---
status: Accepted
owner: "Owner"
reviewers: ["Owner"]
updated_at: "2026-10-11"
feature_size: M
stage: "10"
ticket: N/A
feature: iter3-ibkr-connector
---

# 0010 — Read delayed market data rather than real-time

- **Status:** Accepted (by the owner, 2026-10-11)
- **Date:** decided 2026-10-05 (Iter 2, step 4), recorded 2026-10-11
- **Deciders:** Owner

## Context

Every price the agent judges — the peak, `Dist%`, the `Flag` — comes from `get_quote()`. The paper
account has no market-data subscription of its own: IBKR gives it either free **delayed** data
(about fifteen minutes behind) or the **live** account's real-time subscriptions, shared. Sharing was
offered while the paper account was set up on 2026-10-05 and deliberately left off; the connector
built in Iter 3 (t07) asks for delayed data on every connection. The choice was made in passing and
lives only in `docs/runbook.md`, while it shapes what every number on the dashboard means.

## Decision drivers

- `CLAUDE.md` § Out of scope for Phase 1: *live market data*.
- Shared real-time data reaches the paper session only while both sessions run on the same device.
  Here they never do — the gateway is on the production host, the owner trades from a browser on
  another machine — so prices would vanish exactly while the owner has the portal open
  (`docs/runbook.md`, *The missing paper account*).
- The cycle samples once an hour (`ARCHITECTURE.md` §11 R4, accepted): a price fifteen minutes old is
  inside the error the cadence already accepts.
- A stale number that looks fresh is the worst state for a screen the user sells from
  (`idea-brief.md` §8, PRD §6.1).

## Considered options

1. **Delayed data** — `reqMarketDataType(3)`: free, always available to the paper session, about
   fifteen minutes behind, with the broker's own time of the last trade.
2. **Shared real-time** — tick "share real-time market data subscriptions with paper trading" on the
   live account. Current prices, but delivered to the paper session only while both sessions run on
   one device — never the case here — so the cycle would lose its prices at the very moments the
   owner is active in the portal.
3. **Real-time for a separate live user** — a second IBKR username on the live account with its own
   paid subscription, logged in by the gateway. Current and unaffected by the owner's sessions, but it
   is live data and a live credential on a shared host — both out of Phase 1 — and a monthly fee.
4. **Prices from another source** (Yahoo via `yfinance`, already planned for earnings dates in Iter 6)
   — free and independent of IBKR sessions, but a price asked for by ticker name, not by the
   broker's instrument id, which PRD AC-01 forbids: a name can resolve to another listing.

## Decision outcome

**Chosen: Option 1, delayed data.** It is the only option inside Phase 1's scope that is available
at every cycle regardless of what the owner is doing, and the fifteen minutes it costs are small
next to the sixty-minute sampling already accepted. Option 2 fails exactly when it matters, option 3
is the live-data step itself, and option 4 breaks the instrument-identity rule.

## Consequences

**Positive**
- Free, and available whatever sessions the owner has open.
- Fewer entitlement gaps than real-time would bring — but not none: some venues want a subscription
  even for delayed data, and the broker then answers with a placeholder price. That is why AC-11's
  positive-number check stays; this record is no reason to drop it.
- The broker still reports when each price traded (`delayedLastTimestamp`, kept as `Quote.as_of`
  since t07), so a later iteration can show the age of every number.

**Negative**
- Every `Dist%` and `Flag` describes the market about fifteen minutes ago. A fall in the last quarter
  hour is seen up to fifteen minutes late, on top of up to sixty minutes of sampling.
- **The dashboard must say so** (Iter 6): prices labelled as delayed, with their time. Without that,
  this decision produces exactly the stale-number-that-looks-fresh the idea brief warns against.
- The first cycle of the day (09:30 ET) sees prices from before the open, or none.
- Easy to get subtly wrong in code: the delayed trade time arrives in a different field from the
  real-time one — the t07 review caught `as_of` always empty because of it.

**Neutral**
- Switching to real-time is one line in the connector (`reqMarketDataType(1)`) plus an entitlement.
  It belongs with the move to a live, read-only user (ADR 0002's next step), and would supersede this
  record.
- A price's age is a separate question from its source: `CONTEXT.md` has no term for "delayed" yet,
  and the Iter 6 PRD is where the dashboard's wording is decided.

## Links

- PRD: AC-01, §6.1
- SAD: sad.md §9
- Where it is applied: `src/trading_agent/ibkr/connector.py` (`_DELAYED`), t07
- Where it was first decided: `docs/runbook.md`, *The missing paper account, and the first login*
- Related ADR: [0002 — paper account only](0002-paper-account-only.md), whose next step (live,
  read-only) is where this would be revisited
