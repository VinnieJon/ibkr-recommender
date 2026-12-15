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

# 0005 — Keep non-secret settings in a committed YAML example and secrets in a local env file

- **Status:** Accepted
- **Date:** 2026-07-12 (recorded post-hoc on 2026-10-04)
- **Deciders:** Owner

## Context

The agent needs two kinds of configuration. Operating parameters — trailing percentages and
per-symbol overrides, freshness thresholds, sheet names, the market window — are not secret, and
their shape is worth reviewing in version control. Credentials — the account identifier, the
spreadsheet identifier, the service-account path — must never enter it. One loading mechanism had
to serve both.

## Decision drivers

- Secrets and runtime state never enter version control (`CONTEXT.md` § Invariants).
- The shape of configuration should be diffable and reviewable (`ARCHITECTURE.md` §1, auditability).
- Business code must reach settings through one validated object, never the environment directly.
- Several settings are nested or ranged and need validation: per-symbol overrides, a two-tier
  freshness window, a market open/close pair.

## Considered options

1. **Everything in environment variables** — twelve-factor, nothing to gitignore, nothing to copy.
2. **Everything in one gitignored YAML** — one file, one format, secrets included.
3. **Split** — non-secret YAML committed as an example with the real file gitignored, secrets in a
   local env file, both merged into one validated object.

## Decision outcome

**Chosen: Option 3.** Option 1 flattens nested domain settings into strings and leaves them
unvalidated, and a per-symbol override map is awkward to express at all. Option 2 keeps secrets
safe but hides the shape of configuration from review entirely — nobody reading the repository
could tell what the agent is configurable with. The split keeps that shape in git as the example
file while credentials stay out.

## Consequences

**Positive**
- The example file is the published contract for the configuration shape, validated by the same
  code as the real file, and the test fixtures build from it — so the contract is exercised on
  every test run rather than just documented.
- One validated object crosses module boundaries; no module reads the environment.
- Secrets cannot appear in a diff, because their file is never tracked.

**Negative**
- Two files to keep aligned, and nothing checks that the real file's keys still match the example.
  They can drift apart silently until a load fails.
- Setup requires two copy steps, which the README has to spell out and a new environment has to
  remember.
- Renaming a key is a breaking change for every existing local file. This is not hypothetical: the
  `capital_trades` → `capitol_trades` rename on 2026-10-04 required editing the local file by hand.

**Neutral**
- Environment variables still override the secrets file, so a container or a service unit can
  supply credentials without one.

## Links

- System architecture: [ARCHITECTURE.md](../../ARCHITECTURE.md) §4 (solution strategy), §8 (crosscutting)
- Domain invariants: [CONTEXT.md](../../CONTEXT.md) § Invariants
- Original source: `CLAUDE.md` § Hard constraints, item 3; `README.md` § Setup and the design-decisions paragraph
