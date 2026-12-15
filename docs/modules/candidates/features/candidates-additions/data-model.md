---
status: Accepted
owner: "Owner"
updated_at: "2026-11-17"
stage: "08"
feature: candidates-additions
---

# Data model — candidates-additions

One file changes, by three new versions: `candidates.db` versions 2 and 3 with drop 1, and version 4
with drop 2, so drop 2's tables are shaped with its code (sad.md §9). No merged version is edited (ADR
0004): version 3 adds what drop 1's code found version 2 lacked (below), rather than changing version
2 in place, which a copy migrated to it would never get. The selection command applies them on any
run, as it applies version 1, and each drop's deploy applies its versions at once (sad.md §7); the
cycle then waits for the newest, as it waits for version 1 today.

## `candidates.db` version 2 — drop 1

```sql
-- The candidate's dividend and growth, worked out on selection day (PRD AC-01 - AC-05). NULL on rows
-- of a selection made before this version: the tab says "from the next selection". The figures they
-- come from join the row's figures JSON.
ALTER TABLE candidates ADD COLUMN dividend TEXT
    CHECK (dividend IS NULL OR dividend IN ('YES', 'NO', 'UNKNOWN'));
ALTER TABLE candidates ADD COLUMN dividend_yield REAL;      -- a fraction; NULL unless YES
ALTER TABLE candidates ADD COLUMN dividend_mark TEXT        -- CUT wins when both hold (sad.md §8)
    CHECK (dividend_mark IS NULL OR dividend_mark IN ('ONE_OFF', 'CUT'));
ALTER TABLE candidates ADD COLUMN revenue_growth1 REAL;     -- the last fiscal year, a fraction
ALTER TABLE candidates ADD COLUMN revenue_cagr3 REAL;       -- compound, a year, over three years
ALTER TABLE candidates ADD COLUMN growth_label TEXT
    CHECK (growth_label IS NULL OR growth_label IN ('GROWING', 'STEADY', 'SHRINKING'));
```

## `candidates.db` version 3 — drop 1, the growth reasons

