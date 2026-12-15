---
status: Accepted
owner: "Owner"
reviewers: []
updated_at: "2026-10-04"
feature_size: N/A
stage: "04-05"
ticket: N/A
feature: system
---

# 0001 — Recommend trades without executing them

- **Status:** Accepted
- **Narrowed by:** [0012](0012-read-daily-price-history-as-a-fourth-broker-method.md) (2026-10-11) — the
  connector's surface grows from three reads to four, adding daily price history. The decision —
  recommend, never execute — and its reasoning stand unchanged; only the consequence naming three
  methods is out of date.
- **Date:** 2026-07-12 (recorded post-hoc on 2026-10-04)
- **Deciders:** Owner

## Context

The agent reads a brokerage account and derives trailing-stop levels from it. The broker API it
connects to exposes order placement through the same client object as position reads — writing is
no harder than reading, and nothing in the library distinguishes them. Since the agent runs
unattended on a schedule, how much of the loop it closes had to be settled before the connector
was written.

## Decision drivers

- Quality goal 1: the agent cannot transact (`ARCHITECTURE.md` §1).
- An erroneous order costs real money; an erroneous recommendation costs the user a second look.
- Prices are sampled hourly, so the agent's view is up to an hour stale — too coarse to transact on.
- The user already places trades by hand in TWS; execution would replace a working habit, not a gap.

## Considered options

1. **Full execution** — the agent computes the stop and places the order at the broker.
2. **Execution behind a confirmation** — the agent prepares the order, the user confirms, the agent submits.
3. **Recommendation only** — the agent publishes the numbers; the user places everything by hand.

## Decision outcome

**Chosen: Option 3.** Safety is enforced by absence rather than by a flag: option 2 still requires
the write path to exist, and any write path can be reached by a defect, a bad merge or a
misconfiguration. Hourly data is also too stale to act on automatically.

## Consequences

**Positive**
- There is no order code path to audit, review or guard. The broker connector's whole surface is
  three read methods: fetch positions, fetch a quote, check health.
- The worst case of any defect is a wrong number on a dashboard.
- Combined with [0002](0002-paper-account-only.md), two independent barriers stand between a bug
  and the market.

**Negative**
- Every recommendation needs a human inside market hours. A `STOP TRIGGERED` at 10:05 waits until
  the user next looks at the dashboard.
- The system cannot protect against an overnight or pre-market gap; the user carries that risk.
- The value of the whole system depends on the user's attentiveness, which the agent cannot measure.

**Neutral**
- Adding execution later is not an incremental change: it would supersede this record and require
  its own risk review.
- The recommendations and their history stay useful either way — they are the product, not a
  by-product of execution.

## Links

- System architecture: [ARCHITECTURE.md](../../ARCHITECTURE.md) §1 (quality goal 1), §2 (constraints), §4 (solution strategy)
- Domain invariants: [CONTEXT.md](../../CONTEXT.md) § Invariants
- Original source: `CLAUDE.md` § Hard constraints, item 1
- Related ADR: [0002 — Connect only to the paper account](0002-paper-account-only.md)
