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

# 0029 — Read the next dividends as a sixth broker method

- **Status:** Accepted (by the owner, 2026-12-13, with the wording of `CLAUDE.md` rule 1)
- **Date:** 2026-12-13
- **Deciders:** Owner

## Context

ADR 0028 lowers a peak by a cash dividend on the day the stock first trades without it. To do so in
that day's first cycle — before the price is offered to the peak and a Flag is judged — the agent
has to know the dividend the day before. The broker announces it: its dividend tick (generic tick
456, free with delayed data) gave the next dividend's day and amount for each stock asked on
the live gateway on 13 December, SPY's 2.26882 on 18 December among them
(`scripts/proofs/dividend_source.py`).

`CLAUDE.md` rule 1 closes the connector's surface to five reads, so that nothing order-related can
appear in it unnoticed; the fourth and fifth reads came with ADR 0012 and ADR 0027. Market-or-stock
t02 first asked the tick inside `get_quote`. Two reviews of #211 showed the cost: on the price's own
stream, an error about the tick could cost the price; on a stream of its own per holding, the waits
ran one after another out of the cycle's shared read budget, and at the session's last cycle could
leave the last holdings, the sold watch and the S&P 500 fund unpriced — the starvation the streamed
quote was built to end on 8 December.

## Decision drivers

- No order code, ever (ADR 0001): a new method is a read, named in rule 1.
- A dividend's read never costs a price: it comes after every price of the cycle, on a budget of its
  own.
- Known the day before, so the first cycle of the day can use it.
- Cheap: once a day, a few seconds at most.

## Considered options

1. **A sixth read, `get_dividends(instrument_ids)`:** at the session's last cycle, after every price,
   one stream of the dividend tick per stock asked, all open at once, one wait of at most a few
   seconds on its own budget, each stream cancelled; the next dividend per stock, or none.
2. **The tick inside `get_quote`**, per holding (#211 as first reviewed): no rule change, but either
   the price at risk or the read budget starved.
3. **No advance read:** each morning, every holding's daily history, and a dividend found only on its
   day from the history against the quote's previous close — 5-10 s every day, and whether the
   broker's history is restated by the first cycle is unknown until 18 December; if not, a large
   dividend gives a false stop message that morning.

## Decision outcome

**Chosen: Option 1**, by the owner on 2026-12-13, with `CLAUDE.md` rule 1 reading: "The IBKR
connector exposes ONLY: `get_positions()`, `get_quote()`, `health_check()`, `get_daily_history()`,
`get_fills()`, `get_dividends()`. All six are reads; `get_fills()` reads the account's own filled
trades of the day — what was already done, never what to do; `get_dividends()` reads the next
dividend the broker announces for each stock asked." Applied with the code (market-or-stock t05).

What it reports is the broker's word, never judged in the connector: whether an amount lowers a peak
is ADR 0028's rule, which applies it only when the exchange's own previous close agrees on the day.
A refusal, silence or an empty tick for one stock is that stock's none, logged, and costs nothing
else.

## Consequences

**Positive**
- The first cycle of a dividend's day knows the amount before it judges the peak.
- No price is ever waited for behind a dividend.

**Negative**
- A sixth method on the connector's surface, and one more contract to keep (connector-surface.md).
- A dividend announced after the last cycle of the day before is not known in time (sad.md R2).

**Neutral**
- `CLAUDE.md` rule 1 changes wording (approved 2026-12-13), applied with the code.

## Links

- [0001](0001-recommend-without-executing.md) — the reason the surface is closed
- [0012](0012-read-daily-price-history-as-a-fourth-broker-method.md),
  [0027](0027-take-each-sale-from-the-brokers-record-of-fills.md) — the fourth and fifth reads
- [0028](0028-a-cash-dividend-lowers-the-peak.md) — what the dividend is read for
- sad.md §2, §4, R1, R2 · PR #211 and its two reviews
