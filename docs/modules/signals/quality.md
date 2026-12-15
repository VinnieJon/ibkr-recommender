---
module: signals
owner: "Owner"
status: Living
updated_at: "2026-12-13"
---

# Insider signals — quality

## Tests

| File | What |
|---|---|
| `tests/test_collect.py` | the collection on recorded steps and a fake broker: order, resume, a source failing or off, the broker's stop rules, the free source's queues and three months, alive beats, exit codes, a stop by systemd; the collection never imports the position state, and `main` imports none of this module |
| `tests/test_sec_bulk.py` | quarterly data sets — what is kept, resume, a quarter mostly unreadable — and acceptance times |
| `tests/test_sec_daily.py`, `test_sec_filing.py` | the daily index, Form 4s, a day mostly unreadable, the cursor; what a filing keeps |
| `tests/test_sec_tickers.py` | the ticker map, living and vanished; shares outstanding, cover page or balance sheet |
| `tests/test_sec_bulk_facts.py`, `test_sec_company_facts.py`, `test_sec_share_class.py` | the readers the monthly selection uses |
| `tests/test_prices.py` | Tiingo: listings, reused and `Q` tickers, the month's symbols, prices as traded |
| `tests/test_scoring_*.py` | the method on typed models — labels, exclusions, sessions, size, as traded, signals, margin, verdict |
| `tests/test_scorecard.py` | `make scorecard` and `make set-line` |
| `tests/test_disclosure_store.py`, `test_disclosure_store_derived.py` | the store: checks and cursors, facts stored once, rules R-2 to R-4 |
| `tests/test_disclosures_schema.py` | `state/schema.py` statement for statement against the SQL in the feature's `data-model.md` |
| `tests/test_notify_runs.py` | partly: the collection's message and its kinds |

Every source is tested on responses recorded from it — `tests/fixtures/sec/`, `prices/`, `broker_history/` — and
the suite sends nothing over the network.

```bash
make test        # the whole suite; coverage at least 90% of src/
make lint        # ruff and mypy strict
.venv/bin/pytest tests/test_collect.py tests/test_sec_*.py tests/test_prices.py tests/test_scoring_*.py \
  tests/test_scorecard.py tests/test_disclosure*.py
```

## Limits that hold

| What | Limit | Where it is seen |
|---|---|---|
| Freshness | a purchase is stored by the first collection after it became public, at most 24 h | `filings.first_seen_at` against `accepted_at` |
| Honest entry | no entry priced before its filing became public | `test_scoring_sessions.py` |
| The SEC | at most 10 requests a second, 5 configured, each with the contact; no block | `fetch`; a block fails the `sec` check |
| The free source | the plan's symbols a month, 500 on `starter`, never exceeded; vanished companies until 17 January 2027 | `price_symbol_months`; `prices_collected` |
| Isolation | no cycle failed by a collection | structural: separate process and file; the import tests |
| Coverage | at least 90% of opportunistic purchases in living companies priced | the snapshot's unpriced count |
| Reliability | at least 95% of days succeed over 30 days | the stored checks; nothing counts them by itself |
| The unit | 20 hours; 1,536 MiB and 512 MiB of swap | `trading-collect.service` |

An ordinary night took 74 minutes (26 October 2026); the first backfill took about five hours and peaked at 1.29
GiB. The watcher expects the collection's report two hours and fifteen minutes after its start
([Dashboard](../dashboard/README.md)).

## What to check by hand

- **A changed SEC or Tiingo reader:** a response recorded from the source in `tests/fixtures/`, then the first
  collection after the deploy — its checks `OK`, its `insider_day_collected` lines counting filings as before.
- **A changed rule of the method:** `METHOD_VERSION` raised, `SIGNALS_OF` extended, an ADR when it meets the gate;
  the new version's verdicts stored beside the old ones, never over them.
- **After a deploy:** the next morning's `make scorecard` on the host — four check lines with this morning's time —
  or the Log tab's collection line.

## Risks still open

- **A format change read as a quiet day.** A day or quarter mostly unreadable fails loudly; a change the readers
  still parse as empty — renamed fields, a new spelling of the form type — passes, and nothing compares today's
  counts with yesterday's.
- **Filers' typos.** A year typed backwards — 2021 in a filing of 2022 — passes as a late filing; such a purchase
  most likely falls outside its day's range and is excluded there.
- **The measurement's own limits.** A living-only verdict leaves out companies that failed, so both verdicts are
  shown; the edge may sit in thinly traded stocks, so large and small are shown apart; a split between a share
  count's filing and the purchase can give the wrong size class (accepted; estimated under 1% of purchases).
- **A killed collection stays `RUNNING`** in `collections`: SIGKILL, an oom-kill or a power cut leaves no time to
  record it. The Log tab calls it dead after 15 silent minutes.
- **No copy of `disclosures.db` off the host**: what it first saw cannot be rebuilt ([Platform](../platform/README.md)).
