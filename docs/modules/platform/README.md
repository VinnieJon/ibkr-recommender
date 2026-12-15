---
module: platform
title: "Платформа"
summary: "Налаштування, логи, зупинка, сховища SQLite і міграції, HTTP-клієнт, systemd, два VPS, бекапи й скрипти-перевірки."
owner: "Owner"
status: Living
updated_at: "2026-12-13"
---

# Платформа

The ground every other module stands on. It loads and validates the settings, sets up the logs, turns a
stop by systemd into a recorded failure, keeps the four SQLite files and their migrations, holds the only
HTTP client, and puts the agent on its hosts: three systemd timers, the deploy, the copies taken before
it. Its users are the other modules' code and the owner, who runs its commands on the host by hand.

## Boundaries

- **Tables.** `state/` holds every store's code, and raw SQL lives only there (`CLAUDE.md`). What a table
  means is described in the home of the module whose code writes it — see [Data](#data).
- **The gateway** — IB Gateway, IBC, the virtual display, the second-factor watcher, the SSH tunnel,
  `deploy/gateway-host/`, `deploy/ibc/` and their units — is [Брокер](../broker/README.md).
  Platform keeps the two hosts themselves: access, users, firewall, layout (runbook.md).
- **What a run does.** The cycle is [Стопи](../stops/README.md), the collection
  [Інсайдерські сигнали](../signals/README.md), the selection [Кандидати](../candidates/README.md).
  Platform owns only their units, timers and the start-up every process shares.
- **What is sent.** Messages and the watcher's checks are [Таблиця й сповіщення](../dashboard/README.md);
  `fetch` only carries those two writes, to the hosts ADR 0021 allows.
- **Meaning of settings.** `config.py` validates every section's shape and ranges; what a value does
  belongs to the module that reads it ([contracts.md](contracts.md) lists who owns which section).

## Code

- `src/trading_agent/config.py` — `Settings`, `build_settings`, `load_settings`; the schedule constants
  the timers must match (`CYCLE_TIMES_ET`, `COLLECTION_TIME`).
- `logging_setup.py` — structlog, JSON to `<logs_dir>/<process>.log` and text to the console; masking.
- `shutdown.py` — `stop_on_sigterm()`.
- `state/` — `schema.py`, `migrations.py`, `handle.py`, `backup.py`, `rekey.py`, and the stores
  `store.py`, `sold_store.py`, `disclosure_store.py`, `candidate_store.py`, `notification_store.py`,
  `progress_store.py`.
- `fetch/` — `client.py` (`Fetcher`), `models.py`, `replay.py`. The only importer of `httpx`.
- `backup.py`, `rekey.py` — the commands `make backup|restore|migrate` and `make rekey-account`.
- `deploy/systemd/trading-{cycle,collect,select}.{service,timer}`, `deploy/README.md`.
- `scripts/proofs/` — throwaway proof scripts, run by hand, outside `make lint`; nothing imports them.
  One stays in use: `sheets_template.py build` lays out a spreadsheet's ten tabs and prints their ids.
- `config/settings.yaml.example`, `.env.example`, `Makefile`, `pyproject.toml`, `.github/workflows/ci.yml`.

How it is built — [architecture.md](architecture.md); what others rely on — [contracts.md](contracts.md);
rules, tests and risks — [quality.md](quality.md); the hosts — runbook.md.

## Data

Four SQLite files, each with its own chain of versions; the mechanism and the copies are in
[architecture.md § Data](architecture.md#data). Their tables are described where they are written:

| File | Setting | Tables described in |
|---|---|---|
| `state.db` | `paths.state_db` | [Стопи](../stops/README.md); `fills`, `sales` — [Брокер](../broker/README.md); session points, rules — [Таблиця й сповіщення](../dashboard/README.md) |
| `disclosures.db` | `paths.disclosures_db` | [Інсайдерські сигнали](../signals/README.md); `earnings_calendar` — [Кандидати](../candidates/README.md) |
| `candidates.db` | `paths.candidates_db` | [Кандидати](../candidates/README.md) |
| `notifications.db` | `paths.notifications_db` | [Таблиця й сповіщення](../dashboard/README.md) |

Outside the files: the logs under `paths.logs_dir`, and on the host `config/settings.yaml` and `.env`.

## Links

- Every module loads settings, logs and opens its file through this one; the network only through `fetch`.
- The event catalogue every module's log lines must match: [log-events.md](../../contracts/log-events.md).
- How it got here: features/iter2-vps-infra/ — the hosts and units.

## Decisions

- [ADR 0004](../../adr/0004-sqlite-with-hand-written-migrations.md) — SQLite, hand-written versioned migrations
- [ADR 0005](../../adr/0005-split-settings-yaml-from-secrets-env.md) — settings in YAML, secrets in `.env`
- [ADR 0009](../../adr/0009-share-the-existing-host-with-resource-limits.md) — the shared host, every unit capped
- [ADR 0011](../../adr/0011-run-daily-collection-from-a-systemd-timer.md) — the collection from a systemd timer
- [ADR 0013](../../adr/0013-keep-disclosures-in-their-own-sqlite-file.md) — disclosures in a file of their own
- [ADR 0015](../../adr/0015-start-the-cycle-from-a-systemd-timer-in-new-york-time.md) — the cycle's timer, New York time
- [ADR 0019](../../adr/0019-retire-congressional-trades.md) — retired settings keys dropped unread, the House's hosts refused
- [ADR 0021](../../adr/0021-write-outbound-only-through-fetch-to-one-chat-and-one-watcher.md) — writes only through `fetch`
- [ADR 0022](../../adr/0022-keep-notifications-in-their-own-sqlite-file.md) — notifications in a file of their own
- [ADR 0026](../../adr/0026-read-the-live-account-through-its-own-user.md) — the second host; the re-key command
