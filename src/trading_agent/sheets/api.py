"""The spreadsheet as Google's API answers it: three calls, raw JSON, and Google's failures as three
kinds the client can act on — refused, unreachable, or the key itself refused.

With ``client``, the only place ``gspread`` is imported (CLAUDE.md). It goes through gspread's
lower-level client, one pass-through call per request and none of its convenience layer (sad.md §9,
R4), so replacing gspread touches this file only. The credentials ask for the spreadsheets scope
alone: no Drive, so the key opens only the spreadsheets shared with its account (research §2).
"""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any, Final, Protocol, TypeVar

import requests
from google.auth.exceptions import RefreshError, TransportError
from google.oauth2.service_account import Credentials
from gspread.exceptions import APIError
from gspread.http_client import HTTPClient

SCOPES: Final = ("https://www.googleapis.com/auth/spreadsheets",)
# Each connection, and each wait for the next data of an answer, gives up after this — the token's
# request too (sad.md §8). A server trickling an answer slowly is not bounded by it.
TIMEOUT_S: Final = 20.0
# All the client needs of the spreadsheet's description: each tab's id, title and size.
METADATA_FIELDS: Final = "sheets.properties(sheetId,title,gridProperties(rowCount,columnCount))"
# Values as stored, not as shown: a number stays a number, a percent a fraction (t01's Findings 4).
_RENDER: Final = "UNFORMATTED_VALUE"
# Google's own words are kept in a reason, trimmed: an answer that is not JSON is a whole HTML page.
_MAX_MESSAGE: Final = 200
# The spreadsheet's id stays out of every reason: a reason reaches the log, the run and the Log tab,
# and the id is kept with the secrets.
_ID_SHOWN_AS: Final = "<spreadsheet>"

_T = TypeVar("_T")


class GoogleError(Exception):
    """Why a request to Google came to nothing, in words for the Log tab."""

    @property
    def reason(self) -> str:
        return str(self)


class GoogleRefused(GoogleError):
    """Google answered with an error: its HTTP status and its message."""

    def __init__(self, status: int, message: str) -> None:
        super().__init__(f"Google refused the request: {status} {message}".rstrip())
        self.status = status

    @property
    def may_pass(self) -> bool:
        """Too many requests, or Google's own trouble: worth asking again (sad.md §8)."""
        return self.status == 429 or self.status >= 500


class GoogleUnreachable(GoogleError):
    """No answer: the connection failed or dropped before one, or the time ran out."""

    def __init__(self, what: str) -> None:
        super().__init__(f"Google did not answer: {what}")


class KeyRefused(GoogleError):
    """The service account's key could not be read, or Google would not take it."""

    def __init__(self, what: str) -> None:
        super().__init__(f"the service account's key was refused: {what}")


class SpreadsheetApi(Protocol):
    """The three requests the client makes, each answered with Google's JSON as it came."""

    def metadata(self) -> Any: ...

    def values(self, ranges: Sequence[str], *, by_column: bool) -> Any: ...

    def batch_update(self, body: Mapping[str, Any]) -> Any: ...


class GspreadApi:
    """:class:`SpreadsheetApi` over gspread's lower-level client, for one spreadsheet."""

    def __init__(self, http: HTTPClient, spreadsheet_id: str) -> None:
        self._http = http
        self._id = spreadsheet_id

    def metadata(self) -> Any:
        return self._answer(self._http.fetch_sheet_metadata, self._id, {"fields": METADATA_FIELDS})

    def values(self, ranges: Sequence[str], *, by_column: bool) -> Any:
        params: dict[str, Any] = {
            "majorDimension": "COLUMNS" if by_column else "ROWS",
            "valueRenderOption": _RENDER,
        }
        return self._answer(self._http.values_batch_get, self._id, list(ranges), params)

    def batch_update(self, body: Mapping[str, Any]) -> Any:
        return self._answer(self._http.batch_update, self._id, body)

    def _answer(self, call: Callable[..., _T], *args: Any) -> _T:
        try:
            return call(*args)
        except APIError as exc:
            # The response's own status: gspread reads the code from the body, and an answer that
            # is not JSON — a 502 page from Google's front end — would be code -1, never retried.
            message = str(exc.error.get("message", ""))
            raise GoogleRefused(exc.response.status_code, self._short(message)) from exc
        except RefreshError as exc:
            # google-auth raises it with its words first and Google's answer after them.
            words = str(exc.args[0]) if exc.args else ""
            # A token refused for the server's own trouble is marked retryable; anything else — a
            # revoked key, a deleted account, a clock far off — will not pass by asking again.
            if exc.retryable:
                raise GoogleUnreachable(self._short(f"the token: {words}")) from exc
            raise KeyRefused(self._short(words)) from exc
        except (requests.RequestException, TransportError) as exc:
            # A connection failed or dropped before or during the answer, a time-out, an answer
            # that would not decode. Its words name the URL, so the id is taken out of them.
            raise GoogleUnreachable(self._short(f"{type(exc).__name__}: {exc}")) from exc

    def _short(self, text: str) -> str:
        one_line = re.sub(r"\s+", " ", text.replace(self._id, _ID_SHOWN_AS)).strip()
        return one_line if len(one_line) <= _MAX_MESSAGE else one_line[: _MAX_MESSAGE - 1] + "…"


def connect(key_file: Path, spreadsheet_id: str) -> GspreadApi:
    """The spreadsheet, as the service account whose key is in ``key_file``. Nothing is asked of
    Google yet; the token is fetched with the first request."""
    try:
        credentials = Credentials.from_service_account_file(  # type: ignore[no-untyped-call]
            str(key_file), scopes=list(SCOPES)
        )
    except (OSError, ValueError, TypeError, AttributeError, KeyError) as exc:
        # Not there, not JSON, JSON but not a key. The exception's own words are left out: a key
        # file's content must never reach a log.
        raise KeyRefused(f"its file {key_file} cannot be read ({type(exc).__name__})") from exc
    http = HTTPClient(credentials)
    http.set_timeout(TIMEOUT_S)
    return GspreadApi(http, spreadsheet_id)
