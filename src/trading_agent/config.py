"""Configuration loading and validation.

Non-secret settings come from ``config/settings.yaml``; secrets come from ``.env``
(via ``pydantic-settings``). Both are merged into a single validated :class:`Settings`.
"""

from __future__ import annotations

import math
import re
from functools import lru_cache
from datetime import time
from pathlib import Path
from typing import Annotated, ClassVar, Final, Literal, NamedTuple, get_args

import structlog
import yaml
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    PrivateAttr,
    SecretStr,
    ValidationError,
    ValidationInfo,
    field_validator,
    model_validator,
)
from pydantic_settings import BaseSettings, SettingsConfigDict

from trading_agent.logging_setup import register_secret

log = structlog.get_logger(__name__)

# Project root: <root>/src/trading_agent/config.py -> parents[2] == <root>
PROJECT_ROOT = Path(__file__).resolve().parents[2]

_SETTINGS_YAML = PROJECT_ROOT / "config" / "settings.yaml"
_ENV_FILE = PROJECT_ROOT / ".env"

# Public: the trailing calculator holds `Mine`'s upper bound to the same value (Iter 6 t04).
MIN_TRAIL_PCT = 0.5
MAX_TRAIL_PCT = 50.0

# The SEC's fair-access limit (Iter 4 research §3). The setting may be slower, never faster.
_SEC_MAX_REQUESTS_PER_S = 10.0
# The address in config/settings.yaml.example. Refused, so an unedited copy cannot declare to the
# SEC an address nobody reads.
_CONTACT_PLACEHOLDER = "you@example.com"
_ENV_EXAMPLE = PROJECT_ROOT / ".env.example"


def _example_account() -> str | None:
    """The account id ``.env.example`` ships with, read from it rather than written here.

    Refused, so an unedited copy fails at start-up with a message naming the variable, instead of
    connecting and being refused as the wrong account only then (found in Iter 3 t11). Read from
    the file because ``CLAUDE.md`` forbids account ids in code, a placeholder included; without the
    file — an installation that does not ship it — nothing is refused on this ground.
    """
    try:
        lines = _ENV_EXAMPLE.read_text(encoding="utf-8").splitlines()
    except OSError:
        return None
    for line in lines:
        name, sep, value = line.partition("=")
        if sep and name.strip() == "IBKR_ACCOUNT_ID":
            return value.strip() or None
    return None


_ACCOUNT_PLACEHOLDER = _example_account()
# The two kinds of IBKR account the agent may read (ADR 0026), by their ids' letters — a U and digits
# is a live account, DU and digits a paper one — and the port the gateway serves each on by default.
# A paper id may carry one more letter after the DU, as DUR and six digits (found by the switch,
# 2026-12-05).
_LIVE_ACCOUNT: Final = re.compile(r"U\d+")
_PAPER_ACCOUNT: Final = re.compile(r"DU[A-Z]?\d+")
_GATEWAY_PORTS: Final[dict[str, int]] = {"live": 4001, "paper": 4002}
_OTHER_KIND: Final[dict[str, str]] = {"live": "paper", "paper": "live"}


def _account_kind(account: str) -> Literal["live", "paper"] | None:
    """``live`` for a live account's id, ``paper`` for a paper one's, None for anything else."""
    if _LIVE_ACCOUNT.fullmatch(account):
        return "live"
    if _PAPER_ACCOUNT.fullmatch(account):
        return "paper"
    return None


# One local part, then a domain of at least two dot-separated labels, none empty or edged by "-".
_EMAIL = re.compile(r"[^@\s]+@(?:[A-Za-z0-9](?:[A-Za-z0-9-]*[A-Za-z0-9])?\.)+[A-Za-z]{2,}")


class _PricePlan(NamedTuple):
    max_requests_per_hour: int
    max_requests_per_day: int
    max_symbols_per_month: int


_PricePlanName = Literal["starter", "power"]
# The price source's plans for individuals, as Tiingo's pricing page gave them on 2026-10-19
# (Iter 4 research §1, t25): `starter` the free one; `power` the paid one, $30 a month, taken for
# one month to clear the backfill's queue. A stricter setting is fine; a looser one breaks the
# terms, and the monthly symbol count is never exceeded (Iter 4 sad.md §8).
_PRICE_PLANS: dict[str, _PricePlan] = {
    "starter": _PricePlan(50, 1000, 500),
    "power": _PricePlan(10_000, 100_000, 110_328),
}
_DEFAULT_PRICE_PLAN: _PricePlanName = "starter"

# Sections that used to exist. A local file still holding one is refused by name rather than read
# silently, because what replaced it has to be filled in by hand.
_RETIRED_SECTIONS = {
    "capitol_trades": "removed in Iter 4 with Capitol Trades: delete it — congressional trades are "
    "not collected at all since 2026-10-24 (ADR 0019)",
}
# Retired sections a local file may keep; they are dropped unread. `cycle` went in Iter 6 t02: the
# schedule is a deploy fact — the timer's and CYCLE_TIMES_ET's — not something to edit on the host.
_IGNORED_SECTIONS = frozenset({"seed_positions", "cycle"})
# Retired with congressional trades on 2026-10-24 (ADR 0019) — the freshness tiers, the House's and
# the Senate's switches, the Congress tab's id, the folder of the House's documents — and still in
# the host's file. Accepted and dropped unread, and named in the log of every process that loads
# them (`settings_keys_retired`), so a file that keeps them never stops a deploy. Code before
# Iter 6 t18 requires `congress` and `paths.archive_dir`, so they stay while a rollback past it may
# be wanted (rollback plan §2). Any other unknown key is still refused.
_RETIRED_KEYS: Final = (
    "congress",
    "sources.house",
    "sources.senate",
    "sheets.congress_tab_id",
    "paths.archive_dir",
)

# The cycle's schedule (Iter 6 PRD N1, ADR 0015): New York time, Monday to Friday; the first sees
# the open and the last the close through the 15-minute delay. deploy/systemd/trading-cycle.timer
# starts the cycle at these times and the cycle reads them only to show when the next write is due;
# a test holds the two equal, so neither changes without the other (the review of PR #80).
CYCLE_ZONE = "America/New_York"
CYCLE_TIMES_ET: tuple[time, ...] = tuple(
    time(hour, minute)
    for hour, minute in ((9, 45), (10, 45), (11, 45), (12, 45), (13, 45), (14, 45), (15, 45), (16, 15))
)
# The collection's hour (ADR 0011, amended 2026-10-25): deploy/systemd/trading-collect.timer starts it
# then, and Iter 7 reads it only to say when the collection's next report is due (sad §4); a test
# holds the two equal, as it does the cycle's.
COLLECTION_ZONE = "Europe/Berlin"
COLLECTION_TIME = time(3, 30)
_EXAMPLE_HINT = "Hint: config/settings.yaml.example shows every section and key"


