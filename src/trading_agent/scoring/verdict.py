"""The verdict: the opportunistic signals' lead over routine ones, against the owner's line (sad.md §6
*Forming the verdict*, §8; PRD AC-01, AC-02, AC-05, AC-10, AC-12; ADR 0018).

A snapshot is two verdicts formed together: one on living companies only, one on all (AC-12). Each
counts, for opportunistic and routine signals and for large, small and both, how many were scored
and in how many calendar months; and only once a line is recorded, their average and margin (AC-02,
rule R-3). Beside them, per size class, the lead: how far opportunistic signals lay above routine
ones of the same month and size class, with the months and signals it compared, and once a line is
recorded, its average and margin (`margin.lead_and_margin`). The verdict is judged on the lead over
both size classes together, by these branches in order (method version 2):

1. no line recorded — no verdict, counts only (AC-02);
2. the lead's margin reaches the line, or no month has both labels — cannot tell yet (AC-10); an
   unbounded margin, from fewer than two such months, always does (tracker O10);
3. the whole interval lies above the line — works;
4. the whole of it lies below — does not work.

The ends are inclusive on the cautious side: an interval that touches the line reaches it.

Method version 1 judged the opportunistic average alone and withheld the verdict as "measurement
suspect" when routine signals moved beyond their margin from zero (AC-05 as first written). They
did, on the host's first full history (22 October 2026): +1.14% ± 0.82% on living companies.
Subtracting them month by month takes out whatever moves both labels alike, so version 2 no longer
forms that verdict; version 1's stay stored as they were formed (ADR 0018).
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from datetime import date
from typing import Final, Literal, get_args

from pydantic import BaseModel, ConfigDict, Field

from trading_agent.scoring.exclusions import ExclusionReason, SignalExclusion
from trading_agent.scoring.margin import lead_and_margin, mean_and_margin, month_of
from trading_agent.scoring.method import METHOD_VERSION, SIGNALS_VERSION
from trading_agent.state.disclosure_store import (
    LineRecord,
    Scope,
    ScoredLabel,
    SignalRecord,
    SizeClass,
    Verdict,
    VerdictExclusion,
    VerdictKind,
    VerdictLead,
    VerdictStat,
)

# What a purchase can be counted as without being averaged: unclassified (PRD AC-11), or left out
# for one of the method's reasons (US-07).
CountedReason = Literal[ExclusionReason, SignalExclusion, Literal["UNCLASSIFIED"]]

_LABELS: Final[tuple[ScoredLabel, ...]] = ("OPPORTUNISTIC", "ROUTINE")
_SIZES: Final[tuple[Literal["ALL", "LARGE", "SMALL"], ...]] = ("ALL", "LARGE", "SMALL")
# Every reason a verdict counts, zero included, so a snapshot says what it looked for.
_REASONS: Final[tuple[ExclusionReason | SignalExclusion, ...]] = (
    *get_args(ExclusionReason),
    *get_args(SignalExclusion),
)


class ScoredOutcome(BaseModel):
    """A scored signal as the verdict reads it: one observation of the average, with the purchases
    it groups and whether it was scored at an early exit (tracker O12), which the sample reports."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    label: ScoredLabel
    size_class: SizeClass
    living: bool
    entry_session: date
    outcome: float = Field(allow_inf_nan=False)
    purchases: int = Field(ge=1)
    early_exit: bool


class Counted(BaseModel):
    """Purchases a verdict counts but does not average, and why."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    reason: CountedReason
    living: bool
    purchases: int = Field(default=1, ge=1)


def read_signal(
    signal: SignalRecord, purchases: int, signals_version: int = SIGNALS_VERSION
) -> ScoredOutcome | Counted | None:
    """What the verdict takes from a stored signal of ``purchases`` purchases: its outcome, the
    reason it has none, or ``None`` while it is open. A signal of another version than the verdict
    reads is refused: a verdict is formed from one version's outcomes alone."""
    if signal.method_version != signals_version:
        raise ValueError(
            f"signal {signal.id} is of method version {signal.method_version}, "
            f"not {signals_version}"
        )
    if signal.outcome is not None:
        if signal.size_class is None:
            raise ValueError(f"signal {signal.id} has an outcome but no size class")
        return ScoredOutcome(
            label=signal.label,
            size_class=signal.size_class,
            living=signal.living,
            entry_session=signal.entry_session,
            outcome=signal.outcome,
            purchases=purchases,
            early_exit=bool(signal.early_exit),
        )
    if signal.excluded_reason is not None:
        return Counted(reason=signal.excluded_reason, living=signal.living, purchases=purchases)
    return None


