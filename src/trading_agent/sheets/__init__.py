"""The spreadsheet (Iter 6 t08): the only module that talks to Google, and the only one importing
``gspread`` (CLAUDE.md).

``api`` is the transport — three requests, Google's failures in three kinds; ``client`` is one
cycle's use of it — the tabs found by id, their header rows checked, `Mine` read, each tab written
whole. The rows themselves are ``dashboard``'s, built on typed models alone (sad.md §5).
"""

from trading_agent.sheets.api import (
    GoogleError,
    GoogleRefused,
    GoogleUnreachable,
    GspreadApi,
    KeyRefused,
    SpreadsheetApi,
    connect,
)
from trading_agent.sheets.client import MineRead, NoSpreadsheet, Sheets, Spreadsheet

__all__ = [
    "GoogleError",
    "GoogleRefused",
    "GoogleUnreachable",
    "GspreadApi",
    "KeyRefused",
    "MineRead",
    "NoSpreadsheet",
    "Sheets",
    "Spreadsheet",
    "SpreadsheetApi",
    "connect",
]
