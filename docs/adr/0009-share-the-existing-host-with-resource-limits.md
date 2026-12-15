---
status: Accepted
owner: "Owner"
reviewers: []
updated_at: "2026-10-04"
feature_size: S
stage: "04-05"
ticket: N/A
feature: iter2-vps-infra
---

# 0009 — Share the existing host, and bound the gateway's resources rather than isolating it

- **Status:** Accepted
- **Narrowed by:** [0026](0026-read-the-live-account-through-its-own-user.md), 2026-12-05 — the gateway, logged in to the live
  account as a user that can trade, moved to a host of its own; the agent stays on this one
- **Date:** 2026-10-04
- **Deciders:** Owner

## Context

`ARCHITECTURE.md` §7 described production as "Ubuntu 24.04 LTS on a VPS", which read as a host
dedicated to this agent. The survey at Iter 2 step 1 found otherwise: the machine runs several of
the owner's other working services, with their timers.

That changes the question. Installing IB Gateway here is not provisioning a host, it is adding a
long-lived Java GUI process to a machine other things depend on. And the machine had **no swap at
all**, so memory pressure would not page out — the kernel would kill a process, and not necessarily
ours.

## Decision drivers

- Quality goal 4, operational frugality (`ARCHITECTURE.md` §1): one operator, one account.
- The gateway is a Java desktop application that stays resident for weeks. Applications of that
  shape tend to accumulate memory.
- Nothing watches the agent (`ARCHITECTURE.md` §11 R3), so a resource problem would not announce
  itself; it would appear as someone else's service dying.
- The host had most of its memory and disk free — there is genuine room.

## Considered options

1. **Share the host as-is** — install alongside, change nothing else. Free, and no isolation.
2. **Share with resource limits** — add swap as a cushion, and cap the gateway's memory in its
   systemd unit so that if anything is killed under pressure it is the gateway, not a working
   service.
3. **A second, dedicated VPS** — complete isolation. Removing the agent becomes deleting a server.

## Decision outcome

**Chosen: Option 2.** The host has headroom, so the cost of sharing is not capacity but coupling —
and coupling is exactly what a memory cap and swap address. `MemoryMax=` makes the gateway the
victim of its own excess rather than a neighbour, and swap turns a sudden kill into gradual
slowdown. Both are free and reversible.

Option 3 is cleaner on isolation but adds a second machine to patch and watch, to a project that
has no monitoring at all yet — the second server would be less maintained than the first, which is
a worse kind of risk than coupling. Option 1 was rejected because the no-swap finding makes the
failure mode "a working service dies", which is unacceptable for a convenience.

Swap was added in the same step: 4 GB at `/swapfile`, with `vm.swappiness=10` so it stays a cushion
instead of becoming a working tier that pages out the other services' caches.

## Consequences

**Positive**
- No new machine, no new patching surface, no second host to forget about.
- Under memory pressure the gateway is the designated casualty, and `Restart=` brings it back — a
  self-correcting failure rather than a silent one somewhere else.
- The swap and the lowered swappiness improve the host for its existing services too, independently
  of this agent.

**Negative**
- The agent and the owner's working services now share a fate: a kernel panic, a full disk or a
  botched reboot takes down both.
- The broker credentials live on a machine that also runs several network-facing services. Their
  file permissions and the dedicated `tagent` account narrow who can read them, but a root
  compromise through any of those services reaches everything. That risk is accepted knowingly, and
  is the reason the host was hardened first (see `docs/runbook.md`).
- The rollback plan is more careful than it would be on a dedicated host: removing the agent must
  not disturb the co-tenants, which is why everything lives under one directory and one account.
- `MemoryMax=` has to be set to a real number, and the right number is unknown until the gateway
  has run for a while. The first value will be a guess.

**Neutral**
- Moving to a dedicated host later remains possible and would supersede this record. Nothing in the
  design assumes co-tenancy; it only assumes the limits.

## Links

- Host description and the hardening it required: [docs/runbook.md](../runbook.md)
- Iteration plan: iter2-vps-infra
- System architecture: [ARCHITECTURE.md](../../ARCHITECTURE.md) §1 (quality goal 4), §7, §11 R3
- Related: [0004 — SQLite with hand-written migrations](0004-sqlite-with-hand-written-migrations.md), the other decision driven by frugality
