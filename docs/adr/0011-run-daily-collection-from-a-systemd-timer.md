---
status: Accepted
owner: "Owner"
reviewers: []
updated_at: "2026-10-11"
feature_size: L
stage: "04-05"
ticket: N/A
feature: iter4-insider-signals
---

# 0011 — Run the daily collection from a systemd timer

- **Status:** Accepted
- **Date:** 2026-10-11
- **Deciders:** Owner

## Context

Iter 4 must collect every day from its first day: congressional trades are kept with no gaps, and a
new insider purchase must reach the scorecard within a day of becoming public. No agent process runs
on the production host yet — only the gateway and its display, as two systemd units (ADR 0009) — and
the in-process scheduler is Iter 6's work, queued in the ADR index as "an in-process scheduler rather
than system cron". The requirements also forbid a collection failure from ever failing the hourly
position cycle.

## Decision drivers

- A purchase reaches the scorecard within 24 hours of becoming public (PRD N1).
- A collection failure never fails the hourly cycle (PRD N7).
- At least 95% of days collect successfully; the congressional archive has no gaps (PRD §7).
- Operational frugality: one small, shared host (`ARCHITECTURE.md` §1 goal 4, ADR 0009).

## Considered options

1. **A systemd timer starting a separate collection command once a day** — a one-shot service, with
   missed runs caught up after the host was down.
2. **Bring Iter 6's in-process scheduler forward** — the agent becomes one long-running process that
   schedules both the daily collection and, later, the hourly cycle.
3. **cron** — the classic per-user schedule.

## Decision outcome

**Chosen: Option 1.** It needs no long-running process to supervise, survives a reboot with the
catch-up a missed day needs, logs to the same journal as the gateway, and is the mechanism this host
is already operated with. A separate command makes isolation from the position cycle structural:
the two never share a process. cron offers the same schedule without the catch-up or the journal.

The time is 05:30 host time (Europe/Berlin) — 06:30 Kyiv, 23:30 ET. A Form 4 accepted until 22:00 ET
is dated that day; 22:00 ET is 04:00 host time, or 03:00 in the weeks the European and American clocks
change apart, so 05:30 is after the cut-off in every week. It is also clear of the gateway's daily
restart (00:45 Kyiv) and weekly login (13:00 Kyiv, Sundays), and long before the US open.

**Amended 2026-10-25 by the owner: 03:30 host time, 04:30 Kyiv.** At 05:30 the broker's step ran
into IBKR's daily server resets two mornings in a row:
- 24 October: SPY's history came back empty at 07:13 Kyiv.
- 25 October: "Connectivity between IBKR and Trader Workstation has been lost" at 07:29 Kyiv.

IBKR publishes the European reset as 06:25-07:45 CET (07:25-08:45 Kyiv). North America's starts at
23:45 ET, about 06:45 Kyiv.

The owner chose 04:30 Kyiv, ahead of both, against 09:00 Kyiv after them. The cost is the cut-off
above. At 21:30 ET (20:30 in the weeks the clocks change apart) the SEC has not yet published the
day's index, so a day's filings are read the next morning, one day later than before. Nothing is
lost: the step reads every day after the last one it finished. The upgrades run at 03:00 on the host
(runbook, *Known, not fixed*), half an hour before.

## Consequences

**Positive**
- The first deployment of the agent to the host is one command, one service and one timer.
- A failed day is visible where the gateway's state already is: `systemctl status` and the journal,
  because the command exits non-zero when a source failed.
- The position cycle cannot be failed by collection — there is no shared process to fail.

**Negative**
- Iter 6's queued decision changes premise. systemd timers accept a time zone, so the hourly cycle
  could follow the same pattern; Iter 6 must now decide knowing that one mechanism already exists,
  and two scheduling mechanisms side by side would be a smell.
- A Linux-only piece. In development the command is run by hand.
- Nothing alerts on a failed day: the scorecard's "checked at" line is the only signal until Iter 7
  (`ARCHITECTURE.md` §11 R3).

**Neutral**
- The time is a deployment value, not a decision: moving it is one line in the timer, as long as it
  stays after 22:00 ET.

## Links

- PRD §6 N1, N7, §7
- sad.md §4, §7
- [0009](0009-share-the-existing-host-with-resource-limits.md) — the host this runs on
- [README](README.md) § Queued — the Iter 6 scheduler decision this reframes