class ConfigError(Exception):
    """Raised when configuration cannot be loaded or is invalid."""


def _validate_trail_pct(value: float, *, where: str) -> float:
    if not (MIN_TRAIL_PCT <= value <= MAX_TRAIL_PCT):
        raise ValueError(
            f"{where}: trailing percent {value} out of range "
            f"[{MIN_TRAIL_PCT}, {MAX_TRAIL_PCT}]"
        )
    return value


class TrailingConfig(BaseModel):
    default_pct: float
    # Retired in Iter 6 (ADR 0016): a stock's own percent is set on the dashboard's `Mine` tab.
    # Still loaded, entries and all, since nothing a file holds may stop a deploy, and unused; the
    # cycle says so in its log when entries are left (t09).
    per_ticker_overrides: dict[str, float] = Field(default_factory=dict)

    @field_validator("default_pct")
    @classmethod
    def _check_default(cls, v: float) -> float:
        return _validate_trail_pct(v, where="trailing.default_pct")




class SecConfig(BaseModel):
    """What every request to the SEC declares, and how fast they go (Iter 4 sad.md §8)."""

    # The address is the owner's own: personal data, so a refused value is not echoed.
    model_config = ConfigDict(hide_input_in_errors=True)

    contact_email: str
    # strict: YAML's `yes` would otherwise be read as one request a second.
    max_requests_per_s: float = Field(default=5.0, strict=True)

    @field_validator("contact_email")
    @classmethod
    def _check_contact(cls, v: str) -> str:
        v = v.strip()
        if v.lower() == _CONTACT_PLACEHOLDER:
            raise ValueError(
                "sec.contact_email is still the example's placeholder: put in an address you "
                "read, because the SEC receives it with every request"
            )
        if not _EMAIL.fullmatch(v):
            raise ValueError(
                "sec.contact_email must be an email address the SEC can reach: "
                "it is sent with every request"
            )
        return v

    @field_validator("max_requests_per_s")
    @classmethod
    def _check_rate(cls, v: float) -> float:
        # Written as "not inside the range", so YAML's .nan, which compares false to everything,
        # is refused too.
        if not (0 < v <= _SEC_MAX_REQUESTS_PER_S):
            raise ValueError(
                f"sec.max_requests_per_s must be > 0 and at most {_SEC_MAX_REQUESTS_PER_S:g}, "
                f"the SEC's fair-access limit: {v}"
            )
        return v


class PricesConfig(BaseModel):
    """The free price source's plan and its limits (Iter 4 sad.md §8, t25).

    A limit left out is the plan's; one set may be stricter than the plan's, never looser. Strict,
    so YAML's `yes` is not read as 1. Changing the plan in the file follows the account: `power`
    only while it is paid for, or the source refuses for rate and its check fails. An unknown key
    is refused, so a misspelt `plan` cannot leave the free plan in force unnoticed.
    """

    model_config = ConfigDict(extra="forbid")

    plan: _PricePlanName = _DEFAULT_PRICE_PLAN
    max_requests_per_hour: int = Field(
        default=_PRICE_PLANS[_DEFAULT_PRICE_PLAN].max_requests_per_hour, ge=1, strict=True
    )
    max_requests_per_day: int = Field(
        default=_PRICE_PLANS[_DEFAULT_PRICE_PLAN].max_requests_per_day, ge=1, strict=True
    )
    max_symbols_per_month: int = Field(
        default=_PRICE_PLANS[_DEFAULT_PRICE_PLAN].max_symbols_per_month, ge=1, strict=True
    )

    @model_validator(mode="before")
    @classmethod
    def _limits_default_to_the_plan(cls, data: object) -> object:
        if data is None:
            data = {}  # `prices:` with every line commented out: the defaults, as with no section
        if not isinstance(data, dict):
            return data
        name = data.get("plan", _DEFAULT_PRICE_PLAN)
        plan = _PRICE_PLANS.get(name) if isinstance(name, str) else None
        # An unknown plan fills nothing: its own error says what is wrong.
        return data if plan is None else {**plan._asdict(), **data}

    @field_validator("max_requests_per_hour", "max_requests_per_day", "max_symbols_per_month")
    @classmethod
    def _within_the_plan(cls, v: int, info: ValidationInfo) -> int:
        name = info.data.get("plan")
        if name is None or info.field_name is None:
            return v  # the plan was refused, and that error is the one to read
        limit = getattr(_PRICE_PLANS[name], info.field_name)
        if v > limit:
            raise ValueError(f"at most {limit} on the {name} plan; a higher value breaks its terms")
        return v


class SourceSwitch(BaseModel):
    """Whether the daily collection reads one source; off always says why (Iter 4 sad.md §8)."""

    model_config = ConfigDict(extra="forbid")

    enabled: bool = True
    reason: str | None = None

    @model_validator(mode="after")
    def _off_needs_a_reason(self) -> "SourceSwitch":
        if not self.enabled and not (self.reason and self.reason.strip()):
            raise ValueError(
                "a source switched off needs a reason: the scorecard shows it in place of the check"
            )
        return self


# Shown in place of the earnings check until the key is set (Iter 6 t02, t16).
EARNINGS_NO_KEY_REASON = "no ALPHAVANTAGE_API_KEY in the secrets yet (Iter 6)"


class SourcesConfig(BaseModel):
    """One switch per source of the daily collection, each on unless the file says otherwise —
    except the earnings calendar, off while its key is missing (Iter 6 t02). The House's and the
    Senate's are retired (ADR 0019): the loader drops them unread.

    An unknown key is refused, so a misspelt switch cannot leave a source on unnoticed.
    """

    model_config = ConfigDict(extra="forbid")

    sec: SourceSwitch = Field(default_factory=SourceSwitch)
    broker: SourceSwitch = Field(default_factory=SourceSwitch)
    prices: SourceSwitch = Field(default_factory=SourceSwitch)
    # Iter 6: the earnings calendar. Off, with that reason, while ALPHAVANTAGE_API_KEY is not set —
    # whatever the file says — so a deploy ahead of the key never fails the collection's check every
    # day (the review of PR #76); with the key, on unless the file turns it off (Settings).
    earnings: SourceSwitch = Field(default_factory=SourceSwitch)


