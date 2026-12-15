---
module: candidates
owner: "Owner"
status: Living
updated_at: "2026-12-13"
---

# Кандидати — contracts

No HTTP API. The module gives a database file the cycle reads, pure functions, a command, and the
Alpha Vantage readers; the tables are in [data-model.md](data-model.md).

## What it gives

| What | To whom | Checked by |
|---|---|---|
| `candidates.db` through `CandidateStore(path, read_only=True)`: `unreadable_reason`, `latest_selection` (the latest `OK` one with its candidates and findings), `latest_attempt`, `recent_attempts`, `previous_candidate_ciks`, `latest_companies`, `latest_conclusions`, `reports_told_since` | the cycle: `publish.py`, `notify/cycle.py` — [Таблиця й сповіщення](../dashboard/README.md) | `tests/test_candidate_store.py`, `test_candidate_conclusions.py` |
| `candidates.portfolio`: `Held`, `column`, `rules_line` — the room, never a size | `publish.py` | `test_candidates_portfolio.py` |
| `candidates.rules`: `RULES`, `RULE_LABELS`, `RuleCell`, `RulesRead`, `decide`, `to_record` | `publish.py`, `sheets/client.py`, `dashboard/log.py` | `test_candidates_rules.py` |
| `candidates.schedule`: `next_due`, `first_weekday`, `SELECTION_HOUR_KYIV` (held equal to the timer) | `dashboard/candidates.py`, `notify/` | `test_selection.py` |
| `candidates.sic.industry_of`; `candidates.report`: `revenue_change`, `margin_points`, `eps_surprise`, `long_quarter`, `margins`, `summary_words` | `dashboard/candidates.py`, `notify/cycle.py` | `test_candidates_report.py` |
| `earnings.models`: `EarningsDate`, `TimeOfDay` — a calendar row, without the HTTP client | `disclosure_store`, `dashboard/`, `notify/` | `test_earnings.py` |
| `earnings.calendar.read_calendar(fetcher)` → `Calendar`, or `CalendarUnreadable` | the collection's `earnings` step — [Інсайдерські сигнали](../signals/README.md) | `test_earnings.py` |
| `sec.share_class`: how the ticker map spells a class (`BRK-B`) | `ibkr/connector.py` — [Брокер](../broker/README.md) | `test_sec_share_class.py` |

## What it takes

- **SEC:** its own `sec.bulk_facts` and `sec.company_facts`, and from [Інсайдерські
  сигнали](../signals/README.md) `sec.tickers` (the ticker map) and `sec.filing.why`.
- **`fetch.Fetcher`** ([Платформа](../platform/README.md)): `download` to a file for the bulk files,
  `get` for the rest, `sent()` to count Alpha Vantage's requests. Its sources: `sec`, `earnings`,
  `prices`.
- **The broker** ([Брокер](../broker/README.md)): `IbkrConnector(settings, client="selection")`,
  `health_check` and `get_daily_history` with `split_close` and `split_volume`.
- **The free source:** `prices.FreePrices.traded`, counted against the month in `disclosures.db`.
- **`notify.ending.finish("selection", …)`** and `notify.changes`: the messages and the watcher's
  `trading-select` check.

## Settings

`config/settings.yaml.example`, `candidates:` — each refused by name outside its bounds:

- **The method**, stored with each selection: `min_revenue_usd`, `min_market_value_usd`,
  `min_traded_per_day_usd`, `traded_sessions`, `min_return_on_capital`, `tax_rate`,
  `max_margin_drop_points`, `max_net_debt_to_ebitda`, `min_fcf_positive_years`, `fcf_years`,
  `revenue_years`, `max_share_growth`, `rows`.
- **Schedule and limits:** `selection_weekday` (5, Saturday), `max_free_symbols` (100),
  `max_estimate_requests` (22), `report_retry_days` (5).
- **How a row reads:** `growing_min_cagr`, `dividend_jump_ratio`, `dividend_cut_ratio`,
  `eps_unchanged_within`, `revenue_unchanged_within`, `margin_unchanged_within_points`,
  `report_news_days`.

Also `paths.candidates_db`; in `.env`, `IBKR_SELECTION_CLIENT_ID` (unset: the collection's + 1,
refused if equal to the cycle's or the collection's) and `ALPHAVANTAGE_API_KEY`, shared with the
calendar. The tab ids `sheets.candidates_tab_id`, `findings_tab_id`, `rules_tab_id` are the
dashboard's.

## Commands

| Command | What | Exit |
|---|---|---|
| `python -m trading_agent.selection` — the unit's | the month's selection when due, else the watch | 0 made, watch or nothing due; 1 failed; 3 crash; 143 stopped; 2 bad argument |
| `make select [NOW=1]` | the same, for the development machine; `NOW=1` forms the selection whatever the day | make's 2 for any failure |
| `python -m trading_agent.earnings.history TICKER` | asks Alpha Vantage once, logs whether quarters with estimates came, never the key | 0 with, 1 without, 2 usage, 3 broke |
| `make backup DB=candidates TAG=…`, `make migrate DB=candidates TAG=…` | a copy before a deploy; the schema brought forward at once, refused without the copy | — |

## Messages, events, the spreadsheet

- **Messages:** each try at the month's selection, told once by its row — made, with how many it
  shows and the tries that failed; failed, with why and when it is tried again — and a crash outside
  a selection. Their words are the dashboard's (`notify/messages.py`).
- **Log events** it emits: `selection_*`, `candidate_*`, `company_unchecked`, `conclusion_refused`,
  `earnings_history_*` — catalogued in [log-events.md](../../contracts/log-events.md), held to the
  code by its test.
- **Tabs:** the Candidates, Findings, Calendar and `Rules` sections of
  [sheets-template.md](../../contracts/sheets-template.md); the dashboard writes and reads them.
