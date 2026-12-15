# Architecture decision records

Append-only records of decisions that are expensive to reverse. Numbering is repo-wide: the next
number is the highest here plus one. Every record carries `feature: <slug>` in its frontmatter, or
`feature: system` for a cross-cutting decision.

A decision earns a record when at least two of these hold (blast radius, "2 of 3"):
irreversible — reworking it would cost three days or more; it touches two or more modules;
it had a legitimate alternative. One criterion alone stays inline in `ARCHITECTURE.md`.

A record states the context, the options with their trade-offs, the decision, and the honest
consequences including the downsides. Superseding a record never edits it: a new record points
back at it and the old one's status becomes `Superseded by NNNN`.

A record can also be **narrowed**: a later decision changes part of what it established while the
rest of its reasoning stands. The older record then gains a `Narrowed by NNNN` line beside its
status and keeps `Accepted`, because sending a reader away from a record that is still largely
correct — and making them reconstruct its reasoning from the newer one, which does not restate it —
is worse than the edit. First used for 0003 by 0007.

A record can also be **corrected**: a fact in its context turns out to be wrong while the decision
stands. Nothing above is edited. A dated `## Correction (YYYY-MM-DD)` section is appended at the end,
quoting the wrong statement, giving the right one with its evidence, and saying what the corrected
fact does to the decision — strengthens it, weakens it, or leaves it alone. If it weakens it enough
to change the outcome, that is a superseding record instead, not a correction. The status stays
`Accepted`. First used for 0002, on 2026-10-11.

