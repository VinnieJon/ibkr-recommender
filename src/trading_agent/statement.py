"""The broker's activity statement, imported once (portfolio progress PRD AC-09, AC-10; ADR 0027).

    make import-statement FILE=/path/to/U…_20260601_20261204.csv

Run by hand on the host, with the file the user downloaded from the broker (runbook). It refuses a
file that is not the account's activity statement, or one it cannot read whole; otherwise it stores
the statement's stock trades and the sales they make, each once: a second run, or a trade stored
before, adds nothing (N4). A past day's sale is stored and kept; its kind is told by the
statement itself, counted back from its holdings at the end — the agent's readings before
5 December 2026 are the paper account's — and its cost is the broker's basis. No watch begins from
the import: those days are past.

Orchestration only: the reading is ``progress.statement``'s, the rules ``progress.sales``', the SQL
``state.progress_store``'s. Its answers are log lines, as the other operator commands' are.
"""

from __future__ import annotations

import sys
from collections import defaultdict
from collections.abc import Sequence
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Final

import structlog

from .config import CYCLE_ZONE, Settings, load_settings, log_retired_keys
from .logging_setup import operator_level, setup_logging
from .progress.sales import Listing, Sale, sales_of, session_of
from .progress.statement import StatementRefused, StatementTrade, read_statement
from .rekey import masked
from .state.progress_store import ProgressStore
from .state.store import StateStore
from .trailing.percent import normalize_symbol

log = structlog.get_logger(__name__)

EXIT_DONE: Final = 0
EXIT_REFUSED: Final = 1
EXIT_USAGE: Final = 2
EXIT_FAILED: Final = 3


def _today() -> date:
    return session_of(datetime.now(UTC))


def _listing(
    progress: ProgressStore, account: str, sells: Sequence[StatementTrade]
) -> Listing | None:
    """What a past sale is set against: the holding just before its first sell and the broker's
    cost basis, both from the statement; the stop the agent published from its last reading before
    it, which follows prices alone and so holds even where that reading was the paper account's.
    Without the broker's basis there is no cost to set it against: the paper account's is not one."""
    first = sells[0]
    known = [(t.basis, t.fill.quantity) for t in sells if t.basis is not None]
    if first.held_before <= 0 or not known:
        return None
    reading = progress.last_listing_before(account, first.fill.symbol, first.fill.filled_at)
    return Listing(
        symbol=normalize_symbol(first.fill.symbol),
        listed_at=first.fill.filled_at - timedelta(seconds=1),
        quantity=first.held_before,
        avg_cost=sum(b * q for b, q in known) / sum(q for _, q in known),
        rec_stop=reading.rec_stop if reading else None,
    )


def run(argv: Sequence[str], *, settings: Settings) -> int:
    """``FILE``: the statement's stock orders and sales stored, once."""
    if len(argv) != 1 or not argv[0].strip():
        log.warning("statement_refused", reason="usage", expected="FILE")
        return EXIT_USAGE
    path = Path(argv[0].strip())
    try:
        text = path.read_text(encoding="utf-8-sig")
    except (OSError, UnicodeDecodeError) as exc:
        log.warning("statement_refused", reason=f"cannot read {path.name}: {type(exc).__name__}")
        return EXIT_REFUSED
    try:
        statement = read_statement(text)
    except StatementRefused as refused:
        log.warning("statement_refused", reason=str(refused), file=path.name)
        return EXIT_REFUSED
    account = settings.secrets.ibkr_account_id
    if statement.account != account:
        log.warning(
            "statement_refused",
            reason="another account's statement",
            statement=masked(statement.account),
            settings=masked(account),
        )
        return EXIT_REFUSED
    days: dict[tuple[str, date], list[StatementTrade]] = defaultdict(list)
    for trade in statement.trades:
        days[(normalize_symbol(trade.fill.symbol), session_of(trade.fill.filled_at))].append(trade)
    stop_within = settings.progress.stop_sale_within_pct
    with StateStore(settings.paths.state_db) as store:
        progress = ProgressStore(store)
        first_broker = progress.first_broker_session(account)
        if first_broker is not None and statement.period_end >= first_broker:
            log.warning(
                "statement_refused",
                reason=(
                    f"the statement runs to {statement.period_end}, and the broker's own record "
                    f"has given fills since {first_broker}: one day's trades would count twice — "
                    "download it to the day before"
                ),
                file=path.name,
            )
            return EXIT_REFUSED
        # Every sale worked out before anything is stored: a refusal stores nothing.
        sales: list[Sale] = []
        for (symbol, _day), group in sorted(days.items()):
            group.sort(key=lambda t: t.fill.filled_at)
            sells = [t for t in group if t.fill.side == "SELL"]
            if not sells:
                continue
            listing = _listing(progress, account, sells)
            day = sales_of(
                [t.fill for t in group],
                {symbol: listing} if listing else {},
                {symbol: group[-1].held_after},
                source="STATEMENT",
                stop_within_pct=stop_within,
            )
            for refused_symbol, refused_day, why in day.refused:
                log.warning("statement_sale_refused", symbol=refused_symbol,
                            day=refused_day.isoformat(), reason=why)
            sales.extend(day.sales)
        new_fills = progress.store_fills(
            account, statement.fills, source="STATEMENT", seen_at=datetime.now(UTC)
        )
        written = sum(progress.save_sale(account, sale, today=_today()) for sale in sales)
    log.info(
        "statement_imported",
        period=statement.period,
        trades=len(statement.trades),
        trades_new=new_fills,
        sales=len(sales),
        sales_new=written,
        realized=round(sum(s.realized for s in sales), 2),
        zone=CYCLE_ZONE,
    )
    return EXIT_DONE


def main() -> int:
    settings = load_settings()
    setup_logging(settings.paths.logs_dir, operator_level(settings.secrets.log_level), "statement")
    log_retired_keys(settings)
    try:
        return run(sys.argv[1:], settings=settings)
    except Exception as exc:  # noqa: BLE001 -- top-level guard: logged, and a distinct exit code
        log.critical("fatal", error=f"{type(exc).__name__}: {exc}")
        return EXIT_FAILED


if __name__ == "__main__":
    sys.exit(main())
