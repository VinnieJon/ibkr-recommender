---
module: platform
owner: "Owner"
status: Living
updated_at: "2026-12-13"
---

# Платформа — contracts

No HTTP API. The module gives other modules code, files, settings and commands; the log events it emits
are in the system catalogue, [log-events.md](../../contracts/log-events.md), like every module's.

## Code others call

| What | Who calls | Checker |
|---|---|---|
| `config.load_settings()` → `Settings`, cached; `build_settings(yaml_path, env_file)`, uncached; `ConfigError` | every command; tests | `tests/test_config.py` |
| `log_retired_keys(settings)` — once logging is set up | every command | `tests/test_config.py` |
| `CYCLE_ZONE`, `CYCLE_TIMES_ET`, `COLLECTION_ZONE`, `COLLECTION_TIME` — equal to the timers | `notify`, `dashboard`, `progress` | `tests/test_config.py` |
| `MIN_TRAIL_PCT`, `MAX_TRAIL_PCT` (0.5, 50) | `trailing` | `tests/test_config.py` |
| `setup_logging(logs_dir, level, process)`, `operator_level`, `log_file` | every command | `tests/test_logging.py` |
| `redact(text)`, `register_secret(value)`, `SECRET_QUERY_PARAMS` | `fetch`, `config`, the outbox store | `tests/test_logging.py` |
| `shutdown.stop_on_sigterm()` — first thing in `__main__` | `main`, `collect`, `selection` | `tests/test_shutdown.py` |
| `state.migrations`: `connect`, `apply_migrations`, `apply_{disclosures,candidates,notifications}_migrations`, `read_version`, `SchemaVersionError`, `utc_text`, `utcnow`, `BUSY_TIMEOUT_S` | stores, commands | `tests/test_migrations.py` |
| `state.handle.Handle(db_path, read_only=False)`: `conn`, `read_transaction()`, `write_transaction()` | every store | the stores' tests |
| `state.backup`: `save`, `restore`, `saved_path`, `copy_path`, `BackupRefused` | `backup`, `rekey` | `tests/test_backup.py` |
| `state.rekey`: `account_tables`, `accounts_held`, `rekey` → `Moved`, `RekeyRefused` | `rekey` | `tests/test_rekey.py` |
| `fetch.Fetcher(settings, *, replay, clock, sleep)`: `get(url, budget=)`, `post(url, body, budget=)`, `download(url, path, max_bytes=)`, `budget()`, `sent()`, `on_send()` | `sec`, `prices`, `earnings`, `candidates`, `notify`, `collect`, `selection` | `tests/test_fetch.py`, `tests/test_fetch_writes.py` |
| `Fetched` (`text()`, `parsed()`), `Downloaded`, `Source`; `FetchError` ⊃ `NotAllowed` ⊃ `LimitReached`, `OverBudget`; `Refused` ⊃ `RateRefused` (`retry_after`); `Unreachable` | the same | the same |
| `fetch.Replay(routes)`, `Recorded`, `SeenRequest` — recorded answers in place of the network | every source's tests | `tests/test_fetch.py` |

`post` goes only to `telegram`, `watcher`, `watcher_api`; any other source is refused before sending.

## Settings and secrets

`config/settings.yaml.example` and `.env.example` are the contract for the files' shape; a section the
example lacks is refused. Platform owns `paths` (four databases, `logs_dir`), `sec` (`contact_email`,
`max_requests_per_s`), `prices` (`plan` and its limits; the monthly symbols are counted by
[Інсайдерські сигнали](../signals/README.md)), and the secrets `LOG_LEVEL`, `TIINGO_API_KEY`,
`ALPHAVANTAGE_API_KEY`, `TELEGRAM_BOT_TOKEN`, `HEALTHCHECKS_PING_KEY`, `HEALTHCHECKS_API_KEY` — keys
only `fetch` puts into a request. `fetch` also obeys `sources.*` and `notify.budget_seconds`.

| Section or secret | Owner |
|---|---|
| `trailing`, `sold`, `market` | [Стопи](../stops/README.md) |
| `broker`; `IBKR_*` | [Брокер](../broker/README.md) |
| `sources` | [Інсайдерські сигнали](../signals/README.md) |
| `candidates` | [Кандидати](../candidates/README.md) |
| `sheets`, `notify`, `progress`; `GOOGLE_SERVICE_ACCOUNT_JSON_PATH`, `SHEETS_SPREADSHEET_ID`, `TELEGRAM_CHAT_ID` | [Таблиця й сповіщення](../dashboard/README.md) |

## Files

- `<logs_dir>/<process>.log`, rotated to `.1`–`.5`: one per `Process` name — `cycle`, `collect`, `select`,
  `repair`, `set-line`, `scorecard`, `backup`, `unblock`, `earnings`, `rekey`, `statement`. A new command
  adds its name to `logging_setup.Process`.
- `<name>.before-<deploy tag>.db` beside each database: the copy before a deploy. A tag is letters, digits,
  `.`, `_`, `-`, as `deploy-2026-12-05.2`.

## Commands

| Command | Does | Exit codes |
|---|---|---|
| `make install`, `make test`, `make lint`, `make clean` | the venv; tests with coverage; ruff + mypy | pytest's, ruff's, mypy's |
| `make settings-check` | prints the settings the agent will run with: tab ids, plans, which secrets are set, never their values | 0, or the load error |
| `make backup DB=<db> TAG=<tag>` | copies `state`, `disclosures`, `candidates` or `notifications` beside itself | 0 done, 1 refused, 2 usage, 3 failed |
| `make restore DB=<db> TAG=<tag>` | puts that copy back over the file, waiting up to 30 s for a run to let go | the same |
| `make migrate DB=<db> TAG=<tag>` | applies the file's chain now — refused without that tag's copy, or with no file | the same |
| `make rekey-account FROM=DU… TO=U… TAG=<tag>` | gives every row of one account to another in `state.db` and `notifications.db`, once, timers stopped, both copies taken first, `TO` the settings' account (ADR 0026) | the same |

Every command exits 3 after its `fatal` line, and the three the timers start exit 143 on SIGTERM. Other codes
are in the home of the module that owns the command.
