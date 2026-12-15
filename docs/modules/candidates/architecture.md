---
module: candidates
owner: "Owner"
status: Living
updated_at: "2026-12-13"
---

# Кандидати — how it is built

Tables, keys and the rules the store keeps: [data-model.md](data-model.md).

## Parts

| Part, in `candidates/` unless a path is given | Its job |
|---|---|
| `selection.py` | What is due, the stages, the watch, store calls, exit codes, messages. No rule, no SQL |
| `universe.py` | Common stock on the three exchanges, a ticker per CIK; 10-K filers; 6 fiscal years; no SIC 49, 60–67 |
| `figures.py` | XBRL facts to typed figures, each with its filing; tags in a fixed order per period; *unknown* |
| `checks.py` | Stage 1, T1–T7, and the warning signs: 8-K items 4.01 and 4.02, NT forms, dilution |
| `going_concern.py` | The one sign read from prose, in the latest 10-K of a company that passed every other check |
| `rank.py` | Stage 2: one price source a company, the broker first; the floors, the medians, the order |
| `dividends.py`, `growth.py`, `report.py` | Dividend and marks, growth and label, the report conclusion, news |
| `portfolio.py`, `rules.py`, `sic.py`, `schedule.py` | For the cycle: room, `Rules` cells, industries, next due |
| `earnings/calendar.py`, `history.py` | `EARNINGS_CALENDAR`; one ticker's `EARNINGS`. Typed rows or a refusal |

## The daily run

```mermaid
sequenceDiagram
  participant T as trading-select.timer
  participant S as selection
  participant D as candidates.db
  participant E as SEC
  participant P as broker, then Tiingo
  participant AV as Alpha Vantage
  T->>S: 10:00 Kyiv, every day
  S->>D: migrate; this month's attempts; data/tmp emptied
  alt the month's selection is due
    S->>D: a RUNNING row with the thresholds in force
    S->>E: ticker map; companyfacts.zip and submissions.zip streamed to data/tmp
    S->>S: company by company: universe, figures, stage 1
    S->>E: the latest 10-K of each that passed (going concern)
    S->>P: daily history of the healthy ones (stage 2)
    S->>S: floors, medians, order, first 20; dividend, growth, latest quarter
    S->>AV: EARNINGS, for a quarter whose results are not kept
    S->>D: OK: funnel, failures, companies, candidates, conclusions in one transaction
  else otherwise, the watch
    loop each candidate of the latest OK selection
      S->>E: its submissions; its facts when its report needs them
      S->>AV: EARNINGS, when its estimate is pending
      S->>D: a new warning sign; the conclusion and its REPORT line, one transaction
    end
  end
  S->>S: notify: this month's tries told, the run reported to its check
```

## The selection

- **Stage 1** reads one zip entry at a time and keeps only the figures of companies whose 10-K is
  still to read. A company whose figures the checks refuse is left out as `unchecked`.
- **Stage 2:** price and volume from one source, the broker's `TRADES` bars first. The free source
  steps in when the broker refuses a stock, its bars are short or over 7 days old, or it timed out
  (twice on a stock; given up after 3 in a row or 5 in a stage), for at most `max_free_symbols`.
  Reasonably priced: P/E or P/FCF strictly below its median among those above both floors.
- **Additions fail alone:** a dividend or growth to "unknown", a conclusion left for the watch.
- **A selection fails** on an SEC read that fails or is not in the expected shape, or with fewer
  than half the healthy companies priced. It keeps its funnel as far as it got and no candidate;
  the tab keeps the one before. Reasons and actions: runbook.md.

## The watch

- Warning signs filed since the day before the selection: the bulk files are rebuilt nightly.
- A conclusion is worked on while its latest report has none finished: a new report, one a failed
  day missed, an amendment, a figure or estimate pending. A pending fact is retried on
  `report_retry_days` (5) days its source answered without it, then reads "unknown" or "no
  estimate"; a refusal or the limit note counts no day.
- **A quarter:** a 10-Q's three months against the same quarter a year before, from that filing;
  the fourth is the 10-K's year less nine months, for both years. Lengths 5 or more days apart are
  marked. An estimate matches when its fiscal end is within 10 days of the filing's.
- **News:** filed after the selection began and at most `report_news_days` (7) before it is first
  stored. Only news reaches Findings and the day summary; a catch-up does not.

## Alpha Vantage

Only a ticker is sent; `fetch` adds and masks the key and keeps 2 s between requests. A refusal sent
as HTTP 200 is told from an answer. A Kyiv day's estimate requests, from midnight, are counted in
`estimate_requests`, retries included; a run stops at `max_estimate_requests` (22) or at the first
answer that is not one, so the collection's calendar at 04:30 keeps one of the 25. An estimate kept
for its ticker and quarter is not asked again. With `sources.earnings` off or no key, there is no
calendar and estimates stay pending.