class BrokerConfig(BaseModel):
    """Limits on talking to the gateway (PRD §6). Host, port and client id are secrets."""

    connect_timeout_s: float = 30.0
    read_timeout_s: float = 60.0

    @field_validator("connect_timeout_s", "read_timeout_s")
    @classmethod
    def _check_positive(cls, v: float, info: ValidationInfo) -> float:
        # isfinite: YAML's .inf would never fire and .nan compares false to everything.
        if not math.isfinite(v) or v <= 0:
            raise ValueError(f"broker.{info.field_name} must be a finite number > 0: {v}")
        return v


_RETIRED_SHEET_KEYS = frozenset(
    {"positions_sheet_name", "ct_signals_sheet_name", "log_sheet_name", "calendar_sheet_name"}
)


class SheetsConfig(BaseModel):
    """The dashboard's tabs by numeric id — the `gid` in a tab's address — which a rename leaves
    alone (Iter 6 sad.md §8). Id 0, usually the first tab's, is a valid id.

    All optional at load: the cycle checks them when it publishes, so the collection, which never
    publishes, loads a file without them. The titles used before Iter 6 are dropped by name, and the
    Congress tab's id by the loader (ADR 0019); any other unknown key is refused, so a misspelt id
    is never read as "not set".
    """

    model_config = ConfigDict(extra="forbid")

    positions_tab_id: int | None = Field(default=None, ge=0, strict=True)
    scorecard_tab_id: int | None = Field(default=None, ge=0, strict=True)
    log_tab_id: int | None = Field(default=None, ge=0, strict=True)
    calendar_tab_id: int | None = Field(default=None, ge=0, strict=True)
    mine_tab_id: int | None = Field(default=None, ge=0, strict=True)
    # Iter 5 (candidates t12): two tabs the agent writes and one the user keeps. Unlike the tabs
    # above, a cycle passes over one whose id is not set and says so in its run's record, without
    # a tab recorded as not written: the owner's spreadsheet has none of them until they are added.
    candidates_tab_id: int | None = Field(default=None, ge=0, strict=True)
    findings_tab_id: int | None = Field(default=None, ge=0, strict=True)
    rules_tab_id: int | None = Field(default=None, ge=0, strict=True)
    # The post-sale watch (ADR 0024): a tab the agent writes, passed over like the selection's
    # while its id is not set (PRD AC-14).
    sold_tab_id: int | None = Field(default=None, ge=0, strict=True)
    # Portfolio progress (ADR 0027): a tab the agent writes, passed over the same way while its id
    # is not set (PRD AC-19).
    progress_tab_id: int | None = Field(default=None, ge=0, strict=True)

    @model_validator(mode="before")
    @classmethod
    def _drop_retired_titles(cls, value: object) -> object:
        if isinstance(value, dict):
            return {k: v for k, v in value.items() if k not in _RETIRED_SHEET_KEYS}
        return value

    @model_validator(mode="after")
    def _distinct(self) -> "SheetsConfig":
        ids = [v for v in self.model_dump().values() if v is not None]
        if len(ids) != len(set(ids)):
            raise ValueError(f"sheets: two tabs share an id: {sorted(ids)}")
        return self


# The bounds of the selection's thresholds (candidates PRD §8). Wide enough for any value the owner
# may want once the first selections show how many companies pass, narrow enough that a typo — a
# percent where a fraction belongs, a negative floor — is refused by name rather than run for a month.
# Strict, so YAML's `yes` is not read as 1, and finite, so `.nan` and `.inf` are refused too.
_MAX_FLOOR_USD = 1_000_000_000_000  # a trillion dollars: above it no company would pass
_UsdFloor = Annotated[int, Field(ge=0, le=_MAX_FLOOR_USD, strict=True)]
_Fraction = Annotated[float, Field(ge=0, le=1, strict=True, allow_inf_nan=False)]
_FiscalYears = Annotated[int, Field(ge=1, le=10, strict=True)]


class _OptionalSection(BaseModel):
    """A settings section a file may leave out, or leave with every line commented out: either way,
    its defaults. An unknown key is refused, so a misspelt setting cannot leave a default in force
    unnoticed."""

    model_config = ConfigDict(extra="forbid")

    @model_validator(mode="before")
    @classmethod
    def _empty_section_is_the_defaults(cls, data: object) -> object:
        # `candidates:` with every line commented out: the defaults, as with no section.
        return {} if data is None else data


class SoldConfig(_OptionalSection):
    """The post-sale watch's limits (PRD §1; ADR 0024). The rebound itself is not here: it is the
    default trailing percent, by the owner's choice of 2026-11-16, so the two 8%s move together.

    Optional, so a file written before the watch loads with the defaults.
    """

    # Below this profit, as a percent of the re-entry level, no protective stop is suggested: the
    # default one is, with the user's own money at risk shown (PRD AC-04).
    profit_floor_pct: float = Field(default=4.0, gt=0, le=50, strict=True, allow_inf_nan=False)
    # A typed sale price further than this from the agent's own last price for the stock is a likely
    # typo, and refused (AC-07).
    typo_pct: float = Field(default=20.0, gt=0, le=100, strict=True, allow_inf_nan=False)
    # The broker's history for the sale's day further than this from the agent's own price that day
    # is a split (AC-08).
    split_tolerance_pct: float = Field(default=10.0, gt=0, le=50, strict=True, allow_inf_nan=False)
    # At most this many stocks watched at once; one more is refused on `Mine` (N3).
    max_watches: int = Field(default=20, ge=1, le=50, strict=True)
    # Seconds a cycle may spend pricing watched stocks, after the holdings (N3, N5).
    pricing_budget_s: float = Field(default=60.0, gt=0, le=300, strict=True, allow_inf_nan=False)


