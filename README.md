# Trading Agent

A personal investing assistant that **recommends and never trades**. It reads your Interactive
Brokers account through a read-only API, and public SEC filings. Then it keeps a Google Sheets
dashboard and sends you Telegram messages: where each holding's trailing stop stands, when one is
hit, what insiders are buying, and which companies pass established quality-and-price checks. You
place every trade yourself, by hand.

> **Коротко українською.** Це помічник інвестора, який лише радить і ніколи не торгує. Він читає
> рахунок Interactive Brokers через API лише для читання й публічні звіти SEC. На основі них веде
> таблицю в Google Sheets і пише в Telegram: де трейлінг-стоп кожної позиції, коли його зачеплено,
> що купують інсайдери, які компанії проходять перевірки якості й ціни. Кожну угоду ти робиш сам.
> Почни з [docs/runbook.md](docs/runbook.md): там покрокове розгортання на одному сервері з
> демо-рахунком.

**Not financial advice.** This is software one person wrote for their own account, published as it
is, without warranty ([LICENSE](LICENSE)). A stop it recommends, a selection it shows and a signal it
measures are inputs to your own judgement. Run it on a **paper account** first.

## What it does

- **Trailing stops, every hour of the US session.** For each holding: its peak since you bought it,
  the stop a trailing percent below the peak, and a flag — `OK`, `WATCH` near the stop,
  `STOP TRIGGERED` at or under it. The peak only rises. It is lowered only by a recorded exception:
  a repair you confirm, or a change of the percent. A Telegram message comes when a flag changes.
  It says whether the fall is the stock's own or the market's, with the S&P 500 beside it.
- **After a sale**, read from the broker's record of fills, it watches the stock. It suggests a
  re-entry level and a stop for a re-buy, and never a number of shares.
- **Portfolio progress**: realized and held profit at each close, beside the S&P 500, and a verdict
  on each stop sale, 20 sessions later.
- **Insider signals**: a daily collection of SEC Form 4 purchases. It measures, on a scorecard,
  whether opportunistic insider buying beat its size class once public, against a pass/fail line
  you set.
- **Candidates**: once a month, US companies checked against established tests of quality and
  price from SEC filings alone. The cheapest 20 that pass are shown, with dividend, growth and the
  latest report's conclusion. They are companies to look into, never advice.

## What it never does

There is no code path that places, modifies or cancels an order. The broker connector exposes
reads only: positions, quotes, daily history, the day's fills, a health check. The gateway runs with
its API read-only. See [ADR 0001](docs/adr/0001-recommend-without-executing.md) and
[CLAUDE.md](CLAUDE.md) § Hard constraints. Keep it that way if you fork it.

## Run it

1. **Accounts and keys.** You need:
   - an IBKR account with a paper account;
   - a Google service account and an empty spreadsheet shared with it;
   - a Telegram bot;
   - an email address for the SEC;
   - free Tiingo and Alpha Vantage keys.

   The list, and what each is for: [docs/runbook.md](docs/runbook.md) § Before you start.
2. **The spreadsheet.** One command lays out every tab in your empty spreadsheet, and prints the tab
   ids to put in the settings: [docs/runbook.md](docs/runbook.md) § The spreadsheet.
3. **One Ubuntu 24.04 server** runs everything: IB Gateway under IBC on a virtual display, and the
   agent's three systemd timers. The guide is [docs/runbook.md](docs/runbook.md), step by step.

To try it on your own machine first, start IB Gateway by hand, logged in to the paper account, and
run one cycle:

```bash
make install PYTHON=python3.12      # Python 3.11 or newer
cp .env.example .env                 # the paper account id (DU…), the keys
cp config/settings.yaml.example config/settings.yaml   # the SEC contact email
.venv/bin/python -I scripts/proofs/sheets_template.py build SPREADSHEET_ID path/to/key.json
                                     # the tabs; put the ids it prints under sheets: in the settings
make settings-check                  # what it will run with; never prints a secret
make run                             # one cycle: read the account, update the stops, write the sheet
```

The other commands: `make collect` (the daily insider collection), `make select NOW=1` (a month's
selection now), `make scorecard`, `make repair-hwm SYMBOL=… PRICE=…`, `make backup DB=… TAG=…`. Each
is described in the [Makefile](Makefile).

## How it is built

The agent was designed and written with [Claude Code](https://claude.com/claude-code). The
documents are what Claude reads before it changes anything, so they are part of the code:

- [CLAUDE.md](CLAUDE.md): the hard constraints, never to be broken, and where everything is.
- [ARCHITECTURE.md](ARCHITECTURE.md): the map of the six modules. Each module's home is in
  `docs/modules/<module>/`: what it does, how it is built, its data, contracts, tests and operations.
- [CONTEXT.md](CONTEXT.md): the glossary and the invariants. It wins over any other file.
- [docs/adr/](docs/adr/README.md): every decision, with the options that were rejected.
- [docs/contracts/](docs/contracts/): the log events and the spreadsheet layout, read by the tests.

Code comments cite feature briefs, requirements and task notes ("PRD AC-03", "sad.md §6", "t01"), and
the original host's runbook and rollback plan. Those are the private history of how each feature was
decided and run, and are not published here. The modules' homes, the ADRs and
[docs/runbook.md](docs/runbook.md) describe the result.

Python 3.11+, pydantic v2, structlog, SQLite, `ib_async`, `gspread`, `httpx`. About 4,000 tests at
over 90% coverage; `make test` and `make lint` (ruff, mypy strict) run in CI on every pull request.

```
src/trading_agent/   the package: main.py (hourly cycle), collect.py (daily), selection.py (monthly)
tests/               pytest, flat
deploy/              systemd units, IBC's configuration, the optional gateway host
docs/                runbook, ADRs, module homes, contracts
config/, .env.example   the settings and secrets templates
```

Times on the sheet and in messages are Kyiv time (`Europe/Kyiv`). The cycle itself follows New York's
session.

## License

MIT, see [LICENSE](LICENSE).
