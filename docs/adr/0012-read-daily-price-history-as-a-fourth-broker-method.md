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

# 0012 — Read daily price history as a fourth broker method

- **Status:** Accepted
- **Date:** 2026-10-11
- **Deciders:** Owner

## Context

The owner chose to price stocks that still trade from the broker's own history, through the
read-only gateway, and only companies that no longer trade from the free source, whose limit is 500
symbols a month (PRD §1). The broker connector's surface is fixed at three reads — positions, a
quote, a health check — by `CLAUDE.md` hard constraint 1 and by ADR 0001's consequences. Iter 3 also
established that a price is asked for by the identity the broker supplied with a held position,
never by a name; a stock that is not held has no such identity, so some resolution by name is
unavoidable here.

## Decision drivers

- Living stocks priced within three days of the first run (PRD N4); a verdict within two weeks (PRD §7).
- Safety by absence: the connector offers nothing that can act on the market (`ARCHITECTURE.md` §1 goal 1).
- A name can resolve to the wrong instrument (Iter 3 sad.md §4).
- Free data only (idea-brief §5).

## Considered options

1. **One new read method, `get_daily_history`** — daily bars for one stock named by its ticker and
   its primary exchange, adjusted for splits and dividends; refused unless exactly one US listing in
   US dollars matches; paced inside the connector.
2. **Two new read methods** — resolve a listing to the broker's identity, then read history by that
   identity. Closer to Iter 3's rule in form, but a wider surface for the same job.
3. **No broker history** — the free source for every stock. No change to the connector, but 500
   symbols a month turns the living-stock verdict from days into months.

## Decision outcome

**Chosen: Option 1.** It keeps the verdict the owner asked for inside its two weeks while adding one
read, not two. The primary exchange comes from the SEC's current ticker map, and only companies that
map still lists reach this method, so the listing it resolves is that company's own current listing.

## Consequences

**Positive**
- Living stocks are priced in hours, not months; the free source's symbols go to vanished companies only.
- The surface stays reads only. Nothing about orders changes.

**Negative**
- `CLAUDE.md` hard constraint 1 and `ARCHITECTURE.md` §8 change. The owner approved the wording on
  2026-10-11 — "get_positions(), get_quote(), health_check(), get_daily_history(). All four are reads"
  — and it is applied with the code that adds the method, so the rule never names a method that does
  not exist.
- The broker paces historical requests, so the first backfill of a few thousand symbols runs for
  hours.
- Whether the paper account's delayed data permits daily history for every US stock is known only
  from documentation (research §1). The first task must prove it on the real gateway before anything
  depends on it.

**Neutral**
- The two size-class indexes are priced the same way, through their exchange-traded funds.

## Links

- [0001](0001-recommend-without-executing.md) — narrowed by this record: its consequence "three read
  methods" becomes four; its decision is unchanged
- PRD §1, §6 N4
- sad.md §4, §5, §11
- [0010](0010-use-delayed-market-data.md) — delayed data, which this method reads under