class CandidatesConfig(_OptionalSection):
    """The monthly selection's thresholds, T1–T9 of the candidates PRD §8, each default the value
    the owner approved on 2026-10-23. They live here so they can change after the first selections
    show how many companies pass; a selection records the T1–T8 it ran with (`selections.method`).

    Optional, so a file written before Iter 5 loads with the defaults. An unknown key is refused, so
    a misspelt threshold cannot leave the default in force unnoticed.
    """

    model_config = ConfigDict(extra="forbid")

    # T9: when the selection is due, not what it checks: kept out of `selections.method`. Only the
    # weekday: the hour is the timer's (deploy/systemd/trading-select.timer, 10:00 Kyiv), which the
    # code reads as `candidates.schedule.SELECTION_HOUR_KYIV`, a test holding the two equal (t11).
    SCHEDULE: ClassVar[frozenset[str]] = frozenset({"selection_weekday"})
    # How the selection asks its sources, not what it checks: kept out of `selections.method` too.
    LIMITS: ClassVar[frozenset[str]] = frozenset(
        {"max_free_symbols", "report_retry_days", "max_estimate_requests"}
    )
    # How a candidate's row reads, not which companies are chosen (candidates-additions sad.md §8):
    # kept out of `selections.method` as well.
    DISPLAY: ClassVar[frozenset[str]] = frozenset(
        {
            "growing_min_cagr",
            "dividend_jump_ratio",
            "dividend_cut_ratio",
            "eps_unchanged_within",
            "revenue_unchanged_within",
            "margin_unchanged_within_points",
            "report_news_days",
        }
    )

    # T1, the size and trading floors. Revenue at stage 1, with no price; the rest at stage 2.
    min_revenue_usd: _UsdFloor = 100_000_000
    min_market_value_usd: _UsdFloor = 300_000_000
    min_traded_per_day_usd: _UsdFloor = 1_000_000  # close × volume, averaged over traded_sessions
    traded_sessions: int = Field(default=20, ge=1, le=60, strict=True)
    # T2: operating income after tax_rate ÷ (equity + debt), at least min_return_on_capital.
    min_return_on_capital: _Fraction = 0.10
    tax_rate: _Fraction = 0.21
    # T3: the latest operating margin at most this many percentage points below its five-year
    # average — 2.0 lets 12% pass against 14%, not against 14.5%.
    max_margin_drop_points: float = Field(
        default=2.0, ge=0, le=100, strict=True, allow_inf_nan=False
    )
    # T4: debt less cash at most this many years of operating income before depreciation and
    # amortisation; net cash passes whatever the value.
    max_net_debt_to_ebitda: float = Field(
        default=2.0, ge=0, le=10, strict=True, allow_inf_nan=False
    )
    # T5: free cash flow above zero in at least min_fcf_positive_years of the last fcf_years.
    min_fcf_positive_years: _FiscalYears = 4
    fcf_years: _FiscalYears = 5
    # T6: the latest fiscal year's revenue above that of this many fiscal years before.
    revenue_years: _FiscalYears = 5
    # T7: shares outstanding up more than this fraction in a year is a warning sign.
    max_share_growth: _Fraction = 0.10
    # T8: the rows the Candidates tab shows, cheapest first.
    rows: int = Field(default=20, ge=1, le=100, strict=True)
    # T9: the first such weekday of each month — Python's numbering, 0 Monday to 6 Sunday, so 5 is
    # Saturday, when no market is open. The hour, 10:00 Kyiv, is the timer's (SCHEDULE).
    selection_weekday: int = Field(default=5, ge=0, le=6, strict=True)
    # The most companies one selection asks the free price source for (t11): one past it is counted
    # not priced, "free cap". The source's 500 symbols a month on the free plan are shared with the
    # daily collection (t25), and a broker that lost its market data permissions would send every
    # healthy company there (t10's findings). 0 asks it for none.
    max_free_symbols: int = Field(default=100, ge=0, le=500, strict=True)
    # The growth label (candidates-additions PRD AC-04): "growing" when revenue's compound average
    # over three fiscal years is at least this a year, and the last year not below zero.
    growing_min_cagr: _Fraction = 0.10
    # The dividend's marks (AC-03): "may include a one-off payment" when twelve months' dividends are
    # more than this times the twelve months before; "may have been cut" when the latest quarter's
    # is less than this times the same quarter a year before.
    dividend_jump_ratio: float = Field(default=1.5, gt=1, le=10, strict=True, allow_inf_nan=False)
    dividend_cut_ratio: float = Field(default=0.5, gt=0, lt=1, strict=True, allow_inf_nan=False)
    # The report conclusion (drop 2, AC-06): a fact is "unchanged" within these of what it is
    # compared with, and improved or worse beyond them — earnings per share within this fraction of
    # the analysts' estimate, revenue within this fraction of the same quarter a year before, the
    # operating margin within this many percentage points of it.
    eps_unchanged_within: _Fraction = 0.02
    revenue_unchanged_within: _Fraction = 0.01
    margin_unchanged_within_points: float = Field(
        default=0.5, ge=0, le=100, strict=True, allow_inf_nan=False
    )
    # A conclusion is news — named on Findings and in the day summary — when its report was filed
    # after the selection began and at most this many days before the conclusion was first stored
    # (sad.md §6); a catch-up is not.
    report_news_days: int = Field(default=7, ge=0, le=31, strict=True)
    # The days a pending fact is tried again — the report's figures, the estimate — before it reads
    # "unknown" or "no estimate" (AC-11, AC-12). Days with an answer only: a refusal is not one.
    report_retry_days: int = Field(default=5, ge=1, le=30, strict=True)
    # The most requests to the estimate's source on one day, from midnight Kyiv (N3): Alpha Vantage's
    # free 25 a day less the calendar's one, and two to spare. 0 asks it for none: every estimate
    # stays pending.
    max_estimate_requests: int = Field(default=22, ge=0, le=24, strict=True)

    @model_validator(mode="after")
    def _years_within_their_window(self) -> "CandidatesConfig":
        if self.min_fcf_positive_years > self.fcf_years:
            raise ValueError(
                "candidates.min_fcf_positive_years must be at most candidates.fcf_years, the years "
                f"it counts within: {self.min_fcf_positive_years} > {self.fcf_years}"
            )
        return self

    def method(self) -> dict[str, int | float]:
        """T1–T8 by name, as a selection records the thresholds it was formed by."""
        return self.model_dump(exclude=set(self.SCHEDULE | self.LIMITS | self.DISPLAY))


# Shown in place of the notifications and the reports while their secrets are missing (Iter 7,
# PRD AC-19).
NOTIFY_NO_TOKEN_REASON = "no TELEGRAM_BOT_TOKEN in the secrets yet (Iter 7)"
NOTIFY_NO_CHAT_REASON = "no TELEGRAM_CHAT_ID in the secrets yet (Iter 7)"
REPORTS_NO_NOTIFICATIONS_REASON = "notifications are off, so nothing is reported either (Iter 7)"
REPORTS_NO_CHECKS_REASON = "no watcher check named in notify.checks (Iter 7)"
REPORTS_NO_PING_KEY_REASON = "no HEALTHCHECKS_PING_KEY in the secrets yet (Iter 7)"
REPORTS_NO_API_KEY_REASON = "no HEALTHCHECKS_API_KEY in the secrets yet (Iter 7)"

