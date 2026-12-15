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

# 0016 — Write values to one spreadsheet and read one column of it

- **Status:** Accepted (by the owner, 2026-10-18)
- **Date:** 2026-10-18
- **Deciders:** Owner

## Context

Every integration so far reads: the broker, the SEC, the House, the free price source.
`CONTEXT.md` holds that "every external integration is read-only unless a recorded decision says
otherwise", and `CLAUDE.md` rule 5 the same. Iter 6 publishes to the user's Google spreadsheet —
the agent's first write outside the host — and, by the owner's choice of 2026-10-18, reads each
stock's trailing percent from the user's own tab, `Mine` — the first value the agent takes from
outside that changes what it recommends. The same spreadsheet holds the user's real cost and notes,
and the service account's key, if leaked, opens all of it.

## Decision drivers

- The user's cells — formats, formulas, `Mine` — are never changed by the agent (PRD AC-14).
- Text from outside sources must never become a formula that could read `Mine` and send it out (AC-15).
- A value typed by the user is checked, never obeyed as a command (`CLAUDE.md`, out of scope).
- A broken tab must not hold back the stops (AC-12).

## Considered options

1. **Write values only, in ranges a template contract fixes, one atomic request per tab; read only
   `Mine`'s symbol and percent columns.**
2. **Let the agent own the whole spreadsheet** — formats and formulas included — and keep the user's
   cost and percent in the host's settings.
3. **Read the whole of `Mine`** and compute P&L in the agent.

## Decision outcome

**Chosen: Option 1.** The agent's power over the spreadsheet is the narrowest that still publishes:
values as typed numbers and strings — never text to be parsed, so never a formula — in its own
ranges, on five tabs addressed by id, each written whole in one request that Google applies all or
nothing. It reads the tabs' names; the header row of each of its tabs, so that a column the user has
moved stops that tab's write instead of shifting it; and from `Mine` two columns, the symbol and the
percent, found by their headers. The percent is refused unless it is a number from 1 to 50 beside a
held symbol, and every change it makes is recorded and shown (ADR 0017). The client asks for the spreadsheets scope only. Option 2
would take the template from the user and put the percent back on a server the user does not use;
Option 3 would bring the user's cost and notes into the agent for nothing it needs.

## Consequences

**Positive**
- A test can hold every write to the contract's ranges: "writes outside the agent's ranges: 0".
- The user keeps the look, the formulas and their own numbers.
- Nothing typed in the spreadsheet can make the agent do anything but use another percent.

**Negative**
- The service account is an editor of the whole spreadsheet: a leaked key reads the user's cost and
  notes too. Mitigated by mode 600 on the host, a yearly replacement and Google's own disabling of
  exposed keys; not prevented.
- A valid typo — `1.2` for `12` — moves a stop; it is shown at once, not caught.
- The template becomes a contract: a column the user moves on an agent tab stops that tab's writes,
  refused before writing and named on the run, until its header matches the contract again.

**Neutral**
- The first input from outside is a value, not a command; inbound commands stay out of scope
  (`CLAUDE.md`, wording approved 2026-10-18).

## Links

- PRD AC-04 - AC-06, AC-12, AC-14, AC-15, §6.1
- sad.md §3, §8 · research.md §2
- [0017](0017-a-changed-trailing-percent-moves-the-stop-at-once.md) — what a changed percent does
