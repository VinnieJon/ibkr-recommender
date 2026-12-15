# Trading Agent — Claude Code Memory

A **recommender-mode** agent: it reads an IBKR account through a read-only API, and SEC filings, and
writes recommendations to Google Sheets and messages to Telegram. The user places every trade by hand
in IBKR's own apps. After a sale, which it reads from the broker, it may suggest a re-entry level and
stop, never an order or a share count (ADR 0024, 0027).

## Hard constraints — NEVER violate
1. **NO ORDER EXECUTION.** No `place_order`, `placeOrder`, `submit_order`, or any equivalent
   anywhere in the codebase. The IBKR connector exposes ONLY: `get_positions()`, `get_quote()`,
   `health_check()`, `get_daily_history()`, `get_fills()`. All five are reads; `get_fills()` reads
   the account's own filled trades of the day — what was already done, never what to do. If you
   catch yourself writing order logic — STOP.
2. **PAPER FIRST; LIVE ONLY THROUGH ITS OWN USER, READ-ONLY API.** The paper account (`DU...`, port
   4002) is the default and the way back. The live account (`U...`, port 4001) is read only through a
   separate IBKR user that can neither move money nor change the account, with the gateway set to
   `ReadOnlyApi=yes`, so no API client can place an order, and rule 1 keeps order code out of the
   repository (ADR 0026). The account holder's own login never sits on a host.
3. **NO SECRETS IN GIT.** `.env`, `config/settings.yaml`, `data/*.db`, `logs/*.log` are gitignored.
4. **HWM IS MONOTONIC.** High-water mark per (account, symbol) can only increase while a
   position is open. `recommended_stop = HWM × (1 - trailing_pct)`, also non-decreasing while its
   trailing percent is unchanged; a changed percent moves it at once, either way, and is recorded.
5. **READ-ONLY BY DEFAULT.** Any new external integration defaults to read-only.

Why each of these, with the alternatives that were rejected: `docs/adr/` — 1 → ADR 0001, 2 → 0026
(superseding 0002), 3 → 0005, 4 → 0003. Rule 5 follows from 0001 and 0002 and has no record of its own.

## Where things are
- `ARCHITECTURE.md` — the map of modules: what each does, its code, how they connect. Read first.
- `docs/modules/<module>/` — each module's home: `README.md` (always), `architecture.md`,
  `data-model.md`, `contracts.md`, `quality.md`, `runbook.md`. Edited with the code, in the same PR.
  Modules: `broker`, `stops`, `signals`, `candidates`, `dashboard`, `platform`.
- `docs/modules/<module>/features/<slug>/data-model.md` — the schema contracts the tests read.
- `CONTEXT.md` — the domain glossary and invariants. **Canonical**: read before touching stop,
  Flag, scorecard or dashboard logic; it wins over any other file.
- `docs/adr/` — decisions, append-only; index `docs/adr/README.md`.
- `docs/contracts/` — living contracts the tests read: `log-events.md` (every structlog event),
  `sheets-template.md` (the ranges the agent writes).
- `docs/runbook.md` — setting up and running the one server; `docs/review-checklist.md` — walk it
  before merging.
- Code comments cite feature briefs, requirements and tasks ("PRD AC-03", "sad.md §6", "t01") that
  are not in this repository; the module homes and the ADRs describe what was built.

## Environment and checks
Dev: macOS or Linux. Prod: Ubuntu 24.04 on a small VPS, IB Gateway on the same host or, for a live
account, on a second one that runs nothing else (ADR 0026). Code stays platform-agnostic; IBC, Xvfb
and systemd are Linux-only. Python 3.11+, pydantic v2, structlog, sqlite3, pytest, mypy strict, ruff.

- `make test` (coverage ≥ 90% on `src/`), `make lint` (ruff + mypy strict). CI runs both on PRs.
- Coding rules and anti-patterns (which library may be imported where, no `print()` in `src/`, raw
  SQL only in `state/`, config only via `load_settings()`): `docs/modules/platform/quality.md`.

## Out of scope
Order execution · options / Wheel · ladder buys · position sizing · auto-rebalancing · MCP / Claude
Desktop · Docker · multi-account · live market data · backtesting a trading rule (measuring a signal
class is the insider scorecard) · inbound commands of any kind — a trailing percent or a sale price
typed on `Mine` is a value the agent checks, not a command. CI is in; deployment is manual.
