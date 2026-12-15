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

# 0004 — Keep state in one SQLite file with hand-written versioned migrations

- **Status:** Accepted
- **Narrowed by:** [0013](0013-keep-disclosures-in-their-own-sqlite-file.md) (2026-10-11) — one SQLite
  file becomes one file per concern: positions and peaks, and disclosures. Hand-written versioned
  migrations, and the reasoning against a server database and an ORM, stand for both.
- **Date:** 2026-07-12 (recorded post-hoc on 2026-10-04)
- **Deciders:** Owner

## Context

The agent has to remember the high-water mark between cycles, keep a record of every run, and
accumulate disclosures over time. The data is small, written by one process, and lives on the same
host as the code. Both where it is stored and how its schema evolves had to be decided before the
first table existed.

## Decision drivers

- Operational frugality: one user, one account, one small VPS (`ARCHITECTURE.md` §1).
- Auditability: the user must be able to reconstruct why a recommendation was made (§1).
- No separate database process to run, back up, or monitor.
- Python ships `sqlite3` in the standard library, so this costs no dependency.

## Considered options

1. **SQLite with a migration library** (Alembic) — standard tooling, autogeneration from models,
   generated down-paths.
2. **SQLite with hand-written DDL keyed by a schema version** — no dependency, full control, no
   autogeneration.
3. **Postgres** — a real server with a mature migration ecosystem and concurrent access.

## Decision outcome

**Chosen: Option 2.** The schema is six tables with no ORM behind it, and Alembic's main value is
autogeneration from model classes this project does not have — so it would add a dependency and a
migration environment while giving back little. Postgres would add a process to administer, back up
and monitor for a single-writer workload of a few thousand rows.

## Consequences

**Positive**
- State has no runtime dependency beyond the standard library.
- Migrations are plain DDL that can be read end to end, which matters more than brevity here.
- Applying them is idempotent, and a database written by a newer agent is refused rather than
  silently used.
- The entire state is one file: backing it up is a copy, inspecting it is one command.

**Negative**
- **There is no down path.** Migrations map forward only, so a schema change cannot be undone by
  the code that applied it, and a bad deployment leaves the database ahead of the rollback
  (`ARCHITECTURE.md` §11 R2).
- Every future migration is written and reviewed by hand, with no autogeneration to catch a
  forgotten column.
- Concurrent writers are not supported, which forecloses running two cycles at once — acceptable
  now, and a real constraint if the cycle ever outgrows its hour.

**Neutral**
- Moving to Alembic or to Postgres later stays possible: the DDL is explicit and the data volume is
  small. Either move would supersede this record.

## Links

- System architecture: [ARCHITECTURE.md](../../ARCHITECTURE.md) §4 (solution strategy), §8 (crosscutting), §11 (R2)
- Original source: `CLAUDE.md` § Stack, § Coding standards ("raw SQL only in the state module")
