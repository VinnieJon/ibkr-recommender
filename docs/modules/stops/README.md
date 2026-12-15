---
module: stops
title: "Стопи"
summary: "Годинний цикл: пік і стоп позицій, статуси, ремонт піку, стеження після продажу, рядок «ринок чи акція»."
owner: "Owner"
status: Living
updated_at: "2026-12-13"
---

# Стопи

The hourly cycle and the rules it applies to the user's holdings. Eight times a weekday the cycle reads
the account, keeps each holding's peak and trailing percent, and derives the recommended stop, `Dist%`
and Flag that the dashboard shows and the chat reports. After a full sale it watches the stock and
suggests a re-entry level and a stop. The one reader is the user, who trades by hand. The terms (HWM,
Flag, watch after sale, re-entry level, market reading and others) are defined in
[CONTEXT.md](../../../CONTEXT.md).

## What it does

- **The cycle** (`main.py`): one process per start of the timer, and one row in `runs`. It orchestrates
  every step of the cycle, including the steps other modules own ([architecture.md](architecture.md)).
- **The peak.** Every price passes a gate before it can raise the peak. A reading that omits a symbol
  closes its peak. One empty reading is kept until the next reading confirms it (ADR 0023).
- **The percent and the stop** (`trailing/`). The percent is the one in `Mine`'s Trail % (1-50), or
  `trailing.default_pct`. A change moves the stop at once and is recorded (ADR 0017). The stop is
  rounded to the cent, and the Flag is judged against the rounded stop.
- **The repair** (`repair.py`, `make repair-hwm`): the only way to lower a peak by hand (ADR 0007).
- **The watch after a sale** (`sold.py`, `reentry/`, `state/sold_store.py`). A watch begins from the
  broker's full sale (ADR 0027), or from `Sold at` typed on `Mine` when the broker shows no sale. It
  follows the low since the sale, signals once per low at the re-entry level, and suggests a trailing
  percent and its stop, never an order or a share count (ADR 0024). `no` in `Sold at` turns it off.
- **The market reading** (`market/`): for a `WATCH` or `STOP TRIGGERED` holding, today's move next to
  the S&P 500 fund's, read by the owner's rule (`market.fall_pct`, `market.times`). When a reading is
  left out, the Log tab says why, once a New York day.

## Decided, not built

- [ADR 0028](../../adr/0028-a-cash-dividend-lowers-the-peak.md): a cash dividend lowers the peak by
  its amount, once, on the day the stock trades without it, when the broker's dividend tick and the
  daily history agree within 0.01. Planned in `trailing/dividend.py`, inside `apply_reading`, with
  `state.db` version 10 (market-or-stock t05, t06).
- [ADR 0029](../../adr/0029-read-the-next-dividends-as-a-sixth-broker-method.md): `get_dividends()`,
  a sixth broker read, asked once a day at the session's last cycle.
- Until then the peak ignores dividends, so a stop is too high by the dividends paid since its peak.

## Boundaries

- The connector and its reads, and the day's fills turned into sales: [Брокер](../broker/README.md)
  (`ibkr/`, `broker_sales.py`). The cycle only calls them.
- Tab rows, Google, messages, the session's close and progress:
  [Таблиця й сповіщення](../dashboard/README.md) (`publish.py`, `dashboard/`, `sheets/`, `notify/`,
  `session_close.py`, `progress/`). This module supplies the numbers. It formats no cell or message.
- The `Rules` tab and `candidates.db`, read for the tabs: [Кандидати](../candidates/README.md).
  `disclosures.db`, read-only: [Інсайдерські сигнали](../signals/README.md).
- Settings, the store's code and migrations, backups, logging, and the units
  `deploy/systemd/trading-cycle.{service,timer}`: [Платформа](../platform/README.md).
- The module enforces CLAUDE.md hard constraint 4 through the gate and the SQL `MAX` in
  `StateStore._offer`. A stop falls only through the repair or a changed percent.

## Code

`src/trading_agent/`: `main.py`, `trailing/`, `repair.py`, `sold.py`, `reentry/`, `market/`; their SQL
in `state/store.py` and `state/sold_store.py`. [architecture.md](architecture.md): parts, the cycle,
tables; [contracts.md](contracts.md): what others rely on; [quality.md](quality.md): tests, limits;
runbook.md: the cycle on the host.

## Data and links

- Tables in `state.db`: `hwm`, `hwm_repairs`, `positions_history`, `trail_in_force`, `trail_changes`,
  `mine_refusals`, `sold_watches`, `sold_refusals`, and the run record `runs`, `run_tabs`,
  `cycle_events` ([architecture.md § Data](architecture.md#data)). Settings: `trailing:`, `sold:`,
  `market:` ([contracts.md](contracts.md#settings)).
- Reads Trail % and `Sold at` on `Mine` ([sheets-template.md](../../contracts/sheets-template.md) § Mine);
  a watch begins from the `sales` table `broker_sales` writes, its exchange from `disclosures.db`'s
  `issuers`. Log tab event names: [log-events.md](../../contracts/log-events.md).

## Decisions

- [0003](../../adr/0003-monotonic-high-water-mark.md): the peak only rises (narrowed by 0007, 0017, 0028)
- [0006](../../adr/0006-connect-per-cycle.md): one broker connection per cycle
- [0007](../../adr/0007-lower-the-peak-only-through-a-repair.md): only the repair lowers a peak
- [0008](../../adr/0008-no-broker-disable-switch.md): no cycle without the broker
- [0015](../../adr/0015-start-the-cycle-from-a-systemd-timer-in-new-york-time.md): a timer in New York time
- [0017](../../adr/0017-a-changed-trailing-percent-moves-the-stop-at-once.md): a new percent moves the stop
- [0023](../../adr/0023-confirm-an-empty-position-list-before-closing-peaks.md): an empty reading waits
- [0024](../../adr/0024-suggest-a-re-entry-after-a-sale.md): the watch after a sale, the re-entry level
- [0027](../../adr/0027-take-each-sale-from-the-brokers-record-of-fills.md): a watch begins from the broker's sale
- [0028](../../adr/0028-a-cash-dividend-lowers-the-peak.md): a dividend lowers the peak (not built)
- [0029](../../adr/0029-read-the-next-dividends-as-a-sixth-broker-method.md): a sixth read (not built)
