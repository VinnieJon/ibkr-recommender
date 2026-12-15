"""What a cycle tells of its watches after a sale (post-sale watch t06; PRD AC-01 - AC-13; ADR
0024): each told once, by its own key; the hint on a holding gone; the day summary's line; and the
cycle's queue."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from trading_agent.config import NotifyConfig, Settings, build_settings
from trading_agent.notify import changes
from trading_agent.notify.cycle import CycleReading, queue_cycle
from trading_agent.notify.messages import GoneSale, Written
from trading_agent.reentry import Refuse, Typed, suggest
from trading_agent.reentry.plan import (
    Begun,
    Plan,
    Refused,
    Signal,
    SplitFound,
    Unpriced,
    Waiting,
)
from trading_agent.reentry.state import WatchState
from trading_agent.state.migrations import apply_migrations, apply_notifications_migrations
from trading_agent.state.notification_store import NotificationStore, Told
from trading_agent.state.sold_store import SoldWatches
from trading_agent.state.store import AppliedReading, StateStore
from trading_agent.trailing import Outcome

ACCOUNT = "DU1000001"
NOW = datetime(2026, 11, 20, 15, 46, tzinfo=UTC)
SOLD_ON = date(2026, 11, 16)
WRITTEN = Written(now=NOW, notify=NotifyConfig())
SINCE = datetime(2026, 11, 18, 14, 45, tzinfo=UTC)


def _watch(**change: Any) -> WatchState:
    base: dict[str, Any] = {
        "symbol": "RUNE",
        "sold_on": SOLD_ON,
        "sale_price": 225.0,
        "avg_cost": 205.0,
        "started_at": NOW - timedelta(days=3),
    }
    return WatchState(**{**base, **change})


def _signal(low: float = 210.0) -> Signal:
    at = low * 1.08
    return Signal(
        symbol="RUNE",
        sold_on=SOLD_ON,
        low=low,
        level=at,
        price=at + 0.3,
        price_at=NOW,
        profit=20.0,
        sale_price=225.0,
        avg_cost=205.0,
        suggestion=suggest(20.0, at, 8.0, 4.0),
        before_watch=False,
    )


def _plan() -> Plan:
    return Plan(
        open=(_watch(), _watch(symbol="WEBO", sale_price=130.0, avg_cost=120.0)),
        refusals={"NUKO": "never_held: 140", "AMD": "still_held: 150"},
        begun=(Begun(symbol="WEBO", sale_price=130.0, avg_cost=120.0, low=130.0, level=140.4),),
        signals=(_signal(),),
        splits=(SplitFound(symbol="RUNE", ratio=2.0),),
        unpriced=(Unpriced(symbol="WEBO", since=SINCE),),
        waiting=(Waiting(symbol="AMD", typed=Typed(sale_price=150, avg_cost=120)),),
        refused=(Refused(symbol="NUKO", refusal=Refuse(reason="never_held", value="140")),),
    )


def test_every_watch_outcome_is_told_by_a_key_of_its_own() -> None:
    since = {"NUKO": SINCE, "AMD": SINCE}
    out = changes.of_watches(_plan(), since, WRITTEN)
    assert [(o.kind, o.once_key) for o in out] == [
        ("SOLD_WATCH", "WATCH BEGUN WEBO 2026-11-16"),
        ("SOLD_WATCH", "SOLD AMD 2026-11-18T14:45:00.000000+00:00"),
        ("MINE_REFUSED", "SOLD NUKO 2026-11-18T14:45:00.000000+00:00"),
        ("SOLD_WATCH", "WATCH SPLIT RUNE 2026-11-16 2"),
        ("SOLD_WATCH", "WATCH UNPRICED WEBO 2026-11-18T14:45:00.000000+00:00"),
        ("REENTRY", "REENTRY RUNE 2026-11-16 210.0000"),
    ]
    reentry = out[-1]
    assert reentry.happened_at == NOW and reentry.carries is None
    # The sale's result, from the watch's cost and sale price (owner, 2026-12-12).
    assert "\nbought at 120.00 · the sale: +10.00 a share (+8.33%)\n" in out[0].text
    assert "\nbought at 205.00 · sold at 225.00 · the sale: +20.00 a share (+9.76%)\n" in reentry.text
    assert 'NUKO Sold at "140" not taken — never held in the account' in out[2].text


def test_a_refusal_with_no_record_of_when_it_began_waits_for_the_next_cycle() -> None:
    out = changes.of_watches(_plan(), {}, WRITTEN)
    assert [o.kind for o in out].count("MINE_REFUSED") == 0
    assert all("AMD" not in o.text for o in out)


def test_a_price_not_used_beside_the_brokers_says_both() -> None:
    refusal = Refuse(reason="broker_price_used", value="224", instead=225.0)
    plan = Plan(refused=(Refused(symbol="RUNE", refusal=refusal),))
    (out,) = changes.of_watches(plan, {"RUNE": SINCE}, WRITTEN)
    assert 'RUNE Sold at "224" not used — the broker\'s own sale price 225.00 is' in out.text


def test_a_new_low_is_a_new_signal_key() -> None:
    first = changes.of_watches(Plan(signals=(_signal(210.0),)), {}, WRITTEN)[0].once_key
    second = changes.of_watches(Plan(signals=(_signal(200.0),)), {}, WRITTEN)[0].once_key
    assert first != second


def test_the_symbols_with_a_sale_price_or_a_watch() -> None:
    assert changes.watched_symbols(_plan()) == {"RUNE", "WEBO", "AMD", "NUKO"}
    assert changes.watched_symbols(None) == frozenset()


def test_the_watched_stocks_for_the_summary_the_nearest_first() -> None:
    listed = changes.watched_stocks(
        [
            _watch(symbol="AMD"),
            _watch(symbol="RUNE", last_price=218.0, quote_low=210.0),
            _watch(symbol="NUKO", last_price=250.0, quote_low=210.0),
        ],
        8.0,
    )
    assert [(s.symbol, s.to_level is None) for s in listed] == [
        ("NUKO", False), ("RUNE", False), ("AMD", True),
    ]  # fmt: skip
    assert listed[0].to_level is not None and listed[0].to_level < 0
    assert listed[1].level == pytest.approx(226.80)


def test_a_holding_gone_is_told_how_to_watch_it_unless_it_has_a_sale_price() -> None:
    from trading_agent.state.notification_store import ToldFlag

    told = Told(
        flags={
            "RUNE": ToldFlag(flag="STOP TRIGGERED", watch_told_on=None),
            "WEBO": ToldFlag(flag="OK", watch_told_on=None),
        },
        started=True,
    )
    (holdings,) = changes.of_holdings(
        [], told, WRITTEN, kept=False, confirmed=False, closed=0, listed_again=False,
        watched=frozenset({"WEBO"}),
    )  # fmt: skip
    assert "gone: RUNE, WEBO" in holdings.text
    assert "No sale of RUNE found in the broker's record yet" in holdings.text
    # With its sale found, the broker's figures instead, under the symbol as the account spells it.
    sale = GoneSale(symbol="RUNE", net_price=156.74, realized=-11.86)
    (holdings,) = changes.of_holdings(
        [], told, WRITTEN, kept=False, confirmed=False, closed=0, listed_again=False,
        watched=frozenset({"WEBO"}), sold={"RUNE": sale},
    )  # fmt: skip
    assert "RUNE sold at 156.74 a share net of commission" in holdings.text
    assert "No sale" not in holdings.text


# ------------------------------------------------------------------------ the cycle's queue
@pytest.fixture
def settings(tmp_path: Path, valid_yaml: Path, env_file: Path) -> Settings:
    built = build_settings(valid_yaml, env_file)
    return built.model_copy(
        update={
            "paths": built.paths.model_copy(
                update={
                    "state_db": tmp_path / "state.db",
                    "notifications_db": tmp_path / "notifications.db",
                    "disclosures_db": tmp_path / "disclosures.db",
                }
            )
        }
    )


def test_a_cycle_queues_its_watches_and_its_summary_lists_them(settings: Settings) -> None:
    apply_migrations(settings.paths.state_db)
    apply_notifications_migrations(settings.paths.notifications_db)
    # The last cycle of a New York day: 16:15 ET is 21:15 UTC in November.
    end = datetime(2026, 11, 20, 21, 15, tzinfo=UTC)
    with StateStore(settings.paths.state_db) as state:
        run = state.start_run()
        with state.conn:
            state.conn.execute("UPDATE runs SET started_at = ? WHERE id = ?", (end.isoformat(), run))
        state.finish_run(run, status="OK")
        watch = _watch(last_price=218.0, last_price_at=end, quote_low=210.0)
        SoldWatches(state).save(ACCOUNT, ended=[], open_watches=[watch], refusals={})
        reading = CycleReading(
            views=(),
            applied=AppliedReading(decisions=[]),
            outcome=Outcome(held=(), unheld_refusals=()),
            watch_plan=Plan(open=(watch,), signals=(_signal(),)),
        )
        with NotificationStore(settings.paths.notifications_db) as outbox:
            queue_cycle(
                outbox,
                Written(now=end, notify=NotifyConfig()),
                settings=settings,
                state=state,
                run_id=run,
                reading=reading,
            )
            kinds = [k for k, in outbox.conn.execute("SELECT kind FROM messages ORDER BY id")]
            summary = outbox.conn.execute(
                "SELECT text FROM messages WHERE kind = 'DAY_SUMMARY'"
            ).fetchone()[0]
    assert "REENTRY" in kinds and "DAY_SUMMARY" in kinds
    assert "watched after a sale: RUNE 4.04% to 226.80" in summary


def test_a_holding_gone_is_told_with_its_latest_exits_sale_and_the_plans_watch(
    settings: Settings,
) -> None:

    from trading_agent.notify.cycle import _gone_sales
    from trading_agent.progress.sales import Sale
    from trading_agent.reentry.state import WatchState
    from trading_agent.state.migrations import apply_migrations
    from trading_agent.state.progress_store import ProgressStore
    from trading_agent.state.store import Holding, StateStore

    def sale(symbol: str, day: date, kind: str = "FULL") -> Sale:
        return Sale(
            symbol=symbol, sold_on=day, source="BROKER", kind=kind, quantity=1.0,
            net_price=110.68, commission=1.0, realized=-10.63,
        )  # type: ignore[arg-type]  # fmt: skip

    apply_migrations(settings.paths.state_db)
    account = settings.secrets.ibkr_account_id
    with StateStore(settings.paths.state_db) as state:
        run = state.start_run()
        state.apply_reading(
            account,
            [
                Holding(symbol=s, quantity=1.0, average_cost=100.0, price=100.0)
                for s in ("CEZ", "ILKA", "AOX", "TSM", "OLD", "AGAIN")
            ],
            run_id=run,
        )
        listed = SoldWatches(state).listings(account, {"CEZ"})["CEZ"].last_listed_on
        progress = ProgressStore(state)
        for s in (
            sale("CEZ", listed),
            sale("ILKA", listed),
            sale("TSM", listed),
            sale("AOX", listed, kind="PART"),
            sale("OLD", listed - timedelta(days=9)),
            # Sold before the last reading that listed it: held again since, another exit.
            sale("AGAIN", listed - timedelta(days=1)),
        ):
            progress.save_sale(account, s, today=listed)
        watch = WatchState(
            symbol="CEZ", sold_on=listed, sale_price=110.68, avg_cost=121.31, started_at=WRITTEN.now
        )
        plan = Plan(open=(watch,), switched_off=("ILKA",))
        found = _gone_sales(
            state, account, plan, datetime.combine(listed, datetime.min.time(), UTC)
        )
        unplanned = _gone_sales(
            state, account, None, datetime.combine(listed, datetime.min.time(), UTC)
        )
    assert sorted(found) == ["CEZ", "ILKA", "TSM"]
    # Watched as the plan decided it: begun, switched off, or neither — TSM, refused for the cap.
    assert [found[s].watched for s in ("CEZ", "ILKA", "TSM")] == [True, False, None]
    assert {s.watched for s in unplanned.values()} == {None}
