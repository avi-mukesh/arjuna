"""Order planner: target weights to orders (ADR 0016, docs/concepts/order-planning.md)."""

from __future__ import annotations

import datetime as dt
import math

import pytest

from arjuna.execution.broker import Order, Side
from arjuna.execution.order_planner import (
    OrderPlan,
    choose_trades,
    plan_orders,
    rebalance_order_prefix,
)
from tests.unit.broker_helpers import account


def plan(
    targets: dict[str, float],
    snapshot: object,
    *,
    band: float = 0.02,
    max_turnover: float = 1.0,
    max_gross: float = 1.0,
) -> OrderPlan:
    """Choose with the band and size from the same snapshot (no overnight move)."""
    trade = choose_trades(targets, snapshot, band)  # type: ignore[arg-type]
    return plan_orders(
        targets,
        trade,
        snapshot,  # type: ignore[arg-type]
        max_gross=max_gross,
        max_turnover=max_turnover,
        order_prefix="r1",
    )


def notionals(p: OrderPlan) -> dict[str, float | None]:
    return {o.symbol: o.notional for o in p.orders}


# ------------------------------------------------------------------ the band and full exits


def test_spy_at_the_band_edge_trades_like_the_engine() -> None:
    """Learning log Q1: $18,000 of SPY in $100,000, target 0.20, band 0.02.

    On paper the gap equals the band and nothing trades; in floats 0.20 - 0.18 is a hair over
    0.02, so the planner trades, exactly as the backtest engine would.
    """
    snapshot = account(82_000.0, {"SPY": (36.0, 500.0)})
    assert choose_trades({"SPY": 0.20}, snapshot, 0.02) == {"SPY"}
    assert plan({"SPY": 0.20}, snapshot).orders == (Order("r1-SPY", "SPY", Side.BUY, 2_000.0),)


def test_inside_the_band_nothing_trades() -> None:
    snapshot = account(81_000.0, {"SPY": (38.0, 500.0)})  # 0.19
    assert plan({"SPY": 0.20}, snapshot).orders == ()


def test_a_full_exit_sells_every_share_even_after_the_price_moves() -> None:
    """Learning log Q2: 15 TLT at $100 (0.015 of NAV), target 0: the band alone wouldn't trade."""
    at_close = account(98_500.0, {"TLT": (15.0, 100.0)})
    trade = choose_trades({"TLT": 0.0}, at_close, 0.02)
    assert trade == {"TLT"}
    after_open = account(98_500.0, {"TLT": (15.0, 102.0)})  # TLT rose overnight
    p = plan_orders(
        {"TLT": 0.0}, trade, after_open, max_gross=1.0, max_turnover=0.5, order_prefix="r1"
    )
    assert p.orders == (Order("r1-TLT", "TLT", Side.SELL, qty=15.0),)
    assert p.turnover == pytest.approx(15 * 102 / 100_030)


def test_trades_chosen_at_the_close_are_sized_after_the_open() -> None:
    """Chosen at the close with SPY at 0.10; SPY rises 10% overnight, so less is bought."""
    targets = {"SPY": 0.30}
    trade = choose_trades(targets, account(90_000.0, {"SPY": (20.0, 500.0)}), 0.02)
    after_open = account(90_000.0, {"SPY": (20.0, 550.0)})  # NAV 101,000, SPY 0.1089
    p = plan_orders(targets, trade, after_open, max_gross=1.0, max_turnover=1.0, order_prefix="r")
    assert notionals(p) == {"SPY": math.floor((0.30 * 101_000 - 11_000) * 100) / 100}


# ------------------------------------------------------------------ scaling


def test_turnover_above_the_limit_scales_every_trade_by_one_factor() -> None:
    """From cash, targets add to 0.9 but the limit is 0.5: every buy x 0.5/0.9 (ADR 0014)."""
    p = plan({"SPY": 0.4, "TLT": 0.3, "GLD": 0.2}, account(100_000.0), max_turnover=0.5)
    assert p.turnover_scale == pytest.approx(0.5 / 0.9)
    assert notionals(p) == {"GLD": 11_111.11, "SPY": 22_222.22, "TLT": 16_666.66}
    assert p.turnover <= 0.5


def test_a_scaled_full_exit_sells_that_fraction_of_the_shares() -> None:
    """Exit 0.3 of TLT and buy 0.5 of SPY: turnover 0.8, scaled by 0.625 to fit 0.5."""
    p = plan({"TLT": 0.0, "SPY": 0.5}, account(70_000.0, {"TLT": (300.0, 100.0)}), max_turnover=0.5)
    assert p.turnover_scale == pytest.approx(0.625)
    assert p.orders == (
        Order("r1-TLT", "TLT", Side.SELL, qty=187.5),  # sells come first
        Order("r1-SPY", "SPY", Side.BUY, notional=31_250.0),
    )


def test_buys_are_scaled_so_cash_never_goes_negative() -> None:
    """SPY has drifted to 0.70 (inside the band, left alone): a 0.5 GLD buy fits only 0.3."""
    p = plan({"SPY": 0.71, "GLD": 0.5}, account(30_000.0, {"SPY": (140.0, 500.0)}))
    assert notionals(p) == {"GLD": 30_000.0}


