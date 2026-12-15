"""The set-line command: record the pass/fail line, after a typed confirmation, and form a verdict.

    make set-line LINE=0.25

``LINE`` is in percent over the method's 30 days: ``0.25`` is +0.25%, stored as 0.0025. Run by
hand, never inside a cycle or a collection (ADR 0014, following ADR 0007's repair). A line is
never edited: a new one is added beside the old, and every earlier verdict keeps the line it was
judged against (PRD AC-02). The question shows the lines alone — no result is seen before a line
exists (`CONTEXT.md`). Once it is confirmed, the line and a snapshot judged against it are stored in
one transaction, so the latest snapshot always names the current line.
"""

from __future__ import annotations

import getpass
import math
import sys
from collections.abc import Callable, Sequence
from pathlib import Path

import structlog

from .config import Settings, load_settings, log_retired_keys
from .logging_setup import operator_level, setup_logging
from .scorecard import in_kyiv, percent
from .scoring.method import WINDOW_DAYS
from .state.disclosure_store import DisclosureStore, LineRecord
from .state.migrations import apply_disclosures_migrations
from .state.schema import DISCLOSURES_SCHEMA_VERSION
from .verdicts import form_and_store

log = structlog.get_logger(__name__)

EXIT_DONE = 0  # recorded, or declined at the confirmation: a question asked and answered
EXIT_REFUSED = 1  # a newer file, or the line changed while the question was open
EXIT_USAGE = 2
EXIT_FAILED = 3  # something broke; no line was recorded


def parse_percent(text: str) -> float | None:
    """``LINE`` as a fraction — ``"0.25"``, ``"+0.25"`` or ``"0.25%"`` is 0.0025 — or ``None``."""
    cleaned = text.strip().removesuffix("%").strip()
    try:
        value = float(cleaned)
    except ValueError:
        return None
    return value / 100 if math.isfinite(value) else None


def run(
    argv: Sequence[str],
    *,
    settings: Settings,
    ask: Callable[[str], str],
    user: str,
) -> int:
    """Run the command against ``settings``; ``ask`` puts a question to the operator."""
    threshold = parse_percent(argv[0]) if len(argv) == 1 else None
    if threshold is None:
        log.warning("line_refused", reason="usage", expected="LINE in percent, e.g. 0.25")
        return EXIT_USAGE

    path = settings.paths.disclosures_db
    version = _version(path)
    if version > DISCLOSURES_SCHEMA_VERSION:
        log.warning("line_refused", reason="newer_file", version=version)
        return EXIT_REFUSED
    # Read without creating or migrating the file: nothing is written before a yes.
    current = _current_line(path) if version else None
    if current is None:
        now = "There is no line yet; the scorecard shows averages only once there is one."
    else:
        now = (
            f"The line now is {percent(current.threshold)}, recorded "
            f"{in_kyiv(current.recorded_at)} by {current.recorded_by}; it stays on record, and "
            "every earlier verdict keeps the line it was judged against."
        )
    try:
        answer = ask(
            f"Record the pass/fail line at {percent(threshold)} over {WINDOW_DAYS} days "
            f"(stored as {threshold!r})? {now} A line is never edited, only replaced by a newer "
            "one. Type yes to confirm: "
        )
    except (EOFError, KeyboardInterrupt):
        answer = ""  # Ctrl-D, Ctrl-C or no terminal: not a yes
    if answer.strip().lower() != "yes":
        log.info("line_declined", threshold=threshold)
        return EXIT_DONE

    shown = None if current is None else current.id
    apply_disclosures_migrations(path)
    with DisclosureStore(path) as store, store.transaction():
        # Under the write lock: a line recorded elsewhere while the question was open would be
        # replaced by one the operator never saw beside it, as the repair refuses a moved peak.
        latest = store.current_line()
        if (None if latest is None else latest.id) != shown:
            log.warning("line_refused", reason="line_changed", shown=shown, now=latest and latest.id)
            return EXIT_REFUSED
        line = store.add_line(threshold, recorded_by=user)
        form_and_store(store)
    log.info("line_recorded", line_id=line.id, threshold=line.threshold, recorded_by=user)
    return EXIT_DONE


def _version(path: Path) -> int:
    if not path.exists():
        return 0
    with DisclosureStore(path) as store:
        return store.schema_version()


def _current_line(path: Path) -> LineRecord | None:
    with DisclosureStore(path) as store:
        return store.current_line()


def main() -> int:
    settings = load_settings()
    setup_logging(settings.paths.logs_dir, operator_level(settings.secrets.log_level), "set-line")
    log_retired_keys(settings)
    try:
        return run(sys.argv[1:], settings=settings, ask=input, user=getpass.getuser())
    except Exception as exc:  # noqa: BLE001 -- top-level guard: logged, and a distinct exit code
        # A locked database, a broken file: no line was recorded, and it must not look declined.
        log.critical("fatal", error=f"{type(exc).__name__}: {exc}")
        return EXIT_FAILED


if __name__ == "__main__":
    sys.exit(main())
