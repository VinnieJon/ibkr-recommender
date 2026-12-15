---
status: Accepted
owner: "Owner"
reviewers: []
updated_at: "2026-10-04"
feature_size: M
stage: "04-05"
ticket: N/A
feature: iter3-ibkr-connector
---

# 0007 — Lower the stored peak only through an explicit repair

- **Status:** Accepted
- **Date:** 2026-10-04
- **Deciders:** Owner

## Context

The stored peak only ever rises (ADR 0003). That is what makes a trailing stop a trailing stop, and
it is also what makes a wrong value permanent: an inflated peak raises the recommended stop
forever, can surface a stop signal the user acts on, and cannot be undone by reverting code.

ADR 0003 assigned this iteration two things — a definition of a plausible price, and a repair
procedure. The first is the plausibility gate in the requirements. This record is the second.

The need is sharper than it first looked, because the agent now has exactly one way a peak comes
into being: the first price it accepts for a held symbol becomes that symbol's peak immediately
(PRD AC-07). There is no second opinion, no hand-entered value to cross-check it, and nothing
earlier to compare it against beyond the holding's average cost (PRD AC-11). If that one price is
wrong, the symbol is wrong until something can lower it.

## Decision drivers

- Quality goal 2 (`ARCHITECTURE.md` §1): correctness of monotonic state, because it is not
  self-correcting.
- `ARCHITECTURE.md` §11 R1: the permanent-inflation risk is open, and this iteration is where it is
  either closed or knowingly left open.
- A repair cannot rely on recomputation. `positions_history` has no writer yet, and even with one it
  holds hourly snapshots with gaps (`sad.md` §11 D3). Fetching history from the broker was
  considered on 2026-10-04 and rejected in PRD §3: it adds a fourth operation to a connector
  `CLAUDE.md` fixes at three, and cannot establish when a position opened anyway.
- PRD AC-06 must keep holding: a routine write must never lower the peak.

## Considered options

1. **An explicit repair** — the peak has two writers with declared and different semantics. An
   accepted price raises it and can never lower it; a repair is the only thing that may lower it,
   **and may only lower it**, names the symbol and the value, is recorded loudly, and is never
   replayed on a later cycle.
2. **No repair at all** — keep the single raising writer and accept that a bad value is permanent,
   leaving ADR 0003's assignment unfulfilled. Recovery would mean editing the database by hand,
   outside any record the system keeps.
3. **Recompute from history** — derive the peak from a stored series whenever asked, so a bad
   sample can be corrected by deleting it.

## Decision outcome

**Chosen: Option 1.** It fulfils ADR 0003's assignment without weakening the invariant for normal
operation: the one-way rule still governs every routine write, and lowering requires a deliberate,
named, recorded act. Option 2 leaves the only escape route outside the system entirely, which is
worse than a controlled override — and it is less tolerable now than it was when a hand-entered peak
existed as a second opinion on the first price. Option 3 would make past recommendations change
quietly as history is edited, and rests on a series the project has decided not to fetch.

## Consequences

**Positive**
- ADR 0003's open assignment is closed, and the way out of a corrupted peak is inside the system and
  recorded rather than a hand-edited database file.
- The plausibility gates live at the single function that writes the peak, so a future writer cannot
  bypass them.
- The stored peak carries its origin and the moment its position was first seen, which AC-07 and
  AC-08 need anyway, and which a repair needs in order to know what it is overwriting.

**Negative**
- The invariant "the peak only rises" is no longer unconditional. It is now "the peak only rises
  except through a named repair" — longer to state, and a reader of the code alone may miss the
  condition.
- A repair is a destructive act on data with no undo of its own: repairing to a wrong value is
  itself permanent, short of another repair.
- It is the only remedy. With no hand-entered peak and no history, a wrong first price has exactly
  one cure, so the repair has to actually exist before this iteration can be accepted — not be left
  as a later convenience.

**Neutral**
- A repair may only lower the peak, never raise it. A peak cannot be wrongly low in the first place,
  because accepted prices only raise it; and if one were wrongly discarded, the agent rebuilds it
  from new observations, which errs toward a lower stop and therefore toward holding. Restricting
  the direction also removes most of what a hostile repair could do: it cannot invent a high peak to
  manufacture a stop signal.
- For this iteration the repair is a command run on the machine the agent runs on. That keeps the
  number of ways into the agent from outside at zero, which is the state the project is in today.
  A push channel that could also carry commands is a separate decision with its own record.

## Links

- Feature SAD: sad.md §4, §6, §8, §11 R2
- Requirements: PRD.md AC-03, AC-06, AC-07, AC-08, AC-11
- Glossary: [CONTEXT.md](../../CONTEXT.md) — *HWM*, *recommended stop*
- [0003 — Let the high-water mark only ever increase](0003-monotonic-high-water-mark.md): this record
  **completes** the assignment 0003 left open — 0003 §Neutral pre-authorised exactly that — and at
  the same time **narrows 0003's invariant**, which its §Decision outcome states as "never
  decreases" and whose §Negative accepts "a deliberate re-basing has no supported path today" as a
  cost. 0007 removes that cost, so routine writes still obey the one-way rule while a named repair
  does not. Calling that only "completes" would be the softer word for a real change. How it is
  recorded — a pointer on 0003, or a partial supersession — plus the matching edits to
  `CONTEXT.md` § Invariants and `ARCHITECTURE.md` §8, is open decision O7 in
  sad.md §11, because the glossary is canonical and
  approved term by term.
- Constrained by: [0004 — SQLite with hand-written migrations](0004-sqlite-with-hand-written-migrations.md)
