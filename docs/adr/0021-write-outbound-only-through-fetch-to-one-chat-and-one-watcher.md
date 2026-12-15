---
status: Accepted
owner: "Owner"
reviewers: []
updated_at: "2026-10-25"
feature_size: M
stage: "04-05"
ticket: N/A
feature: iter7-notifications
---

# 0021 — Write outbound only, through fetch, to one chat and one watcher

- **Status:** Accepted (by the owner, 2026-10-25)
- **Date:** 2026-10-25
- **Deciders:** Owner

## Context

Iter 7 sends the user phone messages and reports the agent's runs to a watcher outside the host
(PRD §2, AC-06). Both are writes to outside services. `CONTEXT.md` says every external integration is
read-only unless a recorded decision says otherwise, and `CLAUDE.md` rule 5 the same; the only write
so far is the dashboard's (ADR 0016). `CLAUDE.md` also keeps inbound commands of any kind out of
scope, and allows the HTTP library only inside `fetch`.

## Decision drivers

- Quality goal 1 of the system: the agent cannot transact; nothing may give it a way to be told to.
- Iter 7's goals: no stop missed, silence that can be trusted (sad §1).
- One HTTP client with pacing, retries and redaction (`ARCHITECTURE.md` §4).
- Free services (PRD N5).

## Considered options

1. **Through `fetch`, with no chat library:** a POST to the chat service and to the watcher, two
   hosts added to `fetch`'s allow-list, the bot's token masked wherever an address is logged.
2. **A chat library in a module of its own.** Brings the machinery for receiving — polling, webhooks,
   command handlers — into the code base, and a second HTTP client outside `fetch`'s pacing and
   redaction.
3. **A watchdog on the host itself** — a timer that checks the last run and writes through the same
   bot. Free and simple, but it dies with the host and shares the bot's credentials, so it cannot
   report the two failures that matter most.

For the watcher: **Healthchecks.io** (chosen: free, 20 checks, an API, alarms through its own
Telegram bot), against **Cronitor** (5 free monitors; Telegram on the free plan not confirmed), and
Better Stack, UptimeRobot and Dead Man's Snitch, none with Telegram on a free plan (checked
2026-10-25).

For the watcher's deadline: **set by each report**, from the agent's own schedule (chosen), against
**the watcher holding a copy of the timers' schedule**, which keeps the schedule in two places and
would have needed AC-06 reworded.

## Decision outcome

**Chosen: Option 1**, by the owner on 2026-10-25 (sad §4).
- **The chat:** the agent sends plain-text messages to the one chat configured on the host, through
  the Telegram Bot API. It never calls a method that reads — no updates, no webhook — and acts on
  nothing sent to the bot (AC-15). A message carries no button, link or instruction that trades
  (AC-17).
- **The watcher:** Healthchecks.io, one check for each of the cycle, the collection and the
  selection. A run reports only after its messages are delivered. With each report it sets the
  check's next deadline through the watcher's API — the next scheduled run's start, its usual run
  time, and a grace of 75 minutes for the hourly cycle or 15 for the daily runs — taken from the
  agent's own schedule, the one the timers run on and a test holds equal to them (AC-05, AC-06). The
  watcher alarms the user through its own Telegram bot.
- **No retries for these two:** a run spends at most 15 seconds on the chat and the watcher, and the
  next run is the retry (N3).
- **What the agent holds:** the bot's token, the user's chat id, the checks' ping addresses and a
  project API key for the watcher, all in `.env`, none ever in a log line, a reason, a document or the
  repository (AC-16).

## Consequences

**Positive**
- There is no code path by which anything outside can reach the agent; Iter 7 cannot become the
  inbound command channel by accident.
- Every outside request keeps one client, one pace and one redaction rule.
- The schedule lives in one place; holidays and clock changes need nothing kept at the watcher.

**Negative**
- `fetch` grows a write method and redaction of addresses, not only query parameters.
- The watcher's API key can change checks: leaked, it could silence the watcher. It is kept with the
  other secrets, and the runbook says how to replace it.
- The agent depends on two free services whose plans can change.

**Neutral**
- Accepting commands stays out of scope; it would need its own ADR (`CLAUDE.md`, Iter 7).

## Links

- Iter 7 PRD · sad.md §3, §4
- [0001](0001-recommend-without-executing.md) · [0005](0005-split-settings-yaml-from-secrets-env.md) ·
  [0016](0016-write-one-spreadsheet-and-read-one-column-of-it.md)
