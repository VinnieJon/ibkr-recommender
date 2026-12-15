---
module: broker
title: "Брокер"
summary: "Читає живий рахунок IBKR через власного read-only користувача: позиції, ціни, історію, угоди дня; шлюз на окремому сервері; продажі з угод і виписки."
owner: "Owner"
status: Living
updated_at: "2026-12-13"
---

# Брокер

The agent's only way to the user's IBKR [account](../../../CONTEXT.md). It reads and does nothing else: holdings, delayed prices, daily history, the day's filled trades. It keeps the IB Gateway that answers, on a host of its own, and turns the day's fills, or once the broker's statement, into stored sales. Its callers are the cycle, the collection, the selection, and the owner running the import.

## What it does

- **Five reads** through `IbkrConnector`: `health_check()`, `get_positions()`, `get_quote(instrument_id, previous_close=False)`, `get_daily_history(symbol, primary_exchange, since)`, `get_fills()`. They return frozen pydantic models; no `ib_async` type leaves `ibkr/`.
- **The live account through its own user** (ADR 0026): an IBKR user that can neither move money nor change the account, IBC's `ReadOnlyApi=yes`, reached through an SSH tunnel on `127.0.0.1:4001`. The paper gateway (4002) is for development and the way back.
- **Sales from the broker's record** (ADR 0027): each cycle `broker_sales.record_sales` stores the day's fills and decides the day's sales again from all of them.
- **The statement import**, `make import-statement FILE=…`: the days before the record was read, stored once.

## Boundaries

- No order, ever: [CLAUDE.md](../../../CLAUDE.md) hard constraints 1 and 2. This module holds rule 1 by a closed surface and two tests that fix it ([quality.md](quality.md)).
- It reports what the broker said and judges no price. The order of the cycle's reads, the price gates, peaks, stops, the empty reading kept (ADR 0023), the post-sale watch and the market reading are [Стопи](../stops/README.md).
- The rules of a sale and the statement's parser are pure functions in `progress/` of [Таблиця й сповіщення](../dashboard/README.md); this module calls them and stores the result. That module fixes each sale's verdict.
- Daily history is asked by [Інсайдерські сигнали](../signals/README.md), [Кандидати](../candidates/README.md), [Стопи](../stops/README.md) (a watched stock) and the session's close.
- The `IBKR_*` checks in `config.py`, the SQL in `state/progress_store.py`, migrations, `rekey-account`, the hosts' access and firewall, and the timers are [Платформа](../platform/README.md).
- No dividend read yet: [ADR 0029](../../adr/0029-read-the-next-dividends-as-a-sixth-broker-method.md), accepted, adds `get_dividends()` with market-or-stock t05.

## Code

- `src/trading_agent/ibkr/` — `connector.py` (`IbkrConnector`, exceptions), `models.py` (models, `broker_exchange`), `__init__.py`.
- `src/trading_agent/broker_sales.py` — the cycle's step: fills stored, sales decided, told on the Log tab.
- `src/trading_agent/statement.py` — the import command.
- `deploy/gateway-host/` — units `trading-{xvfb,ibgateway,totp}`, `totp-watch.sh`, IBC's live `config.ini.template`, `totp_key_from_qr.py` (Mac only).
- Main host: `deploy/systemd/trading-{xvfb,ibgateway}.service` and `deploy/ibc/config.ini.template` (paper), `deploy/systemd/trading-gw-tunnel.service`.

How it is built: [architecture.md](architecture.md). What it gives and takes: [contracts.md](contracts.md). Tests, limits, risks: [quality.md](quality.md). The gateway on the hosts: runbook.md.

## Data

`state.db`: `fills` and `sales` ([architecture.md § Data](architecture.md#data)). The connector keeps nothing between runs. The gateway's settings, session and logs are on the hosts (runbook.md); its secrets never in git ([ADR 0005](../../adr/0005-split-settings-yaml-from-secrets-env.md)).

## Links

- [Стопи](../stops/README.md) calls the cycle's reads (`main._read_broker`), prices watched stocks, and begins a watch from a full sale stored here.
- [Таблиця й сповіщення](../dashboard/README.md) shows sales on `Sold`, `Progress` and the Log tab, tells them, and writes their verdicts.
- [Кандидати](../candidates/README.md) and the watch name an exchange as the broker spells it with `broker_exchange`.
- Log events: [log-events.md](../../contracts/log-events.md). History: features/iter3-ibkr-connector/.

## Decisions

- [0001](../../adr/0001-recommend-without-executing.md) — recommend without executing: reads only
- [0006](../../adr/0006-connect-per-cycle.md) — one connection per cycle, closed after
- [0008](../../adr/0008-no-broker-disable-switch.md) — no switch that runs the agent without the broker
- [0009](../../adr/0009-share-the-existing-host-with-resource-limits.md) — the paper gateway's memory cap
- [0010](../../adr/0010-use-delayed-market-data.md) — delayed market data, about 15 minutes
- [0012](../../adr/0012-read-daily-price-history-as-a-fourth-broker-method.md) — daily history, the fourth read
- [0026](../../adr/0026-read-the-live-account-through-its-own-user.md) — the live account, its own user and host
- [0027](../../adr/0027-take-each-sale-from-the-brokers-record-of-fills.md) — sales from the record of fills
- [0029](../../adr/0029-read-the-next-dividends-as-a-sixth-broker-method.md) — a sixth read: accepted, not built
