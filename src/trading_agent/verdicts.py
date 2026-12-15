"""Form a verdict snapshot from what ``disclosures.db`` holds, and store it (sad.md §6 *Forming the
verdict*; ADR 0014).

Both writers of a snapshot run this: ``make set-line``, right after a new line, and the daily
collection (t20), after it has scored what it could. Orchestration only: the store reads and
writes, :mod:`trading_agent.scoring.verdict` forms the verdict. It reads and stores inside one
transaction, so the snapshot is formed from one state of the file and against the line that is
current when it is stored.
"""

from __future__ import annotations

import structlog

from trading_agent.scoring.method import METHOD_VERSION, SIGNALS_VERSION
from trading_agent.scoring.verdict import Counted, ScoredOutcome, form_snapshot, read_signal
from trading_agent.state.disclosure_store import DisclosureStore, VerdictRecord

log = structlog.get_logger(__name__)


def form_and_store(store: DisclosureStore) -> list[VerdictRecord]:
    """Form the method's snapshot against the current line — counts only before the first (PRD
    AC-02) — from the signals of the version it reads, store it beside the earlier ones, and return
    it: living stocks only, then all."""
    with store.transaction():
        line = store.current_line()
        purchases = store.signal_purchase_counts(SIGNALS_VERSION)
        scored: list[ScoredOutcome] = []
        counted: list[Counted] = []
        for signal in store.signals(SIGNALS_VERSION):
            read = read_signal(signal, purchases[signal.id])
            if isinstance(read, ScoredOutcome):
                scored.append(read)
            elif read is not None:
                counted.append(read)
        counted.extend(
            Counted(reason=left.reason, living=left.living, purchases=left.purchases)
            for left in store.left_out_purchases(SIGNALS_VERSION)
        )
        records = store.store_snapshot(form_snapshot(scored, counted, line))
    living, everything = sorted(records, key=lambda r: r.scope != "LIVING")
    log.info(
        "verdict_formed",
        method_version=METHOD_VERSION,
        line_id=living.line_id,
        living=living.verdict,
        all=everything.verdict,
        scored=len(scored),
    )
    return [living, everything]
