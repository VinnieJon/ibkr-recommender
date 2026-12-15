---
module: signals
owner: "Owner"
status: Living
updated_at: "2026-12-13"
---

# Insider signals — how it works

## The daily collection

`collect.run`, in this order; every step stores as it goes, through `DisclosureStore` ([tables](data-model.md)).

```mermaid
sequenceDiagram
    autonumber
    participant T as trading-collect.timer
    participant C as collect
    participant IB as ibkr (Broker)
    participant SEC as sec
    participant SC as scoring
    participant PR as prices (Tiingo)
    participant EA as earnings (Candidates)
    participant ST as disclosures.db
    participant N as notify (Dashboard)

    T->>C: 03:30 Europe/Berlin (04:30 Kyiv); a day missed while the host was down runs at boot
    C->>ST: start_collection() → collection_id
    C->>IB: health_check, get_positions — for the "held in the account" mark
    C->>SEC: quarters not loaded; daily index after the cursor; ticker map; up to 20,000 acceptance times
    C->>SC: each open purchase's first exclusion; each kept one's insider label for its year
    C->>SEC: shares outstanding of the companies still to size; check "sec"
    C->>IB: daily history — SPY and IWM, then each living company still needed; check "broker"
    C->>PR: vanished and unsettled companies, in turn, within the month's symbols; check "prices"
    C->>EA: the earnings calendar, one request, stored whole; check "earnings"
    C->>SC: day-range check, signals, first prices, outcomes
    C->>ST: exclusions, signals, outcomes; the snapshot (verdicts.form_and_store)
    C->>ST: finish_collection(OK | FAILED)
    C->>N: queue a failure, or the return after failures; send what waits
    C-->>T: exit 0; 1 a source that is on failed; 3 a crash
```

- **What is asked for.** The facts step yields each company with a purchase still to check or a signal still to
  score, and the earliest date its prices must reach — never for an unclassified purchase. Shares and prices are
  asked for those companies only.
- **Resumable.** The SEC's daily cursor is the last successful check's `covered_through` and moves only after a
  whole day is stored; a quarter is stored with its `bulk_quarters` row; acceptance times fill the filings still
  without one, 20,000 a collection (about 67 minutes at 5 a second). Rows are keyed by source ids.
- **A source fails** when its step raises one of `SOURCE_ERRORS` (fetch failures, unreadable data): its check is
  `FAILED` with the reason, the rest run. Anything else — a database error, a refused model — stops the
  collection: `FAILED`, exit 3. A failed `sec` skips the shares; a switched-off source's check is `OFF` with why.
- **The broker step.** An index fund refused fails it: they are the calendar and the benchmark. One stock refused
  (`no_listing`, `several_listings`, `no_history`, `no_permission`, `unknown_contract`) or on an exchange other than
  NYSE or Nasdaq goes to the free source. One empty twice waits for the next collection. Five refused for
  permissions, three unknown contracts or three empty twice in a row, with no stock read between, fail it.
- **The free source.** Vanished companies are priced until three months after the file's first collection (17
  January 2027 on the host), then counted unpriced (`NO_PRICE`). A company the broker did not answer for waits
  for the broker. A pause — the month's symbols or the hour's requests spent — is no failure.
- **Memory.** The work goes company by company, holding one company's bars and the index funds'.
- **Alive.** `collections.alive_at`, touched at most once a minute; silent 15 minutes reads dead on the Log tab.
- **The last step** (`collect.tell`) never changes the outcome or exit code. A stop by systemd: `FAILED`, exit 143.

## The method

Rules are constants in `scoring/method.py`, never settings. `METHOD_VERSION = 2`; `SIGNALS_OF = {1: 1, 2: 1}`, so
version 2 reads version 1's labels, exclusions and signals and derives none of its own.

- **Entry:** the open of the first session after the acceptance time. Sessions are SPY's own trading days.
- **Exit:** the close of the last session on or before 30 calendar days later. A vanished company with no bar
  there exits at its last close, the index over the same span, marked `early_exit`.
- **Unit:** one company, one entry session, one label. Unclassified purchases are counted, never priced.
- **Size class:** shares filed before the purchase × the previous session's close as traded, against $5 billion;
  the benchmark is SPY for large, IWM for small.
- **Exclusions,** the first that applies: `NOT_A_PRICE`, `AMENDED`, `OFFERING_WORDS`, `COMPANY_PLAN`, `NO_COMPANY`,
  `DATED_AFTER_FILING`, `NOT_A_SESSION`, `OUTSIDE_DAY_RANGE`; per signal `NO_SIZE_CLASS`, `NO_PRICE`.
- **Outcome:** the stock's adjusted change less the index's, each pair from one fetch (data-model R-1).
- **Margin:** 95%, each calendar month one observation, Student's t; under two months, unbounded.
- **Lead:** opportunistic less routine within each month and size class with both, weighed `n·m / (n + m)`.
- **Verdict** on the lead: no line — counts only; the interval touches the line, or no month has both labels —
  *cannot tell yet*; wholly above — *works*; wholly below — *does not work*.
- **Snapshot:** `verdicts.form_and_store`, in one transaction — the current line, the signals and the purchases
  left out, through `scoring.verdict.form_snapshot`, into two `verdicts` rows, `LIVING` and `ALL`, with their
  stats, leads and exclusion counts. `make set-line` calls it in the transaction that adds the line.
- **Prices as traded** (data-model R-2): the broker's bars are split-restated. A filed price inside a day's
  broker range whose high is under 1.25 × its low means no split since, so those bars stand as traded for it
  (`scoring/as_traded.py`); any other purchase sends its company to the free source.

The full statement: features/iter4-insider-signals/sad.md §8. A change to
any rule raises the version ([ADR 0014](../../adr/0014-record-the-line-by-command-and-version-the-method-in-code.md)).

