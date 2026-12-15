---
status: Accepted
owner: "Owner"
updated_at: "2026-10-26"
feature: iter7-notifications
stage: "04-05"
---

# Data model — iter7-notifications

Two stores change, and the settings grow:
- **`data/notifications.db`** is new, version 1 ([ADR 0022](../../../../adr/0022-keep-notifications-in-their-own-sqlite-file.md)),
  then version 2, a message set aside by hand (t14). The cycle, the collection and the selection
  write it; the cycle reads it for the Log tab; `make unblock-message` sets one message aside.
- **`data/state.db`** moves to version 7: each run records how many positions it read, which is what
  [ADR 0023](../../../../adr/0023-confirm-an-empty-position-list-before-closing-peaks.md) needs.
- **Settings and secrets** gain the outbox's path, the schedule's missing hour, the deadlines'
  allowances, the bot's and the watcher's credentials.

Raw SQL lives only in `state/` (`CLAUDE.md`). Migrations are forward-only (ADR 0004).

## `notifications.db` version 1

```sql
-- The migration runner's own table, the shape the other three files have.
CREATE TABLE schema_version (
    version    INTEGER PRIMARY KEY,
    applied_at TEXT NOT NULL                         -- UTC ISO-8601
);

-- The outbox: every notification, kept after delivery (about 30 a busy day; KPI 1 reads them).
CREATE TABLE messages (
    id            INTEGER PRIMARY KEY,               -- the order they are sent in, oldest first
    process       TEXT NOT NULL CHECK (process IN ('cycle', 'collection', 'selection')),
    kind          TEXT NOT NULL CHECK (kind IN (
                      'FLAG',                        -- AC-01, AC-04, AC-11's turned Flag
                      'HOLDINGS',                    -- AC-12: new and gone, or the empty reading
                      'PRICE_REFUSED',               -- AC-10
                      'MINE_REFUSED', 'TRAIL_CHANGED', -- AC-11
                      'EARNINGS',                    -- AC-13
                      'RUN_FAILED', 'RUN_BACK',      -- AC-07, AC-08, for any of the three
                      'SELECTION',                   -- AC-14
                      'DAY_SUMMARY')),               -- AC-09
    happened_at   TEXT NOT NULL,                     -- UTC: the change it reports (AC-03)
    queued_at     TEXT NOT NULL,                     -- UTC
    -- As sent, plain text. A cap only: the chat counts UTF-16 units, which SQLite's
    -- length() does not, so the store and the catalogue measure UTF-16 before queueing.
    text          TEXT NOT NULL CHECK (length(text) BETWEEN 1 AND 4096),
    carries       TEXT CHECK (carries IS NULL OR (json_valid(carries)
                      AND kind IN ('FLAG', 'HOLDINGS', 'DAY_SUMMARY'))),
                                                     -- JSON {symbol: Flag} this message delivers
    once_key      TEXT UNIQUE,                       -- for what is told once: 'EARNINGS NUKO
                                                     -- 2026-11-19', 'MINE NUKO 80 not a percent';
                                                     -- NULL for the rest
    delivered_at  TEXT,                              -- UTC; NULL until the service confirms it
    attempts      INTEGER NOT NULL DEFAULT 0 CHECK (attempts >= 0),
    last_error    TEXT                               -- the last refusal, redacted (§8 of sad.md)
    -- No CHECK that delivered_at follows queued_at: a clock stepped back between the two would
    -- refuse the write after the message went out, and the message would be sent again.
);
CREATE INDEX messages_waiting ON messages (id) WHERE delivered_at IS NULL;

-- The Flag last delivered for each holding: what a change is judged against (AC-02).
CREATE TABLE flags_delivered (
    account_id    TEXT NOT NULL,
    symbol        TEXT NOT NULL,
    flag          TEXT NOT NULL CHECK (flag IN ('OK', 'WATCH', 'STOP TRIGGERED', 'NEW')),
    delivered_at  TEXT NOT NULL,                     -- UTC
    message_id    INTEGER NOT NULL REFERENCES messages(id),
    watch_told_on TEXT,                              -- New York date WATCH was last told (AC-18)
    PRIMARY KEY (account_id, symbol)
);

-- Each process's standing with the user and the watcher.
CREATE TABLE processes (
    process         TEXT PRIMARY KEY CHECK (process IN ('cycle', 'collection', 'selection')),
    failing_since   TEXT,                            -- UTC of the first failed run told; NULL when well
    failed_runs     INTEGER NOT NULL DEFAULT 0 CHECK (failed_runs >= 0), -- since then (AC-07)
    check_uuid      TEXT,                            -- the watcher's id for its check, looked up once
    reported_at     TEXT,                            -- UTC of the last report
    deadline        TEXT,                            -- UTC the last report set (AC-06)
    CHECK ((failing_since IS NULL) = (failed_runs = 0))
);
```

