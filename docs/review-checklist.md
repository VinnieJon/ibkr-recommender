---
status: Living
updated_at: "2026-10-24"
---

# Review checklist

Walk this before merging anything. This project is solo, so the reviewer is the same person who
wrote the change — which makes a written list the only thing standing between "I looked at it" and
an actual review.

**This file deliberately does not restate the coding standards.** Those live in
`docs/modules/platform/quality.md`, and copying them here would create a second copy to keep in
sync. Item 3 sends you there. Everything else below is a check that exists nowhere else.

## Automated — green before anything else

- [ ] `make lint` and `make test` pass locally; CI enforces the same on 3.11 and 3.12.
- [ ] `/code-review` run on the diff; findings fixed, or deferred on purpose with a note saying why.

## Rules a linter cannot check

- [ ] Walked the coding rules and anti-patterns in `docs/modules/platform/quality.md` against the
      diff. Either no violation, or the exception is written there as a carve-out — not left
      implicit in the code.
- [ ] The five hard constraints still hold after this change, not just before it.

## Safety — specific to this system

- [ ] No new code path can place, modify or cancel an order, directly or through a library call
      that happens to allow it ([ADR 0001](adr/0001-recommend-without-executing.md)).
- [ ] Nothing reaches an account other than the one the settings name — the live account through
      the agent's own IBKR user, or the paper one for development
      ([ADR 0026](adr/0026-read-the-live-account-through-its-own-user.md)).
- [ ] Any price that can reach the high-water mark is validated, or the gap is recorded as a known
      risk. The mark only rises, so a bad value cannot be undone by reverting this change
      ([ADR 0003](adr/0003-monotonic-high-water-mark.md)).
- [ ] Nothing writes to the dashboard's `Note` column.
- [ ] No congressional trade is collected, shown or scored: they are retired
      ([ADR 0019](adr/0019-retire-congressional-trades.md)), and the rows stored before stay unread.

## State and configuration

- [ ] A schema change ships with its migration, and the absence of a down path is accounted for in
      the rollback plan ([ADR 0004](adr/0004-sqlite-with-hand-written-migrations.md)).
- [ ] No raw SQL outside the state module.
- [ ] Every new configuration key appears in `config/settings.yaml.example`; a renamed or removed
      key is called out as breaking, because it breaks every existing local file
      ([ADR 0005](adr/0005-split-settings-yaml-from-secrets-env.md)).
- [ ] A new log event name is recorded wherever the event vocabulary is documented — the dashboard's
      `Log` sheet consumes it, so renaming one is a visible change, not a detail.

## Did the change land in the right documents?

- [ ] A new or changed domain term, role or invariant → `CONTEXT.md`.
- [ ] A new module, integration, external system or boundary → `ARCHITECTURE.md`.
- [ ] A decision meeting two of the three blast-radius criteria → an ADR, listed in
      `docs/adr/README.md` and in its module's line in `ARCHITECTURE.md`.
- [ ] Anything a user would notice, and anything breaking → a `CHANGELOG.md` entry under
      `[Unreleased]`.
- [ ] Every new behaviour has at least one test. Where acceptance criteria exist, each one has a
      test that can be traced back to it.

## Scope and hygiene

- [ ] The diff does only what the change was for; anything else found along the way is a separate
      change or a note, not a quiet extra commit.
- [ ] No secret, real account identifier or real position appears in code, tests, documentation or
      log output. Examples are synthetic.
