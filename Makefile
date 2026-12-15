PYTHON ?= python3

install:
	$(PYTHON) -m venv .venv
	.venv/bin/pip install -U pip
	.venv/bin/pip install -e ".[dev]"

test:
	.venv/bin/pytest

lint:
	.venv/bin/ruff check src tests
	.venv/bin/mypy src

run:
	.venv/bin/python -m trading_agent.main

# Lower one stored peak, after a typed confirmation (ADR 0007). Both arguments are required.
repair-hwm:
	.venv/bin/python -m trading_agent.repair "$(SYMBOL)" "$(PRICE)"

# Set aside one waiting notification the chat refused for good, by its id from the journal's
# notification_not_sent line (runbook, A message refused for good): make unblock-message ID=17.
# After make backup DB=notifications, between two runs.
unblock-message:
	.venv/bin/python -m trading_agent.notify.unblock "$(ID)"

# Record the pass/fail line, in percent over 30 days, after a typed confirmation (ADR 0014), and
# form a verdict against it: make set-line LINE=0.25 for +0.25%.
set-line:
	.venv/bin/python -m trading_agent.set_line "$(LINE)"

# One daily collection (ADR 0011): every source's check, then signals, outcomes and the day's
# snapshot; exits non-zero when a source that is on failed. For the development machine: on the
# host the trading-collect unit runs the module itself, and this target is never used there.
collect:
	.venv/bin/python -m trading_agent.collect

# One day's run of the monthly selection (candidates t11): the month's selection when it is due —
# its first Saturday, or one of the six days after a failed one — otherwise the watch of the
# current candidates' new filings. Exits 1 when a selection failed, 3 on a crash. NOW=1, and only
# 1, forms the month's selection whatever the day, for a run by hand. For the development machine: on the host
# the trading-select unit runs the module itself (t15).
select:
	.venv/bin/python -m trading_agent.selection $(if $(filter 1,$(NOW)),--now)

# Show the latest stored verdicts and every source's last check. Reads disclosures.db only.
scorecard:
	.venv/bin/python -m trading_agent.scorecard

# What the agent will run with, after the host's settings or secrets were edited (runbook): the
# dashboard's tab ids, the price source's plan, the monthly selection's thresholds and broker client
# id, whether each of the dashboard's secrets is set — the key's path, never a secret's value — and
# the retired keys the file still holds (ADR 0019).
settings-check:
	.venv/bin/python -c "from trading_agent.config import load_settings as l; s = l(); \
	print('sheets:', s.sheets); print('prices:', s.prices); \
	print('candidates:', s.candidates); \
	print('notify:', s.notify); \
	print('notifications:', s.notifications); print('reports:', s.reports); \
	print('progress:', s.progress); \
	print('selection client id:', s.secrets.selection_client_id); \
	print('key:', s.secrets.google_service_account_json_path); \
	print('spreadsheet id set:', bool(s.secrets.sheets_spreadsheet_id)); \
	print('retired keys, unread:', ', '.join(s.retired_keys) or 'none')"

# The databases' copies around a deploy (runbook, Moving to a newer version; rollback plan 4g):
# make backup DB=disclosures TAG=deploy-2026-10-22 before the new code runs, make restore to put one
# back; DB is state, disclosures, candidates or notifications. A copy is never overwritten, and a
# missing file is never made empty.
backup:
	.venv/bin/python -m trading_agent.backup save "$(DB)" "$(TAG)"

restore:
	.venv/bin/python -m trading_agent.backup restore "$(DB)" "$(TAG)"

# A database's schema brought to the new code's version at once, refused until its copy for TAG is
# made: for a deploy that cannot wait for the process that migrates it — candidates.db, which only
# the selection migrates, while the cycle waits for it (candidates-additions sad.md §7).
migrate:
	.venv/bin/python -m trading_agent.backup migrate "$(DB)" "$(TAG)"

# The switch's one-time move of every row from the paper account to the live one (ADR 0026), with the
# timers stopped: refused while TO is not the account the settings name, until each file's copy for
# TAG is made after its last write, and for a FROM with no rows: make backup DB=state TAG=deploy-
# 2026-12-06, make backup DB=notifications TAG=deploy-2026-12-06, then make rekey-account FROM=DU…
# TO=U… TAG=deploy-2026-12-06.
rekey-account:
	.venv/bin/python -m trading_agent.rekey "$(FROM)" "$(TO)" "$(TAG)"

# The broker's activity statement, once (portfolio progress AC-09): its stock trades and the sales
# they make, each stored once; refused for another account's file or one it cannot read whole.
import-statement:
	.venv/bin/python -m trading_agent.statement "$(FILE)"

clean:
	rm -rf .venv __pycache__ .pytest_cache .mypy_cache .ruff_cache .coverage htmlcov
	find . -type d -name __pycache__ -exec rm -rf {} +

.PHONY: install test lint run repair-hwm unblock-message collect select set-line scorecard settings-check backup restore migrate rekey-account import-statement clean
