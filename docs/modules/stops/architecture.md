---
module: stops
owner: "Owner"
status: Living
updated_at: "2026-12-13"
---

# Стопи — architecture

## Parts

- `main.py`: the cycle, orchestration only.
- `trailing/`, pure: the percent in force (`percent.py`); the stop to the cent, 0.0001 below $1, with
  `Dist%` and Flag (`stop.py`); the gate's reasons (`gate.py`). The gate itself is in `StateStore`.
- `repair.py`: the repair command, over `StateStore.check_repair` and `repair_hwm`.
- `reentry/`, pure: the watch's rules, plan and models. `sold.py`: prices, decides and stores watches.
- `market/`: the rule (`reading.py`, pure), the holdings read or left out, the Log tab line (`log.py`).

## The cycle

```mermaid
sequenceDiagram
    participant T as timer
    participant M as main
    participant DB as state.db
    participant IB as ibkr
    participant R as trailing / reentry / market
    participant D as dashboard
    T->>M: Mon-Fri 09:45 … 15:45, 16:15 ET
    M->>DB: start_run(), then the open watches
    M->>IB: one connection: health_check, get_positions, get_fills, get_quote(previous_close) each
    M->>IB: each watch: a quote, a history once a New York day · the fund's quote · the close's prices
    alt the broker fails
        M->>DB: finish_run(FAILED)
        M->>D: the Log tab only — exit 1
    else read in full
        M->>DB: apply_reading — one transaction: gate, peaks, positions_history
        Note over M,D: fills → sales (broker_sales) · the session's close at its last cycle (dashboard)
        M->>D: read Mine: Trail %, Sold at
        M->>R: resolve the percents, plan the watches
        M->>DB: apply_percents, then SoldWatches.save — a transaction each
        Note over M,D: Rules recorded (candidates) · disclosures.db, candidates.db read-only
        M->>R: stop, Dist%, Flag per holding · market reading at WATCH / STOP TRIGGERED
        M->>D: write the tabs, none begun after the seventh minute
        M->>DB: finish_run(OK | PARTIAL, tabs)
    end
    M->>D: notifications queued and sent, the run reported
```

- **Outcomes.** Until `apply_reading` commits, a failure records `FAILED` and stores nothing else. After
  it, a failure records `PARTIAL` with each tab not written and why. A failure before the run row
  (settings, logging, migrations) records nothing. Exit codes: [contracts.md](contracts.md#commands).
- **Steps that fail nothing** and change no peak, stop or percent: the fills, the fund's quote, the
  close's prices, the watches, the market reading and the notifications. The notifications run
  whatever the outcome, except after a stop by a signal.

## The peak

- **The gate** (`StateStore._offer`), in order: closed position or price not positive, refused; first
  price, taken; within 20% of the last accepted price, taken; within 20% of the previous reading's
  price, taken with the higher of the two (`confirmed`); else `implausible_move`. The peak is
  `MAX(stored, price)` in SQL. A refusal writes nothing.
- **Held or not.** A reading that omits a symbol closes its peak and deletes its percent; a closed
  peak held again is discarded. An empty reading closes nothing unless the previous run that read the
  broker listed none too (ADR 0023).
- **The stop** is derived every cycle. Only a changed percent stores it, before and after.
- **The repair** sets one open peak lower and marks it `REPAIRED`, lowers a higher last accepted price
  too, and writes `hwm_repairs`, in one transaction that checks the peak again (`peak_changed`).

## Data

`state.db` version 9; times in UTC. A row about a holding carries `account_id` and `symbol`.

| Table | A row | Key columns |
|---|---|---|
| `hwm` | one peak | `hwm_price`, `hwm_origin`, `last_accepted_price`, `position_closed_at` (NULL while held) |
| `hwm_repairs` | one repair | `old_price`, `new_price` (CHECK below old), `repaired_by`, `repaired_at` |
| `positions_history` | a holding read | `quantity`, `avg_cost`, `last_price`, `instrument_id`, `rec_stop` |
| `trail_in_force` | a held position's percent | `pct` (0.5-50), `source` (`DEFAULT`/`MINE`), `since` |
| `trail_changes` | a percent changed | `run_id`, `old_pct`, `new_pct`, both sources, `old_stop`, `new_stop` |
| `mine_refusals` | a refused Trail % still typed | `value` ("reason: value"), `since` |
| `sold_watches` | one sale watched | `sold_on` (keyed), `sale_price`, `avg_cost`, `split_ratio`, lows, `ended_why` |
| `sold_refusals` | a `Sold at` refused or waiting | `value`, `since` |
| `runs` | one cycle | `started_at`, `finished_at`, `status`, `error_message`, `positions_read` |
| `run_tabs` | a tab in a run that published | `run_id`, `tab`, `outcome` (`WRITTEN`, `NOT_WRITTEN`), `reason` |
| `cycle_events` | a Log tab line beyond the run | `run_id`, `at`, `event`, `level`, `symbol`, `detail` |

Run statuses: `RUNNING`, `OK`, `PARTIAL`, `FAILED`. A watch is open while `ended_at` is NULL; `ended_why`
is `CLEARED`, `HELD_AGAIN` or `SWITCHED_OFF`. Never written: `runs.components_json`, `recommendations`,
`positions_history.unrealized_pnl`, `raw_json`, and `rec_stop` ([dashboard's risk](../dashboard/quality.md)).
