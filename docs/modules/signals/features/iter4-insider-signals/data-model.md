---
status: Accepted
owner: "Owner"
reviewers: ["Owner (Tech Lead)"]
updated_at: "2026-10-11"
feature_size: L
stage: "08"
ticket: N/A
feature: iter4-insider-signals
---

# Data model — iter4-insider-signals

The contract for two schema changes: **`disclosures.db` version 1**, a new file (ADR 0013), and
**`state.db` version 4**, which drops one empty table. The statements below are what
`src/trading_agent/state/` will contain, statement for statement; the code and its tests land with
the tasks, not with this document.

Written from PRD §5, sad.md §4-§8, [CONTEXT.md](../../../../../CONTEXT.md) and
the conventions of the existing `src/trading_agent/state/schema.py`. The owner approved the shape
on 2026-10-11, including two choices: insider sales are kept as trading months only, and purchases
reported in an amended filing are excluded and counted in method version 1.

## Conventions — this project's, not the generator's defaults

The data-model skill defaults to a server database with generated identifiers, separate
up-and-down migration files and no `CHECK`. This project decided otherwise (ADR 0004 and the
existing schema), and its conventions win:

| Topic | Here | Why |
|---|---|---|
| Engine | SQLite, one file per concern (ADR 0013) | ADR 0004 |
| Migrations | Forward only, a tuple of statements per version in `state/schema.py`, applied atomically by the existing runner; no down path | ADR 0004. A wrong shape cannot be rolled back, so it is reviewed here first |
| Keys | The source's own identifier where it has one — a CIK, an accession number, a report id; otherwise `INTEGER PRIMARY KEY AUTOINCREMENT` | The source's key is what makes every step repeatable without duplicates (sad.md §8) |
| Time | `TEXT`, ISO 8601 UTC for moments; `YYYY-MM-DD` New York date for sessions and trade dates | As `runs` and `hwm` today |
| Money and shares | `REAL` | As `hwm` today; no arithmetic here needs exact decimals |
| `CHECK` | For invariants that will not change — each with its reason in a comment. **Not** for lists that may grow with a later method version (exclusion reasons, sources): SQLite cannot alter a `CHECK` without rebuilding the table, so those are validated in code | Same rule `SCHEMA_V2` states |
| Mutability | Facts are written once; derived rows are keyed by method version; lines and verdicts are only ever added | ADR 0014 |

## ER diagram

```mermaid
erDiagram
    collections ||--o{ checks : "one per source"
    issuers ||--o{ filings : "files"
    insiders ||--o{ purchases : "makes"
    filings ||--o{ purchases : "reports"
    insiders ||--o{ trade_months : "traded in"
    insiders ||--o{ insider_labels : "labelled per year"
    purchases ||--o{ purchase_exclusions : "excluded under a method"
    issuers ||--o{ signals : "signals"
    signals ||--|{ signal_purchases : "groups"
    purchases ||--o{ signal_purchases : "belongs to"
    issuers ||--o{ shares_outstanding : "reports"
    congressional_reports ||--|{ congressional_trades : "lists"
    lines ||--o{ verdicts : "judges"
    verdicts ||--|{ verdict_stats : "per label and size"
    verdicts ||--o{ verdict_exclusions : "counts"
    verdicts ||--o{ verdict_leads : "per size, from method v2"
```

`daily_bars`, `bulk_quarters` and `price_symbol_months` stand alone: bars are keyed by an
instrument that is either a company or an index fund, and the other two record progress.

## Three layers

| Layer | Tables | Rule |
|---|---|---|
| Facts | `collections`, `checks`, `bulk_quarters`, `issuers`, `insiders`, `filings`, `purchases`, `trade_months`, `daily_bars`, `shares_outstanding`, `price_symbol_months`, `congressional_reports`, `congressional_trades` | What the sources said and when the agent saw it. Independent of the method |
| Derived | `insider_labels`, `purchase_exclusions`, `signals`, `signal_purchases` | Computed from facts under one method version, and keyed by it: a later version is added beside an earlier one, never over it. A version that changes only how the verdict is judged derives nothing of its own: method version 2 reads version 1's rows (ADR 0018) |
| Decisions | `lines`, `verdicts`, `verdict_stats`, `verdict_exclusions`, `verdict_leads` (version 3) | Only ever added (ADR 0014) |