# The processes that notify, each with a check of its own at the watcher (ADR 0021).
NotifyProcess = Literal["cycle", "collection", "selection"]
# A Healthchecks slug: lower-case letters, digits, dashes and underscores.
_SLUG = re.compile(r"[a-z0-9_-]{1,100}")
_DAY_MINUTES = 24 * 60
_MARK_MAX = 20
# Each run's usual minutes, and the grace after them: an hour and 15 minutes for the cycle, so one
# failed delivery is absorbed by the next cycle (PRD AC-06, N2); 15 minutes for the daily runs
# (sad §4, §11). A file naming some runs keeps these for the rest. The daily runs' "usual" is two
# hours, never past their unit's own limit (`TimeoutStartSec=20h` for trading-collect, `2h` for
# trading-select, held by a test): 26 October's collection took 74 minutes, so two hours spares an
# ordinary night, and a collection that never starts is noticed at 06:45 Kyiv the same morning
# rather than at 00:45 the next night. A backfill of hours is then "late" while it still runs; its
# report brings the check back (t14, after the review of PR #134). The cycle, an hour away, stays 5.
_USUAL_MINUTES: Final = {"cycle": 5, "collection": 2 * 60, "selection": 2 * 60}
_GRACE_MINUTES: Final = {"cycle": 75, "collection": 15, "selection": 15}


class _PerProcessMinutes(BaseModel):
    """A number of minutes for each of the three processes that notify."""

    model_config = ConfigDict(extra="forbid")

    cycle: int = Field(ge=1, le=_DAY_MINUTES, strict=True)
    collection: int = Field(ge=1, le=_DAY_MINUTES, strict=True)
    selection: int = Field(ge=1, le=_DAY_MINUTES, strict=True)

    def of(self, process: NotifyProcess) -> int:
        """The minutes set for ``process``."""
        minutes: int = getattr(self, process)
        return minutes


class _WatcherChecks(BaseModel):
    """Each process's check at the watcher, by slug; none, and that process never reports."""

    model_config = ConfigDict(extra="forbid")

    cycle: str | None = "trading-cycle"
    collection: str | None = "trading-collect"
    selection: str | None = "trading-select"

    @field_validator("cycle", "collection", "selection")
    @classmethod
    def _a_slug(cls, v: str | None, info: ValidationInfo) -> str | None:
        if v is not None and _SLUG.fullmatch(v) is None:
            raise ValueError(
                f"notify.checks.{info.field_name} must be a check's slug — lower-case letters, "
                f"digits, dashes and underscores — not {v!r}"
            )
        return v

    def of(self, process: NotifyProcess) -> str | None:
        """The slug ``process`` reports to, or None."""
        slug: str | None = getattr(self, process)
        return slug


class NotifyConfig(_OptionalSection):
    """Iter 7's notifications and reports (data-model.md § Settings and secrets; sad §4, §8).

    Optional, so a file written before Iter 7 loads with the defaults. Whether anything is sent at
    all is the secrets' to say (`Settings.notifications`, `Settings.reports`): without the bot's
    token or the chat id nothing is sent, and nothing is reported either.
    """

    # Put before every message. The Mac's settings set it, so its messages — through the one bot, to
    # the one chat — read as from development (PRD N6, amended 2026-10-25). Empty on the host.
    mark: str = ""
    # Each process's usual run time, added to its next start for its deadline, and the grace after it
    # (sad §4).
    usual_minutes: _PerProcessMinutes = Field(
        default_factory=lambda: _PerProcessMinutes(**_USUAL_MINUTES)
    )
    grace_minutes: _PerProcessMinutes = Field(
        default_factory=lambda: _PerProcessMinutes(**_GRACE_MINUTES)
    )
    # The most a run spends on the chat and the watcher together; the next run is the retry. At most
    # the PRD's 15 seconds (N3).
    budget_seconds: int = Field(default=15, ge=1, le=15, strict=True)
    checks: _WatcherChecks = Field(default_factory=_WatcherChecks)

    @model_validator(mode="before")
    @classmethod
    def _named_runs_over_the_defaults(cls, data: object) -> object:
        # `grace_minutes: {cycle: 90}` changes the cycle's and keeps the others' defaults, as
        # `checks` does; an empty `usual_minutes:` is the defaults. A misspelt run is still refused.
        if not isinstance(data, dict):
            return data
        merged = dict(data)
        for key, defaults in (("usual_minutes", _USUAL_MINUTES), ("grace_minutes", _GRACE_MINUTES)):
            value = merged.get(key)
            if value is None and key in merged:
                merged[key] = dict(defaults)
            elif isinstance(value, dict):
                merged[key] = {**defaults, **value}
        return merged

    @field_validator("mark")
    @classmethod
    def _mark_on_one_line(cls, v: str) -> str:
        # Any line break — \n, \r, \v, \f, \x85,   — would split the message's first line.
        mark = v.strip()
        if len(mark.splitlines()) > 1:
            raise ValueError("notify.mark must fit on one line")
        if len(mark) > _MARK_MAX:
            raise ValueError(f"notify.mark must be at most {_MARK_MAX} characters")
        return mark


