---
module: stops
owner: "Owner"
status: Living
updated_at: "2026-12-13"
---

# Стопи — quality

## Tests

| File | Covers |
|---|---|
| `tests/test_main.py` | the whole cycle against a fake broker: `FAILED`, `PARTIAL`, the Log tab alone, the seventh minute, kept readings, watches and the fund's quote failing nothing |
| `tests/test_store.py` | runs; the gate (20%, a confirmed move, a glitch); the one-way peak; closing and reopening; a reading applied whole |
| `tests/test_store_iter6.py` | the price's own time, percents in force, changes, refusals told once, events, tabs |
| `tests/test_store_iter7.py` | an empty reading kept, confirmed or followed by a listing (ADR 0023) |
| `tests/test_trailing.py` | the percent from `Mine`, the stop, `Dist%`, Flag; 500 random price paths never lower a stop at an unchanged percent |
| `tests/test_repair.py` | every refusal and exit code; the peak unchanged except after a confirmed repair |
| `tests/test_reentry_rules.py`, `test_reentry_plan.py` | the watch's rules and one cycle's plan; N2 over 20,000 random levels and profits |
| `tests/test_sold_cycle.py`, `test_sold_store.py` | pricing watches within the budget, the exchange, the Log lines; the watches' store |
| `tests/test_market_reading.py`, `test_market_holdings.py` | the rule on every printed pair from −20.0% to +5.0%; the line's length; which holdings are left out |
| `tests/test_schema_iter6.py`, `test_schema_post_sale.py` | this module's tables as created by migrations |

```bash
make test          # every test, coverage at least 90% of src/
make lint          # ruff check, mypy in strict mode
.venv/bin/pytest tests/test_trailing.py tests/test_store.py tests/test_main.py
```

The broker and the spreadsheet are fakes, and every store is a temporary SQLite file.

## Limits that hold

- **The cycle:** 8 a weekday (`CYCLE_TIMES_ET`; `tests/test_config.py` holds it to the timer). 95% of
  cycles finish within 2 minutes, writing included, and none runs past 10. No tab is begun after the
  seventh minute. At least 95% of cycles on a session succeed.
- **The gate:** a price more than 20% from the last accepted one needs the next reading to confirm it.
- **Watches:** at most 20 at once, priced within 60 s a cycle, one history each per New York day. Five
  watches add at most 10 s to a cycle. A signal is sent within 2 minutes of the end of the cycle that
  read the price, once per new low. From a 4% profit, a re-buy at the level never loses more than the
  profit per share.
- **The market reading** adds at most 3 s to a cycle (a previous close waits at most 1 s). Its line is
  at most 95 characters. It matches the rule on the printed numbers, and its failure delays no message
  and fails no cycle.

## Check by hand

- **After a deploy that changes the cycle:** the first cycles' `ExecMainStatus` and the Log tab
  (runbook.md). Recompute one holding by hand: stop = peak × (1 − Trail %).
- **After a change that adds a broker read:** run durations from `runs` for a week before and a week
  after.
- **After a change to the gate, `apply_reading` or the percent:** every held stock's peak and stop
  compared before and after the first cycle. Only a repair or a changed percent may lower a stop.

## Open risks

- **A bad price reported twice running** passes the gate, and the peak keeps it. This is the owner's
  choice; the fix is the repair.
- **A split, or a sale and re-buy between two readings,** keeps the old peak, which shows a false
  `STOP TRIGGERED`. A deeply negative `Dist%` is the sign of a split. Fix with the repair
  (runbook.md).
- **Hourly sampling** misses highs between cycles, so the peak lags the true high. Accepted.
- **Dividends are not applied** until ADR 0028 is built, so a stop stays high by the dividends paid
  since its peak. Peaks set before that deploy are not corrected afterwards.
- **A `SIGKILL`** leaves the run `RUNNING` (`docs/runbook.md`, *Known, not fixed*).
- **Watches:** the limit holds per share and near the level, and only if the stop fills. A stock the
  SEC's map does not list is watched on hourly quotes only, with no session lows and no split check.
- **The market reading** is left out when the previous close comes more than 1 s after the price.