## `disclosures.db` version 1

### Collections and checks

```sql
CREATE TABLE IF NOT EXISTS schema_version (
    version    INTEGER PRIMARY KEY,
    applied_at TEXT NOT NULL                -- ISO8601 UTC
);

-- One daily pass over the sources (CONTEXT.md: collection). OK when every source that is on
-- succeeded (sad.md §8); a stable list, so a CHECK.
CREATE TABLE IF NOT EXISTS collections (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    started_at  TEXT NOT NULL,
    finished_at TEXT,
    status      TEXT NOT NULL CHECK (status IN ('RUNNING', 'OK', 'FAILED'))
);

-- One attempt at one source (CONTEXT.md: check). `source` is validated in code: the list grows if
-- a source is added. A failed or switched-off check always says why; a successful one always says
-- how many new items it brought (PRD AC-13: "N new since [previous check]", N shown even at 0).
-- `covered_through` is the source's own cursor — the last daily index read, the last report date —
-- so the next collection asks for everything after it and skips nothing.
CREATE TABLE IF NOT EXISTS checks (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    collection_id   INTEGER NOT NULL REFERENCES collections(id),
    source          TEXT NOT NULL,
    checked_at      TEXT NOT NULL,
    outcome         TEXT NOT NULL CHECK (outcome IN ('OK', 'FAILED', 'OFF')),
    reason          TEXT,
    new_items       INTEGER,
    covered_through TEXT,
    CHECK ((outcome = 'OK') = (reason IS NULL)),
    CHECK ((outcome = 'OK') = (new_items IS NOT NULL))
);
CREATE INDEX IF NOT EXISTS idx_checks_source_time ON checks(source, checked_at);
CREATE INDEX IF NOT EXISTS idx_checks_collection  ON checks(collection_id);

-- The quarterly bulk sets already loaded, so a first backfill that dies resumes at the next one.
CREATE TABLE IF NOT EXISTS bulk_quarters (
    quarter    TEXT PRIMARY KEY,            -- '2013Q1'
    loaded_at  TEXT NOT NULL,
    trade_rows INTEGER NOT NULL
);
```

### Companies, insiders, filings, purchases