class PathsConfig(BaseModel):
    state_db: Path
    disclosures_db: Path
    # Optional, so a file written before Iter 5 loads: the monthly selection's own file (sad §4).
    # Unnamed, it goes beside state.db (`_beside_state_db`); the default here is never reached.
    candidates_db: Path = Field(default=Path("data/candidates.db"), validate_default=True)
    # Optional, so a file written before Iter 7 loads: the notifications' own file (ADR 0022).
    notifications_db: Path = Field(default=Path("data/notifications.db"), validate_default=True)
    logs_dir: Path

    @model_validator(mode="before")
    @classmethod
    def _beside_state_db(cls, data: object) -> object:
        # A file the settings do not name goes in state.db's directory, never under the code: on the
        # host the code is /opt/trading-agent/app and the only directory the units may write is
        # /opt/trading-agent/data, where state.db is (runbook). A file written before the two were
        # added then needs no new line — and a line older code does not know is one a rollback
        # would trip on (rollback plan §2). A relative state_db gives a relative neighbour, made
        # absolute against the project as every path here is.
        if not isinstance(data, dict) or not isinstance(data.get("state_db"), (str, Path)):
            return data
        beside = Path(data["state_db"]).parent
        merged = dict(data)
        for key, name in (("candidates_db", "candidates.db"), ("notifications_db", "notifications.db")):
            if merged.get(key) is None:
                merged[key] = beside / name
        return merged

    @field_validator("state_db", "disclosures_db", "candidates_db", "notifications_db", "logs_dir")
    @classmethod
    def _absolutize(cls, v: Path) -> Path:
        return v if v.is_absolute() else (PROJECT_ROOT / v).resolve()

    @model_validator(mode="after")
    def _check_distinct_databases(self) -> "PathsConfig":
        # Each file has its own migration chain and version (ADR 0013, 0022); one cannot hold two.
        named = (
            ("state_db", self.state_db),
            ("disclosures_db", self.disclosures_db),
            ("candidates_db", self.candidates_db),
            ("notifications_db", self.notifications_db),
        )
        # Compared resolved: `/x/data/./state.db`, or a link to it, is still state.db.
        for i, (first, path) in enumerate(named):
            for second, other in named[i + 1 :]:
                if path.resolve() == other.resolve():
                    raise ValueError(
                        f"paths.{first} and paths.{second} must be different files: {path}"
                    )
        return self


# Telegram: a chat's number has at most 52 significant bits, the bound its API documents; a channel's
# public name starts with a letter and is 5 to 32 of these.
_CHAT_NUMBER_MAX = 2**52
_CHANNEL = re.compile(r"@[A-Za-z][A-Za-z0-9_]{4,31}")


def _is_chat_number(text: str) -> bool:
    """Whether ``text`` is a chat's number: an integer, not zero, within Telegram's 52 bits."""
    if re.fullmatch(r"-?\d{1,17}", text) is None:
        return False
    return 0 < abs(int(text)) <= _CHAT_NUMBER_MAX


class _Secrets(BaseSettings):
    """Secrets loaded from ``.env`` / environment."""

    model_config = SettingsConfigDict(
        env_file=str(_ENV_FILE),
        env_file_encoding="utf-8",
        extra="ignore",
        # A refused value must not be echoed into the error, the console or a log: these are secrets.
        hide_input_in_errors=True,
    )

    ibkr_account_id: str = Field(..., min_length=1)
    ibkr_gateway_host: str = "127.0.0.1"
    ibkr_gateway_port: int = 4002
    ibkr_client_id: int = 42
    # The daily collection's own API client (Iter 4): two clients with one id displace each other.
    ibkr_collection_client_id: int = 43
    # The monthly selection's own (candidates t11). Unset, the collection's + 1: what
    # `selection_client_id` gives. The selection starts at 09:00 Berlin while a collection begun at
    # 03:30 may still be at work, and the hourly cycle may run beside either.
    ibkr_selection_client_id: int | None = None
    # The free price source's key (Tiingo, personal-use plan); needed once prices are fetched.
    tiingo_api_key: SecretStr | None = None
    # The earnings calendar's key (Alpha Vantage, free plan); the fetcher adds it to each request.
    alphavantage_api_key: SecretStr | None = None
    google_service_account_json_path: str | None = None
    sheets_spreadsheet_id: str | None = None
    # Iter 7 (ADR 0021): one bot for the host and the Mac; the user's chat; the watcher's project ping
    # key and its API key, which can change checks. None of them ever in a log line (PRD AC-16).
    telegram_bot_token: SecretStr | None = None
    telegram_chat_id: SecretStr | None = None
    healthchecks_ping_key: SecretStr | None = None
    healthchecks_api_key: SecretStr | None = None
    log_level: str = "INFO"

    @field_validator("ibkr_account_id")
    @classmethod
    def _check_account(cls, v: str) -> str:
        # CLAUDE.md hard constraint 2, ADR 0026: the live account (U…) through its own user, or the
        # paper account (DU…) for development and as the way back. Nothing else is IBKR's.
        if _account_kind(v) is None:
            raise ValueError(
                "ibkr_account_id must be the live account (U...) or the paper account (DU...)"
            )
        if v == _ACCOUNT_PLACEHOLDER:
            raise ValueError(
                "IBKR_ACCOUNT_ID is still the example's placeholder: put in the account the "
                "gateway serves"
            )
        return v

    @model_validator(mode="after")
    def _check_account_port(self) -> "_Secrets":
        # The gateway serves the live account on 4001 and the paper one on 4002, by its own default
        # (ADR 0026): an account id on the other account's port is a switch done by half, refused
        # here rather than at the first cycle's connect (`BrokerWrongAccount`). Any other port — a
        # tunnel forwarding elsewhere — is the connector's to check.
        kind = _account_kind(self.ibkr_account_id)
        assert kind is not None  # the field's own check refused every other id
        other = _OTHER_KIND[kind]
        if self.ibkr_gateway_port == _GATEWAY_PORTS[other]:
            raise ValueError(
                f"ibkr_gateway_port {self.ibkr_gateway_port} is where the gateway serves the {other} "
                f"account, not the {kind} one: set IBKR_GATEWAY_PORT={_GATEWAY_PORTS[kind]}, or the "
                "port a tunnel forwards to it"
            )
        return self

    @field_validator("ibkr_client_id", "ibkr_collection_client_id", "ibkr_selection_client_id")
    @classmethod
    def _check_client_id(cls, v: int | None, info: ValidationInfo) -> int | None:
        # Client id 0 makes the client library send reqAutoOpenOrders on every connect — an
        # order-binding request, which ADR 0001's read-only surface excludes.
        if v is not None and v < 1:
            raise ValueError(f"{info.field_name} must be >= 1")
        return v

    @field_validator(
        "tiingo_api_key",
        "alphavantage_api_key",
        "telegram_bot_token",
        "telegram_chat_id",
        "healthchecks_ping_key",
        "healthchecks_api_key",
        mode="before",
    )
    @classmethod
    def _blank_key_is_none(cls, v: object) -> object:
        # `TIINGO_API_KEY=`, as in .env.example, means "no key yet" rather than an empty key.
        return None if isinstance(v, str) and not v.strip() else v

    @field_validator("telegram_chat_id", mode="before")
    @classmethod
    def _a_chat_id(cls, v: object) -> object:
        # A user's chat is a number, a group's a negative one, a channel @its_name. Never echoed.
        if isinstance(v, str) and v.strip():
            chat = v.strip()
            if not (_is_chat_number(chat) or _CHANNEL.fullmatch(chat)):
                raise ValueError(
                    "telegram_chat_id must be a chat's number, never zero and at most 2**52 either "
                    "way, or a channel's @name: a letter, then four to 31 letters, digits or "
                    "underscores"
                )
            return chat
        return v

    @model_validator(mode="after")
    def _check_distinct_client_ids(self) -> "_Secrets":
        if self.ibkr_collection_client_id == self.ibkr_client_id:
            raise ValueError(
                "ibkr_collection_client_id must differ from ibkr_client_id: "
                "two API clients with one id displace each other at the gateway"
            )
        if self.selection_client_id in (self.ibkr_client_id, self.ibkr_collection_client_id):
            # Named, never shown. Unset, it is the collection's + 1, so a cycle's id one above the
            # collection's clashes with no line in the file saying so: the message says why.
            unset = (
                " (unset, so ibkr_collection_client_id + 1)"
                if self.ibkr_selection_client_id is None
                else ""
            )
            raise ValueError(
                f"ibkr_selection_client_id{unset} must differ from ibkr_client_id and "
                "ibkr_collection_client_id: two API clients with one id displace each other at "
                "the gateway"
            )
        return self

    @property
    def selection_client_id(self) -> int:
        """The monthly selection's client id in force: its own, or the collection's + 1."""
        if self.ibkr_selection_client_id is not None:
            return self.ibkr_selection_client_id
        return self.ibkr_collection_client_id + 1


