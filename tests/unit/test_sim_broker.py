"""SimBroker: a cash account that fills market orders at the price it was given."""

from __future__ import annotations

import datetime as dt

import pytest

from arjuna.execution.broker import DuplicateOrderError, Order, OrderRejectedError, Side
from arjuna.execution.sim import SimBroker
from arjuna.risk.kill_switch import InMemoryKillSwitchStore, KillSwitch, KillSwitchEngagedError
from tests.unit.broker_helpers import open_switch

NOW = dt.datetime(2026, 12, 7, 14, 32, tzinfo=dt.UTC)


def sim(**kwargs: object) -> SimBroker:
    return SimBroker(open_switch(), clock=lambda: NOW, **kwargs)  # type: ignore[arg-type]


def tlt_account() -> SimBroker:
    """Learning log 2026-12-05, Q2: NAV $100,000 with 15 TLT at $100 ($1,500, 0.015 of NAV)."""
    return sim(cash=98_500.0, positions={"TLT": 15.0}, prices={"TLT": 100.0})


def sell(cid: str, *, notional: float | None = None, qty: float | None = None) -> Order:
    return Order(client_order_id=cid, symbol="TLT", side=Side.SELL, notional=notional, qty=qty)


def test_a_notional_buy_fills_at_the_price() -> None:
    broker = sim(cash=10_000.0, prices={"SPY": 500.0})
    broker.submit(Order("o1", "SPY", Side.BUY, notional=1_000.0))
    account = broker.account()
    assert account.cash == 9_000.0
    assert account.positions[0].qty == pytest.approx(2.0)
    assert account.nav == pytest.approx(10_000.0)
    [fill] = broker.fills(["o1"])
    assert (fill.qty, fill.price, fill.filled_at) == (pytest.approx(2.0), 500.0, NOW)


def test_selling_every_share_exits_fully_whatever_the_price() -> None:
    for price in (102.0, 98.0):
        broker = tlt_account()
        broker.set_prices({"TLT": price})
        broker.submit(sell("exit", qty=15.0))
        account = broker.account()
        assert account.positions == ()
        assert account.cash == pytest.approx(98_500.0 + 15 * price)


def test_a_dollar_sell_after_a_rise_leaves_a_remainder() -> None:
    broker = tlt_account()
    broker.set_prices({"TLT": 102.0})
    broker.submit(sell("s1", notional=1_500.0))  # 14.71 shares
    [tlt] = broker.account().positions
    assert tlt.qty == pytest.approx(15 - 1_500 / 102)  # 0.29 shares left
    assert tlt.market_value == pytest.approx(30.0)


def test_a_dollar_sell_after_a_fall_is_refused_as_an_oversell() -> None:
    broker = tlt_account()
    broker.set_prices({"TLT": 98.0})
    before = broker.account()
    with pytest.raises(OrderRejectedError, match=r"only 15\.000000 are held"):
        broker.submit(sell("s1", notional=1_500.0))  # 15.31 shares
    assert broker.account() == before
    assert broker.fills(["s1"]) == []


def test_a_buy_given_as_text_buys() -> None:
    broker = sim(cash=1_000.0, positions={"SPY": 5.0}, prices={"SPY": 100.0})
    broker.submit(Order("o1", "SPY", "buy", notional=100.0))  # type: ignore[arg-type]
    account = broker.account()
    assert (account.cash, account.positions[0].qty) == (900.0, pytest.approx(6.0))


def test_buys_are_limited_to_the_cash() -> None:
    broker = sim(cash=1_000.0, prices={"SPY": 500.0})
    with pytest.raises(OrderRejectedError, match="no margin"):
        broker.submit(Order("o1", "SPY", Side.BUY, notional=1_000.01))
    broker.submit(Order("o2", "SPY", Side.BUY, notional=1_000.0))
    assert broker.account().cash == 0.0


@pytest.mark.parametrize(
    ("order", "message"),
    [
        (Order("o9", "GLD", Side.BUY, notional=100.0), "no price for GLD"),
        (Order("o9", "SPY", Side.SELL, qty=1.0), "can't go short"),  # SPY isn't held
        (Order("used", "TLT", Side.SELL, qty=1.0), "already used"),
    ],
)
def test_refused_orders_change_nothing(order: Order, message: str) -> None:
    broker = sim(cash=98_500.0, positions={"TLT": 15.0}, prices={"TLT": 100.0, "SPY": 500.0})
    broker.submit(sell("used", qty=1.0))
    before = broker.account()
    with pytest.raises(OrderRejectedError, match=message):
        broker.submit(order)
    assert broker.account() == before


def test_a_reused_id_is_a_duplicate_not_just_a_refusal() -> None:
    """The runner counts DuplicateOrderError as "already sent" (ADR 0017); other refusals halt."""
    broker = tlt_account()
    broker.submit(sell("paper-20261207-TLT", qty=5.0))
    with pytest.raises(DuplicateOrderError):
        broker.submit(sell("paper-20261207-TLT", qty=5.0))
    assert broker.account().positions[0].qty == pytest.approx(10.0)  # sold once, not twice
    with pytest.raises(OrderRejectedError) as refused:
        broker.submit(sell("other", qty=50.0))
    assert not isinstance(refused.value, DuplicateOrderError)


def test_the_kill_switch_stops_the_sim_too() -> None:
    broker = SimBroker(KillSwitch(InMemoryKillSwitchStore()), cash=1_000.0, prices={"SPY": 500.0})
    with pytest.raises(KillSwitchEngagedError):
        broker.submit(Order("o1", "SPY", Side.BUY, notional=100.0))
    assert broker.account().cash == 1_000.0
    assert broker.fills(["o1"]) == []


def test_fills_come_back_in_the_order_asked_and_skip_unknown_ids() -> None:
    broker = sim(cash=10_000.0, prices={"SPY": 500.0, "TLT": 100.0})
    broker.submit(Order("a", "SPY", Side.BUY, notional=1_000.0))
    broker.submit(Order("b", "TLT", Side.BUY, notional=500.0))
    assert [f.client_order_id for f in broker.fills(["b", "missing", "a"])] == ["b", "a"]


def test_setup_checks() -> None:
    with pytest.raises(ValueError, match="cash"):
        sim(cash=-1.0)
    with pytest.raises(ValueError, match="whole cents"):
        sim(cash=100.005)
    with pytest.raises(ValueError, match="shares of TLT"):
        sim(cash=0.0, positions={"TLT": 0.0})
    with pytest.raises(ValueError, match="price for TLT"):
        sim(cash=0.0, prices={"TLT": 0.0})
    with pytest.raises(ValueError, match="no price for held"):
        sim(cash=0.0, positions={"TLT": 1.0}).account()
