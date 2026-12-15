---
module: dashboard
owner: "Owner"
status: Living
updated_at: "2026-12-13"
---

# Таблиця й сповіщення — architecture

## Parts

| Part | Does | Reaches |
|---|---|---|
| `dashboard/` | each tab as `TabContent`: the lines above its table and its rows, as typed cells | nothing |
| `publish.py` | what the tabs read; a holding's stop, Dist%, Flag, price note, next report; `Rules` kept | stores |
| `sheets/` | tabs by id, header rows checked, `Mine` and `Rules` read at once, a tab in one write | Google |
| `session_close.py` | the session's last cycle: its close priced, verdicts fixed, its point made | broker, `state.db` |
| `progress/` | a sale from fills, the statement parsed, a verdict, a point, the return, each stock's share | nothing |
| `notify/` | what changed since told, its words, the frame of each run, the send, the report | outbox, `fetch` |

## A cycle, from the reading on

```mermaid
sequenceDiagram
    participant M as main (Стопи)
    participant C as session_close
    participant P as publish + dashboard
    participant S as sheets
    participant N as notify
    Note over M,C: broker phase, last cycle only: price_close — SPY's history, one per sale due, 90 s
    M->>C: close_session — verdicts, missing points, the session's point
    M->>S: Mine and Rules — tab ids, header rows, the cells: 3 requests
    M->>P: percents and watches decided by Стопи; record_rules
    loop Positions, Calendar, Scorecard, Candidates, Findings, Sold, Progress, Log
        M->>P: build the tab
        M->>S: write — header checked, one batchUpdate of values
    end
    M->>M: finish_run OK or PARTIAL
    M->>N: ending.finish("cycle", queue_cycle)
    N->>N: queue what changed; send what waits to Telegram; report to Healthchecks.io
```

- **Tabs.** The Log tab goes last, so it shows this cycle. Candidates, Findings, Rules, Sold and Progress
  are passed over while their id is unset, said on the run's own Log row; another tab without one is
  recorded not written. A header row unlike `layout.py` — a column moved, an older version cell —
  leaves its tab with "layout changed". A tab not written costs itself alone: the run is `PARTIAL`,
  exit 2. No tab is begun after the seventh minute.
- **Google.** 20 s a request; on 429, 5xx or a dropped connection two retries, after 2 and 8 s; a
  request that fails every attempt marks Google down, and nothing more is sent that cycle. The key
  asks for the spreadsheets scope alone. A broker failure leaves the run `FAILED`: only the Log tab.
- **Times.** Each tab opens with when it was written and "next write by": the cycle timer's next start
  ([ADR 0015](../../adr/0015-start-the-cycle-from-a-systemd-timer-in-new-york-time.md)) plus 10
  minutes, in Kyiv time. A price shows the broker's own time, about 15 minutes late
  ([ADR 0010](../../adr/0010-use-delayed-market-data.md)).
- **Kept holdings.** An empty reading not yet confirmed keeps the last holdings on Positions, said on
  each row ([ADR 0023](../../adr/0023-confirm-an-empty-position-list-before-closing-peaks.md)).
- **Sold** shows each watch the cycle decided, on its current basis, a split allowed for; a suggested
  percent and stop at the level, never a share count ([ADR 0024](../../adr/0024-suggest-a-re-entry-after-a-sale.md)).

## The last step of every run

`notify.ending.finish` closes the cycle, the collection and the selection alike:

1. Without the bot's token or the chat id nothing is queued and `notifications.db` is not opened.
2. The run's own step queues what it has to tell, read back from its own records.
3. Everything waiting is sent, oldest first whoever queued it, one a second, within the budget. A
   message is delivered only when the chat confirms it; a refusal or time-out stops the send, and the
   rest wait for the next run. No retries.
4. When reports are on and the chat took all it was given, the run pings its own check, then sets
   the next deadline: the process's next start, its usual minutes and its grace (`notify:` settings).
5. Anything raised in 1-4 is logged `notifications_failed`; the run's status and exit code stand.

## The session's close

A weekday's cycle at or after 16:15 New York time, on a trading day, once: a cycle by hand later the
same evening finds the point made. Once the reading is stored and before Google: verdicts due are
fixed — the 20th session's close, or a re-buy within them — and the rest show the last close; points
missing since 7 December 2026 are filled from stored readings (`FILLED`); the session's point is made
from this cycle's accepted prices. No point — a gap, never a zero — when a holding has no accepted
price, the reading is an unconfirmed empty one, or a holding fell in shares with no sale stored. A
step that fails is said on the Log tab and fails nothing; no peak, stop or percent is touched.

## Data

`notifications.db` (`messages`, `flags_delivered`, `processes`) and this module's tables in `state.db`
(`session_points`, `point_holdings`, the verdict columns of `sales`, `rules_in_force`, `rules_events`),
with the rules the stores keep: [data-model.md](data-model.md).
