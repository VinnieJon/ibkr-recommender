---
status: Accepted
owner: "Owner"
updated_at: "2026-10-24"
feature: candidates
stage: "04-05"
---

# Data model — candidates

Two stores change:
- **`data/candidates.db`** is new, version 1. The monthly selection writes it, and the cycle reads
  it read-only.
- **`data/state.db`** gains the rules read from the `Rules` tab. It is written by the cycle, as
  `Mine`'s percents are.

Raw SQL lives only in `state/` (`CLAUDE.md`). Migrations are forward-only (ADR 0004).

## `candidates.db` version 1

```sql
-- The migration runner's own table, the shape the other two files have: it records each version
-- with the time it was applied (state/migrations.py).
CREATE TABLE schema_version (
    version    INTEGER PRIMARY KEY,
    applied_at TEXT NOT NULL                         -- UTC ISO-8601
);

-- One row per selection attempted: the funnel and why it failed, if it did.
CREATE TABLE selections (
    id            INTEGER PRIMARY KEY,
    started_at    TEXT NOT NULL,                     -- UTC ISO-8601
    finished_at   TEXT,
    status        TEXT NOT NULL CHECK (status IN ('RUNNING', 'OK', 'FAILED')),
    reason        TEXT,                              -- why it failed
    month         TEXT NOT NULL,                     -- 'YYYY-MM' it is the selection of
    universe      INTEGER, healthy INTEGER, priced INTEGER, reasonable INTEGER, shown INTEGER,
    median_pe     REAL, median_pfcf REAL,
    method        TEXT NOT NULL                      -- the thresholds in force, as JSON (T1–T8)
);

-- Why companies left at stage 1, by check: failed and unknown apart (AC-03).
CREATE TABLE selection_failures (
    selection_id  INTEGER NOT NULL REFERENCES selections(id),
    check_name    TEXT NOT NULL,                     -- 'roc', 'margin', 'debt', 'fcf', 'revenue',
                                                     -- 'warning:going_concern', ..., 'size', 'trading'
    failed        INTEGER NOT NULL,
    unknown       INTEGER NOT NULL,
    PRIMARY KEY (selection_id, check_name)
);

-- Every company in the universe of a selection, with its industry: the cycle's SIC for holdings.
CREATE TABLE companies (
    selection_id  INTEGER NOT NULL REFERENCES selections(id),
    cik           TEXT NOT NULL CHECK (length(cik) = 10),
    ticker        TEXT NOT NULL,
    name          TEXT NOT NULL,
    exchange      TEXT NOT NULL,
    sic           INTEGER,                           -- NULL: the SEC gives none
    PRIMARY KEY (selection_id, cik)
);

-- The rows shown: rank 1 is the cheapest by P/E.
CREATE TABLE candidates (
    selection_id  INTEGER NOT NULL REFERENCES selections(id),
    rank          INTEGER NOT NULL CHECK (rank >= 1),
    cik           TEXT NOT NULL,
    ticker        TEXT NOT NULL,
    price         REAL NOT NULL, price_session TEXT NOT NULL, price_source TEXT NOT NULL
                  CHECK (price_source IN ('BROKER', 'TIINGO')),
    market_value  REAL NOT NULL,
    pe            REAL, pfcf REAL,                   -- at least one below its median (AC-04)
    roc           REAL NOT NULL, margin REAL NOT NULL, margin_avg5 REAL NOT NULL,
    net_debt_to_ebitda REAL,                         -- negative: net cash; NULL: net cash, no
                                                     -- earnings above zero to divide by
    fcf_years     INTEGER NOT NULL CHECK (fcf_years >= 0), -- of the settings' fcf_years (T5)
    revenue_growth5 REAL,                            -- a fraction over five years; NULL: no
                                                     -- revenue above zero five years before
    tenk_url      TEXT NOT NULL,                     -- the latest 10-K's document
    newest_filed  TEXT NOT NULL,                     -- the newest filing date among the figures used
    figures       TEXT NOT NULL,                     -- each figure with its accession, form, filed: JSON
    PRIMARY KEY (selection_id, rank),
    UNIQUE (selection_id, cik)
);

-- Warning signs found after a selection (AC-11), and from step 2 Claude's notes (AC-15).
CREATE TABLE findings (
    id            INTEGER PRIMARY KEY,
    selection_id  INTEGER NOT NULL REFERENCES selections(id),
    cik           TEXT NOT NULL,
    kind          TEXT NOT NULL CHECK (kind IN ('WARNING', 'NOTE')),
    what          TEXT NOT NULL,
    filing_url    TEXT NOT NULL,
    filed         TEXT NOT NULL,
    found_at      TEXT NOT NULL,
    quote         TEXT,                              -- step 2: found word for word in the filing
    UNIQUE (selection_id, cik, kind, filing_url, what)
);
```

