"""Orders, fills, positions, account snapshots, and the kill-switch check in Broker.submit."""

from __future__ import annotations

import datetime as dt
import math
from collections.abc import Iterable

import pytest

from arjuna.execution.broker import (
    AccountSnapshot,
    Broker,
    Fill,
    Order,
    Position,
    Side,
)
from arjuna.risk.kill_switch import InMemoryKillSwitchStore, KillSwitch, KillSwitchEngagedError
from tests.unit.broker_helpers import BrokenStore, open_switch


def buy(cid: str = "o1", notional: float = 1_000.0) -> Order:
    return Order(client_order_id=cid, symbol="SPY", side=Side.BUY, notional=notional)


# ------------------------------------------------------------------ orders


def test_an_order_is_sized_by_notional_or_qty() -> None:
    assert buy().shares_at(500.0) == pytest.approx(2.0)
    exit_ = Order(client_order_id="o2", symbol="TLT", side=Side.SELL, qty=15.0)
    assert exit_.shares_at(102.0) == 15.0  # the whole position, whatever the price


@pytest.mark.parametrize(
    ("kwargs", "message"),
    [
        ({"notional": 100.0, "qty": 1.0}, "exactly one"),
        ({}, "exactly one"),
        ({"notional": 0.0}, "positive"),
        ({"notional": -5.0}, "positive"),
        ({"notional": math.nan}, "positive"),
        ({"notional": math.inf}, "positive"),
        ({"notional": 100.005}, "whole cents"),
        ({"notional": 0.1 + 0.2}, "whole cents"),  # 0.30000000000000004
        ({"qty": 0.0, "side": Side.SELL}, "positive"),
        ({"qty": 2.0, "side": Side.BUY}, "buy by notional"),
        ({"notional": 100.0, "client_order_id": ""}, "client_order_id"),
        ({"notional": 100.0, "client_order_id": "x" * 49}, "client_order_id"),
        ({"notional": 100.0, "symbol": ""}, "symbol"),
    ],
)
def test_bad_orders_are_refused(kwargs: dict[str, object], message: str) -> None:
    fields: dict[str, object] = {"client_order_id": "o1", "symbol": "SPY", "side": Side.BUY}
    fields.update(kwargs)
    with pytest.raises(ValueError, match=message):
        Order(**fields)  # type: ignore[arg-type]


def test_a_side_given_as_text_is_stored_as_a_side() -> None:
    """Code compares with ``is Side.BUY``: a plain "buy" string must not read as a sell."""
    order = Order("o1", "SPY", "buy", notional=100.0)  # type: ignore[arg-type]
    assert order.side is Side.BUY
    fill = Fill("o1", "SPY", "sell", qty=1.0, price=1.0, filled_at=dt.datetime.now(dt.UTC))  # type: ignore[arg-type]
    assert fill.side is Side.SELL
    with pytest.raises(ValueError, match="hold"):
        Order("o2", "SPY", "hold", notional=100.0)  # type: ignore[arg-type]


def test_fill_and_position_values() -> None:
    fill = Fill("o1", "SPY", Side.BUY, qty=2.0, price=500.0, filled_at=dt.datetime.now(dt.UTC))
    assert fill.notional == 1_000.0
    assert Position("SPY", qty=2.0, price=510.0).market_value == 1_020.0
    with pytest.raises(ValueError, match="qty"):
        Position("SPY", qty=-1.0, price=510.0)  # long/flat only


# ------------------------------------------------------------------ account


def test_account_nav_and_weights() -> None:
    account = AccountSnapshot(
        cash=80_000.0,
        positions=(Position("SPY", 36.0, 500.0), Position("TLT", 20.0, 100.0)),
    )
    assert account.nav == 100_000.0
    assert account.weights() == pytest.approx({"SPY": 0.18, "TLT": 0.02})


def test_account_checks() -> None:
    with pytest.raises(ValueError, match="twice"):
        AccountSnapshot(cash=0.0, positions=(Position("SPY", 1, 500), Position("SPY", 2, 500)))
    with pytest.raises(ValueError, match="positive NAV"):
        AccountSnapshot(cash=-10.0, positions=()).weights()


# ------------------------------------------------------------------ the kill switch in submit


class SpyBroker(Broker):
    """Records what reaches _send, i.e. what would really go to the broker."""

    def __init__(self, kill_switch: KillSwitch) -> None:
        super().__init__(kill_switch)
        self.sent: list[Order] = []

    def account(self) -> AccountSnapshot:
        return AccountSnapshot(cash=0.0, positions=())

    def _send(self, order: Order) -> None:
        self.sent.append(order)

    def fills(self, client_order_ids: Iterable[str]) -> list[Fill]:
        return []

    def unfinished(self, client_order_ids: Iterable[str]) -> list[str]:
        return []

    def untradable(self, symbols: Iterable[str]) -> dict[str, str]:
        return {}


class ExplodingSwitch(KillSwitch):
    def is_engaged(self) -> bool:
        raise RuntimeError("bug in the check")


def test_submit_sends_when_the_switch_is_disengaged() -> None:
    broker = SpyBroker(open_switch())
    broker.submit(buy())
    assert broker.sent == [buy()]


@pytest.mark.parametrize(
    "switch",
    [
        KillSwitch(InMemoryKillSwitchStore()),  # never set
        KillSwitch(BrokenStore()),  # can't be read
        ExplodingSwitch(InMemoryKillSwitchStore()),  # the check itself raises
    ],
    ids=["never-set", "unreadable", "check-raises"],
)
def test_submit_sends_nothing_unless_the_switch_is_clearly_off(switch: KillSwitch) -> None:
    broker = SpyBroker(switch)
    with pytest.raises(KillSwitchEngagedError):
        broker.submit(buy())
    assert broker.sent == []


def test_engaging_the_switch_mid_batch_stops_the_rest() -> None:
    switch = open_switch()
    broker = SpyBroker(switch)
    broker.submit(buy("o1"))
    switch.engage("operator pressed stop")
    with pytest.raises(KillSwitchEngagedError):
        broker.submit(buy("o2"))
    assert [o.client_order_id for o in broker.sent] == ["o1"]
