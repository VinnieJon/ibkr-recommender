---
module: broker
owner: "Owner"
status: Living
updated_at: "2026-12-13"
---

# Брокер — quality

## Tests

| File | What |
|---|---|
| `tests/test_ibkr_connector.py` | the five reads on a fake `IB` and on answers recorded from the paper gateway: connecting, positions passed over, the streamed quote and its waits, the previous close, the read budget, fills with reports and corrections, history refusals, failures and pace, a share class's spelling. `test_exactly_five_public_operations` fixes the surface; `test_the_connector_calls_nothing_that_touches_orders` fails on any call named like an order |
| `tests/test_ibkr_models.py` | the models' refusals; `test_no_broker_library_type_in_exported_annotations` |
| `tests/test_broker_sales.py` | `record_sales`: an unread record, unreadable stocks, a kept empty reading, a sale told once, a busy store |
| `tests/test_statement.py` | the import: refusals, another account, an overlap with the broker's record, a second run adding nothing, exit codes |
| partly | `test_progress_store.py` (the SQL of `fills` and `sales`), `test_progress_sales.py` (the sale rules), `test_schema_portfolio_progress.py`, `test_config.py` (account and port), `test_main.py` (the order of reads; the later reads failing nothing), `test_logging.py` (`ib_async` only at `DEBUG`), `test_event_vocabulary.py` |

Recorded answers: `tests/fixtures/broker/` (a paper session of 12 Oct 2026 and the 10-of-10 check against the broker's screen) and `tests/fixtures/broker_history/`. No test reaches a gateway.

```bash
.venv/bin/pytest tests/test_ibkr_connector.py tests/test_ibkr_models.py tests/test_broker_sales.py tests/test_statement.py
make test    # everything, coverage ≥ 90% on src/
make lint    # ruff, mypy strict
```

The units and `totp-watch.sh` have no tests: `systemd-analyze verify` before a unit is installed, the checks in runbook.md after.

## Limits that hold

| What | Limit | Held by |
|---|---|---|
| Operations able to act on the market | 0 | the surface test; ADR 0001 |
| Connecting, and the health probe | ≤ 30 s, then the run fails | `broker.connect_timeout_s` |
| Positions and every quote of a run | ≤ 60 s together | `broker.read_timeout_s` |
| One quote | ≤ 15 s, then ≤ 1 s for its time and previous close | `QUOTE_*` in `connector.py` |
| The day's fills | ≤ 7 s, then ≤ 3 s for reports; given back to the budget | `FILLS_*` |
| Daily history | one request at a time, ≥ 1 s apart, ≤ 60 s each | `HISTORY_PAUSE_S` |
| A quote asked by a name | never: by the broker's id only | `get_quote`'s signature |
| A sale's realized profit | the broker's figures summed, to the cent | `progress.sales` |
| A fill stored | once, however often read or imported | the two keys of `fills` |
| Cycles reading the portfolio without error | ≥ 95% over 30 days | not measured automatically |
| Gateway memory | `MemoryMax` 1.5G on the main host (ADR 0009), 2G on the gateway host | the units |
| Second-factor codes | ≤ 3 an hour, none with < 5 s left | `totp-watch.sh` |

Measured: connect, probe, positions and three quotes in 2.4-3.6 s (paper, 12 Oct 2026); seven streamed quotes, each under a second (live, 8 Dec 2026); after a reboot the gateway host logged in by itself in 30 s.

## What to check by hand

- **The connector changed.** Against a paper gateway started by hand on the Mac ([platform quality](../platform/quality.md)): `scripts/proofs/record_broker.py` to record anew, its `check` mode against the broker's own screen; `live_trial.py` through the tunnel for the live account.
- **Fills or sales changed.** The next real sale's `sale_recorded` against the broker's own record: quantity, net price, commission, realized.
- **A gateway, IBC or unit changed.** The healthy state in runbook.md; after new credentials, one start with `Restart=no` first.

## Risks still open

- **The record holds one day.** A sale after the session's last cycle, or on a day without cycles, is never seen, and the user types `Sold at` ([Стопи](../stops/README.md)). A fill the agent's user does not see looks the same: a holding gone with no sale.
- **Nothing watches the gateway itself.** A dead or stuck gateway shows as failed runs, which [Таблиця й сповіщення](../dashboard/README.md) messages.
- **The live login sits on the gateway host.** Whoever gets root there can trade the account, though not move money: the reason the host runs nothing else.
- **A full login needs the second factor.** A wrong key or clock stops the watcher after three codes, and the gateway waits for a human: Sundays 13:00 Kyiv, a reboot, a crash.
- **The gateways listen on all interfaces** (`*:4001`, `*:4002`). The firewalls and IBC's `AcceptIncomingConnectionAction=reject` keep them closed from outside.
- **Early-morning history time-outs** fail the collection's broker step ([runbook](../../runbook.md), *Known, not fixed*).
- **The rollback plan covers only the main host's paper gateway.** The way back from live is the runbook's *The switch*.
- **No dividend is read** until ADR 0029 is built.
