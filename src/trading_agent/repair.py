"""The repair command: lower one stored peak, deliberately, after a typed confirmation.

    make repair-hwm SYMBOL=WEBO PRICE=100.5

Orchestration only; the rules live in ``StateStore.check_repair`` and ``repair_hwm``. Contract:
``docs/modules/stops/contracts.md``. Never part of a cycle, and not
reachable from outside this machine (ADR 0007).
"""

from __future__ import annotations

import getpass
import math
import sys
from collections.abc import Callable, Sequence

import structlog

from .config import Settings, load_settings, log_retired_keys
from .logging_setup import operator_level, setup_logging
from .state.migrations import apply_migrations
from .state.store import RepairRefused, StateStore

log = structlog.get_logger(__name__)

EXIT_DONE = 0  # repaired, or declined at the confirmation: a question asked and answered
EXIT_REFUSED = 1
EXIT_USAGE = 2
EXIT_FAILED = 3  # something broke; nothing was repaired


def run(
    argv: Sequence[str],
    *,
    settings: Settings,
    ask: Callable[[str], str],
    user: str,
) -> int:
    """Run the command against ``settings``; ``ask`` puts a question to the operator."""
    if len(argv) != 2 or not argv[0].strip():
        log.warning("repair_refused", reason="usage", expected="SYMBOL PRICE")
        return EXIT_USAGE
    symbol = argv[0].strip().upper()
    try:
        new_price = float(argv[1])
    except ValueError:
        new_price = math.nan
    if not math.isfinite(new_price):
        log.warning("repair_refused", reason="usage", symbol=symbol, expected="PRICE as a number")
        return EXIT_USAGE

    account_id = settings.secrets.ibkr_account_id
    apply_migrations(settings.paths.state_db)
    with StateStore(settings.paths.state_db) as store:
        old, refusal = store.check_repair(account_id, symbol, new_price)
        if refusal is not None:
            log.warning("repair_refused", reason=refusal, symbol=symbol, old=old, new=new_price)
            return EXIT_REFUSED
        try:
            answer = ask(
                f"Lower the peak of {symbol} from {old} to {new_price}? This cannot be undone "
                "except by another repair. Type yes to confirm: "
            )
        except (EOFError, KeyboardInterrupt):
            answer = ""  # Ctrl-D, Ctrl-C or no terminal: not a yes
        if answer.strip().lower() != "yes":
            log.info("repair_declined", symbol=symbol, old=old, new=new_price)
            return EXIT_DONE

        assert old is not None  # no refusal means a held position with a peak
        try:
            store.repair_hwm(account_id, symbol, new_price, expected_old=old, repaired_by=user)
        except RepairRefused as refused:
            log.warning(
                "repair_refused",
                reason=refused.reason,
                symbol=symbol,
                shown=old,
                old=refused.current,
                new=new_price,
            )
            return EXIT_REFUSED
    return EXIT_DONE


def main() -> int:
    settings = load_settings()
    # This command's only answers are log lines: at least INFO, whatever the agent's own level.
    setup_logging(settings.paths.logs_dir, operator_level(settings.secrets.log_level), "repair")
    log_retired_keys(settings)
    try:
        return run(sys.argv[1:], settings=settings, ask=input, user=getpass.getuser())
    except Exception as exc:  # noqa: BLE001 -- top-level guard: logged, and a distinct exit code
        # A locked database, a broken file: nothing was repaired, and it must not look refused.
        log.critical("fatal", error=f"{type(exc).__name__}: {exc}")
        return EXIT_FAILED


if __name__ == "__main__":
    sys.exit(main())