| # | Decision | Status | Feature | Superseded by |
|---|---|---|---|---|
| [0001](0001-recommend-without-executing.md) | Recommend trades without executing them | Accepted | system | — |
| [0002](0002-paper-account-only.md) | Connect only to the paper account | Superseded | system | [0026](0026-read-the-live-account-through-its-own-user.md) |
| [0003](0003-monotonic-high-water-mark.md) | Let the high-water mark only ever increase | Accepted, narrowed by 0007, 0017, 0028 | system | — |
| [0004](0004-sqlite-with-hand-written-migrations.md) | Keep state in one SQLite file with hand-written versioned migrations | Accepted | system | — |
| [0005](0005-split-settings-yaml-from-secrets-env.md) | Keep non-secret settings in a committed YAML example and secrets in a local env file | Accepted | system | — |
| [0006](0006-connect-per-cycle.md) | Connect to the broker once per cycle and disconnect | Accepted | iter3-ibkr-connector | — |
| [0007](0007-lower-the-peak-only-through-a-repair.md) | Lower the stored peak only through an explicit repair | Accepted | iter3-ibkr-connector | — |
| [0008](0008-no-broker-disable-switch.md) | Do not add a switch that runs the agent without the broker | Accepted | iter3-ibkr-connector | — |
| [0009](0009-share-the-existing-host-with-resource-limits.md) | Share the existing host, and bound the gateway's resources rather than isolating it | Accepted, narrowed by 0026 | iter2-vps-infra | — |
| [0010](0010-use-delayed-market-data.md) | Read delayed market data rather than real-time | Accepted | iter3-ibkr-connector | — |
| [0011](0011-run-daily-collection-from-a-systemd-timer.md) | Run the daily collection from a systemd timer | Accepted | iter4-insider-signals | — |
| [0012](0012-read-daily-price-history-as-a-fourth-broker-method.md) | Read daily price history as a fourth broker method | Accepted | iter4-insider-signals | — |
| [0013](0013-keep-disclosures-in-their-own-sqlite-file.md) | Keep disclosures in their own SQLite file | Accepted | iter4-insider-signals | — |
| [0014](0014-record-the-line-by-command-and-version-the-method-in-code.md) | Record the pass/fail line by command and version the method in code | Accepted | iter4-insider-signals | — |
| [0015](0015-start-the-cycle-from-a-systemd-timer-in-new-york-time.md) | Start the cycle from a systemd timer in New York time | Accepted | iter6-dashboard | — |
| [0016](0016-write-one-spreadsheet-and-read-one-column-of-it.md) | Write values to one spreadsheet and read one column of it | Accepted, amended by 0024 and 0027 | iter6-dashboard | — |
| [0017](0017-a-changed-trailing-percent-moves-the-stop-at-once.md) | A changed trailing percent moves the stop at once | Accepted | iter6-dashboard | — |
| [0018](0018-judge-opportunistic-purchases-by-their-lead-over-routine-ones.md) | Judge opportunistic purchases by their lead over routine ones of the same months | Accepted | iter4-insider-signals | — |
| [0019](0019-retire-congressional-trades.md) | Retire congressional trades: stop collecting and showing them, keep what was stored | Accepted | system | — |
| [0020](0020-show-a-selection-whose-edge-is-not-measured.md) | Show a selection whose edge is not measured | Accepted, amended by 0025 | candidates | — |
| [0021](0021-write-outbound-only-through-fetch-to-one-chat-and-one-watcher.md) | Write outbound only, through fetch, to one chat and one watcher | Accepted | iter7-notifications | — |
| [0022](0022-keep-notifications-in-their-own-sqlite-file.md) | Keep notifications in their own SQLite file | Accepted | iter7-notifications | — |
| [0023](0023-confirm-an-empty-position-list-before-closing-peaks.md) | Confirm an empty position list before closing peaks | Accepted | iter7-notifications | — |
| [0024](0024-suggest-a-re-entry-after-a-sale.md) | Suggest a re-entry after a sale, and read the cost and sale price on `Mine` | Accepted, amended by 0027 | post-sale-watch | amends [0016](0016-write-one-spreadsheet-and-read-one-column-of-it.md) |
| [0025](0025-compare-a-candidates-earnings-with-an-outside-estimate.md) | Compare a candidate's earnings with an outside estimate, refreshed after each report | Accepted | candidates-additions | amends [0020](0020-show-a-selection-whose-edge-is-not-measured.md) |
| [0026](0026-read-the-live-account-through-its-own-user.md) | Read the live account through its own IBKR user, from a gateway host of its own | Accepted | system | supersedes [0002](0002-paper-account-only.md), narrows [0009](0009-share-the-existing-host-with-resource-limits.md) |
| [0027](0027-take-each-sale-from-the-brokers-record-of-fills.md) | Take each sale from the broker's record of filled trades | Accepted (in effect after a weekday fill is seen) | portfolio-progress | amends [0016](0016-write-one-spreadsheet-and-read-one-column-of-it.md), [0024](0024-suggest-a-re-entry-after-a-sale.md) |
| [0028](0028-a-cash-dividend-lowers-the-peak.md) | A cash dividend lowers the peak by its amount | Accepted | market-or-stock | narrows [0003](0003-monotonic-high-water-mark.md) |
| [0029](0029-read-the-next-dividends-as-a-sixth-broker-method.md) | Read the next dividends as a sixth broker method | Accepted | market-or-stock | — |

The first five, 0001-0005, were decided on 2026-07-12 during Iter 1 and recorded here on 2026-10-04 exactly as they
were taken — the options as they stood then, the consequences as they turned out. None was
reopened in the process.

0007 completes the assignment 0003 left open — 0003 made the peak one-way and named a repair
procedure as Iter 3's work — and in doing so narrows 0003's own invariant: routine writes still
only raise the peak, but a named repair may lower it. It is recorded as a pointer on 0003 — the
`Narrowed by` form described above — and `CONTEXT.md` states the exception. 0017 narrows 0003 the
same way for the stop: a changed trailing percent moves it at once.

**Queued, now recorded.** How the hourly cycle is scheduled, queued as "an in-process scheduler
rather than system cron", was decided by 0015 on 2026-10-18: a systemd timer, as 0011 runs the
collection. The browser-driven scraper queued for Iter 4 lapsed with Capitol Trades on 2026-10-11 —
Iter 4 reads official sources over plain HTTP. The broker as the sole source of truth for held
positions is settled inside 0008 and the Iter 3 requirements.

**Queued and not recorded.** The Iter 2 epic queued three records — IBC for unattended login, a
virtual display, systemd units rather than cron. On 2026-10-11 none met two of the three criteria:
each is undone in hours, touches no module of the agent's code, and only two had a real alternative.
They are stated inline in `ARCHITECTURE.md` §7, as the gate prescribes, together with the
replacement of the owner's read-only checkbox by IBC's `ReadOnlyApi`.
