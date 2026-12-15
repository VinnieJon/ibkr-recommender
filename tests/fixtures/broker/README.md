# Recorded broker responses — Iter 3 t11

Recorded by `scripts/proofs/record_broker.py` on **12 October 2026 at 17:14 Kyiv** (14:14 UTC),
during US market hours, from the host's IB Gateway 10.50 through an SSH tunnel: the **paper**
account, the read-only API, **delayed** data (ADR 0010). The account held the three positions the
owner placed on Sunday 11 October, filled at Monday's open: **TSM 23, AAPL 10, NUKO 10**.

| File | What it is |
|---|---|
| `broker-session.json` | `record` mode: the positions the gateway sent while connecting, one ticker per position asked for by its `conId` as `get_quote` asks, and every message on the gateway's error channel |
| `acceptance-check.json` | `check` mode: the connector itself run ten times — `health_check`, `get_positions`, `get_quote` for each — against the holdings the owner copied from Client Portal. 10 of 10 matched |

What was changed after recording, and nothing else:

- The account id is replaced by `DU1000001`, the tests' fake paper account. The recorder writes a
  fixed stand-in at record time; it was `DU1234567`, the `.env.example` placeholder, until t11
  made the settings loader refuse that value, and was then replaced by `DU1000001` here and in
  the recorder.
- Values JSON cannot hold are kept as text: NaN as `"nan"`, times in ISO 8601, and library objects
  the recorder does not serialise (market depth, tick lists, the time zone in `defaults`) as
  placeholders like `"<dict>"`. The tests read none of the placeholders.