def form_snapshot(
    scored: Iterable[ScoredOutcome],
    counted: Iterable[Counted],
    line: LineRecord | None,
) -> tuple[Verdict, Verdict]:
    """The verdict of :data:`METHOD_VERSION` on living companies, then the one on all, against
    ``line`` — the current one, or ``None`` before the first is recorded. For
    ``DisclosureStore.store_snapshot``.

    ``scored`` and ``counted`` are :data:`SIGNALS_VERSION`'s alone: read them with
    :func:`read_signal`. ``unpriced`` repeats the ``NO_PRICE`` row of the exclusions, as PRD AC-12's
    headline: add up the exclusions alone, never both."""
    outcomes, left_out = list(scored), list(counted)
    return (
        _verdict("LIVING", outcomes, left_out, line),
        _verdict("ALL", outcomes, left_out, line),
    )


def _verdict(
    scope: Scope,
    scored: Sequence[ScoredOutcome],
    counted: Sequence[Counted],
    line: LineRecord | None,
) -> Verdict:
    outcomes = [o for o in scored if scope == "ALL" or o.living]
    left_out = [c for c in counted if scope == "ALL" or c.living]
    stats = tuple(
        _stat(label, size, outcomes, averaged=line is not None)
        for label in _LABELS
        for size in _SIZES
    )
    leads = tuple(_lead(size, outcomes, averaged=line is not None) for size in _SIZES)

    def purchases(reason: CountedReason) -> int:
        return sum(c.purchases for c in left_out if c.reason == reason)

    return Verdict(
        method_version=METHOD_VERSION,
        line_id=None if line is None else line.id,
        scope=scope,
        verdict=None if line is None else judge(leads, line.threshold),
        unclassified=purchases("UNCLASSIFIED"),
        unpriced=purchases("NO_PRICE"),
        stats=stats,
        exclusions=tuple(
            VerdictExclusion(reason=reason, purchases=purchases(reason)) for reason in _REASONS
        ),
        leads=leads,
    )


def _stat(
    label: ScoredLabel,
    size: Literal["ALL", "LARGE", "SMALL"],
    outcomes: Sequence[ScoredOutcome],
    *,
    averaged: bool,
) -> VerdictStat:
    group = [o for o in outcomes if o.label == label and size in ("ALL", o.size_class)]
    months = {month_of(o.entry_session) for o in group}
    found = mean_and_margin((o.entry_session, o.outcome) for o in group) if averaged else None
    return VerdictStat(
        label=label,
        size_class=size,
        signals=len(group),
        purchases=sum(o.purchases for o in group),
        early_exits=sum(o.early_exit for o in group),
        months=len(months),
        mean=None if found is None else found[0],
        margin=None if found is None else found[1],
    )


def _lead(
    size: Literal["ALL", "LARGE", "SMALL"], outcomes: Sequence[ScoredOutcome], *, averaged: bool
) -> VerdictLead:
    group = [o for o in outcomes if size in ("ALL", o.size_class)]

    def of(label: ScoredLabel) -> list[tuple[date, str, float]]:
        # Compared within each size class, so the labels' different mix of sizes stays out.
        return [(o.entry_session, o.size_class, o.outcome) for o in group if o.label == label]

    found = lead_and_margin(of("OPPORTUNISTIC"), of("ROUTINE"))
    return VerdictLead(
        size_class=size,
        signals=found.leading,
        control_signals=found.control,
        months=found.months,
        mean=found.mean if averaged else None,
        margin=found.margin if averaged else None,
    )


def judge(leads: Sequence[VerdictLead], threshold: float) -> VerdictKind:
    """The verdict in words from a verdict's leads, against a line of ``threshold``. The leads must
    hold the ``ALL`` row, which the verdict is judged on."""
    overall = next((lead for lead in leads if lead.size_class == "ALL"), None)
    if overall is None:
        raise ValueError("a verdict is judged on the lead over both size classes, and it is not here")
    if overall.mean is None or overall.margin is None:
        return "CANNOT_TELL"
    if overall.mean - overall.margin > threshold:
        return "WORKS"
    if overall.mean + overall.margin < threshold:
        return "DOES_NOT_WORK"
    return "CANNOT_TELL"
