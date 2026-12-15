---
status: Accepted
owner: "Owner"
reviewers: []
updated_at: "2026-10-24"
feature_size: M
stage: "10"
ticket: N/A
feature: system
---

# 0019 — Retire congressional trades

- **Status:** Accepted (by the owner, 2026-10-24)
- **Date:** 2026-10-24
- **Deciders:** Owner

## Context

Since Iter 4 the daily collection read the House's periodic transaction reports, kept each original
under `data/archive/` and stored its trade lines in `disclosures.db`. The Senate was a source too,
switched off from the start because its site refuses non-browser clients (Iter 4 t02, t12).
Congressional trades were *context only*: never scored, never actionable. The scorecard ended in a
"Congressional trades — context only" block, and Iter 6 added a Congress tab to the dashboard: the
members' trades in held stocks over the last 90 days, each with its freshness tier.

On 23 October 2026 the owner studied the House's past reports, outside the repository. The study
found no lead: all members' purchases together did not beat the market, and the one subgroup with a
story behind it — purchases in an industry the member's own committee oversees — showed no lead that
could be told from none.

The owner decided twice:

1. **2026-10-23:** the owner dropped these signals. Congressional trades would not become a signal
   in Iter 5 or later. That left open whether they stay as unscored context.
2. **2026-10-24,** asked whether to keep the Congress tab as context or remove it, the owner chose to
   remove it.

## Decision drivers

- What is shown should be worth reading. A tab and a scorecard block about trades the owner has
  decided not to act on, from a source that showed no lead, are noise beside the stops.
- Less to run and to keep alive on a shared host: a PDF reader for documents from the internet, a
  daily step, a Google request every cycle, a source that can fail a collection.
- Nothing that cannot be rebuilt is thrown away: when each trade was first seen exists only in
  `disclosures.db`, and the House may change or withdraw a report (ADR 0013).
- A file a deploy finds on the host must keep loading (ADR 0005): the host's settings still hold
  the congressional keys.

## Considered options

1. **Keep them as context.** Keep collecting the House, keep the archive, the Congress tab and the
   scorecard's block, with the tiers. Costs nothing to decide; keeps the daily step, the PDF reader,
   one source more to fail, one tab more to keep in step with the template, and Iter 4's open O11
   (how amended and partial rows are stored), all for trades the owner will not act on.
2. **Remove them.** The collection stops asking the House and the Senate; the code that read them,
   the Congress tab and the scorecard's block go; the PDF reader leaves the dependencies. What was
   stored stays where it is, and the settings that name them are accepted and ignored. A variant
   that also deleted the stored rows, or the tables, was not taken: it needs a migration, and it
   would destroy the one record of first sightings that nothing can rebuild.

## Decision outcome

**Chosen: Option 2**, by the owner on 2026-10-24, built as Iter 6 t18.

- The collection's checks are `sec`, `broker`, `prices` and `earnings`. The House and the Senate are
  no sources: the HTTP client owns neither host, so a request to either is refused before it leaves.
- `src/trading_agent/congress/`, the Congress tab's builder and the scorecard's congressional block
  are deleted; `pypdf` is no longer a dependency.
- The settings keys `congress` (the freshness tiers), `sources.house`, `sources.senate`,
  `sheets.congress_tab_id` and `paths.archive_dir` load and are dropped unread; every process names
  them in its log as `settings_keys_retired`. Any other unknown key is still refused.
- The template contract keeps version 1: no remaining tab's header changed. The Congress tab is
  marked retired, and the owner deletes it from the spreadsheet at the deploy.

**The data stays.** `congressional_reports` and `congressional_trades` stay in `disclosures.db` with
their migrations unchanged; they simply stop growing. The old House and Senate checks stay in
`checks`, and the Log tab still words a collection that one of them failed. `state.db`'s `run_tabs`
rows naming `congress` stay valid: that column has no CHECK, and they are read as text.
`data/archive/` stays on the host, kept and no longer written.

## Consequences

**Positive**
- One step, one source and one dependency fewer in the daily collection; no PDF from the internet
  is parsed on the host any more.
- One tab fewer: a cycle sends seven requests to Google instead of eight (Iter 6 PRD N6).
- The scorecard and the dashboard show only what Iter 4 measures and Iter 5 may build on.
- Iter 4's O11 is moot: no new row is stored, so how amended and partial rows would be stored no
  longer needs an answer.

**Negative**
- The members' trades in held stocks are no longer in front of the owner. Anyone wanting them reads
  the House's own site.
- The record of first sightings stops on 24 October 2026. Bringing the trades back is more than a
  revert — `congress/` and its tests from git history, `pypdf`, the tab, its layout and template
  rows, the settings, about three days — and the days in between can be re-read from the House's
  index, but never as first seen when they were filed.
- The host's settings file keeps the retired keys — and should, while a rollback past this change
  may be wanted, since older code needs them (rollback plan §2); each run logs them, a warning that
  is expected until then.
- The Congress tab left in the spreadsheet would keep its last rows and a "next write by" that never
  comes, so the owner deletes it at the deploy. A rollback past this change then records that tab as
  not written every cycle, until a Congress tab is put back.

**Neutral**
- `disclosures.db` keeps its schema version; no migration is added or changed.
- A template built from now on has no Congress tab; a copy made before keeps one, untouched by the
  agent, until the user deletes it.
- `CONTEXT.md` keeps the terms *congressional trade*, *freshness tier* and *size bucket*, marked
  retired with this date, so the stored rows and the older records stay readable.

## Links

- Iter 4 tracker O21 (the study and the first
  decision), O11 (moot)
- Iter 6 t18 — the removal
- [0013](0013-keep-disclosures-in-their-own-sqlite-file.md): why `disclosures.db` holds what nothing
  can rebuild · [0005](0005-split-settings-yaml-from-secrets-env.md): the settings file on the host
- Superseded in part, without an ADR of their own: Iter 4 PRD AC-09 (the scorecard's congressional
  archive) and Iter 6 PRD AC-17 (the Congress tab)
