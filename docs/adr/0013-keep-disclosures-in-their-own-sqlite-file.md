---
status: Accepted
owner: "Owner"
reviewers: []
updated_at: "2026-10-11"
feature_size: L
stage: "04-05"
ticket: N/A
feature: iter4-insider-signals
---

# 0013 — Keep disclosures in their own SQLite file

- **Status:** Accepted
- **Date:** 2026-10-11
- **Deciders:** Owner

## Context

ADR 0004 keeps all state in one SQLite file. That file holds the peaks the recommended stops come
from, and the hourly cycle writes it. Iter 4 adds insider filings since 2013 (three years before
2016, to label insiders), the prices its scored purchases need, congressional trades, and stored
verdicts — millions of rows, written for hours on the first collection and for minutes every day
after. A SQLite file has one writer at a time.

## Decision drivers

- A collection failure never fails the hourly cycle (PRD N7).
- Correctness of monotonic state (`ARCHITECTURE.md` §1 goal 2): the file holding the peaks is the
  one whose loss or corruption costs most.
- Operational frugality (goal 4): no new server, no new process.

## Considered options

1. **A second SQLite file, `disclosures.db`**, with its own forward-only migrations run by the same
   runner. The state file keeps positions, peaks and runs, and loses only its empty congressional table.
2. **New tables in the existing state file**, written in short transactions so that the hourly
   cycle's writes are never held for long.

## Decision outcome

**Chosen: Option 1.** Isolation becomes structural: a long write, a lock, even a corrupted file on
the collection side cannot reach the peaks. Option 2 holds only as long as every future writer keeps
its transactions short, and it would grow the file that matters most a thousandfold.

## Consequences

**Positive**
- The position state file stays small, quick to back up and quick to inspect.
- Most of the new file can be rebuilt from public sources if lost.

**Negative**
- Two files to back up and to restore. Not everything in the new one can be rebuilt: when a
  congressional trade was first seen, and the archived documents behind it, exist nowhere else.
  The runbook and the rollback plan must name both files.
- Two migration chains, each with its own version.
- Marking a purchase "held in the paper account" (PRD AC-08) cannot be a join across files: the
  collection asks the broker for positions itself.

**Neutral**
- The empty `ct_signals` table leaves the state file in its next schema version; nothing is lost.
- `recommendations` stays where it is: it belongs to Iter 5 and 6.

## Links

- [0004](0004-sqlite-with-hand-written-migrations.md) — narrowed by this record: one SQLite file
  becomes one file per concern — positions and peaks, and disclosures. Its reasoning against a
  server database and an ORM stands for both
- PRD §6 N7, AC-08
- sad.md §4, §5, §7