def test_rounding_cents_are_trimmed_off_the_largest_buy() -> None:
    """No cash; two sells of $3,333.335 each round down to $3,333.33, raising $6,666.66.

    The buy they fund is $6,666.67 to the cent, one cent more than there is, so it's trimmed.
    """
    snapshot = account(0.0, {"A": (50.0, 100.0), "B": (50.0, 100.0)})  # NAV $10,000
    targets = {"A": 0.5 - 0.3333335, "B": 0.5 - 0.3333335, "C": 0.666667}
    p = plan(targets, snapshot, band=0.0, max_turnover=2.0)  # 1.33 traded: no scaling here
    assert notionals(p) == {"A": 3_333.33, "B": 3_333.33, "C": 6_666.66}


def test_a_sell_too_small_to_place_is_trimmed_off_the_buys() -> None:
    """Found by the property test in test_limits.py. GLD's $0.26 sell is under the $1 minimum,
    so it's dropped, and the cash the buy fit counted on from it never arrives."""
    snapshot = account(0.0, {"SPY": (1.0, 1.0), "GLD": (0.25, 63.0), "TLT": (10.0, 99.0)})
    targets = {"SPY": 0.0, "TLT": 0.0, "GLD": 0.015625 / 1.015625, "TIP": 1.0 / 1.015625}
    p = plan(targets, snapshot, band=0.0)
    assert "GLD" in p.dropped
    raised = sum(
        o.value_at(99.0 if o.symbol == "TLT" else 1.0) for o in p.orders if o.side is Side.SELL
    )
    spent = sum(o.notional or 0.0 for o in p.orders if o.side is Side.BUY)
    assert 0 < spent <= raised


def test_a_cash_shortfall_beyond_rounding_is_refused_not_trimmed() -> None:
    """max_gross 1.5 asks for $150,000 of buys from $100,000: that's borrowing, not rounding."""
    targets = {"SPY": 0.5, "TLT": 0.5, "GLD": 0.5}
    with pytest.raises(ValueError, match=r"need 50,000\.00 more cash"):
        plan(targets, account(100_000.0), band=0.0, max_gross=1.5, max_turnover=2.0)


# ------------------------------------------------------------------ rounding and limits


def test_amounts_round_down_to_cents_and_tiny_trades_are_dropped() -> None:
    p = plan({"SPY": 0.123456789, "GLD": 0.000004}, account(100_000.0), band=0.0)
    assert notionals(p) == {"SPY": 12_345.67}  # 12,345.6789 rounded down
    assert p.dropped == ("GLD",)  # $0.40 is below the $1 minimum


def test_order_ids_name_the_rebalance_and_the_symbol() -> None:
    p = plan({"SPY": 0.5}, account(100_000.0))
    assert [o.client_order_id for o in p.orders] == ["r1-SPY"]


def test_the_order_prefix_is_the_same_when_a_rebalance_is_retried() -> None:
    """Same env and trade date, same ids: the broker refuses an order already sent."""
    day = dt.date(2026, 12, 7)
    assert rebalance_order_prefix("paper", day) == "paper-20261207"
    assert rebalance_order_prefix("paper", day) == rebalance_order_prefix("paper", day)
    assert rebalance_order_prefix("live", day) != rebalance_order_prefix("paper", day)
    with pytest.raises(ValueError, match="env"):
        rebalance_order_prefix("Paper 1", day)


@pytest.mark.parametrize(
    ("targets", "message"),
    [
        ({"SPY": -0.1}, "long/flat"),
        ({"SPY": math.nan}, "finite"),
        ({"GLD": 0.1}, "held symbols with no target"),  # SPY is held
    ],
)
def test_bad_targets_are_refused(targets: dict[str, float], message: str) -> None:
    with pytest.raises(ValueError, match=message):
        choose_trades(targets, account(50_000.0, {"SPY": (100.0, 500.0)}), 0.02)


def test_other_bad_inputs_are_refused() -> None:
    snapshot = account(100_000.0)
    with pytest.raises(ValueError, match="band"):
        choose_trades({"SPY": 0.1}, snapshot, -0.01)
    with pytest.raises(ValueError, match="have no target"):
        plan_orders({"SPY": 0.1}, {"GLD"}, snapshot, max_gross=1, max_turnover=1, order_prefix="r")
    with pytest.raises(ValueError, match="one cent"):
        plan_orders(
            {"SPY": 1e-8},
            {"SPY"},
            snapshot,
            max_gross=1,
            max_turnover=1,
            order_prefix="r",
            min_notional=0.0,
        )
    with pytest.raises(ValueError, match="order_prefix"):
        plan_orders({"SPY": 0.1}, {"SPY"}, snapshot, max_gross=1, max_turnover=1, order_prefix="")
    with pytest.raises(ValueError, match="positive NAV"):
        plan_orders(
            {"SPY": 0.1}, {"SPY"}, account(0.0), max_gross=1, max_turnover=1, order_prefix="r"
        )