```sql
-- A company by the SEC's identifier, never by its ticker (sad.md §4). `ticker` is what the SEC's
-- current map lists; NULL means vanished (CONTEXT.md: living / vanished company). Updated in place
-- when a later map changes it — `map_date` says which map the row reflects.
CREATE TABLE IF NOT EXISTS issuers (
    cik      TEXT PRIMARY KEY,              -- ten digits, zero-padded
    name     TEXT NOT NULL,
    ticker   TEXT,
    exchange TEXT,                          -- primary exchange from the same map
    map_date TEXT NOT NULL
);

-- Directors and officers only (CONTEXT.md: insider purchase). An owner of more than 10% who is
-- neither is never stored.
CREATE TABLE IF NOT EXISTS insiders (
    cik  TEXT PRIMARY KEY,
    name TEXT NOT NULL
);

-- A Form 4 or 4/A. `accepted_at` is when it became public (PRD AC-03); history loaded from the
-- quarterly sets has none until it is fetched per filing (research §3), hence nullable.
-- `first_seen_at` is when the agent first stored it — PRD N1 is measured from the pair.
CREATE TABLE IF NOT EXISTS filings (
    accession     TEXT PRIMARY KEY,         -- '0001234567-24-000123'
    issuer_cik    TEXT NOT NULL REFERENCES issuers(cik),
    form_type     TEXT NOT NULL CHECK (form_type IN ('4', '4/A')),
    filed_date    TEXT NOT NULL,
    accepted_at   TEXT,
    first_seen_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_filings_issuer ON filings(issuer_cik);
CREATE INDEX IF NOT EXISTS idx_filings_unaccepted ON filings(accession) WHERE accepted_at IS NULL;

-- One open-market purchase line (code P) by a director or officer, as filed. Kept even when it
-- will be excluded — every exclusion is counted (PRD US-07) — so `price` may be missing or zero
-- here and is judged in code. `footnotes` holds the text attached to the line, for the offering
-- check (PRD AC-04). `held_in_paper` is the "held in the paper account" mark at first record
-- (PRD AC-08); NULL when the broker could not be read that day.
CREATE TABLE IF NOT EXISTS purchases (
    id               INTEGER PRIMARY KEY AUTOINCREMENT,
    accession        TEXT NOT NULL REFERENCES filings(accession),
    line_no          INTEGER NOT NULL,
    owner_cik        TEXT NOT NULL REFERENCES insiders(cik),
    role             TEXT NOT NULL CHECK (role IN ('DIRECTOR', 'OFFICER', 'BOTH')),
    transaction_date TEXT NOT NULL,
    shares           REAL NOT NULL,
    price            REAL,
    ticker_as_filed  TEXT,
    footnotes        TEXT,
    held_in_paper    INTEGER CHECK (held_in_paper IN (0, 1)),
    UNIQUE (accession, line_no)
);
CREATE INDEX IF NOT EXISTS idx_purchases_owner ON purchases(owner_cik);

-- The months in which an insider made any open-market trade, purchase or sale. This is all the
-- labels need (CONTEXT.md: opportunistic / routine / unclassified insider); keeping every sale in
-- full would multiply the file for data out of scope (PRD §3). Owner-approved, 2026-10-11.
CREATE TABLE IF NOT EXISTS trade_months (
    owner_cik TEXT NOT NULL REFERENCES insiders(cik),
    year      INTEGER NOT NULL,
    month     INTEGER NOT NULL CHECK (month BETWEEN 1 AND 12),
    PRIMARY KEY (owner_cik, year, month)
);
```

### Prices and company size

```sql
-- Daily prices: for companies only the days the method needs, for the two index funds every
-- session — their history is the session calendar (CONTEXT.md: session). `instrument` is an
-- issuer's CIK or an index fund's ticker ('SPY', 'IWM').
--
-- Adjusted prices are restated by the source after every split and dividend, so two adjusted
-- prices are comparable only when fetched together: an outcome is always computed from one fetch
-- covering its entry and exit, for the stock and the index alike (rule R-1 below). Raw prices, as
-- traded, are what the day-range check and market value need; NULL when the source does not give
-- them — the broker never does (t01). Split prices are restated for splits only, as of the fetch:
-- the broker's TRADES bars, never stored as raw (rule R-2).
--
-- One row per source: a company the broker prices may also be priced as traded by the free source
-- for one purchase (R-2), and the two rows of one session never mix into one outcome.
CREATE TABLE IF NOT EXISTS daily_bars (
    instrument  TEXT NOT NULL,
    session     TEXT NOT NULL,               -- YYYY-MM-DD, New York
    raw_open    REAL,
    raw_high    REAL,
    raw_low     REAL,
    raw_close   REAL,
    split_open  REAL,
    split_high  REAL,
    split_low   REAL,
    split_close REAL,
    adj_open    REAL NOT NULL,
    adj_close   REAL NOT NULL,
    source      TEXT NOT NULL,               -- validated in code: 'BROKER' | 'TIINGO'
    fetched_at  TEXT NOT NULL,               -- the adjustment basis
    PRIMARY KEY (instrument, session, source)
);

-- Shares outstanding as the company last reported them to the SEC, for the size class
-- (sad.md §8). Market value = shares × the previous session's raw close. "Reported before the
-- purchase" means filed before it: a count is public from its filing date, not its cover date. A
-- correction — a 10-Q/A for the same cover date — is its own row, public from its own filing.
-- The count is the cover page's; a report with none there gives its balance sheet's, dated at
-- the period's end (tracker O16), and `basis` says which.
CREATE TABLE IF NOT EXISTS shares_outstanding (
    issuer_cik TEXT NOT NULL REFERENCES issuers(cik),
    as_of      TEXT NOT NULL,                -- the count's own date: the cover's, or the period's end
    shares     REAL NOT NULL CHECK (shares > 0),
    accession  TEXT,                         -- the 10-K or 10-Q it came from; not a Form 4
    filed_date TEXT NOT NULL,                -- when that report reached the SEC, days after as_of
    basis      TEXT NOT NULL CHECK (basis IN ('COVER', 'BALANCE_SHEET')),
    fetched_at TEXT NOT NULL,
    PRIMARY KEY (issuer_cik, as_of, filed_date)
);

-- The free price source allows so many distinct symbols a calendar month — 500 on its free plan
-- (PRD N5; the plans: t25). A symbol is counted the first time it is requested in a month; the
-- count is checked before every request.
CREATE TABLE IF NOT EXISTS price_symbol_months (
    month              TEXT NOT NULL,        -- 'YYYY-MM', UTC
    symbol             TEXT NOT NULL,
    first_requested_at TEXT NOT NULL,
    PRIMARY KEY (month, symbol)
);
```

