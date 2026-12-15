---
status: Accepted
owner: "Owner"
reviewers: []
updated_at: "2026-10-18"
feature_size: M
stage: "04-05"
ticket: N/A
feature: iter6-dashboard
---

# 0017 — A changed trailing percent moves the stop at once

- **Status:** Accepted (by the owner, 2026-10-18)
- **Date:** 2026-10-18
- **Deciders:** Owner

## Context

ADR 0003 makes the peak one-way, and its consequences say "the recommended stop is guaranteed
non-decreasing"; `CLAUDE.md` rule 4 and the `CONTEXT.md` invariant say the same. That holds while
the trailing percent stays put. But the percent is the user's to set per stock — since 2026-10-18
from the spreadsheet (ADR 0016). At a $140 peak, 8% gives a stop of $128.80 and 12% gives $123.20:
loosening the percent lowers the stop, which the guarantee forbids. ADR 0007 already narrowed 0003
once, for an explicit, recorded repair of the peak.

## Decision drivers

- The market must never pull a stop down (`CONTEXT.md`).
- The user's deliberate choice should take effect when made, not when the price allows it.
- Every lowering of a stop is explicit and recorded, as a repair is (ADR 0007).

## Considered options

1. **A changed percent moves the stop at once, either way, and is recorded.**
2. **The stop never decreases**: a looser percent takes effect only once the peak has risen enough
   for it to give a higher stop — at $140 and 12%, not before the peak passes $146.36.
3. **Loosening only through a command on the host**, like the repair.

## Decision outcome

**Chosen: Option 1**, by the owner on 2026-10-18. The stop is derived each cycle from the peak and
the percent in force; the percent in force and every change to it are stored, and each change is
shown on the Log tab with the old and new percent and stop. With the percent unchanged the stop
still only rises, because the peak only rises. Option 2 makes the user's change look ignored for as
long as the price takes to climb; Option 3 puts a phone-sized decision behind a server the user does
not use.

This narrows ADR 0003: the peak's rule is untouched; the stop's guarantee becomes "non-decreasing
while its trailing percent is unchanged". 0003 gains a `Narrowed by 0017` line, as it did for 0007.

## Consequences

**Positive**
- The stop always matches the percent the user sees beside it.
- A loosening is as visible as a repair: recorded, with its time.

**Negative**
- A stop can now drop without a repair — by a typo on `Mine` as well as by intent (ADR 0016's
  negative).
- Changing the default percent in the settings moves every stock without its own percent at once,
  each recorded.

**Neutral**
- `CLAUDE.md` rule 4 and the `CONTEXT.md` invariant change wording (approved 2026-10-18, PRD §9),
  applied with the code.

## Links

- [0003](0003-monotonic-high-water-mark.md) — narrowed · [0007](0007-lower-the-peak-only-through-a-repair.md) — the first narrowing, the pattern
- PRD AC-03, AC-04 · sad.md §4, §6
