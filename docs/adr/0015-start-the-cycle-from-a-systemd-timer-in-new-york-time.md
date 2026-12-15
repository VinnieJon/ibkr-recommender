---
status: Accepted
owner: "Owner"
reviewers: []
updated_at: "2026-10-18"
feature_size: M
stage: "04-05"
ticket: N/A
feature: iter6-dashboard
---

# 0015 — Start the cycle from a systemd timer in New York time

- **Status:** Accepted (by the owner, 2026-10-18)
- **Date:** 2026-10-18
- **Deciders:** Owner

## Context

Since Iter 3 a cycle runs only when someone types `make run`. Iter 6 must run it every market hour
on the host, unattended. `CLAUDE.md` planned an in-process scheduler (APScheduler) for this, and the
ADR index queued the decision as "an in-process scheduler rather than system cron". Iter 4 then ran
the daily collection from a systemd timer (ADR 0011), whose own consequences say that two scheduling
mechanisms side by side would be a smell. The broker's prices arrive about 15 minutes late (ADR
0010), and the owner reads the dashboard in Kyiv while the market keeps New York's clock, which
changes on different dates from Europe's.

## Decision drivers

- A failed or hung cycle must not stop the next one (PRD AC-13), and must show (`ARCHITECTURE.md`
  §11 R3: "a silently dead agent looks exactly like a calm market").
- One scheduling mechanism on the host.
- The first cycle of a day should see the open and the last the close, through the delay (PRD N1).
- Operational frugality on a shared host (ADR 0009).

## Considered options

1. **A systemd timer starting a one-shot cycle**, its calendar in New York time.
2. **APScheduler inside a long-running agent process**, itself kept alive by a systemd service.
3. **cron**, in the host's time zone.

## Decision outcome

**Chosen: Option 1.** Each cycle is a fresh process that exits in seconds; one that hangs is
stopped by the unit's 10-minute limit and the next starts clean, while a hung long-running process
would block every later cycle and still look alive to systemd. It is the mechanism the collection
already uses (ADR 0011), logs to the same journal, and systemd 255 on the host takes a calendar in
`America/New_York`, so the schedule follows the market through the weeks when the clocks change
apart (checked on the host, 2026-10-18). cron offers the schedule but no journal, no time limit
on a run, and no time zone per entry without extensions.

The calendar, chosen by the owner on 2026-10-18: Monday to Friday at 09:45, 10:45 … 15:45 and
16:15 ET — eight cycles, 16:45 … 23:15 Kyiv in most weeks. `Persistent=false`: a cycle missed while
the host was down is stale by the next one, so it is not caught up.

## Consequences

**Positive**
- A hang costs one cycle, never the rest of the day.
- One mechanism, one place to look: `systemctl list-timers`, the journal.
- The schedule needs no time-zone arithmetic in the code.

**Negative**
- Linux-only: in development the cycle is run by hand, as the collection is.
- The schedule lives in two places — the timer, and the settings the cycle reads to write "next
  write due". A test holds them together.
- Cycles run on US holidays too, finding unchanged prices; harmless, and each price shows its own
  time.
- Nothing alerts on a missed cycle: the past due time on the dashboard is the only signal until
  Iter 7.

**Neutral**
- `CLAUDE.md` drops APScheduler from the Iter 6 dependencies and states the schedule (wording
  approved 2026-10-18, PRD §9).

## Links

- PRD N1, N2, AC-13 · sad.md §4, §7
- [0011](0011-run-daily-collection-from-a-systemd-timer.md) — the pattern this follows
- [0010](0010-use-delayed-market-data.md) — why the schedule is 15 minutes late
