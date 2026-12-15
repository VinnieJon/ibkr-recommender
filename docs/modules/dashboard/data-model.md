---
module: dashboard
owner: "Owner"
status: Living
updated_at: "2026-12-13"
---

# Таблиця й сповіщення — data

The tables as `src/trading_agent/state/schema.py` builds them now; the SQL is the stores' (`state/`,
[Платформа](../platform/README.md)), migrations forward only.

## `notifications.db` — version 4

`data/notifications.db`, beside `state.db`, a chain of versions of its own
([ADR 0022](../../adr/0022-keep-notifications-in-their-own-sqlite-file.md)). The cycle, the collection
and the selection open it at their last step; the Log tab reads it read-only; `make unblock-message`
sets one message aside. While notifications are off nothing creates or opens it.

| Table | A row | Key columns |
|---|---|---|
| `messages` | one notification, kept after delivery; `id` is the send order | `process`, `kind`, `happened_at`, `text`, `carries`, `once_key`, `delivered_at`, `attempts`, `last_error`, `set_aside_at`, `set_aside_why` |
| `flags_delivered` | per account and symbol: the Flag last told | `flag`, `message_id`, `watch_told_on` |
| `processes` | per process — cycle, collection, selection: its standing | `failing_since`, `failed_runs`, `failing_kinds`, `check_uuid`, `reported_at`, `deadline` |

`text` is plain, 1 to 4,096 characters (the chat's own count, UTF-16 units, is checked in code);
`carries` is JSON, symbol → Flag, on `FLAG`, `HOLDINGS` and `DAY_SUMMARY` only; `once_key` is unique.
Index `messages_waiting`: what waits, oldest first — the only rows a send reads.

**Rules the store keeps:**

- **Delivered means confirmed.** `delivered_at` is set only on the chat's confirmation, in the
  transaction that applies its `carries` to `flags_delivered`. At least once: a crash between the two
  can repeat a message, never lose one.
- **What was told** is `flags_delivered` with the `carries` of the messages still waiting applied on
  top (`NotificationStore.told`). A Flag is judged against it, never against the last cycle.
- **Told once.** A message with a `once_key` is queued only if that key never was. The key holds its
  episode — a refusal's first time, an earnings date, a `trail_changes` row's time, a New York day for
  the day summary — so a new episode is told again.
- **Failing and back.** A process's first failed run sets `failing_since` and queues `RUN_FAILED`; a
  later one with a class not yet in `failing_kinds` is told too, any other only counted. The first
  good run queues `RUN_BACK` and clears the three.
- `reported_at` and `deadline` change only when the watcher accepts a report; `check_uuid` is looked
  up by the check's slug once and kept.
- **Set aside** (`make unblock-message`): only a message not delivered; it keeps its `once_key`, is
  never sent, and its `carries` are never applied, so a Flag change it held is told afresh.
- SQLite's default journal and a 30-second busy wait, as the other three files; every `*_at` is the
  same ISO 8601 UTC text.

## `state.db` — version 9, what this module writes

| Table | A row | Key columns |
|---|---|---|
| `session_points` | one session's close, by account and New York date | `realized_total`, `held_profit`, `value_at_close`, `flows_in`, `flows_out`, `period_factor`, `benchmark_close`, `made_by`, `written_at` |
| `point_holdings` | one holding at that close | `quantity`, `avg_cost` (the broker's), `close_price` |
| `sales` | [Брокер](../broker/README.md)'s table; this module writes the verdict columns | `pending_close`, `pending_on`, `verdict_price`, `verdict`, `verdict_on`, `split_ratio`, a later `rebuy_price`/`on` |
| `rules_in_force` | the owner's rule in force, `MAX_PER_COMPANY` or `MAX_PER_INDUSTRY` | `pct` (1-100), `since_run` |
| `rules_events` | a rule changed, refused or not read, per run | `kind`, `old_pct`, `new_pct`, `value`, `reason` |

- **A point is written once**, by the session's last cycle (`made_by` `CYCLE`) or filled from the
  readings stored at that close (`FILLED`), and never rewritten. Only a missing `benchmark_close` is
  filled in later, from SPY's history up to 30 days back.
- `period_factor` = (`value_at_close` − `flows_in` + `flows_out`) / the previous point's
  `value_at_close`; NULL when not known — nothing held at the previous point, holdings changed with
  no fill to explain them, or changed with no point the session before. Both return lines on the tab
  leave such a period out, and one without an SPY close.
- `verdict` = (`net_price` − `verdict_price`) × `quantity`, every price on the sale's own basis: a
  split-restated close × `split_ratio`. A verdict once fixed never changes.
- A cleared cell on `Rules` deletes its `rules_in_force` row. Money is in dollars as the broker gives
  it, rounded only when shown.

Read, not written: `runs`, `run_tabs`, `cycle_events`, `trail_in_force`, `trail_changes`,
`mine_refusals`, `hwm`, `hwm_repairs`, `positions_history`, `sold_watches`, `fills`, `sales`
([Стопи](../stops/README.md), [Брокер](../broker/README.md)); `disclosures.db` and `candidates.db`
read-only.
