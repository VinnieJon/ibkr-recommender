"""Tests for the connector's boundary models."""

from __future__ import annotations

import typing
from datetime import UTC, date, datetime

import pytest
from pydantic import BaseModel, ValidationError

from trading_agent import ibkr
from trading_agent.ibkr import DailyHistory, HistoryBar, Position, Quote

# The client library Iter 3 uses, its successor, IBKR's own, and the event library under them.
_BROKER_MODULES = ("ib_insync", "ib_async", "ibapi", "eventkit")


def _position(**overrides: object) -> Position:
    fields: dict[str, object] = {
        "instrument_id": 265598,
        "symbol": "XYZ",
        "quantity": 10.0,
        "average_cost": 101.25,
        "account_id": "DU0000000",
    }
    fields.update(overrides)
    return Position.model_validate(fields)


def test_position_holds_a_fractional_quantity() -> None:
    assert _position(quantity=0.5).quantity == 0.5


def test_quote_holds_an_absent_price() -> None:
    quote = Quote(instrument_id=265598)
    assert quote.price is None
    assert quote.as_of is None


def test_quote_keeps_a_non_positive_price() -> None:
    # A placeholder is reported, not judged: AC-11 refuses it at the peak gate.
    assert Quote(instrument_id=265598, price=-1.0).price == -1.0


@pytest.mark.parametrize("price", [float("nan"), float("inf")])
def test_quote_refuses_nan_and_inf(price: float) -> None:
    with pytest.raises(ValidationError):
        Quote(instrument_id=265598, price=price)


@pytest.mark.parametrize("field", ["quantity", "average_cost"])
@pytest.mark.parametrize("value", [float("nan"), float("inf")])
def test_position_refuses_nan_and_inf(field: str, value: float) -> None:
    with pytest.raises(ValidationError):
        _position(**{field: value})


def test_quote_refuses_a_naive_timestamp() -> None:
    with pytest.raises(ValidationError):
        Quote(instrument_id=265598, price=10.0, as_of=datetime(2026, 10, 12, 15, 0))  # noqa: DTZ001


def test_quote_accepts_an_aware_timestamp() -> None:
    as_of = datetime(2026, 10, 12, 15, 0, tzinfo=UTC)
    assert Quote(instrument_id=265598, price=10.0, as_of=as_of).as_of == as_of


def test_models_are_frozen() -> None:
    position = _position()
    with pytest.raises(ValidationError):
        position.quantity = 1.0  # type: ignore[misc]


def test_unknown_field_is_refused() -> None:
    with pytest.raises(ValidationError):
        _position(con_id=1)


def _types_in(annotation: object) -> typing.Iterator[object]:
    yield annotation
    for arg in typing.get_args(annotation):
        yield from _types_in(arg)


def _broker_typed_fields(model: type[BaseModel]) -> list[str]:
    return [
        name
        for name, field in model.model_fields.items()
        if any(
            (getattr(t, "__module__", "") or "").startswith(_BROKER_MODULES)
            for t in _types_in(field.annotation)
        )
    ]


def test_checker_flags_a_broker_type() -> None:
    # Without this, the real check below could pass by never looking at anything.
    fake = type("Contract", (), {"__module__": "ib_insync.contract"})

    class Leaky(BaseModel):
        model_config = {"arbitrary_types_allowed": True}
        contract: fake | None = None  # type: ignore[valid-type]
        symbol: str = "XYZ"

    assert _broker_typed_fields(Leaky) == ["contract"]


def test_no_broker_library_type_in_exported_annotations() -> None:
    exported = [getattr(ibkr, name) for name in ibkr.__all__]
    models = [obj for obj in exported if isinstance(obj, type) and issubclass(obj, BaseModel)]
    # Iter 4 t13 adds the fourth read's two (ADR 0012).
    assert {m.__name__ for m in models} == {
        "Position",
        "Quote",
        "DailyHistory",
        "HistoryBar",
        "BrokerFill",
        "FillsRecord",
    }
    for model in models:
        assert _broker_typed_fields(model) == [], model.__name__


