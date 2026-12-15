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

# 0008 — Do not add a switch that runs the agent without the broker

- **Status:** Accepted
- **Date:** 2026-10-04
- **Deciders:** Owner

## Context

During development the gateway is not always running, and a cycle that cannot reach it fails
(PRD AC-02). A natural convenience would be a configuration switch that turns the broker off and
lets the agent fall back to the hand-typed seed list, so a developer can exercise a cycle with no
gateway at all. Whether that switch exists has to be decided before the module is written, because
it changes what "a successful cycle" means.

## Decision drivers

- Quality goal 1 (`ARCHITECTURE.md` §1): safety outranks convenience, and the dashboard is a screen
  the user sells from.
- `ARCHITECTURE.md` §11 R3: nothing watches the agent, so a wrong mode would not announce itself.
- The environment rule was relaxed on 2026-10-04 to permit a hand-started local gateway, which
  removes most of the need this switch would serve.
- `CONTEXT.md` gives the seed list a development-only role and states it never filters what the
  broker reports.

## Considered options

1. **No switch** — a cycle that cannot reach the broker fails, in every environment.
2. **A switch with loud marking** — the fallback exists, and every row and every cycle it produces
   is marked as not coming from the broker, all the way to the dashboard.
3. **A plain switch** — the fallback exists and the data looks like any other data.

## Decision outcome

**Chosen: Option 1.** A switch left on in production would publish hand-typed numbers on the screen
the user trades from — the same failure shape as a stale price presented as current, which is why
the "serve the last good snapshot" approach was parked in the idea brief. Option 2 removes that
specific danger but adds a second data provenance that every downstream component, through to the
dashboard, would have to carry and display correctly; that is a large surface for a convenience
whose need was just removed by permitting a local gateway. Option 3 is Option 2 without the
mitigation and is not seriously considered.

## Consequences

**Positive**
- There is exactly one source of portfolio data, so no component downstream has to ask where a
  number came from.
- A failing cycle during development is honest feedback that the environment is incomplete.
- Nothing can be left in a mode that fabricates a portfolio.

**Negative**
- Developing anything downstream of the connector requires a gateway running locally. That is a
  real friction, newly acceptable only because the rule changed on the same day.
- A deliberately gateway-less run is indistinguishable from a broken one in the run record, so
  development produces failed-cycle noise that a reader of the records later has to interpret
  (`PRD.md` §8).

**Neutral**
- If that noise becomes a genuine problem, the answer is more likely a development-only entry point
  that does not record a cycle at all, rather than a mode inside the production path. That would be
  a new decision superseding this one.

## Links

- Feature SAD: sad.md §4
- Requirements: PRD.md §3 Non-goals, AC-02, §8
- Idea brief: idea-brief.md §7 Approach C (parked for the same reason)
- Glossary: [CONTEXT.md](../../CONTEXT.md) — *seed position*
- Related ADR: [0002 — Connect only to the paper account](0002-paper-account-only.md)
