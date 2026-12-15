---
status: Accepted
owner: "Owner"
reviewers: []
updated_at: "2026-12-13"
feature_size: M
stage: "04-05"
ticket: N/A
feature: portfolio-progress
---

# 0027 — Take each sale from the broker's record of filled trades

- **Status:** Accepted (by the owner, 2026-12-05); in effect once a weekday trial shows a real fill (the user's next trade)
- **In effect:** from 2026-12-13, by the owner's decision, without waiting for the trial: real
  sales had gone unseen because the read was held back. The trial's questions (sad.md R3) are
  answered by the first real fill instead: a fill the agent's user does not see shows as a holding gone with no sale, and the typed price and
  the statement stay the fallback
- **Date:** 2026-12-05
- **Deciders:** Owner

## Context

Since 5 December the agent reads the live account (ADR 0026). After each sale the user still types
two numbers on `Mine`, the average cost and the sale price net of commission, before the watch can
start (ADR 0024); the profit on `Positions` rests on costs typed by hand (ADR 0016); and nothing shows
profit over time or what a stop did. The portfolio-progress PRD (approved 2026-12-05) wants nothing
typed after a sale and a profit that agrees with the broker's statement. The broker knows each sale,
its commissions and its realized profit; on the paper account those were a copy made by hand, now
they are the user's own. Reading them is a new kind of read: `CLAUDE.md` rule 1 lists four.

## Decision drivers

- Nothing typed after a sale (PRD §2, KPI "numbers typed per sale" 2 → 0).
- The broker's numbers, untouched: realized profit to the cent (PRD N2), the total within 1 $ of the
  statement (N3).
- Read-only: no order path in code (ADR 0001); the gateway's `ReadOnlyApi=yes` stays the barrier
  (ADR 0026).
- No new outside service or secret (system quality goals; ADR 0005).

## Considered options

1. **Keep typing on `Mine`** — the cost and the sale price after each sale, as ADR 0024 does.
2. **The broker's reporting service** — a report of trades fetched each day over the internet with a
   token: the whole history and the realized profit, but a new outside service and a new secret.
3. **The infer-from-quotes way** — a holding gone means sold at the agent's last price: no new read,
   but a delayed price, not the fill, and no commission or realized profit.
4. **The gateway's record of filled trades** — read each cycle through the connection the cycle
   already holds: each fill with its commission and the broker's realized profit; the current day
   only.

## Decision outcome

**Chosen:** option 4, with typing kept as the fallback for a sale the record no longer shows. Of the
options that give the broker's own figures, it is the one with no new service or secret; its one-day
memory is met by reading every cycle and asking only for what was missed (PRD AC-06). It takes
effect once a weekday trial shows a real fill through the agent's IBKR user — with its commission
and realized profit, and for a trade the user placed under their own login (the trial of 5 December
was a Saturday: the read was accepted, the record empty).

What it changes:
- **A fifth read**, `get_fills()`: the account's filled trades of the day, with their commissions and
  the broker's realized profit. It only reads; nothing places, changes or cancels an order. Rule 1 of
  `CLAUDE.md` is reworded to name it (the owner's wording, below).
- **ADR 0024 amended:** a watch begins from the broker's sale, with the broker's price and cost; a
  sale price typed on `Mine` is used only when no sale was found, and the broker's wins when both
  exist; `no` in `Sold at` ends a watch, and no new watch of that stock begins while it stands.
- **ADR 0016 amended:** `Mine`'s `Avg Cost` is no longer read, and `Sold at` is read with or without
  it; `Positions`' cost column is written by the agent, the broker's average cost, instead of the
  template's formula over `Mine`; a seventh tab, `Progress`, is written values only, its charts the
  template's.
- **The sales before the switch** come from the broker's activity statement, imported once by a
  command the user runs on the host.

`CLAUDE.md` hard constraint 1, approved verbatim by the owner on 2026-12-05, applied with drop 1's code:

> 1. **NO ORDER EXECUTION.** No `place_order`, `placeOrder`, `submit_order`, or any equivalent
>    anywhere in the codebase. The IBKR connector exposes ONLY: `get_positions()`, `get_quote()`,
>    `health_check()`, `get_daily_history()`, `get_fills()`. All five are reads; `get_fills()` reads
>    the account's own filled trades of the day — what was already done, never what to do. If you
>    catch yourself writing order logic — STOP.

## Glossary terms

Approved by the owner on 2026-12-05, all of them, from a condensed preview of each; the full
sentences below are shown to the owner again when they are applied to `CONTEXT.md` with the code
that makes them true (drop 1: *sale*, *realized profit* and the four reworded; drop 2: the rest).

> NEW
> - **Sale** — a stock sold in the account, as the broker's record of filled trades shows it on its day: one or more fills, with their commissions and the broker's realized profit; full when the account no longer holds the stock, a part when it holds fewer shares. NOT the agent's last price for the stock, and NOT a value typed on Mine, which stands in only when the record no longer shows the sale.
> - **Realized profit** — the broker's own figure for a sale: what it brought over the cost, commissions included. NOT recomputed by the agent: it adds the broker's figures up and never replaces them.
> - **Profit held** — a holding's closing price less the broker's average cost, times the quantity held. NOT realized: it moves with the price until the stock is sold.
> - **Portfolio return** — the holdings' change from session to session, chained: each session, the shares held at the previous close valued at this close against that close. NOT the profit in dollars, and not moved by buying or selling: a purchase counts from the next session.
> - **Benchmark** — the S&P 500, as its fund's price over the same sessions, without dividends, as the profit is. NOT a target, and NOT a suggestion to buy the fund.
> - **Verdict** — what a full sale saved or cost: its sale price less the close 20 sessions after it, or less the re-buy price if the stock was bought back sooner, times the quantity sold; fixed then, "pending" before. NOT a judgement of the stock or advice: it measures one exit after the fact.
> - **Stop sale** — a full sale at or below the agent's recommended stop at its last reading, plus 1%; the rest are manual sales. NOT reported by the broker, which does not say which order sold the stock: the agent infers it from its own stop.
>
> REWORDED
> - **Mine** — the dashboard tab the user keeps: per symbol a note and, if wanted, a trailing percent; for a stock sold, `no` to stop its watch, or its sale price when the agent found no sale. NOT an agent output: the agent never writes it and reads from it only the trailing percent and `Sold at` (ADR 0024, 0027).
> - **Watch after sale** — the agent's following of a stock the user sold, begun by the sale itself, until the user types `no` in its `Sold at` or the stock is held again (ADR 0024, 0027). NOT a position: nothing is held, and no peak or stop is kept for it.
> - **Sale price** — a sale's price net of commissions, from the broker's record of filled trades; typed on Mine as `Sold at` only when the record no longer shows the sale. NOT the agent's last price, a delayed one read at the cycle's hour, which may differ.
> - **Profit per share** — the sale price less the broker's average cost at the last reading that listed the stock. From 4% of the re-entry level up, the suggested trailing percent keeps a re-buy's loss at the level within it. NOT the profit of a whole position, which is the sale's realized profit.

## Consequences

**Positive**
- Nothing typed after a sale the record shows; the price, commission and realized profit are the
  broker's.
- The watch starts after every sale, so no sale is forgotten; a `no` drops one for good.
- The progress tab rests on the broker's numbers, which makes its total checkable against the
  statement.

**Negative**
- The record holds one day: a sale after the session's last cycle, or on a day the agent did not run,
  needs the typed fallback.
- A fifth read widens the connector's surface; the test that fixes its methods grows by one name.
- Every sale starts a watch: more rows on `Sold` until the user types `no`.

**Neutral**
- The reporting service (option 2) stays open if the one-day record proves too short; it would need
  its own record for the new service and its secret.
- Positions' template moves to version 2; the owner changes its cost column once.

## Links

- PRD: ../features/portfolio-progress/PRD.md (AC-02 - AC-08, AC-17, AC-18; N2 - N4)
- SAD: ../features/portfolio-progress/sad.md §2, §4, §9
- Related ADR: [0001](0001-recommend-without-executing.md), [0016](0016-write-one-spreadsheet-and-read-one-column-of-it.md), [0024](0024-suggest-a-re-entry-after-a-sale.md), [0026](0026-read-the-live-account-through-its-own-user.md)