### Congressional trades

```sql
-- One report as published, kept in the archive (sad.md §8). `doc_id` carries its chamber —
-- 'HOUSE:20012345' — so two chambers' ids never collide. An unreadable scan is stored with
-- readable = 0 and counted, never dropped (sad.md §11 R9).
CREATE TABLE IF NOT EXISTS congressional_reports (
    doc_id        TEXT PRIMARY KEY,
    chamber       TEXT NOT NULL CHECK (chamber IN ('HOUSE', 'SENATE')),
    member        TEXT NOT NULL,
    disclosed_on  TEXT NOT NULL,
    first_seen_at TEXT NOT NULL,
    archive_path  TEXT NOT NULL,             -- relative to data/archive/
    readable      INTEGER NOT NULL CHECK (readable IN (0, 1))
);

-- One trade line of a report (CONTEXT.md: congressional trade). Its disclosure date and first
-- sighting come from the report; its freshness tier is computed on display, never stored, because
-- the thresholds are settings (PRD AC-09).
CREATE TABLE IF NOT EXISTS congressional_trades (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    doc_id      TEXT NOT NULL REFERENCES congressional_reports(doc_id),
    line_no     INTEGER NOT NULL,
    asset       TEXT NOT NULL,               -- as written
    ticker      TEXT,
    side        TEXT NOT NULL,               -- validated in code: BUY | SELL | EXCHANGE
    size_bucket TEXT NOT NULL,               -- the published band, as written
    traded_on   TEXT NOT NULL,
    UNIQUE (doc_id, line_no)
);
```

### Derived, per method version