## `notifications.db` version 2

Added by t14, the review of PR #134, before any host had the file; version 1 is merged, so the
change goes through the migration runner like any other (ADR 0004).

```sql
-- A message set aside by hand (`make unblock-message`): the chat refused it for good, and every
-- later message waited behind it (t11). Never a delivered one.
ALTER TABLE messages ADD COLUMN set_aside_at TEXT
    CHECK (set_aside_at IS NULL OR delivered_at IS NULL);
-- Why, always given with the time, never without it.
ALTER TABLE messages ADD COLUMN set_aside_why TEXT
    CHECK ((set_aside_why IS NULL) = (set_aside_at IS NULL)
           AND (set_aside_why IS NULL OR length(set_aside_why) > 0));
```

## `notifications.db` version 3

Added on the owner's decision of 2026-10-26 (AC-07 amended), before any host had the file; versions
1 and 2 are merged, so it goes through the migration runner (ADR 0004). SQLite checks a new column's
CHECK against the rows already there and cannot add a table CHECK, so `processes` is rebuilt. A
streak kept by version 2 — none was ever released — takes an empty set, so its next failure is told.

```sql
-- Each process's standing, as version 1 had it, and the classes of failure told while it fails: a
-- sorted JSON array (§ Failing and back), there exactly while the process fails.
CREATE TABLE processes_v3 (
    process       TEXT PRIMARY KEY CHECK (process IN ('cycle', 'collection', 'selection')),
    failing_since TEXT,
    failed_runs   INTEGER NOT NULL DEFAULT 0 CHECK (failed_runs >= 0),
    failing_kinds TEXT CHECK (failing_kinds IS NULL
                              OR (json_valid(failing_kinds)
                                  AND json_type(failing_kinds) = 'array')),
    check_uuid    TEXT,
    reported_at   TEXT,
    deadline      TEXT,
    CHECK ((failing_since IS NULL) = (failed_runs = 0)),
    CHECK ((failing_since IS NULL) = (failing_kinds IS NULL))
);
INSERT INTO processes_v3 (process, failing_since, failed_runs, failing_kinds, check_uuid,
                          reported_at, deadline)
SELECT process, failing_since, failed_runs,
       CASE WHEN failing_since IS NULL THEN NULL ELSE '[]' END,
       check_uuid, reported_at, deadline
FROM processes;
DROP TABLE processes;
ALTER TABLE processes_v3 RENAME TO processes;
```

## `state.db` version 7

```sql
-- How many positions the run read from the broker (ADR 0023). NULL on runs before version 7 and on
-- runs that never read the broker. A reading of 0 closes no peak unless the previous run that read
-- the broker also read 0.
ALTER TABLE runs ADD COLUMN positions_read INTEGER
    CHECK (positions_read IS NULL OR positions_read >= 0);
```

The Positions tab, after an unconfirmed empty reading, shows the holdings whose peaks are still open,
with their last prices and a line saying the broker listed none.

## Settings and secrets

