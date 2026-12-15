---
module: platform
owner: "Owner"
status: Living
updated_at: "2026-12-13"
---

# Платформа — quality

The rules below hold for every module's code; `CLAUDE.md` points here.

## Stack and boundaries

Python 3.11+ (the host runs 3.12) · pydantic v2 + pydantic-settings · structlog · `sqlite3` (stdlib) · PyYAML ·
pytest + pytest-cov · mypy strict · ruff (rules `E4 E7 E9 F`, line 100) · `pyproject.toml`, dev tools pinned.

Each integration library is imported only in its own package: `ib_async` in `ibkr/` (and `scripts/proofs/`),
`httpx` in `fetch/`, `gspread`, `google-auth` and `requests` in `sheets/`. Tests hold the last two rules
(`tests/test_fetch.py`, `tests/test_sheets.py`), review the first. The chat and the watcher have no client
library: they are reached through `fetch` (ADR 0021).

## Coding rules

- mypy strict passes; every public function is typed. Pydantic models cross module boundaries — no bare
  `dict[str, Any]` in business logic. `pathlib.Path`, never string paths.
- Settings only through `load_settings()`, never `os.environ` in business code. No account id in code.
- structlog only: no `print()` in `src/`, no `logging.getLogger()` outside `logging_setup.py`.
- Every structlog event is in [log-events.md](../../contracts/log-events.md) with its level and emitting
  module, added in the same PR. `tests/test_event_vocabulary.py` fails on an event emitted but not
  catalogued, catalogued but never emitted, or emitted at another level or from another module.
- No bare `except Exception` without re-raise. A catch on purpose says why after `# noqa: BLE001`: a
  command's top-level guard, which logs `fatal` and exits 3, or a step whose failure must not cost the run.
- Raw SQL only inside `state/`. `main.py` orchestrates and holds no business logic.
- Tests are written with the code. Before merging, walk [review-checklist.md](../../review-checklist.md).
- `scripts/proofs/` are run by hand, outside `make lint`: they may `print()` and import a client library
  directly. Nothing in `src/` imports them.

**Environment.** Development on macOS (Homebrew Python), production on Ubuntu 24.04 (runbook.md).
Code stays platform-agnostic: paths from the settings, times with a named zone. IBC, Xvfb and systemd are
Linux-only and never run on the Mac; IB Gateway may, in paper mode, started by hand and never automated.

## Tests

| File | What |
|---|---|
| `tests/test_config.py` | the example loads; every refusal; retired keys; timers equal to the code's times |
| `tests/test_logging.py` | a file per process; levels; library lines at `DEBUG`; keys masked in every shape |
| `tests/test_shutdown.py` | a real SIGTERM exits 143; each command systemd runs installs it first |
| `tests/test_migrations.py` | chains fresh and idempotent; a failed version leaves nothing; newer, foreign files out |
| `tests/test_backup.py` | the copy's name; never overwritten, never empty; a held file waited for; `migrate` |
| `tests/test_rekey.py` | every account table found and moved; refusals; a failure leaves the file as it was |
| `tests/test_fetch.py` | pacing per source on a fake clock; contact; keys; redirects; retries; downloads |
| `tests/test_fetch_writes.py` | the chat and the watcher only; tried once; the budget |
| `tests/test_event_vocabulary.py` | the catalogue against every structlog call, read from the syntax tree |

```bash
make test                               # pytest; fails under 90% coverage of src/
make lint                               # ruff check src tests; mypy src
.venv/bin/pytest tests/test_fetch.py    # one file
```

CI (`.github/workflows/ci.yml`) runs ruff, mypy and pytest on Python 3.11 and 3.12 for every push to
`main` and every pull request. Tests build their own settings from the example in a temporary folder, and
every source is tested on recorded answers (`fetch.Replay`). The schema tests of each file's tables
(`tests/test_*schema*.py`) belong to the modules that own those tables.

## Limits that hold

- Coverage of `src/` at least 90%. A connection waits at most 30 s for another process's lock, then fails.
- The chat and the watcher add at most `notify.budget_seconds` (1–15 s) to a run.
- Each process's log: 10 MB, 5 more kept. The units' time and memory limits: runbook.md.
- Every source's pace: [architecture.md](architecture.md). The SEC is never asked more than 10 a second.

## What to check by hand

Settings or secrets edited on the host: `make settings-check`. A deploy: each `database_saved` line shows
two equal sizes, `git describe --tags` the tag. A changed timer: its constant in `config.py` (or
`SELECTION_HOUR_KYIV`) changes with it — tests hold the two equal.

## Risks still open

- **No copy off the host.** Each `*.before-<tag>.db` sits beside its file; a lost host loses both. The
  peaks in `state.db` and what `disclosures.db` first saw cannot be rebuilt (runbook, *Known, not fixed*).
- **Forward-only migrations** (ADR 0004): older code needs its copy back, and loses what was written since.
- **A kill is not recorded:** after `SIGKILL`, an oom-kill or a power cut, the process's row stays `RUNNING`.
- **Two copies of one process share a log file** (`make run` beside the timer's cycle) and may rotate it apart.
- **The units' walls stop a mistake, not code in the process:** it runs as `tagent`, who also owns the
  paper gateway's password and the deploy key on the main host.
- **The main host is shared** (ADR 0009) with the owner's other services; `unattended-upgrades` runs at
  04:00 Kyiv and may restart what it upgrades.
