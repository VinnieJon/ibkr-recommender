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

# 0022 — Keep notifications in their own SQLite file

- **Status:** Accepted (by the owner, 2026-10-25)
- **Date:** 2026-10-25
- **Deciders:** Owner

## Context

Three processes have something to tell the user: the cycle (Flag changes, the day summary, refusals,
holdings new or gone, earnings ahead), the collection (its failures and recoveries) and the selection
(the month's outcome). A message must be stored before it is sent and kept until delivered, and the
Flag last delivered for each holding must be remembered (PRD AC-02, AC-03). The collection and the
selection never open `state.db`, so a collection cannot fail a cycle (Iter 4 PRD N7); ADR 0013 kept
the disclosures in a file of their own for the same reason.

## Decision drivers

- No stop missed: one record of what was delivered (sad §1, goal 1).
- The cycle's isolation from the long-running processes (Iter 4 N7, ADR 0013).
- One place to compare what should have been sent with what was delivered (PRD KPI 1).

## Considered options

1. **`notifications.db`, a file of its own** in `data/`, with its own migration chain, opened by all
   three processes.
2. **A queue in each process's own store** — `state.db`, `disclosures.db`, `candidates.db`. Three
   copies of the same logic and schema, three migrations, and no order between the processes'
   messages.
3. **Only the cycle sends**, reading the collection's and the selection's outcomes from their stores
   at its next run. Saturday's selection would reach the phone on Monday evening, and a weekend's
   failed collection only through the watcher, without its reason.

## Decision outcome

**Chosen: Option 1**, by the owner on 2026-10-25 (sad §4). `notifications.db` holds the outbox — every
message with its kind, its time, the time it was delivered — and the Flag last delivered for each
holding. Each process writes its own messages and, at its end, sends whatever is waiting, oldest
first. SQL stays inside `state/`; the file follows ADR 0004's hand-written, versioned, forward-only
migrations.

## Consequences

**Positive**
- The collection and the selection tell the user at once, and still never touch `state.db`.
- A broken `notifications.db` costs messages, never the peaks or the disclosures.

**Negative**
- A fourth SQLite file to back up (`make backup`) and migrate.
- Three processes may write it at once; SQLite serialises them, and a run never waits on it for long.

**Neutral**
- Losing the file loses only history: the next cycle treats every Flag as not yet delivered and
  tells the current ones once.

## Links

- Iter 7 PRD · sad.md §4, §5
- [0004](0004-sqlite-with-hand-written-migrations.md) · [0013](0013-keep-disclosures-in-their-own-sqlite-file.md)
