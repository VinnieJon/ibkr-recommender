---
status: Accepted
owner: "Owner"
reviewers: []
updated_at: "2026-10-11"
feature_size: L
stage: "04-05"
ticket: N/A
feature: iter4-insider-signals
---

# 0014 — Record the pass/fail line by command and version the method in code

- **Status:** Accepted
- **Date:** 2026-10-11
- **Deciders:** Owner

## Context

Measuring a class of public signals is allowed in Phase 1 only "with its rules fixed before any number
is seen and every later change recorded with its date" (`CONTEXT.md`, Out of scope). The requirements
add that no verdict is given before a line exists, and that every earlier verdict keeps the line it
was judged against (PRD AC-02). Two kinds of rule are involved: the owner's line, a single number;
and the method — the 30-day window, the entry at the next open, the size-class benchmark, the size
boundary, how the margin is computed. The local settings file is outside version control and keeps
no history.

## Decision drivers

- No silent change to the line or the method (`CONTEXT.md`; PRD AC-02).
- Auditability (`ARCHITECTURE.md` §1 goal 3): any verdict can be traced to what it was judged by.
- Changes to the method deserve the same review as any other code.

## Considered options

1. **Line by command, method in code.** The line is recorded by a command on the host that shows it,
   asks for confirmation and stores it with its date; records are never edited, only added. The
   method is a set of constants with a version number, changed only through a reviewed change. Every
   stored verdict names the line record and the method version.
2. **Everything in the settings file.** Simplest, but a value there can change without trace, and
   stored verdicts could not say what they were judged by.
3. **Everything by command.** The line and every parameter of the method as dated records. A change
   to the method would then bypass code review, and the command would have to know every parameter.

## Decision outcome

**Chosen: Option 1.** The line is the owner's judgement and changes by the owner's deliberate act;
the method is engineering and changes by review. The command follows the repair's pattern (ADR 0007):
run by hand on the host, never inside a cycle or a collection, confirmed before it writes.

## Consequences

**Positive**
- A verdict cannot drift: it is stored with its line and method, and a later change produces a new
  verdict beside the old one rather than rewriting it.
- The line's history reads as a dated list.

**Negative**
- One more operator command to build and test.
- Changing the method means a release, not a setting — deliberate friction.
- Before the first line is recorded the scorecard shows counts only — no average, no margin, no
  verdict — so that no result is seen before the line exists (`CONTEXT.md`; PRD AC-02 as amended
  on 2026-10-11). Recording the line is therefore the first step on the host.

**Neutral**
- Verdicts are stored, not recomputed on each view.

## Links

- PRD AC-02
- [CONTEXT.md](../../CONTEXT.md) § Out of scope
- [0007](0007-lower-the-peak-only-through-a-repair.md) — the command pattern this follows
- sad.md §4, §8