# SPY on ARCA at the broker (scripts/proofs/dividend_source.py, the live gateway, 13 Dec 2026).
SPY_INSTRUMENT_ID: Final = 756733


class ProgressConfig(_OptionalSection):
    """Portfolio progress's settings (PRD §1, sad.md §5; ADR 0027), each with the owner's value of
    2026-12-05 as its default. Optional, so a file written before the feature loads with them."""

    # A sale's verdict is fixed at the close this many sessions after it, unless a re-buy comes
    # first (PRD AC-14).
    verdict_sessions: int = Field(default=20, ge=1, le=250, strict=True)
    # A full sale at or below the recommended stop of its last reading, plus this percent of that
    # stop, is a stop sale; the rest are manual (AC-14).
    stop_sale_within_pct: float = Field(default=1.0, ge=0, le=10, strict=True, allow_inf_nan=False)
    # The S&P 500 is its fund's split-restated close, as the daily history gives it (sad.md §4).
    benchmark_symbol: str = Field(default="SPY", pattern=r"^[A-Z][A-Z.]{0,9}$")
    benchmark_exchange: str = Field(default="ARCA", pattern=r"^[A-Z]{2,10}$")
    # The fund's own id at the broker, which the market reading's quote is asked for by every
    # cycle (market-or-stock t04): a listing's id never changes. Left out, SPY's on ARCA — 756733,
    # read on the live gateway on 13 Dec 2026; required for any other fund.
    benchmark_instrument_id: int | None = Field(default=None, gt=0, strict=True)

    @model_validator(mode="after")
    def _a_fund_other_than_spy_names_its_id(self) -> ProgressConfig:
        if self.benchmark_instrument_id is None and self.benchmark_symbol != "SPY":
            raise ValueError(
                f"benchmark_instrument_id: the broker's id of {self.benchmark_symbol} is needed; "
                f"only SPY's is known without it"
            )
        if self.benchmark_symbol == "SPY" and self.benchmark_instrument_id not in (
            None,
            SPY_INSTRUMENT_ID,
        ):
            # The label, the close's history and the reading's quote must name one fund.
            raise ValueError(
                f"benchmark_instrument_id: SPY's broker id is {SPY_INSTRUMENT_ID}, "
                f"not {self.benchmark_instrument_id}; leave it out for SPY"
            )
        return self

    @property
    def benchmark_id(self) -> int:
        """The fund's broker id: the one given, or SPY's."""
        return self.benchmark_instrument_id or SPY_INSTRUMENT_ID


class MarketConfig(_OptionalSection):
    """The market reading's rule (market-or-stock PRD §1, sad.md §5), with the owner's values of
    2026-12-13 as its defaults. Optional, so a file written before the feature loads with them."""

    # A move down by less than this percent is no fall — a holding's is "a little move today", the
    # market's leaves a holding's fall its own — and a move of exactly this much is one (AC-01,
    # AC-04, AC-05). In steps of 0.1, as the line prints the moves it is compared with.
    fall_pct: float = Field(default=1.0, gt=0, le=10, strict=True, allow_inf_nan=False)
    # Up to this many times the market's fall, a holding moved with the market; beyond, mostly on
    # its own (AC-02, AC-03). In steps of 0.1, as the line prints the multiple.
    times: float = Field(default=3.0, ge=1, le=20, strict=True, allow_inf_nan=False)

    @field_validator("fall_pct", "times")
    @classmethod
    def _in_tenths(cls, value: float) -> float:
        # 2.95 would make a printed 3.0× read "mostly its own": a rule the user cannot check by eye.
        if abs(value * 10 - round(value * 10)) > 1e-9:
            raise ValueError(f"a step of 0.1 is the finest the line prints, not {value}")
        return value


