---
status: Accepted
owner: "Owner"
reviewers: []
updated_at: "2026-12-13"
feature_size: M
stage: "04-05"
ticket: N/A
feature: market-or-stock
---

# 0028 — A cash dividend lowers the peak by its amount

- **Status:** Accepted (by the owner, 2026-12-13: the rule's wording in `CLAUDE.md` and `CONTEXT.md`)
- **Date:** 2026-12-13
- **Deciders:** Owner

## Context

ADR 0003 makes the peak one-way, narrowed twice: an explicit repair may lower it (0007), and a
changed trailing percent moves the stop at once (0017). Both narrowings are acts of the user. A cash
dividend is neither the user's act nor the market's move: on the day a stock first trades without
it, the company has paid that money out, and the price opens lower by about the same amount, while
the holder has the cash.

It happened on a real holding. Say a stock trailed at 8% closes at 100.00, its peak, and the next
day first trades without a dividend of 5.00 a share. It opens near 95.00; the peak stays at 100.00,
and the stop at 92.00: 3.2% under the price instead of 8%. The dividend eats more than half the room
the trailing percent gives, though the holder lost nothing. If the stock then falls on its own, the
stop message comes long before the stop the 8% would give — near 87.40 — is reached. Some stocks pay
a few percent a quarter; most pay a fraction of one.

US brokers face the same problem with resting orders: FINRA Rule 5330 has them lower the price of an
open sell stop by the dividend on that day, unless the order is marked "Do Not Reduce".

## Decision drivers

- The market must never pull a stop down (`CONTEXT.md`); a dividend is not the market.
- The trailing percent should mean the room the user chose, from the value the user still holds.
- Every lowering of a stop is explicit and recorded, as a repair and a changed percent are.
- The agent never guesses an amount: a wrong figure moves a real stop.

## Considered options

1. **Lower the peak by the dividend per share, before tax, on the day the stock first trades without
   it, and record the change.** As FINRA Rule 5330 does for a resting sell stop.
2. **Keep the peak; let the user lower it with the repair** after each dividend that matters.
3. **Lower it by the dividend after tax.** The cash that actually reaches the user.
4. **Lower it only for dividends above a size**, a quarter of a percent, say, to spare small moves.

## Decision outcome

**Chosen: Option 1**, by the owner on 2026-12-13, with the wording of `CLAUDE.md` rule 4 and of the
`CONTEXT.md` HWM and invariant (PRD §9). Option 2 leaves the stop wrong until the user notices, and a
quarterly chore per dividend stock; it remains the fallback when the agent cannot read or trust an
amount (PRD AC-14). Option 3 makes the stop depend on the user's tax treaty, which the agent does not
know, and departs from the rule brokers follow. Option 4 adds a threshold for no gain: a small
dividend moves the stop by cents, and one rule for every dividend is easier to check.

Where the amount is read — the broker's dividend-adjusted daily history (ADR 0012) or another
record — is the architecture's choice (`sad.md`), proved on a real dividend before the code relies on
it. A peak is lowered once per dividend, only if it was first seen before that day, and before the
cycle's price is applied.
An amount above a quarter of the price, or one that looks like a split, is not applied (FINRA Rule
11140 treats a distribution of 25% or more apart). A split stays the repair's (ADR 0007).

This narrows ADR 0003 a third time: the peak's rule becomes "only rises while a position is open,
save by a cash dividend on the day the stock first trades without it". 0003 gains a third
`Narrowed by` line.

## Consequences

**Positive**
- The trailing percent keeps its meaning across a dividend: 8% is 8% of what the user still holds.
- A stop message no longer comes early on a dividend stock, as one did on a real holding.

**Negative**
- A stop can now drop without any act of the user. Each lowering is named in the day summary and on
  the Log tab (PRD AC-13), and an amount the agent cannot trust is not applied (AC-14).
- One more read of the broker's history in a cycle that finds a holding trading without a dividend.
- Dividends paid before the deploy are not caught up: a holding that paid one keeps its stop a
  little higher than this rule would.

**Neutral**
- `CLAUDE.md` rule 4 and the `CONTEXT.md` HWM and invariant change wording (approved 2026-12-13, PRD
  §9), applied with the code.

## Links

- [0003](0003-monotonic-high-water-mark.md) — narrowed · [0007](0007-lower-the-peak-only-through-a-repair.md),
  [0017](0017-a-changed-trailing-percent-moves-the-stop-at-once.md) — the earlier narrowings
- [0012](0012-read-daily-price-history-as-a-fourth-broker-method.md) — the dividend-adjusted daily
  history, one candidate source of the amount
- PRD §1 (amended), AC-11 - AC-14, N6, N7
- [FINRA Rule 5330](https://www.finra.org/rules-guidance/rulebooks/finra-rules/5330) — adjustment of
  open orders for a dividend
