---
status: Accepted
owner: "Owner"
reviewers: []
updated_at: "2026-12-05"
feature_size: M
stage: "04-05"
ticket: N/A
feature: system
---

# 0026 — Read the live account through its own IBKR user, from a gateway host of its own

- **Status:** Accepted (by the owner, 2026-12-05). Supersedes [0002](0002-paper-account-only.md);
  narrows [0009](0009-share-the-existing-host-with-resource-limits.md)
- **Date:** 2026-12-05
- **Deciders:** Owner

## Context

ADR 0002 kept the agent on the paper account while the code was unverified, and named its own price:
the user trades the live account by hand, so every trade has to be copied into the paper account by
hand too, and the two drift apart silently. Its correction of 2026-10-11 named the cure — the live
account, read-only — and that cure's price: a live password on a host.

The drift turned out to cost money. A stock was bought back in the live account after the post-sale
watch's signal, and copied into the paper account only days later, at a lower price. The agent's peak
began below the real purchase price, and its stop stood lower than that price allowed. The user sold
at the agent's stop: the second trade lost more than was due, and most of what the first had made. The
post-sale watch also waits for the paper sale before it starts (post-sale watch PRD AC-07b). On
28 November the owner asked to move every feature to the live account.

What was found on the way, 28 November to 5 December:

- **A user of its own.** IBKR lets the account holder add a second user to the same account. The
  owner added one with every right removed — funding of every kind, settings, reports, account
  configuration — so that the password stored on a host can neither move money nor change the
  account. The owner's own login never sits on a host.
- **No read-only login.** IBC's `ReadOnlyLogin=yes` would have skipped the second factor for a session
  that cannot trade. The gateway refuses it — IBC logs "Read-only login not supported by Gateway" —
  and asks for the code, here a time-based one from an authenticator app.
- **No login without trading access.** With the user's "TWS" (trading platform) right off, three
  correct codes on 1 December each sent the gateway back to its login screen with no message. With the
  right on, on 5 December, the login completed at once. The user therefore keeps the right to trade:
  IBKR gives the gateway nothing less.
- **The trial passed** (5 December, `scripts/proofs/live_trial.py`, through a tunnel to the gateway):
  one account served, live; its positions matched the owner's screen; a delayed quote for every
  holding, about 12 seconds each, as on paper; a year of daily bars in 4 seconds.

## Decision drivers

- The agent never trades ([0001](0001-recommend-without-executing.md)). With the user able to trade,
  that now rests on the gateway's read-only API and on rule 1's absence of order code, and on who can
  reach the logged-in session.
- The full login each week asks for the second factor with no one present — the reason IBC logs in
  unattended at all (`ARCHITECTURE.md` §7).
- The main host is shared with the owner's other working services (ADR 0009): a root compromise
  through any of them would reach a session that can trade.
- One account, one operator, little to maintain (`ARCHITECTURE.md` §1, quality goal 4).

## Considered options

1. **The live account through its own user, the gateway on a host of its own.** Nothing else runs
   there; the agent stays on the main host and reaches the gateway through a tunnel.
2. **The same, with the gateway on the shared host** — the second factor typed by the owner at each
   full login, or its key stored beside those services. Rejected by the owner on 1 December and again on
   5 December: a session that can trade beside services that face the network.
3. **The owner's own login.** Rejected on 28 November: a password that can move money on a host, and
   one session per username would log the owner out of the web portal at every gateway login.
4. **Stay on paper and copy every trade by hand.** Rejected: it drifted, and the drift cost a real
   trade most of its margin.
5. **IBKR's Flex reports** — statements fetched over HTTPS by a token, read-only by construction, no
   gateway. Not chosen: positions at most daily and late, no quotes and no daily history, so the hourly
   cycle and the watch would need a second source of prices.

## Decision outcome

**Chosen: Option 1**, on these terms:

- The agent reads the live account (`U…`) on the gateway's live port, 4001, through the separate user.
  The settings accept a live account on 4001 or the paper account (`DU…`) on 4002, and refuse an
  account on the other's port, so a switch done by half fails at `make settings-check`.
- The gateway runs on **a dedicated gateway host**, a small VPS with nothing else on it: key-only SSH,
  a firewall that opens nothing else, the API bound to that host's own loopback. The main host reaches
  it through an SSH tunnel whose key can only forward to `127.0.0.1:4001` — no shell, no other port.
- IBC asserts `ReadOnlyApi=yes` at every start: no API client can place, change or cancel an order.
  `ReadOnlyLogin=yes` stays set, though the gateway ignores it.
- The second factor of each full login is typed by a watcher on the gateway host: `oathtool` computes
  the code from the authenticator's key, `xdotool` types it into the gateway's dialog. The key and the
  password are readable only by the gateway's own user, and the virtual display accepts that user
  alone.
- The switch moves every row the paper account keys — peaks, percents in force, watches after a sale,
  the readings behind them, the repairs and changes of a percent, what the user was told — to the live
  account, once, after the copies of both files (`make rekey-account`). No stop falls back to a first
  price, and a stock sold in the live account before the switch is watched from its last day held.
- The paper account and its port stay, for development and as the way back: the paper settings and the
  copies taken before the move.
- [0010](0010-use-delayed-market-data.md) stands: the user has no market-data subscription, and quotes
  stay 15 minutes late, labelled as they are.

## Consequences

**Positive**
- The dashboard shows what the user holds, at its real cost: no copying, no drift, no paper-only P&L.
- A watch after a sale starts on the real sale; the stop of a re-buy starts from its real price.
- ADR 0002's two negatives are gone.

**Negative**
- A session that can trade lives on a host. Whoever gets root on the gateway host has the password,
  the authenticator's key and the session — enough to trade the account, though not to move money out
  of it. The host runs nothing else and is reached by keys alone.
- A second host to patch and watch — ADR 0009's own argument against its option 3. Since Iter 7 a
  gateway that does not answer shows as failed cycles in the chat, which ADR 0009 did not have.
- The weekly full login depends on the watcher. If the dialog changes and the code is not typed, the
  cycles fail until someone types it by hand.
- Wrong data now concerns the real account — 0002's reason for paper. Two months of cycles on paper
  and the trial against the live account are what that rests on.
- `purchases.held_in_paper` keeps its name (ADR 0004: a shipped version is never edited); from the
  switch it marks a stock held in the live account.

**Neutral**
- No new broker method: the four reads stay four (`CLAUDE.md` hard constraint 1).
- Nothing in the code assumed simulated data, as 0002 foresaw; the wording on the tabs and in the
  messages says "the account" instead of "the paper account".

## Links

- Superseded: [0002 — Connect only to the paper account](0002-paper-account-only.md), with its
  correction of 2026-10-11
- Narrowed: [0009 — Share the existing host](0009-share-the-existing-host-with-resource-limits.md) —
  the agent stays on the shared host; the gateway leaves it
- [0001](0001-recommend-without-executing.md) · [0010](0010-use-delayed-market-data.md) ·
  [0004](0004-sqlite-with-hand-written-migrations.md) · [0024](0024-suggest-a-re-entry-after-a-sale.md)
- `CLAUDE.md` hard constraint 2 · `ARCHITECTURE.md` §2, §7 · [docs/runbook.md](../runbook.md)