class Settings(BaseModel):
    # hide_input: a missing section is reported with the whole input as its value, and the input
    # carries the secrets; the messages written in this module state the values worth showing.
    # forbid: a misspelt section — `source:` for `sources:` — would otherwise be dropped and its
    # defaults used, leaving on a source the file switches off.
    model_config = ConfigDict(hide_input_in_errors=True, extra="forbid")

    trailing: TrailingConfig
    # Optional, so a settings.yaml written before Iter 3 still loads.
    broker: BrokerConfig = Field(default_factory=BrokerConfig)
    sec: SecConfig
    prices: PricesConfig = Field(default_factory=PricesConfig)
    sources: SourcesConfig = Field(default_factory=SourcesConfig)
    # Optional, so a file written before Iter 6 loads (t02).
    sheets: SheetsConfig = Field(default_factory=SheetsConfig)
    # Optional, so a file written before Iter 5 loads with the approved thresholds.
    candidates: CandidatesConfig = Field(default_factory=CandidatesConfig)
    # Optional, so a file written before Iter 7 loads.
    notify: NotifyConfig = Field(default_factory=NotifyConfig)
    # Optional, so a file written before the post-sale watch loads (ADR 0024).
    sold: SoldConfig = Field(default_factory=SoldConfig)
    # Optional, so a file written before portfolio progress loads (ADR 0027).
    progress: ProgressConfig = Field(default_factory=ProgressConfig)
    # Optional, so a file written before market-or-stock loads with the owner's rule.
    market: MarketConfig = Field(default_factory=MarketConfig)
    paths: PathsConfig
    secrets: _Secrets
    # The retired keys the file still holds, dotted — `sources.house` — dropped unread (ADR 0019).
    # Private, so only the loader sets it: a file naming it is refused like any unknown key.
    _retired_keys: tuple[str, ...] = PrivateAttr(default=())

    @property
    def retired_keys(self) -> tuple[str, ...]:
        """The retired keys the settings file still holds, as log_retired_keys names them."""
        return self._retired_keys

    @property
    def notifications(self) -> SourceSwitch:
        """Whether messages are sent: only with the bot's token and the chat id (PRD AC-19)."""
        if self.secrets.telegram_bot_token is None:
            return SourceSwitch(enabled=False, reason=NOTIFY_NO_TOKEN_REASON)
        if self.secrets.telegram_chat_id is None:
            return SourceSwitch(enabled=False, reason=NOTIFY_NO_CHAT_REASON)
        return SourceSwitch()

    @property
    def reports(self) -> SourceSwitch:
        """Whether runs report to the watcher: never while notifications are off, since a run that
        cannot tell the user has not told them (sad §8); never with no check named at all — the
        Mac's settings; and only with the watcher's ping key and API key. A process whose own check
        is not named still never reports (`watcher_check`)."""
        if not self.notifications.enabled:
            return SourceSwitch(enabled=False, reason=REPORTS_NO_NOTIFICATIONS_REASON)
        checks = self.notify.checks
        if all(checks.of(process) is None for process in get_args(NotifyProcess)):
            return SourceSwitch(enabled=False, reason=REPORTS_NO_CHECKS_REASON)
        if self.secrets.healthchecks_ping_key is None:
            return SourceSwitch(enabled=False, reason=REPORTS_NO_PING_KEY_REASON)
        if self.secrets.healthchecks_api_key is None:
            return SourceSwitch(enabled=False, reason=REPORTS_NO_API_KEY_REASON)
        return SourceSwitch()

    def watcher_check(self, process: NotifyProcess) -> str | None:
        """The slug ``process`` reports to, or None when it does not report at all."""
        return self.notify.checks.of(process) if self.reports.enabled else None

    @model_validator(mode="after")
    def _earnings_needs_its_key(self) -> "Settings":
        if self.secrets.alphavantage_api_key is None and self.sources.earnings.enabled:
            self.sources.earnings = SourceSwitch(enabled=False, reason=EARNINGS_NO_KEY_REASON)
        return self


def _read_yaml(path: Path) -> dict[str, object]:
    if not path.exists():
        raise ConfigError(
            f"Config file not found: {path}\n"
            "Hint: cp config/settings.yaml.example config/settings.yaml"
        )
    try:
        with path.open("r", encoding="utf-8") as fh:
            data = yaml.safe_load(fh)
    except yaml.YAMLError as exc:
        raise ConfigError(f"Invalid YAML in {path}: {exc}") from exc
    if not isinstance(data, dict):
        raise ConfigError(f"Config root must be a mapping in {path}")
    return data


def build_settings(
    yaml_path: Path | None = None,
    env_file: Path | None = None,
) -> Settings:
    """Load and validate settings from explicit paths (uncached).

    When a path is omitted the module-level default is resolved at call time
    (so tests can monkeypatch it). Raises :class:`ConfigError` on a missing or
    invalid file, or on a validation failure.
    """
    yaml_path = yaml_path if yaml_path is not None else _SETTINGS_YAML
    env_file = env_file if env_file is not None else _ENV_FILE
    raw = _read_yaml(yaml_path)
    for section, why in _RETIRED_SECTIONS.items():
        if section in raw:
            raise ConfigError(f"Settings section '{section}' in {yaml_path} is {why}")
    kept, retired = _drop_retired_keys(
        {key: value for key, value in raw.items() if key not in _IGNORED_SECTIONS}
    )
    try:
        secrets = _Secrets(_env_file=str(env_file) if env_file else None)  # type: ignore[call-arg]
        settings = Settings.model_validate({**kept, "secrets": secrets})
        settings._retired_keys = retired
    except ConfigError:
        raise
    except ValidationError as exc:
        # A missing or unknown key is a file out of step with the example, as after a release
        # that adds or retires a section. The secrets' own errors are about .env instead.
        shape = exc.title == Settings.__name__ and any(
            e["type"] in ("missing", "extra_forbidden") for e in exc.errors()
        )
        hint = f"\n{_EXAMPLE_HINT}" if shape else ""
        raise ConfigError(f"Invalid configuration: {exc}{hint}") from exc
    except Exception as exc:  # noqa: BLE001 -- normalize into ConfigError
        raise ConfigError(f"Invalid configuration: {exc}") from exc
    # Every key masked by its value in every log line and failure from now on (Iter 7 t06, AC-16).
    for key in (
        secrets.tiingo_api_key,
        secrets.alphavantage_api_key,
        secrets.telegram_bot_token,
        secrets.healthchecks_ping_key,
        secrets.healthchecks_api_key,
    ):
        if key is not None:
            register_secret(key.get_secret_value())
    return settings


def _drop_retired_keys(raw: dict[str, object]) -> tuple[dict[str, object], tuple[str, ...]]:
    """``raw`` without the retired keys it holds (_RETIRED_KEYS), and their dotted names. A section
    is copied before a key is taken out of it, so ``raw`` itself is left as read."""
    kept = dict(raw)
    found: list[str] = []
    for name in _RETIRED_KEYS:
        section, _, key = name.partition(".")
        if not key:
            if section in kept:
                del kept[section]
                found.append(name)
            continue
        body = kept.get(section)
        if isinstance(body, dict) and key in body:
            kept[section] = {k: v for k, v in body.items() if k != key}
            found.append(name)
    return kept, tuple(found)


def log_retired_keys(settings: Settings) -> None:
    """Name in the log, once it is set up, the retired keys the settings file still holds: read by
    nothing since congressional trades were retired (ADR 0019), and to be deleted once no rollback
    past Iter 6 t18 is wanted — code before it requires some of them (rollback plan §2)."""
    if settings.retired_keys:
        log.warning("settings_keys_retired", keys=list(settings.retired_keys), adr="0019")


@lru_cache(maxsize=1)
def load_settings() -> Settings:
    """Load and validate settings (cached singleton). Raises ``ConfigError``."""
    return build_settings()
