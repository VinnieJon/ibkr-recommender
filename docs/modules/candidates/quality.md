---
module: candidates
owner: "Owner"
status: Living
updated_at: "2026-12-13"
---

# Кандидати — quality

## Tests

| File | What |
|---|---|
| `tests/test_selection.py` | the command on fakes: what is due, the stages, a source failing, the watch, conclusions, the day's request count, the messages; the units and the timer's hour |
| `test_candidates_universe.py`, `_figures.py`, `_checks.py`, `_rank.py` | stages 1 and 2 on real entries cut from the SEC's files of 2026-10-24, and on made figures |
| `test_candidates_going_concern.py` | real 10-Ks recorded from EDGAR, cut to the paragraphs that matter |
| `test_candidates_dividends.py`, `_growth.py`, `_report.py` | the additions' rules: a fourth quarter, a 53-week year, an amendment, a cut, no estimate |
| `test_candidates_portfolio.py`, `test_candidates_rules.py`, `test_store_rules.py` | the room, the `Rules` cells, the rules in `state.db` |
| `test_candidate_store.py`, `test_candidate_conclusions.py`, `test_candidates_schema.py` | `candidates.db`: the store's rules; the schema held to its contract |
| `test_earnings.py`, `test_earnings_history.py` | both Alpha Vantage readers on recorded answers, refusals sent as HTTP 200 among them |
| `test_sec_bulk_facts.py`, `test_sec_company_facts.py`, `test_sec_share_class.py` | the module's SEC readers |

Fixtures: `tests/fixtures/candidates/` (its README names each cut) and `tests/fixtures/alphavantage/`.
Elsewhere: the tab's rows, every figure with its filing, in `test_dashboard_candidates.py`
([Таблиця й сповіщення](../dashboard/README.md)); Alpha Vantage's pacing in `test_fetch.py`.

```bash
make test        # everything; coverage at least 90% of src/
make lint        # ruff and mypy strict
.venv/bin/pytest tests/test_selection.py tests/test_candidate*.py tests/test_earnings*.py \
  tests/test_sec_bulk_facts.py tests/test_sec_company_facts.py tests/test_sec_share_class.py tests/test_store_rules.py
```

The tests run on recorded answers and fakes; none needs the network, the gateway or a key.

## Limits that hold

- **A selection:** at most 2 hours, `MemoryMax=768M` and 512 MB of swap, about 3 GB in `data/tmp/`,
  each bulk file at most 4 GiB. On the development machine: 24.5 minutes and 377 MiB for 2,520 →
  255 → 233 → 137 → 20 (candidates t16). The host's peak and duration are not recorded here yet.
- **The additions' cost:** the selection at most 10 minutes longer, the watch 5, with 20 candidates.
- **Outside limits:** the SEC at 5 requests a second with the declared contact; the free source at
  most 100 symbols a selection, of the month's 500 shared with the collection; Alpha Vantage at most
  22 estimate requests a Kyiv day, 2 s apart, leaving the calendar's one of 25.
- **Timeliness:** a conclusion is stored by the first watch that finds its report readable, and is
  on the tab after the next cycle — 16:45 Kyiv on a weekday.
- **Isolation:** a dividend, growth or conclusion that fails fails neither the selection nor the
  watch's warning signs. A failed selection never fails a cycle; the tab keeps the one before.
- **Traceability:** every figure on the tab carries its filing and date, or for the two from Alpha
  Vantage the source's name and the day read.

## Check by hand

- **After a selection on the host:** the Candidates tab's second line (made, next due) and fourth
  (the funnel; `could not be checked 0 / N`); the journal's `selection_priced` reasons;
  `systemctl show trading-select -p MemoryPeak,MemorySwapPeak` against the cap.
- **After changing a check, a tag or a threshold:** `make select NOW=1` on the development machine
  against the development spreadsheet; compare the funnel with the last one.
- **After a change to the estimates or `fetch`:** the next `selection_watch` line's `reports` —
  requests sent and left of 22, and no `source_stopped` on a limit note.
- **A figure the owner reports wrong:** open its filing link; fix the tag mapping in `figures.py`.
- **Alpha Vantage looks changed:** `python -m trading_agent.earnings.history <ticker>` on the host.

## Risks still open

- **Unknown debt.** A company whose debt the filings do not give fails T4 as *unknown*: 244 on the
  files of 2026-10-24, 40 of them passing every other check.
- **A tag mis-mapped** gives a precise-looking wrong figure. The filing link is the check.
- **The SEC changes a file's shape.** The selection fails whole and retries daily; seven such days,
  or a gateway down all seven, leave the month without a selection.
- **Read as advice.** "N of 3 improved · not a recommendation", the tab's opening line (ADR 0020).
- **Alpha Vantage** moves `EARNINGS` to a paid plan or changes its terms: EPS reads "no estimate"
  or "estimate pending"; the other two facts and the rest of the row stand. A fiscal end that does
  not match within 10 days is "no estimate", never another quarter's.
- **The trading floor errs lax** by about 1.2–1.8× for a company the free source prices: the broker
  counts regular hours only.
- **Going concern is read by regular expressions;** a phrasing they do not cover passes.
- **A selection killed by memory** stays `RUNNING`; the Log tab calls it unfinished after 3 hours.
- **A `Rules` value refused, then one accepted that changes nothing, then the first again** is not
  logged the second time; the rule in force is right throughout.
- **News not yet seen on the host:** the first report named in a day summary (candidates-additions
  t13) is still the owner's check.