Added by t04 (2026-11-17): version 2, merged with t01 (PR #156), cannot tell a growth figure's "too
few years" from "unknown" (AC-05). Drop 1's deploy (t05) applies versions 2 and 3 together.

```sql
-- Why a growth figure is NULL on a row of drop 1: too few fiscal years, or a revenue unknown or not
-- above zero (AC-05). NULL with its figure, and on rows of a selection made before drop 1.
ALTER TABLE candidates ADD COLUMN revenue_growth1_why TEXT
    CHECK (revenue_growth1_why IS NULL OR revenue_growth1_why IN ('TOO_FEW_YEARS', 'UNKNOWN'));
ALTER TABLE candidates ADD COLUMN revenue_cagr3_why TEXT
    CHECK (revenue_cagr3_why IS NULL OR revenue_cagr3_why IN ('TOO_FEW_YEARS', 'UNKNOWN'));
```

## `candidates.db` version 4 — drop 2

```sql
-- One conclusion a company and quarter, kept across selections; the row shows its company's latest
-- (PRD AC-06 - AC-15). An amendment replaces its quarter's row. shown_at and change move together,
-- when the row is first stored or a fact's state changes; news says whether the report is new to the
-- user. The day summary names rows with news, a named change and shown_at after the last summary
-- (sad.md §6).
CREATE TABLE report_conclusions (
    cik                  TEXT NOT NULL,
    period_end           TEXT NOT NULL,          -- the quarter's end, as the filing gives it
    ticker               TEXT NOT NULL,          -- as the selection showed it; what the source is asked
    quarter              TEXT NOT NULL,          -- 'Q3 FY2026'
    form                 TEXT NOT NULL CHECK (form IN ('10-Q', '10-K', '10-Q/A', '10-K/A')),
    accession            TEXT NOT NULL,          -- the report the quarter's figures came from
    report_url           TEXT NOT NULL,
    filed                TEXT NOT NULL,          -- the report's filing date
    announced            TEXT,                   -- NULL: no 8-K item 2.02 and no reported day found
    announced_from       TEXT CHECK (announced_from IS NULL OR announced_from IN ('8-K', 'ALPHA_VANTAGE')),
    days                 INTEGER,                -- the quarter's length, for the long-quarter mark
    days_before          INTEGER,                -- the year-before quarter's
    revenue              REAL, revenue_before REAL,
    operating_income     REAL, operating_income_before REAL,
    revenue_state        TEXT NOT NULL
        CHECK (revenue_state IN ('IMPROVED', 'UNCHANGED', 'WORSE', 'PENDING', 'UNKNOWN')),
    margin_state         TEXT NOT NULL
        CHECK (margin_state IN ('IMPROVED', 'UNCHANGED', 'WORSE', 'PENDING', 'UNKNOWN')),
    facts_pending_since  TEXT,                   -- UTC: the figures not readable yet (AC-12)
    facts_misses         INTEGER NOT NULL DEFAULT 0 CHECK (facts_misses >= 0),
                                                 -- days the facts were read without the quarter
    eps_reported         REAL,                   -- Alpha Vantage, on the estimate's basis
    eps_estimate         REAL,
    eps_state            TEXT NOT NULL
        CHECK (eps_state IN ('IMPROVED', 'UNCHANGED', 'WORSE', 'PENDING', 'NO_ESTIMATE')),
    eps_read_at          TEXT,                   -- UTC, when the source answered with it
    eps_pending_since    TEXT,                   -- UTC: waited for since (AC-11)
    eps_misses           INTEGER NOT NULL DEFAULT 0 CHECK (eps_misses >= 0),
                                                 -- days the source answered without it; a refusal
                                                 -- or the limit note is not one
    improved             INTEGER NOT NULL CHECK (improved BETWEEN 0 AND 3),
    figures              TEXT NOT NULL,          -- each figure's sources: JSON, as candidates.figures
    news                 INTEGER NOT NULL CHECK (news IN (0, 1)),
                                                 -- filed after the selection began, within the
                                                 -- settings' report_news_days (7) of first stored;
                                                 -- kept, unless an amendment moves the row
    change               TEXT NOT NULL
        CHECK (change IN ('NEW', 'FIGURES_CAME', 'ESTIMATE_CAME', 'AMENDED', 'SETTLED')),
    shown_at             TEXT NOT NULL,          -- UTC
    PRIMARY KEY (cik, period_end)
);
CREATE INDEX report_conclusions_shown ON report_conclusions (shown_at);

-- What Alpha Vantage answered, by ticker and quarter (sad.md §4): a retried selection or watch never
-- asks twice for a quarter whose reported figure is kept. A row with no reported figure is asked
-- again. eps_estimate NULL with a reported figure: the source lists the quarter without an estimate.
CREATE TABLE estimates (
    ticker        TEXT NOT NULL,
    fiscal_end    TEXT NOT NULL,                 -- the source's fiscal period end
    reported_on   TEXT,                          -- the source's reported day
    eps_reported  REAL,
    eps_estimate  REAL,
    read_at       TEXT NOT NULL,                 -- UTC
    PRIMARY KEY (ticker, fiscal_end)
);

-- Every request to the estimate's source (PRD N3), the fetcher's retries included: a run counts the
-- day's, from midnight Kyiv, and asks at most the settings' 22.
CREATE TABLE estimate_requests (
    id        INTEGER PRIMARY KEY,
    ticker    TEXT NOT NULL,
    asked_at  TEXT NOT NULL,                     -- UTC
    outcome   TEXT NOT NULL
        CHECK (outcome IN ('ANSWERED', 'NO_QUARTERS', 'REFUSED', 'LIMIT', 'FAILED'))
);
CREATE INDEX estimate_requests_asked ON estimate_requests (asked_at);

-- Findings gain a kind: a conclusion that is news, new or changed (PRD AC-11, AC-13, AC-15). SQLite
-- cannot widen a CHECK in place: the table is rebuilt, rows and ids kept. Nothing refers to it.
CREATE TABLE findings_v4 (
    id            INTEGER PRIMARY KEY,
    selection_id  INTEGER NOT NULL REFERENCES selections(id),
    cik           TEXT NOT NULL,
    kind          TEXT NOT NULL CHECK (kind IN ('WARNING', 'NOTE', 'REPORT')),
    what          TEXT NOT NULL,
    filing_url    TEXT NOT NULL,
    filed         TEXT NOT NULL,
    found_at      TEXT NOT NULL,
    quote         TEXT,
    UNIQUE (selection_id, cik, kind, filing_url, what)
);
INSERT INTO findings_v4 SELECT id, selection_id, cik, kind, what, filing_url, filed, found_at, quote
    FROM findings;
DROP TABLE findings;
ALTER TABLE findings_v4 RENAME TO findings;
```

## Notes

- **The `Candidate` model** is strict, and its columns are read in its fields' order: version 2's
  six fields and then version 3's two go last, in the order above, matching `ALTER TABLE`'s appended
  columns. The model holds what the schema cannot: a growth figure or its why, never both; and drop
  1's columns all worked out on a row, or none — a row of a selection made before drop 1 has all
  eight NULL, and the tab says "from the next selection".
- **Figures' sources:** drop 1's figures join the row's `figures` JSON under their own names —
  `dividends_paid` and `dividends_paid_before` (twelve months, and the twelve before them),
  `dividends_quarter` and `dividends_quarter_year_before` (what the cut mark compared),
  `no_dividend_reported` (value 0, citing the report that ends the twelve months, as
  `no_debt_reported` cites its 10-K), and the fiscal years' `revenue` the growth used; a
  conclusion keeps its own in `report_conclusions.figures`, the two Alpha Vantage figures with the
  source's name and `read_at` in place of an accession.
- **Why a conclusion moved** is the store's to name, from what moved (t06's review): `NEW` when
  first stored; with a new report, `AMENDED`; otherwise only a pending fact moves — `FIGURES_CAME`
  for revenue or the margin compared, `ESTIMATE_CAME` for earnings per share, `SETTLED` for one
  that became "unknown" or "no estimate". A fact moving with no new report and nothing pending is
  refused. No fact moving, the row's figures and report are brought up to date and `change`,
  `shown_at` and `news` stay. `news` is the caller's when the row is first stored or an amendment
  moves it.
- **An estimate kept** takes a newer answer's figures, but a figure the newer answer leaves out is
  kept: the source listing a quarter again without its estimate does not erase it.
- **Retention:** conclusions, estimates and requests are kept; at about 80 reports and 100 requests a
  year they stay small. `estimate_requests` older than 30 days may be deleted by the selection.
- **Backup:** the runbook's `make backup DB=candidates` before each drop's deploy.

## Test fixtures

As version 1's (`candidates/data-model.md` § Test fixtures): synthetic identifiers only. Recorded
facts for made-up companies covering a 10-Q quarter with its comparative column, a 10-K's fourth
quarter, a 53-week year, an amendment, a revenue tag changed between years, dividends with a special
payment and with a cut, and none; one recorded `EARNINGS` answer in the shape of the demo's, under a
made-up ticker, with a quarter without an estimate; the limit note's answer; an empty answer.
