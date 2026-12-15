---
status: Accepted
owner: "Owner"
reviewers: []
updated_at: "2026-10-22"
feature_size: M
stage: "04-05"
ticket: N/A
feature: iter4-insider-signals
---

# 0018 — Judge opportunistic purchases by their lead over routine ones of the same months

- **Status:** Accepted (by the owner, 2026-10-22)
- **Date:** 2026-10-22
- **Deciders:** Owner

## Context

Method version 1 judged opportunistic insider purchases by their own average outcome: the stock's
change over 30 days less its size class's index fund. Routine purchases — insiders who bought in the
same calendar month three years running — were the control. They carry no news, so they should
average about zero. If they did not, PRD AC-05 withheld the verdict as "measurement suspect: the
control group moved".

On the host's first full history the control moved. The verdict formed on 22 October 2026 at 08:20
Kyiv covered 129 months, living companies only:

| | Signals | Average | Margin (95%) |
|---|--:|--:|--:|
| Opportunistic | 8,289 | +0.63% | ±0.82% |
| Routine (the control) | 7,345 | +1.14% | ±0.82% |

Including companies that no longer trade, the routine average was +0.91% ± 0.74%. The first verdict
on 18 October had covered 71 months and read "cannot tell yet": opportunistic +1.22% ± 1.07%,
routine +0.70% ± 0.97%. The paid price plan (t25) then priced the older years.

The control's move has candidate causes, none of them measured:
- Insiders tend to buy after a fall, and a fallen stock often recovers part of it within a month,
  whoever bought it.
- The small-company index fund is not the very small companies many insiders buy into.
- Living companies are survivors.

Whatever the cause, a drift that affects every insider purchase alike says nothing about whether
opportunistic ones are better.

## Decision drivers

- An honest verdict (`ARCHITECTURE.md` §1, sad.md §1). A measure whose control moved cannot say
  "works", and must not say so by accident.
- Rules are fixed before results, and every change is versioned and dated (`CONTEXT.md`, ADR 0014).
  This change comes after a result, so it must be stated as such.
- No new data source and no new prices for the change: the paid month is temporary (t25).

## Considered options

1. **The lead over routine purchases of the same months.** In each calendar month and size class
   that has both labels, take the opportunistic average less the routine average. Each difference
   is weighed by its thinner side, `n·m / (n + m)`: 300 opportunistic signals against one routine
   weigh about as much as two against two, because the difference rests on that one. Each month is
   one observation of the margin, as in version 1, and Student's t is used. The verdict judges
   this lead against the line.
2. **A better benchmark.** Match each signal with companies of its own size and its own recent move.
   This needs prices for a universe of companies the agent does not hold: a new source or months of
   pricing. And since the cause is unknown, the match might fix the wrong thing.
3. **Find the cause first.** Break the control's +1.1% down by year, size and the fall before the
   purchase, then choose a method. This delays the verdict and still ends in a method change.
4. **Keep version 1's verdict as final.** "Measurement suspect" says neither that the signal works
   nor that it does not, so Iter 4's question would stay unanswered.

## Decision outcome

**Chosen: Option 1**, by the owner on 2026-10-22, as method version 2. The 2012 study behind these
labels reported routine buys beside opportunistic ones as their contrast: 0.09% against 0.72% a
month (research §5). Version 2 makes that contrast the measure.

The owner's line is unchanged: +0.25% over 30 days, recorded on 17 October. From version 2 the
lead must clear it with its margin included.

**The change follows a seen result.** It was chosen while version 1's numbers showed opportunistic
purchases *behind* routine ones, by about 0.5%, so it cannot have been picked to bring "works"
closer. It is recorded here, the version rises, and version 1's verdicts stay stored beside the
new ones (ADR 0014).

The verdict branches become: no line, counts only; the lead's margin reaching the line, or no month
with both labels, cannot tell yet; the lead wholly above the line, works; wholly below, does not
work. "Measurement suspect" is no longer formed. It stays a stored value, because version 1's
verdicts hold it.

Version 2 changes no rule a signal is derived by, so its verdicts read version 1's labels,
exclusions and signals as they stand (`scoring.method.SIGNALS_VERSION`). Nothing is derived or
priced again.

## Consequences

**Positive**
- A drift every insider purchase shares cancels, whatever its cause, and so does a month in which
  the whole market moved, which takes that month's swing out of the margin.
- Comparing within a size class keeps a different large/small mix between the labels out of the
  lead.
- It needs nothing new: no source, no prices, no re-scoring. `disclosures.db` version 3 adds one
  table, `verdict_leads`.
- The scorecard still shows each label's own average against its index, so the control's move stays
  visible rather than hidden.

**Negative**
- What differs between the labels beyond size is not removed. If routine insiders cluster in some
  kinds of company, such as banks whose directors buy every year, the lead carries that difference.
  On 22 October the averages alone put the opportunistic signals about 0.05% ahead in small
  companies and about 3.6% behind in large ones.
- The lead answers "better than an insider buying out of habit", not "better than the market". With
  both averages below zero, a lead above the line would read "works" even though following the
  purchases lost against the index. The averages beside it say so, and Iter 5 would have to read
  both.
- Months and size classes with only one label drop out of the lead, and the scorecard says how many
  signals of each label were compared.
- A version 2 verdict cannot be compared with a version 1 verdict one to one.

**Neutral**
- `CONTEXT.md` (*Scorecard*, *Pass/fail line*) and PRD AC-05 change wording. AC-05 is amended with
  its date.
- The next collection after the deploy forms the first version 2 verdict. Until then the scorecard
  shows version 1's verdict as it was formed.

## Links

- [0014](0014-record-the-line-by-command-and-version-the-method-in-code.md): the line by command,
  the method versioned in code.
- PRD AC-05 ·
  sad.md §8 ·
  [data-model.md](../modules/signals/features/iter4-insider-signals/data-model.md) § `disclosures.db` version 3 ·
  t26

## Refined in review, before release (2026-10-22)

The first draft weighed each month by its opportunistic signals alone and compared whole months.
The review of PR #94 found two faults, each shown on the draft's own code:

1. **A month with a thin control narrowed the margin wrongly.** In a simulation with no real lead,
   one month had 300 opportunistic signals against 1 routine, and eleven months had 10 against 10.
   The 95% interval missed zero in 24.6% of 2,000 trials, not 5%. Weighed by the thinner side, the
   miss rate is 3.2%. In eight cases simulated, it is 5.1% or less, including 129 months of varied
   counts like the host's.
2. **Pooling the sizes let their mix into the lead.** Within large and within small companies the
   two labels were alike. But the opportunistic signals were mostly small and the routine ones
   mostly large, and the pooled lead came out at −7.2%, "does not work". Compared within each size
   class, it is zero.

Both are fixed above. The decision itself is unchanged.