```sql
-- An insider's label for one calendar year, from the three before it (CONTEXT.md).
CREATE TABLE IF NOT EXISTS insider_labels (
    owner_cik      TEXT NOT NULL REFERENCES insiders(cik),
    year           INTEGER NOT NULL,
    method_version INTEGER NOT NULL,
    label          TEXT NOT NULL CHECK (label IN ('OPPORTUNISTIC', 'ROUTINE', 'UNCLASSIFIED')),
    PRIMARY KEY (owner_cik, year, method_version)
);

-- Why a purchase was left out under a method version — the first reason that applies (PRD US-07).
-- Reasons in version 1, validated in code: NOT_A_PRICE, AMENDED, OFFERING_WORDS,
-- COMPANY_PLAN, NO_COMPANY, DATED_AFTER_FILING, NOT_A_SESSION, OUTSIDE_DAY_RANGE.
CREATE TABLE IF NOT EXISTS purchase_exclusions (
    purchase_id    INTEGER NOT NULL REFERENCES purchases(id),
    method_version INTEGER NOT NULL,
    reason         TEXT NOT NULL,
    decided_at     TEXT NOT NULL,
    PRIMARY KEY (purchase_id, method_version)
);

-- The unit that is scored: one company, one entry session, one label (sad.md §8). Opportunistic
-- and routine only — unclassified purchases are counted, never priced (sad.md §4).
-- `first_price` is the entry open as first recorded, live (PRD US-04); the outcome uses
-- `entry_adj` from the fetch that also gave `exit_adj` (rule R-1). A signal is either scored or
-- excluded, never both.
-- A vanished company that stopped trading before its exit session is scored at its last session's
-- close, and the index over the same span: `exit_session` is then that session and `early_exit` is
-- 1 (owner's decision, tracker O12). Set with the outcome; NULL without one.
CREATE TABLE IF NOT EXISTS signals (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    method_version  INTEGER NOT NULL,
    issuer_cik      TEXT NOT NULL REFERENCES issuers(cik),
    label           TEXT NOT NULL CHECK (label IN ('OPPORTUNISTIC', 'ROUTINE')),
    entry_session   TEXT NOT NULL,
    living          INTEGER NOT NULL CHECK (living IN (0, 1)),
    first_price     REAL,
    first_price_at  TEXT,
    size_class      TEXT CHECK (size_class IN ('LARGE', 'SMALL')),
    exit_session    TEXT,
    early_exit      INTEGER CHECK (early_exit IN (0, 1)),
    entry_adj       REAL,
    exit_adj        REAL,
    index_entry_adj REAL,
    index_exit_adj  REAL,
    outcome         REAL,                    -- stock's change minus the index's, as a fraction
    excluded_reason TEXT,                    -- validated in code: NO_SIZE_CLASS | NO_PRICE
    scored_at       TEXT,
    UNIQUE (method_version, issuer_cik, entry_session, label),
    CHECK (outcome IS NULL OR excluded_reason IS NULL)
);
CREATE INDEX IF NOT EXISTS idx_signals_issuer ON signals(issuer_cik);
CREATE INDEX IF NOT EXISTS idx_signals_open
    ON signals(method_version, entry_session) WHERE outcome IS NULL AND excluded_reason IS NULL;

CREATE TABLE IF NOT EXISTS signal_purchases (
    signal_id   INTEGER NOT NULL REFERENCES signals(id),
    purchase_id INTEGER NOT NULL REFERENCES purchases(id),
    PRIMARY KEY (signal_id, purchase_id)
);
CREATE INDEX IF NOT EXISTS idx_signal_purchases_purchase ON signal_purchases(purchase_id);
```

### Lines and verdicts

