---
status: Accepted
owner: "Owner"
reviewers: []
updated_at: "2026-10-24"
feature_size: M
stage: "04-05"
ticket: N/A
feature: candidates
---

# 0020 — Show a selection whose edge is not measured

- **Status:** Accepted (by the owner, 2026-10-23)
- **Date:** 2026-10-24
- **Deciders:** Owner

## Context

Iter 4 measured a signal before it was shown. The pass/fail line came first, then a versioned
method, then a verdict (ADR 0014). Both signal classes came back empty:
- insider purchases: *cannot tell yet*, a lead of −0.16% ± 1.10% (t26);
- congressional trades: no lead (Iter 4 O21).

The owner then asked for something else (Candidates idea brief §1): to find companies by the
established checks for judging a company. The agent's job is gathering and summing up; the owner
did not ask for that hypothesis to be tested. A check on history would be underpowered anyway.
Free SEC data gives about 14 yearly groups, so a margin of about ±3% a year, against a realistic
edge of 1–3% (research §3).

## Decision drivers

- The owner's need: a way to find companies at all.
- Honesty: nothing on the dashboard may look like a verdict it is not (`ARCHITECTURE.md` §1).
- Traceability in place of a measurement: what cannot be proved should at least be checkable.

## Considered options

1. **Show the selection as established practice, unmeasured,** with every figure traced to its
   filing and the tab saying what it is not.
2. **Measure it first, as Iter 4 did.** About 14 yearly groups, likely *cannot tell yet* again, and
   weeks of pricing.
3. **Show nothing until something is proved.** The dashboard stays without ideas.

## Decision outcome

**Chosen: Option 1**, by the owner on 2026-10-23. The selection is shown on its own tab, which
opens with:

> "Companies that passed established checks, cheapest first. Not advice, and not measured against
> the market."

It is never placed beside a stop's flag, and no ranking claims more than "cheapest first". Each
month's selection is kept, so it can be looked back at, but it is never scored.

## Consequences

**Positive**
- The owner gets a short list where there was none, built from the practice they asked for.
- Every figure can be checked against its filing in one click.

**Negative**
- Nothing says the list does better than the market, and the tab must keep saying so.
- A rule kept without a verdict can stay wrong for long. Its thresholds are settings, and the
  owner revisits them after the first selections.

**Neutral**
- ADR 0014's measure-first rule still governs any signal the agent *judges*. This list is not
  judged.

## Links

- Candidates PRD · sad.md ·
  research
- [0014](0014-record-the-line-by-command-and-version-the-method-in-code.md) ·
  [0018](0018-judge-opportunistic-purchases-by-their-lead-over-routine-ones.md)