The latest selection shown is the latest with `status = 'OK'`. A failed one keeps its funnel and
reason, and has no `candidates` rows (sad §6).

Two corrections made with the code (t02, 2026-10-24), before any file was created:
- `schema_version` has the shape the migration runner writes, `(version, applied_at)`, as in the
  other two files; the first draft's single column would have failed the first migration.
- `candidates.fcf_years` was `CHECK (fcf_years BETWEEN 4 AND 5)`, which held only for T5 as approved.
  T5 is a setting the owner may change after the first selections (PRD §8): "3 of 5" would have
  failed the whole selection on its first candidate with 3. A CHECK guards only what cannot change,
  as in `disclosures.db`, so it is now `>= 0`; the threshold itself is in `selections.method`.

A third, made with the selection command (t11, 2026-10-25), still before any `candidates.db` was
created outside the tests — none is on the host or the development machine:
- `candidates.net_debt_to_ebitda` and `candidates.revenue_growth5` were `NOT NULL`, but a healthy
  company can pass T4 or T6 with no ratio to store (t07). Net cash passes T4 whatever the earnings,
  so earnings before depreciation not given, or at or below zero, leave debt less cash with nothing
  to divide by; and revenue above that of five years before passes T6 when that revenue was none.
  Both columns now take `NULL`, and the Candidates tab writes "net cash" and "from no revenue".
  The alternatives — a made-up number, or leaving out a company that passed — would show a figure
  no filing gives, or hide one that passed.

## `state.db`: the rules

```sql
-- The user's rules in force, one row per rule; a cleared cell deletes its row (AC-19).
CREATE TABLE rules_in_force (
    rule        TEXT PRIMARY KEY CHECK (rule IN ('MAX_PER_COMPANY', 'MAX_PER_INDUSTRY')),
    pct         REAL NOT NULL CHECK (pct >= 1 AND pct <= 100),
    since_run   INTEGER NOT NULL REFERENCES runs(id)
);

-- Changes and refusals, for the Log tab, as trail_changes and mine_refusals are.
CREATE TABLE rules_events (
    id          INTEGER PRIMARY KEY,
    run_id      INTEGER NOT NULL REFERENCES runs(id),
    rule        TEXT NOT NULL,
    kind        TEXT NOT NULL CHECK (kind IN ('CHANGED', 'REFUSED', 'UNREAD')),
    old_pct     REAL, new_pct REAL, value TEXT, reason TEXT
);
```

`state.db`'s next version, 6, adds both tables. Its migration is forward-only, and the backup before
the deploy covers it (runbook *Moving to a newer version*, step 5).

## Rules the stores keep that a schema cannot

`candidates.db` (`state/candidate_store.py`):
- A selection is finished once, from `RUNNING`: `OK` with its funnel, failures, companies and
  candidates in one transaction, or `FAILED` with its reason, its funnel as far as it got and its
  failures, and no companies or candidates.
- An `OK` selection's funnel has every count; the counts never grow from one stage to the next;
  `universe` is the number of its `companies` rows and `shown` of its `candidates`, ranked 1 to N.
- A candidate is one of its selection's companies, has a P/E or a P/FCF, has at least one figure,
  and its `newest_filed` is the newest of its figures' filing dates.
- A finding is about a candidate of an `OK` selection; the same finding twice is stored once. A note
  (step 2) always has its quote.

`state.db` (`state/store.py`):
- A change and the `rules_in_force` write it describes are one transaction, as `trail_changes` and
  `trail_in_force` are. A `CHANGED` row is written only with such a change; setting the value
  already in force writes nothing.
- `rules_events.rule` is one of the two rules, checked in code: the table has no CHECK on it.
