---
module: platform
owner: "Owner"
status: Living
updated_at: "2026-12-13"
---

# Платформа — how it is built

Scheduled batch jobs, not a service: each run is a process that starts, works and exits, and nothing
listens for a connection. State is local SQLite, settings one validated object, the network one client.

## Parts

- **`config`.** `build_settings(yaml_path, env_file)` merges `config/settings.yaml` and `.env` into one
  `Settings`; `load_settings()` caches it. An unknown section is refused, and an unknown key in every section
  but `trailing`, `sec`, `broker` and `paths`; a refused value is never echoed. `capitol_trades` is refused
  by name, `seed_positions` and `cycle` ignored, ADR 0019's keys dropped unread and logged. Refused too:
  the example's contact address and account id, a live id (`U…`) on 4002 or a paper id (`DU…`) on 4001,
  client ids below 1 or equal, two database paths naming one file. Relative paths resolve against the
  project root; `candidates_db`, `notifications_db` default to `state_db`'s folder. Keys are masked once loaded.
- **`logging_setup`.** One JSON file per process, `<logs_dir>/<process>.log`, rotated at 10 MB with 5 kept,
  and a text rendering on the console. Every rendered line passes `redact`: an `apikey=` value, a bot token
  after `/bot`, a watcher check id, and every registered secret of 8 characters or more become `***`.
  `httpx` and `ib_async` log below `WARNING` only at `DEBUG`. Commands run by hand log at least `INFO`.
- **`shutdown`.** `stop_on_sigterm()` turns SIGTERM into `SystemExit(143)`, so a stop or a unit's time
  limit reaches the command's own handler, which records how the run ended.
- **`state`.** `connect()` turns foreign keys on and waits 30 s for another process's lock; `read_only`
  opens `mode=ro`: SQLite refuses every write, and a missing file is an error. `Handle` is the stores' base:
  `read_transaction()` is one snapshot ending in a rollback; `write_transaction()` takes `BEGIN IMMEDIATE`
  and commits whole or rolls back. Every `*_at` column is ISO 8601 UTC to the microsecond (`utc_text`).
- **`fetch`.** `Fetcher(settings)`, one per run. HTTPS only; a host no source owns is refused before
  sending, and so is a redirect out of its source. Each request is paced, declared (`trading-agent/<ver>`,
  the SEC also gets the contact address) and given its key here, never by the caller. A read is tried up
  to 5 times, 2, 8, 32 and 128 s apart, on a network error, a timeout or 500/502/503/504; timeout 30 s,
  connect 10 s, 5 redirects. A refusal for rate (429, or the SEC's 403 rate page) closes that source for
  the fetcher. A pace that would wait more than 60 s raises `LimitReached`. Writes go only to the chat and
  the watcher, each tried once and cut off at the run's budget (`notify.budget_seconds`). A source switched
  off, or without its key, is refused with the reason (`NotAllowed`).

| Source | Hosts | Pace | Key |
|---|---|---|---|
| `sec` | `sec.gov` | `sec.max_requests_per_s` (5; at most 10) | — (contact in User-Agent) |
| `prices` | `tiingo.com` | `prices.plan`: starter 50/h, 1,000/day | `TIINGO_API_KEY`, header |
| `earnings` | `alphavantage.co` | 1 per 2 s, 25/day | `ALPHAVANTAGE_API_KEY`, query `apikey` |
| `telegram` (write) | `api.telegram.org` | 1/s | `TELEGRAM_BOT_TOKEN`, path |
| `watcher` (write) | `hc-ping.com` | 5/min | `HEALTHCHECKS_PING_KEY`, path |
| `watcher_api` (write) | `healthchecks.io` | 100/min | `HEALTHCHECKS_API_KEY`, header `X-Api-Key` |

## A process's start

```mermaid
sequenceDiagram
    autonumber
    participant T as systemd timer
    participant P as process
    participant C as config
    participant L as logging_setup
    participant S as state
    participant F as fetch
    T->>P: start the oneshot unit as tagent
    P->>P: stop_on_sigterm()
    P->>C: load_settings() — YAML + .env, validated
    P->>L: setup_logging(logs_dir, level, process)
    P->>S: apply_*_migrations(its file) — pending versions only
    P->>F: Fetcher(settings), when it needs the network
    P->>S: Handle.write_transaction() — its rows
    P-->>T: exit 0, a code of its own, 3 after "fatal", 143 on SIGTERM
```

A command run by hand starts the same way, without the timer and step 2. A failure before the run's row
exists — settings, logging, migration — records nothing: `fatal`, on the console only if logging was not
set up yet, and a non-zero exit. A `SIGKILL` leaves the row `RUNNING`.

## Data

| File | Marker | Version | Migrated by | Also written by | Only read by |
|---|---|---|---|---|---|
| `state.db` | `hwm` | 9 | the cycle, `repair-hwm` | `import-statement`, `rekey-account` | — |
| `disclosures.db` | `collections` | 3 | the collection, `set-line` | the selection | the cycle, `scorecard` |
| `candidates.db` | `selections` | 4 | the selection | — | the cycle |
| `notifications.db` | `messages` | 4 | the three runs, as they send; `unblock-message` | `rekey-account` | — |

- **`schema_version`** (`version`, `applied_at`) is in every file; a file's version is its highest row. Each
  file has its own chain (ADR 0013): the `*MIGRATIONS` maps in `state/migrations.py`, DDL in `state/schema.py`.
- **A version applies whole:** `BEGIN IMMEDIATE`, its statements one by one, its row, `COMMIT` — or nothing.
  A version already there is skipped, so a second process migrating at once waits and finds it done.
- **Refused:** a file newer than the code, and a file without the chain's marker table — another chain's.
  There is no down path (ADR 0004): the way back is the copy `make backup` takes before a deploy,
  `<name>.before-<deploy tag>.db` beside the file, made by SQLite's own backup and never overwritten.