| Name | Where | Default | Meaning |
|---|---|---|---|
| `paths.notifications_db` | `settings.yaml` | `notifications.db` beside `paths.state_db` | The outbox (ADR 0022). Unnamed, it goes in `state.db`'s directory — on the host the only one the units may write — as `paths.candidates_db` does (t14, the review of PR #134) |
| `notify.mark` | `settings.yaml` | empty | Put before every message; the Mac's settings set it, so its messages read as from development (PRD N6) |
| `notify.usual_minutes` | `settings.yaml` | cycle 5, collection 120, selection 120 | Each process's longest ordinary run, added to its deadline (sad §4): two hours for the daily runs, never past their units' `TimeoutStartSec` (20 h, 2 h), held by a test — an ordinary 74-minute collection is spared and one that never starts is noticed the same morning; a backfill of hours is "late" while it runs (t14, after the review of PR #134) |
| `notify.grace_minutes` | `settings.yaml` | cycle 75, collection 15, selection 15 | The grace after it (sad §4) |
| `notify.budget_seconds` | `settings.yaml` | 15 | The most a run spends on the chat and the watcher (N3) |
| `notify.checks` | `settings.yaml` | cycle `trading-cycle`, collection `trading-collect`, selection `trading-select` | The watcher's slugs; the Mac's settings name none, so it never reports |
| `TELEGRAM_BOT_TOKEN` | `.env` | — | The bot's token; none means notifications off (AC-19) |
| `TELEGRAM_CHAT_ID` | `.env` | — | The user's chat |
| `HEALTHCHECKS_PING_KEY` | `.env` | — | The project's ping key: a report is `hc-ping.com/<key>/<slug>` |
| `HEALTHCHECKS_API_KEY` | `.env` | — | The project's API key, not read-only: it sets each check's next deadline |
| `COLLECTION_TIME` | `config.py` | 03:30 `Europe/Berlin` | The collection's hour, held equal to its timer by a test, as `CYCLE_TIMES_ET` is |

## Rules the stores keep that a schema cannot

- **Delivered means confirmed.** `delivered_at` is set only after the chat service confirms the
  message, in the same transaction that applies its `carries` to `flags_delivered` (AC-02, AC-03).
- **Oldest first, across processes.** A run sends whatever waits, by `id`, before its own. While it
  sends it holds the outbox's write lock, at most the 15-second budget; another process's send waits.
- **What counts as a change.** A Flag is compared with what the user was told, never with the last
  cycle: `flags_delivered`, with the `carries` of the messages still waiting applied on top in their
  order, by the rule a delivery applies — read as one snapshot (`NotificationStore.told`). A change
  waiting for the chat is not queued again at each cycle; it still counts as delivered only when the
  chat confirms it, and a waiting message cleared by hand takes its change with it, so the next cycle
  tells it again. A delivered day summary sets the row of every holding told of to its Flag at that
  moment — one still `NEW` keeps it; a holding gone, once its `HOLDINGS` message is delivered, loses
  its row. Before any message carrying Flags was ever queued nothing was told: the first holdings
  message lists what is held as it is now, none of it as new.
- **Told once.** A message with an `once_key` is queued only if that key was never queued. The key
  carries its episode, so a new episode is told again: a refusal's key includes the time it was
  first refused (`mine_refusals.since`), so a value refused, put right and refused again months later
  is a new key; an earnings key includes the date, so a moved date is a new key (AC-11, AC-13). A
  percent the user applied is keyed by the holding and the time `state.db`'s `trail_changes` row
  was recorded (`TRAIL NUKO <changed_at>`), and told from those rows, not from the cycle's own
  outcome: a change a cycle stored and died before telling is told by the next, within four days.
  The day summary is keyed by its New York day — its sending cycle's start, in New York —
  (`SUMMARY 2026-10-26`), so a cycle run by hand after the day's last queues no second one (N4).
- **A summary that delivers nothing is nothing told.** After a cycle that could not read the broker
  the summary names the holdings as the last reading left them and carries nothing (`carries`
  NULL), as it does when a reading listed holdings none of which was told yet: neither counts as the
  start, so the first good cycle still says that notifications start. A reading that listed no
  holdings at all — an empty account — delivers its empty list, and is told (t12, the review of PR
  #133).
- **One time format.** Every `*_at` column holds the same ISO 8601 UTC form (`migrations.utcnow`),
  so the store compares and orders them as text.
- **The journal.** `notifications.db` keeps SQLite's default journal and the 30-second wait every
  connection has, as the other three files do (Iter 6 data-model.md § Readers and writers): the
  three writers take turns either way, and write-ahead logging would leave a `-wal` file that the
  rollback plan's copy and `tar` do not carry.
- **Failing and back.** A process's first failed run sets `failing_since`, counts 1, keeps its
  classes in `failing_kinds` and queues `RUN_FAILED`. A later failure that brings a class not in
  `failing_kinds` is queued too — "failed for another reason", with since when the process fails —
  and its classes join the told; any other only counts. The start and the count run on through the
  row (the owner, 2026-10-26). The classes are coarse and never a failure's words: for the cycle
  `broker` (no fresh reading because the broker failed, known from the error itself), `crash`
  (stopped before the reading was stored) or `tabs` (the reading stored, some tab not written — any
  tabs, a stop after the reading included); for the collection one per source whose check failed,
  `check:sec`, and `crash` when it crashed — one failure may carry several; for the selection's
  standing only `crash`. The store reads the standing inside its write and hands it to the caller's
  function that writes the message, so what the message says is what the store decided. The first
  good run queues `RUN_BACK` — the whole row's start and count — and clears all three (AC-07,
  AC-08).
  The month's selection is not told this way: its tries are a day apart, each with its own next try
  or the word that the month's retries are spent, so each failed try is queued as a `SELECTION` of
  its own, and the success after them is one `SELECTION` message — ready, how many candidates,
  "after N failed tries", the failed rows before it — with no `RUN_BACK` (AC-14, AC-08). Each is
  keyed by its row in `candidates.db` (`SELECTION 2026-11 FAILED 41`, `SELECTION 2026-11 READY
  42`), and every selection run, the daily watch's included, tells the month's rows it finds
  untold: a message lost to a failed last step, a stop or a crossing of midnight goes with the next
  run, and a hand run's try beside the timer's is told once, by whichever reads it first (t13). The
  selection's standing is left to its other failures: the watch, a crash before a selection's row
  existed; a crash inside one is that row's failure.
- **Reports.** `reported_at` and `deadline` change only when a report is accepted by the watcher;
  `check_uuid` is looked up by slug the first time and kept.
- **Set aside by hand.** A message the chat refuses for good (`lasting` `message`, t11) holds every
  later one. `NotificationStore.set_aside`, run by `make unblock-message ID=…` after a backup, sets
  `set_aside_at` and `set_aside_why`: the message stays, with its `once_key`, so it is never queued
  again; no read of the line hands it out or counts it; its `carries` are never applied, so a Flag
  change it told is judged again at the next cycle and told in a new message, and a start set aside
  is not a start. A `RUN_FAILED` or `RUN_BACK` set aside is not told again: the standing it
  reported has moved on. Refused for a message not there, delivered, or set aside already (t14, the
  review of PR #134).
- **The Log tab reads the outbox** read-only, as it reads `disclosures.db`, for messages that wait or
  failed (AC-03) — one row pinned at its top: how many, the oldest, and why the head of the line was
  not delivered — as of the cycle's start, before its own send, so a refusal shows at the next
  cycle; a refused chat ends in the watcher's alarm meanwhile (t11).
- **Off means unopened.** Without the bot's token or the chat id no run queues anything or opens
  `notifications.db`, and the Log tab says notifications are off and why (AC-19): a message kept
  meanwhile would reach the chat days late, and the first run with the credentials starts afresh.
- **Backup.** `make backup` copies `notifications.db` with the other three.
