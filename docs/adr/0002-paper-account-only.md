---
status: Superseded
owner: "Owner"
reviewers: []
updated_at: "2026-10-04"
feature_size: N/A
stage: "04-05"
ticket: N/A
feature: system
---

# 0002 — Connect only to the paper account

- **Status:** Superseded by [0026](0026-read-the-live-account-through-its-own-user.md) on 2026-12-05
- **Date:** 2026-07-12 (recorded post-hoc on 2026-10-04)
- **Deciders:** Owner

## Context

The broker gateway serves the live account and the simulated one on separate ports, with
separate account identifiers, from the same credentials. The agent authenticates as the user and
reads positions. Phase 1 is a first build with no verification history behind it: there is no test
plan and no integration has yet been exercised against real data. Which account the agent may see
had to be fixed before the connector existed.

## Decision drivers

- No QA phase exists yet; the integrations are entirely unverified (`ARCHITECTURE.md` §11 R7).
- Every external integration is read-only by default (`CONTEXT.md` § Invariants).
- The agent's output drives real decisions, so wrong data is worse than no data.

## Considered options

1. **Live account, read-only** — real positions and real P&L; the dashboard is immediately useful.
2. **Paper account only** — simulated numbers, shaped exactly like the real thing.
3. **Either, selected by configuration** — one codebase, the user picks per environment.

## Decision outcome

**Chosen: Option 2**, fixed by configuration convention — the simulated gateway port and the
simulated account-id prefix. The project is unverified, and the cheapest guarantee that unverified
code cannot touch the live account is for the live account never to be configurable. Option 3
keeps the live path one typo away.

## Consequences

**Positive**
- A misconfiguration cannot reach the live account, because the live account is not in scope at all.
- The agent can be run against junk data with no consequence, which makes experimentation free.
- Independent of [0001](0001-recommend-without-executing.md): even if an order path appeared by
  accident, it would hit a simulated account.

**Negative**
- The dashboard reflects simulated holdings. For it to mirror what the user actually owns, those
  holdings have to be entered into the paper account by hand, and the two can drift apart silently.
- P&L figures on the dashboard are not the user's real P&L and must not be read as such.

**Neutral**
- Moving to the live account is a configuration change plus a new record superseding this one;
  nothing in the code assumes the data is simulated.

## Links

- System architecture: [ARCHITECTURE.md](../../ARCHITECTURE.md) §2 (constraints), §11 (R7)
- Domain invariants: [CONTEXT.md](../../CONTEXT.md) § Invariants
- Original source: `CLAUDE.md` § Hard constraints, item 2
- Related ADR: [0001 — Recommend trades without executing them](0001-recommend-without-executing.md)

## Correction (2026-10-11)

*A fact in the Context above is wrong; the decision is unchanged. Appended rather than edited in,
per the correction convention in [the ADR index](README.md).*

The Context says the gateway serves the live and the simulated account "from the same credentials".
It does not. IBKR gives the paper account a username and password of its own, separate from the live
login. This was established on 2026-10-05, when the paper account turned out not to exist yet and
was created in Client Portal before the gateway could log in to anything (`docs/runbook.md`, *The
missing paper account*).

The correction strengthens the decision. The outcome above rests on configuration convention — a
port and an account-id prefix — and rejects Option 3 for leaving the live path "one typo away". With
separate credentials, the only password stored on the production host cannot log in to the live
account at all: a configuration mistake reaches a login screen that refuses it. This record is now
enforced by the credentials themselves, not only by configuration.

The first Negative also turned out more concrete than written. The owner trades the live account by
hand in IBKR's web portal, and nothing held there appears in the paper account. The paper account
opened with 1,000,000 USD and no positions, so until positions are mirrored into it by hand the
dashboard has nothing to show — and once they are, every live trade without a matching paper one is
a silent drift. The step this record itself names after paper, the live account read-only, is the
cure; its price is the live password on a shared host (`docs/runbook.md`, the paper / live
comparison).