```sql
-- The owner's pass/fail line (CONTEXT.md), recorded by `make set-line` (ADR 0014). Never updated:
-- a new line is a new row. 0.0025 means +0.25% over 30 days.
CREATE TABLE IF NOT EXISTS lines (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    threshold   REAL NOT NULL,
    recorded_at TEXT NOT NULL,
    recorded_by TEXT NOT NULL                -- who ran the command, at the host's terminal
);

-- A stored snapshot, formed by each collection and by each new line (sad.md §6). Two per snapshot:
-- living stocks only, and all (PRD AC-12). No line means no verdict — and no averages either
-- (PRD AC-02 as amended): the CHECK below ties the verdict to the line; that verdict_stats has no
-- mean without one is the writer's job (rule R-3), since a CHECK cannot read another table.
CREATE TABLE IF NOT EXISTS verdicts (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    formed_at      TEXT NOT NULL,
    method_version INTEGER NOT NULL,
    line_id        INTEGER REFERENCES lines(id),
    scope          TEXT NOT NULL CHECK (scope IN ('LIVING', 'ALL')),
    verdict        TEXT CHECK (verdict IN ('WORKS', 'DOES_NOT_WORK', 'CANNOT_TELL', 'MEASUREMENT_SUSPECT')),
    unclassified   INTEGER NOT NULL,
    unpriced       INTEGER NOT NULL,
    CHECK ((line_id IS NULL) = (verdict IS NULL))
);
CREATE INDEX IF NOT EXISTS idx_verdicts_formed ON verdicts(formed_at);
CREATE INDEX IF NOT EXISTS idx_verdicts_line   ON verdicts(line_id);

-- Per label and size class: overall, large, small (sad.md §8). `mean` and `margin` are NULL when
-- the verdict has no line; the code that writes them checks the verdict's line_id.
CREATE TABLE IF NOT EXISTS verdict_stats (
    verdict_id INTEGER NOT NULL REFERENCES verdicts(id),
    label      TEXT NOT NULL CHECK (label IN ('OPPORTUNISTIC', 'ROUTINE')),
    size_class TEXT NOT NULL CHECK (size_class IN ('ALL', 'LARGE', 'SMALL')),
    signals    INTEGER NOT NULL,
    purchases  INTEGER NOT NULL,              -- the purchases those signals group
    early_exits INTEGER NOT NULL,             -- of the signals, scored at an early exit (O12)
    months     INTEGER NOT NULL,
    mean       REAL,
    margin     REAL,                          -- half-width of the 95% interval
    PRIMARY KEY (verdict_id, label, size_class),
    CHECK ((mean IS NULL) = (margin IS NULL))
);

CREATE TABLE IF NOT EXISTS verdict_exclusions (
    verdict_id INTEGER NOT NULL REFERENCES verdicts(id),
    reason     TEXT NOT NULL,
    purchases  INTEGER NOT NULL,
    PRIMARY KEY (verdict_id, reason)
);
```

## `state.db` version 4

```sql
-- ADR 0013: congressional trades live in disclosures.db. The table never had a writer, so
-- nothing is lost; its two indexes go with it.
DROP TABLE IF EXISTS ct_signals;
```

`recommendations.rec_type` keeps its comment's `CT_SIGNAL` value until Iter 5 decides what that
table holds; no statement is needed for a comment.

## `disclosures.db` version 3

Iter 4 t26, method version 2 ([ADR 0018](../../../../adr/0018-judge-opportunistic-purchases-by-their-lead-over-routine-ones.md)).
Version 2 is Iter 6's ([its data model](../../../dashboard/features/iter6-dashboard/data-model.md)). One table added; no row
of an earlier version changes, and a version 1 verdict keeps its stats alone.

```sql
-- Method version 2 judges the verdict on the opportunistic signals' lead over routine ones of the
-- same month and size class (ADR 0018): per size class, what it compared and — only once a line
-- exists — the lead and its margin. A verdict of version 1 has none of these rows.
CREATE TABLE IF NOT EXISTS verdict_leads (
    verdict_id INTEGER NOT NULL REFERENCES verdicts(id),
    size_class TEXT NOT NULL CHECK (size_class IN ('ALL', 'LARGE', 'SMALL')),
    signals    INTEGER NOT NULL,              -- opportunistic signals compared
    control_signals INTEGER NOT NULL,         -- routine signals compared
    months     INTEGER NOT NULL,              -- calendar months with a month and size of both
    mean       REAL,                          -- opportunistic less routine, within month and size
    margin     REAL,                          -- half-width of the 95% interval
    PRIMARY KEY (verdict_id, size_class),
    CHECK ((mean IS NULL) = (margin IS NULL))
);
```

A reader of the verdicts — the scorecard, the hourly cycle's Scorecard tab — still opens a file at
version 2, the hours between a deploy and the next collection's migration: it reads no leads there,
and shows the version 1 verdict the file holds.

## Indexes and the query each serves

