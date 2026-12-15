---
module: dashboard
owner: "Owner"
status: Living
updated_at: "2026-12-13"
---

# Таблиця й сповіщення — quality

## Tests

| Files | What they hold |
|---|---|
| `test_dashboard.py` | `layout.py` against the template contract, header rows and limits; the freshness line; Positions; the Log tab, its event names against the catalogue |
| `test_dashboard_calendar.py`, `_candidates.py`, `_lines.py`, `_scorecard.py`; `test_sold_tab.py`, `test_progress_tab.py` | one tab, or the lines above a table, each |
| `test_sheets.py`, `test_sheets_candidates.py` | the client over `gspread` on Google's answers recorded from the development spreadsheet (`tests/fixtures/sheets/`); `gspread` imported nowhere else |
| `test_publish.py`, `test_publish_kept.py` | what the tabs read, on real stores; the kept holdings of an empty reading |
| `test_notify_changes.py`, `_changes_events.py`, `_watches.py`, `_messages.py` | what is told, once, and how it reads |
| `test_notify_cycle.py`, `_runs.py`, `_send.py`, `_unblock.py` | each run's step; send and report on recorded answers and a fake clock; one Telegram method only |
| `test_notify_schedule.py`, `test_notify_holidays.py` | next starts and the promise; NYSE holidays by rule |
| `test_notification_store.py`, `test_notifications_schema.py` | the outbox's rules; its schema statement for statement against its data model |
| `test_progress_{sales,verdicts,points,returns,sessions,store}.py`, `test_statement.py` | the pure rules, the store, the statement parsed and imported |
| `test_session_close.py`, `test_session_close_t15.py`, `test_schema_portfolio_progress.py` | the close: verdicts, SPY, points filled, gaps; `state.db` version 9 |
| `test_store_rules.py` | `rules_in_force` and `rules_events` |

Elsewhere: `test_config.py` holds `CYCLE_TIMES_ET` to `trading-cycle.timer`; `test_main.py` runs whole cycles.
Nothing reaches Google, Telegram or the watcher: every answer is recorded or built.

```bash
make test && make lint      # the whole suite (coverage ≥ 90% on src/), ruff, mypy strict
.venv/bin/pytest --no-cov tests/test_dashboard*.py tests/test_sheets*.py tests/test_notify_*.py \
  tests/test_notification*.py tests/test_progress_*.py tests/test_session_close*.py tests/test_publish*.py
```

`--no-cov` for a subset: `pytest`'s defaults fail any run below 90% coverage of the whole package.

## Limits that hold

| What | Limit |
|---|---|
| Google | 3 reads and 1 write a tab — at most 11 requests a cycle, against Google's 60 a minute; 20 s each, 2 retries after 2 and 8 s |
| A cycle | 95% finish within 2 minutes, writing included; no tab begun after minute 7; the unit stops it at 10 |
| Tab rows | Positions, Calendar, Candidates 100; Sold 50; Scorecard, Findings 200; Log 500; Progress 1,000 |
| A message | ≤ 4,096 UTF-16 units, ≤ 60 symbols named a list; sent within 2 minutes of its cycle's end |
| Sending | 1 a second, 2 s a request, ≤ 15 s of a run with 6 s kept for the report; no retries — the next run is the retry |
| Volume | a quiet day sends 1 message, the summary; at most 10 reports a weekday |
| Watcher | alarms within 75 minutes of a missed cycle report; daily runs: their next start + 2 h + 15 min |
| Session close | 90 s for its histories; the Progress tab within 5 minutes of the last cycle's end |
| Progress total | within 1 $ of the broker's statement for that day; realized profit the broker's figures, to the cent |

## What to check by hand

- **A tab's header changed:** raise its version in `layout.py` and in the template contract; the
  owner edits that header row on his copy, or the tab is passed over with "layout changed".
- **After a deploy:** every tab's freshness line, the first cycle's Log tab, a message on the phone.
- **Monthly:** the Progress total against the broker's statement.
- **The watcher:** the drill — the cycle's timer stopped for an hour on a weekday, the alarm timed.
- **The guide tab `Інструкція`** is updated by hand when a tab, a column or a message changes.

## Open risks

- **No stop on a sale.** `positions_history.rec_stop` is never written: `ProgressStore.record_published_stops`
  has no caller in `src/`. Every broker sale reads "stop not known" on Progress, and none counts as a stop sale.
- **A message refused for good** holds every later one, and no run reports, until
  `make unblock-message`; the watcher's alarm is what says so.
- **At least once:** a crash between the chat's confirmation and its record repeats a message.
- **Daily runs:** one failed delivery of the collection or the selection raises the watcher's alarm,
  since their next run is a day away (accepted by the owner).
- **The watcher** is one replaceable part (`watcher.py`, two settings). A leaked API key silences it;
  its account goes after a year without a log-in. A leaked bot token writes as the bot: revoke it.
- **`gspread`** is used through one pass-through call, so replacing it touches `sheets/api.py` alone.
- **No rollback for the tabs:** each is rewritten whole every cycle; `Mine` has the spreadsheet's history.
- **The statement's format** may change: the parser refuses what it does not know, with the line.