def _history_bar(**overrides: object) -> HistoryBar:
    fields: dict[str, object] = {"session": date(2024, 6, 7), "adj_open": 119.4, "adj_close": 120.5}
    fields.update(overrides)
    return HistoryBar.model_validate(fields)


def test_a_history_bar_may_lack_its_split_restated_prices() -> None:
    bar = _history_bar()
    assert (bar.split_open, bar.split_high, bar.split_low, bar.split_close) == (None,) * 4


@pytest.mark.parametrize("field", ["adj_open", "adj_close", "split_low"])
@pytest.mark.parametrize("value", [0.0, -1.0, float("nan"), float("inf")])
def test_a_history_bar_refuses_what_is_no_price(field: str, value: float) -> None:
    # Unlike a quote, which reports a placeholder for the peak gate to judge: a bar's prices are
    # divided by and compared, and the connector has already dropped the broker's placeholders.
    with pytest.raises(ValidationError):
        _history_bar(**{field: value})


def test_a_history_is_dated_with_its_zone() -> None:
    fields: dict[str, object] = {
        "instrument_id": 1000047,
        "symbol": "NUKO",
        "primary_exchange": "NASDAQ",
        "bars": (_history_bar(),),
    }
    with pytest.raises(ValidationError):
        DailyHistory.model_validate(fields | {"fetched_at": datetime(2026, 10, 12, 9, 0)})  # noqa: DTZ001
    assert DailyHistory.model_validate(fields | {"fetched_at": datetime(2026, 10, 12, tzinfo=UTC)})


# --- Candidates t09: the TRADES bar's volume ------------------------------------------------------


def test_a_history_bar_may_lack_its_volume() -> None:
    assert _history_bar().split_volume is None


def test_a_history_bar_keeps_a_zero_volume() -> None:
    # A session in which nothing traded, as the broker said; unlike a price, 0 is a volume.
    assert _history_bar(split_volume=0.0).split_volume == 0.0


@pytest.mark.parametrize("value", [-1.0, float("nan"), float("inf")])
def test_a_history_bar_refuses_what_is_no_volume(value: float) -> None:
    # The connector turns the broker's -1 and NaN into None; absence has one spelling.
    with pytest.raises(ValidationError):
        _history_bar(split_volume=value)


def test_a_bar_without_a_volume_is_the_bar_it_was_before_t09() -> None:
    # A bar as callers built it before t09 validates, compares and serialises as it did: the volume
    # is one more field, never a changed one.
    before: dict[str, object] = {
        "session": date(2024, 6, 7),
        "adj_open": 119.4,
        "adj_close": 120.5,
        "split_close": 120.888,
    }
    bar = HistoryBar.model_validate(before)
    assert bar == _history_bar(split_close=120.888)
    assert bar.model_dump(exclude={"split_volume"}) == before | dict.fromkeys(
        ("split_open", "split_high", "split_low")
    )
    with_volume = _history_bar(split_volume=239856120.0)
    assert HistoryBar.model_validate_json(with_volume.model_dump_json()) == with_volume
    assert with_volume != _history_bar()


# ------------------------------------------- the exchange in the broker's words (17 Nov 2026)
@pytest.mark.parametrize(
    ("name", "spelled"),
    [
        ("Nasdaq", "NASDAQ"),  # the SEC's spelling
        ("NASDAQ", "NASDAQ"),  # already the broker's
        ("NYSE", "NYSE"),
        ("NYSE American", "AMEX"),
        ("AMEX", "AMEX"),
        ("OTC", None),  # not asked on
        ("", None),
        (None, None),
    ],
)
def test_an_exchange_is_named_as_the_broker_names_it(name: str | None, spelled: str | None) -> None:
    from trading_agent.ibkr.models import broker_exchange

    assert broker_exchange(name) == spelled