| Index | Columns | Query it serves |
|---|---|---|
| `idx_checks_source_time` | `checks(source, checked_at)` | A source's last successful check and the one before it (PRD AC-06, AC-13); the date a source was first found off |
| `idx_checks_collection` | `checks(collection_id)` | A collection's checks, to set its status; foreign key |
| `idx_filings_issuer` | `filings(issuer_cik)` | A company's purchases, when grouping signals and pricing; foreign key |
| `idx_filings_unaccepted` | `filings(accession) WHERE accepted_at IS NULL` | History filings still waiting for their acceptance time |
| `idx_purchases_owner` | `purchases(owner_cik)` | An insider's purchases, when labelling; foreign key |
| `UNIQUE (accession, line_no)` | `purchases` | Repeating a step never duplicates; a filing's lines; foreign key |
| `idx_signals_issuer` | `signals(issuer_cik)` | A company's signals; foreign key |
| `idx_signals_open` | `signals(method_version, entry_session)`, partial | Signals whose 30 days may have passed and still lack an outcome |
| `idx_signal_purchases_purchase` | `signal_purchases(purchase_id)` | Whether a purchase already belongs to a signal; foreign key |
| `idx_verdicts_formed` | `verdicts(formed_at)` | The latest snapshot, for `make scorecard` |
| `idx_verdicts_line` | `verdicts(line_id)` | Foreign key |

Every other lookup is served by a primary key: a label by insider and year, a bar by instrument and
session, the next session after a date (on an index fund's bars), shares as last reported before a
date, this month's symbol count, a report's trades.

## Rules the store keeps that a schema cannot

- **R-1 — one fetch per outcome.** Entry and exit, for the stock and for its index, come from
  fetches made together: the stock's two adjusted prices from one fetch, and the index's two from
  one, so each pair shares one basis. A split between entry and exit otherwise turns into a 50%
  "loss". The stock and the index need not share a fetch with each other, since each change is a
  ratio of one instrument's own prices (t18). Tested with a recorded split.
- **R-2 — raw prices for raw comparisons.** The day-range check (PRD AC-04) and market value use
  prices as traded, never adjusted ones. **Answered by t01 (2026-10-12):** the broker gives no
  prices as traded — its `TRADES` bars are restated for splits (not dividends). The owner's route,
  with the guard the review of PR #55 added: on a day whose broker high is less than 1.25 times its
  low — 1.25 being the smallest common split ratio, 5-for-4 — a filed price within the broker's
  `TRADES` low–high means no split since, and those bars serve as prices as traded for it. Any other
  purchase — outside that range, or on a wider day — sends its company to the free source for prices
  as traded, within its monthly symbols, and stays pending until it answers; it is never excluded on
  the broker's prices alone. Details and costs: t01's findings. Those companies and the vanished
  ones share the free source's symbols a month (500 on the free plan, t25) in turn, one of each, the whole allowance going
  to one queue when the other is empty (the owner's decision, 2026-10-12, tracker O14).
  **Storage, changed in version 1 by
  t13 while it is unreleased:** the broker's `TRADES` bars go in `split_*`, never in `raw_*`, whose
  meaning stays "as traded" — the store refuses a broker row with raw prices; and `daily_bars` is
  keyed `(instrument, session, source)`, so a company priced by both sources keeps one row per
  source for a session. An outcome is formed from one source's rows: two bars for one session are
  refused by the scoring code, and R-1's one-fetch rule already keeps two sources apart.
- **R-3 — no average before a line.** `verdict_stats.mean` and `verdict_leads.mean` stay NULL
  while their verdict has no line (PRD AC-02).
- **R-4 — append only where the decision says so.** `lines`, `verdicts` and their children are
  never updated or deleted; facts are upserted by their source keys; derived rows are replaced only
  within their own method version.

## Test fixtures

No seed data: nothing here is bootstrapped. Tests build rows through typed factories in
`tests/`, beside the existing ones, with synthetic identifiers — a CIK of `0000000001`, an
accession of `0000000001-26-000001`, names like "Test Director" — never a real person or company.

Recorded responses are the one exception (`sad.md` §8, "recorded responses for every source"):
documents saved unedited from a public source under `tests/fixtures/`, with their provenance
beside them. A congressional report names a real member of Congress because that name is the
public record being parsed; editing it out would test a document no source ever sends. A recorded
response never holds the owner's account, holdings or contact address (t02, 2026-10-12).
