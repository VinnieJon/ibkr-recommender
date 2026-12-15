---
status: Accepted
owner: "Owner"
reviewers: []
updated_at: "2026-10-04"
feature_size: N/A
stage: "04-05"
ticket: N/A
feature: system
---

# 0003 — Let the high-water mark only ever increase

- **Status:** Accepted
- **Narrowed by:** [0007](0007-lower-the-peak-only-through-a-repair.md) (2026-10-04) — routine writes
  still only raise the peak; an explicit repair may lower it, and may only lower it. The reasoning
  below stands unchanged for every routine write, which is why this record is narrowed rather than
  superseded.
- **Narrowed by:** [0017](0017-a-changed-trailing-percent-moves-the-stop-at-once.md) (2026-10-18) —
  the peak's rule is untouched; the recommended stop is non-decreasing *while its trailing percent is
  unchanged*, and a changed percent, recorded, moves it at once either way.
- **Narrowed by:** [0028](0028-a-cash-dividend-lowers-the-peak.md) (2026-12-13) — a cash dividend
  lowers the peak by its amount, before tax, on the day the stock first trades without it, recorded;
  every other routine write still only raises it.
- **Date:** 2026-07-12 (recorded post-hoc on 2026-10-04)
- **Deciders:** Owner

## Context

The recommended stop is derived from the highest price seen since a position opened. Prices arrive
once an hour, so the agent observes a sparse and occasionally noisy series rather than a tick
stream. Whether that mark may ever move down — on a correction, a bad tick, a stale quote, or a
recomputation from history — determines what the recommendation means and had to be settled before
the state store was written.

## Decision drivers

- Quality goal 2: correctness of monotonic state (`ARCHITECTURE.md` §1).
- A trailing stop that can fall is not a trailing stop; ratcheting is the definition.
- Hourly sampling undersamples the true high (`ARCHITECTURE.md` §11 R4).
- State is single-writer and local; no reconciliation process exists or is planned.

## Considered options

1. **Monotonic** — the stored mark is `max(previous, current)` and never decreases.
2. **Derived from history each cycle** — recompute the mark from stored price snapshots, so a bad
   sample can be corrected by deleting that row.
3. **Monotonic with a reset window** — the mark expires after a period with no new high, letting
   the stop loosen on a long drift.

## Decision outcome

**Chosen: Option 1.** It is what a trailing stop means, and it makes the invariant checkable in a
single function. Option 2 depends on a complete price history that the hourly snapshot does not
provide — the stored last price is nullable and sampled, not a tick record — so recomputation would
be approximate and would quietly change past recommendations. Option 3 solves a problem the user
has not reported and would make the stop non-monotonic through the back door.

## Consequences

**Positive**
- The invariant lives in one place and is directly unit-tested.
- The recommended stop is guaranteed non-decreasing, which is what the user expects when reading it.
- No reconciliation logic, no history dependency, no ordering requirements between cycles.

**Negative**
- **A single out-of-range price permanently inflates the mark.** Nothing validates the incoming
  price, and because the mark only rises, one bad quote raises the recommended stop forever. That
  can surface a false `STOP TRIGGERED`, which the user may act on by selling. Reverting code does
  not undo it — the damage is in the data (`ARCHITECTURE.md` §11 R1).
- Recovery would mean recomputing from an hourly, nullable snapshot history, so even a repair
  procedure can only approximate the true mark.
- A deliberate re-basing — the user wants the mark reset after a corporate action or a re-entry —
  has no supported path today.

**Neutral**
- Two things are missing rather than wrong: a definition of a plausible quote, and a repair
  procedure. Adding either completes this decision instead of changing it, so neither needs a new
  record; both belong in the Iter 3 requirements, where quotes first arrive.

## Links

- System architecture: [ARCHITECTURE.md](../../ARCHITECTURE.md) §1 (quality goal 2), §8 (crosscutting), §11 (R1, R4)
- Domain invariants: [CONTEXT.md](../../CONTEXT.md) § Invariants; terms *HWM*, *recommended stop*, *Dist%*
- Original source: `CLAUDE.md` § Hard constraints, item 4
