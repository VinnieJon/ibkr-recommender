---
status: Accepted
owner: "Owner"
reviewers: []
updated_at: "2026-10-04"
feature_size: M
stage: "04-05"
ticket: N/A
feature: iter3-ibkr-connector
---

# 0006 — Connect to the broker once per cycle and disconnect

- **Status:** Accepted
- **Date:** 2026-10-04
- **Deciders:** Owner

## Context

The agent reads the portfolio once an hour. The broker is reached through a gateway that holds a
session, and a client library that keeps a long-lived connection with its own callbacks and
heartbeats. Today the agent is a job: it starts, does one cycle, and exits with a status. Whether
the connection outlives a cycle has to be settled before the module is written, because it decides
the process model.

## Decision drivers

- The process runs and exits (`ARCHITECTURE.md` §4): there is nothing to keep a connection in.
- Reconnection is the part of such an integration most likely to be wrong and least likely to be
  noticed, and nothing watches the agent yet (`ARCHITECTURE.md` §11 R3).
- Hourly cadence: a few seconds of connection setup is a rounding error against a 60-second read
  budget inside a 3600-second cycle (PRD §6).
- Quality goal 3, auditability: a cycle that owns its whole connection has no state inherited from
  an earlier cycle to explain.

## Considered options

1. **Connect per cycle** — connect, probe, read, disconnect, every cycle.
2. **Persistent connection** — connect once, keep it alive across cycles, reconnect on drop.
3. **Lazy persistent** — keep the connection if the process happens to live on, reconnect when it
   is found dead.

## Decision outcome

**Chosen: Option 1.** It matches the process the agent actually is. Option 2 would require the
agent to become long-lived now, two iterations before the scheduler that would justify it, and
would add reconnection logic whose failures are silent in a system with no monitoring. Option 3 is
Option 2 with the decision deferred into the code, which is worse than either.

## Consequences

**Positive**
- No reconnection logic, no heartbeat, no stale-session handling, nothing to get wrong between
  cycles.
- Each cycle is independently explainable, which is what the run record is for.
- The process model stays as it is; the scheduler iteration can revisit this with evidence.

**Negative**
- Connection setup is paid every hour. If the broker penalises repeated logins — a limit that would
  only show up in production, where nothing is watching yet — this is where it would hurt
  (`sad.md` §11 R4).
- Per-cycle latency is higher than it needs to be. Irrelevant at an hourly cadence, and a reason to
  revisit if the cadence ever tightens.

**Neutral**
- Moving to a persistent connection later is a change inside this module plus the orchestration
  step that calls it. It would supersede this record; the three operations it exposes do not change.

## Links

- Feature SAD: sad.md §4, §6
- Requirements: PRD.md §6 (timeouts), AC-02
- System architecture: [ARCHITECTURE.md](../../ARCHITECTURE.md) §4, §11 R3
- Related ADR: [0001 — Recommend trades without executing them](0001-recommend-without-executing.md)
