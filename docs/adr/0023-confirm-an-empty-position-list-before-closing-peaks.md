---
status: Accepted
owner: "Owner"
reviewers: []
updated_at: "2026-10-25"
feature_size: M
stage: "04-05"
ticket: N/A
feature: iter7-notifications
---

# 0023 — Confirm an empty position list before closing peaks

- **Status:** Accepted (by the owner, 2026-10-25)
- **Date:** 2026-10-25
- **Deciders:** Owner

## Context

When a healthy broker connection lists no positions, the cycle reads it as an empty account and
closes every peak (Iter 3 PRD AC-09). A holding that comes back starts a fresh peak at today's price
(`ARCHITECTURE.md` §8). If the empty list was false — a gateway that has just restarted or reconnected
and has not yet loaded the account — every stop drops, a stop that was due may never trigger, and
nothing can put the old peak back: the repair only lowers a peak (ADR 0007). The gateway stalled after
a reconnection on 25 October (Iter 6 t11's findings). The Iter 7 PRD left this open (§8) and its AC-12
only makes such a reading visible.

## Decision drivers

- The system's quality goal 2: monotonic state is not self-correcting (`ARCHITECTURE.md` §1, §11 R1).
- No stop missed (Iter 7 sad §1, goal 1).
- A real sale must still close its peak.

## Considered options

1. **Confirm an all-empty reading by the next one.** A reading that lists no positions at all closes
   nothing; the next reading closes the peaks only if it is empty too. One holding missing from a
   non-empty list closes at once, as now.
2. **Keep Iter 3's rule**, and let AC-12's message say what happened.
3. **Confirm every missing holding by the next reading.** Delays every real sale by a cycle to guard
   against a failure seen only for the whole list.

## Decision outcome

**Chosen: Option 1**, by the owner on 2026-10-25 (sad §4). The first empty reading is stored and
recorded as unconfirmed; the dashboard keeps the last holdings with their peaks; AC-12's message says
the broker listed no positions and that the peaks are kept until the next reading.

## Consequences

**Positive**
- One false empty reading costs nothing.
- The HWM invariant — the peak rises only while a position stays open — now has a sturdier meaning of
  *open*.

**Negative**
- Selling everything closes the peaks one cycle later than now.
- Iter 3's AC-09 changes; its connector contract is unchanged, the store's reconciliation and
  `state.db` (version 7, how many positions each run read) are not.

**Neutral**
- A position sold and bought back between two readings keeps its old peak, as before (`ARCHITECTURE.md`
  §11 R8).

## Links

- Iter 7 PRD §8 · sad.md §4
- Iter 3 PRD AC-09
- [0003](0003-monotonic-high-water-mark.md) · [0007](0007-lower-the-peak-only-through-a-repair.md)
