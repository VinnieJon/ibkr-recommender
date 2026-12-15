---
status: Accepted
owner: "Owner"
reviewers: []
updated_at: "2026-11-16"
feature_size: S
stage: "04-05"
ticket: N/A
feature: post-sale-watch
---

# 0024 — Suggest a re-entry after a sale, and read the cost and sale price on `Mine`

- **Status:** Accepted (by the owner, 2026-11-16)
- **Date:** 2026-11-16
- **Deciders:** Owner

## Context

The first stop on a real holding fired and the user sold the stock. The user asked whether
the agent would recommend buying it back; it cannot — every recommendation so far concerns a stock
already held: its stop, or a look at a company (the monthly selection, ADR 0020). The post-sale watch
(PRD, approved 2026-11-16) suggests a re-entry level and the trailing percent that keeps a re-buy's
loss within the sale's profit. Two records stand in its way:

- ADR 0001 — the agent recommends and never trades. A suggestion to buy is a recommendation, but a new
  kind, and the first that could be read as an instruction to spend money.
- ADR 0016 — the agent reads one column of `Mine`, the trailing percent, with the symbol beside it.
  The watch needs the user's real average cost and sale price, which only the user knows: the paper
  account's prices are not the live account's (ADR 0002).

## Decision drivers

- The user's own choice of 16 November: trend logic, the profit as a ceiling, the user types the two
  numbers (PRD §1).
- Recommender mode stays whole: nothing that places, prepares or sizes an order.
- Every value taken from outside is checked, refused with its reason or taken, and recorded (ADR 0016).

## Considered options

1. **Suggest a level and a stop, reading two more columns of `Mine`** for stocks with a sale price.
2. **Show the watch on the tab only, never message a suggestion** — the user reads the numbers and
   decides. Keeps the agent further from "buy", but loses the signal the user asked for.
3. **Point the user to the broker's own buy trailing order** and only compute the percent — no watch.
   The broker knows nothing of the profit; the order executes, which the user does not want unseen.
4. **Use the agent's own last price as the sale price**, reading nothing new. Rejected by the owner:
   paper and live prices differ, and the error is a large share of a small profit.

## Decision outcome

**Chosen: Option 1.** The agent may suggest a re-entry after a sale the user records on `Mine`, on
these terms (PRD AC-11):

- it says "if you buy", never "buy" or "buy now";
- it names no number of shares, and states the limit's conditions — near the level, no more shares
  than were sold, a gap can take more — never "safe" or "no risk";
- it carries no link or button that could place an order.

`Mine` is read for its `Avg Cost` and `Sold at` columns of rows with a sale price, each value checked
and refused with its reason or taken, as the trailing percent is. ADR 0016 stands otherwise: the agent
never writes `Mine` and reads nothing else of it.

## Consequences

**Positive**
- The user hears of a turn after a sale without watching, with a stop that respects the profit.
- The agent's recommendations stay advice; the order is still the user's, typed by hand.

**Negative**
- The agent's first suggestion to buy: a rule with no measured edge, by the user's choice of
  established practice (23 October) — as ADR 0020 records for the selection.
- More of the user's tab is read: a typo in a sale price could set a wrong limit, which the 20% check
  against the agent's own price and the told-once refusal guard against.

**Neutral**
- No new broker method: the four reads stay four (`CLAUDE.md` hard constraint 1).
- A typed value starts a watch, but stays a value the agent checks, not a command (`CLAUDE.md` out of
  scope: inbound commands).

## Links

- PRD §1, AC-07, AC-11 · sad.md §2, §9
- [0001](0001-recommend-without-executing.md) · [0016](0016-write-one-spreadsheet-and-read-one-column-of-it.md) · [0020](0020-show-a-selection-whose-edge-is-not-measured.md)
