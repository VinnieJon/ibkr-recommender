---
status: Accepted
owner: "Owner"
reviewers: []
updated_at: "2026-11-17"
feature_size: M
stage: "04-05"
ticket: N/A
feature: candidates-additions
---

# 0025 — Compare a candidate's earnings with an outside estimate, refreshed after each report

- **Status:** Accepted (by the owner, 2026-11-17)
- **Date:** 2026-11-17
- **Deciders:** Owner

## Context

The owner asked on 16 November for a conclusion from each candidate's reports, such as how
investors would probably take them. A forecast was ruled out (Candidates AC-16); the owner chose
facts and a count by a stated rule, and on 17 November that the first fact be earnings per share
against the analysts' estimate — what most often moves a stock on a report day. Two records stand in
its way:

- ADR 0020 and Candidates AC-06: every figure on the Candidates tab is traced to its filing, "no
  figure appears without its filing". No filing holds an analysts' estimate. And the estimate is on
  the "adjusted" basis analysts use, which a filing's earnings per share is not; compared with the
  filing's figure, a one-off charge would read as a miss. So the reported figure must come from the
  same source as the estimate: two figures not from a filing.
- Candidates AC-11: a row's figures stay those of the selection day. A conclusion is worth having
  only for the latest report, which can come any day of the month.

## Decision drivers

- The owner's choices of 16 and 17 November (PRD §1): EPS against the estimate; the conclusion after
  each new report; the count "of 3", with margins, never a rating.
- Traceability stays the rule: what cannot be traced to a filing must at least name its source and
  when it was read.
- Free sources only; the key already held for the earnings calendar (Iter 6).

## Considered options

1. **EPS and its estimate from Alpha Vantage, named, beside the filing's revenue and margin; the
   report columns refreshed by the daily watch.**
2. **EPS from the filing against EPS a year before** — every figure stays a filing's. Rejected by the
   owner on 17 November: it says nothing of what the market expected.
3. **The estimate from Alpha Vantage against the filing's EPS** — one outside figure, not two. The
   bases differ: a write-down or a tax gain would read as a miss or a beat.
4. **No refresh: the conclusion of the report before the selection only.** Keeps AC-11 whole, but a
   conclusion up to three months old, and rows of the same list on different reports.

## Decision outcome

**Chosen: Option 1.** On the Candidates tab:

- earnings per share and its estimate come from Alpha Vantage, each shown with "Alpha Vantage" and the
  day read; every other figure keeps its filing, as ADR 0020 requires;
- only a ticker is sent, with the key the collection already uses;
- the report columns — the quarter, its announced and filed days, the three facts and the count — are
  worked out on selection day and again when the daily watch finds a new 10-Q or 10-K, an amendment
  that changes a fact, or a figure or estimate that was pending; every other column stays the
  selection's;
- nothing in a conclusion chooses, ranks or drops a candidate, and nothing says buy, sell, a score, a
  rating or a forecast (PRD AC-08).

ADR 0020 stands otherwise: the selection is shown unmeasured, and its tab says so.

## Consequences

**Positive**
- The user sees how each candidate's latest report went without opening it: on the tab from the
  first cycle after the daily watch reads it — the weekday evening, 16:45 Kyiv — and in that
  evening's day summary.
- The two outside figures are compared on one basis, so a one-off item does not fake a miss.

**Negative**
- Two figures on the tab cannot be checked against a filing in one click — only against the source,
  whose estimate may differ from another provider's (Zacks gave 0.93 where others gave 0.95 for one
  quarter, idea-brief §6).
- A dependence on a free plan that could change: the facts then read "no estimate", and the rest
  stands.
- A row now mixes dates: the selection's figures and a later report's. Each block shows its own.

**Neutral**
- No new secret, service, unit or timer; Alpha Vantage requests rise from one a day to at most 23.
- The count is a rule's output, not Claude's: Candidates AC-16, on Claude's notes, is untouched.

## Links

- PRD §1, AC-06, AC-11, AC-14, AC-15 · sad.md §2, §9
- [0020](0020-show-a-selection-whose-edge-is-not-measured.md) · [0016](0016-write-one-spreadsheet-and-read-one-column-of-it.md) · Candidates PRD AC-06, AC-11
