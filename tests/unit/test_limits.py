"""Pre-trade risk checks: a breach halts the whole rebalance (ADRs 0002 and 0014)."""

from __future__ import annotations

import pytest
from hypothesis import assume, given, settings
from hypothesis import strategies as st

from arjuna.config.schema import RiskLimits
from arjuna.execution.broker import AccountSnapshot, Order, Side
from arjuna.execution.order_planner import OrderPlan, choose_trades, plan_orders
from arjuna.execution.sim import SimBroker
from arjuna.risk.limits import RiskLimitBreachError, check_orders, turnover_limit
from tests.unit.broker_helpers import account, open_switch

UNIVERSE = ("SPY", "TLT", "GLD", "TIP")


def limits(**overrides: object) -> RiskLimits:
    """The paper account's limits (configs/environments/paper.yaml)."""
    values: dict[str, object] = {
        "max_order_notional": 25_000.0,
        "max_daily_turnover": 0.5,
        "initial_deployment_max_turnover": 1.0,
        "max_gross_leverage": 1.0,
        "reconcile_tolerance": 0.01,
    }
    values.update(overrides)
    return RiskLimits.model_validate(values)


def planned(*orders: Order, nav: float = 100_000.0) -> OrderPlan:
    return OrderPlan(orders=orders, nav=nav, turnover=0.0, turnover_scale=1.0, dropped=())


def breaches(plan: OrderPlan, snapshot: AccountSnapshot, **kwargs: object) -> tuple[str, ...]:
    with pytest.raises(RiskLimitBreachError) as info:
        check_orders(plan, snapshot, kwargs.pop("lim", limits()), universe=UNIVERSE, **kwargs)  # type: ignore[arg-type]
    return info.value.breaches


def buy(symbol: str, notional: float) -> Order:
    return Order(f"r1-{symbol}", symbol, Side.BUY, notional=notional)


CASH = account(100_000.0)


def test_a_normal_rebalance_passes() -> None:
    check_orders(
        planned(buy("SPY", 20_000.0), buy("TLT", 15_000.0)), CASH, limits(), universe=UNIVERSE
    )


def test_an_order_above_the_order_limit_halts_instead_of_shrinking() -> None:
    """ADR 0014: the order-size check is a tripwire for errors; nothing is shrunk."""
    [message] = breaches(planned(buy("TIP", 26_000.0)), CASH)
    assert "TIP for 26,000.00 is above the 25,000.00 order limit" in message


def test_an_exit_above_the_order_limit_goes_ahead() -> None:
    """ADR 0014 (2026-12-06): TIP held at the 25% cap rose to $26,000. Selling all of it is an
    exit, so it isn't held to the order limit; a dollar sell of the same size still is."""
    snapshot = account(74_000.0, {"TIP": (260.0, 100.0)})
    exit_all = planned(Order("r1-TIP", "TIP", Side.SELL, qty=260.0))
    check_orders(exit_all, snapshot, limits(), universe=UNIVERSE)
    dollars = planned(Order("r1-TIP", "TIP", Side.SELL, notional=26_000.0))
    [message] = breaches(dollars, snapshot)
    assert "sell TIP for 26,000.00 is above the 25,000.00 order limit" in message


def test_every_breach_is_listed() -> None:
    plan = planned(buy("XYZ", 26_000.0), buy("SPY", 20_000.0), buy("TLT", 20_000.0))
    found = breaches(plan, CASH)
    assert any("XYZ is not an allowed symbol" in b for b in found)
    assert any("order limit" in b for b in found)
    assert any("turnover 0.6600 of NAV is above the 0.5 limit" in b for b in found)


def test_allowed_symbols_replace_the_universe() -> None:
    [message] = breaches(planned(buy("SPY", 1_000.0)), CASH, lim=limits(allowed_symbols=("TLT",)))
    assert "SPY is not an allowed symbol" in message


def test_gross_exposure_after_trading_is_capped() -> None:
    snapshot = account(30_000.0, {"SPY": (140.0, 500.0)})  # 0.70 invested
    found = breaches(planned(buy("GLD", 40_000.0)), snapshot, lim=limits(max_order_notional=1e6))
    assert any("gross exposure after trading 1.1000" in b for b in found)


def test_selling_more_shares_than_held_is_a_breach() -> None:
    snapshot = account(98_500.0, {"TLT": (15.0, 100.0)})
    exits = planned(
        Order("r1-TLT", "TLT", Side.SELL, qty=16.0), Order("r1-GLD", "GLD", Side.SELL, qty=1.0)
    )
    found = breaches(exits, snapshot)
    assert "sells 16.000000 shares of TLT but 15.000000 are held" in found
    assert "sells GLD, which isn't held (a cash account can't go short)" in found


def test_a_dollar_sell_is_checked_against_holdings_too() -> None:
    """$10,000 of TLT held: selling $12,000 of it, or $500 of GLD (not held), would go short."""
    snapshot = account(90_000.0, {"TLT": (100.0, 100.0)})
    plan = planned(
        Order("r1-TLT", "TLT", Side.SELL, notional=12_000.0),
        Order("r1-GLD", "GLD", Side.SELL, notional=500.0),
    )
    found = breaches(plan, snapshot)
    assert "sells TLT for 12,000.00 but only 10,000.00 is held" in found
    assert "sells GLD, which isn't held (a cash account can't go short)" in found
    everything = planned(Order("r1-TLT", "TLT", Side.SELL, notional=10_000.0))
    check_orders(everything, snapshot, limits(), universe=UNIVERSE)  # selling all of it is fine


def test_a_plan_sized_for_another_nav_is_refused() -> None:
    [message] = breaches(planned(buy("SPY", 1_000.0), nav=90_000.0), CASH)
    assert "plan again" in message


def test_two_orders_for_one_symbol_is_a_breach() -> None:
    plan = planned(buy("SPY", 1_000.0), Order("r2-SPY", "SPY", Side.BUY, notional=1_000.0))
    assert breaches(plan, CASH) == ("more than one order for SPY",)


def test_initial_deployment_only_from_an_empty_account() -> None:
    """ADR 0002: the 1.0 cap needs the flag *and* no positions."""
    assert turnover_limit(limits(), CASH) == 0.5
    assert turnover_limit(limits(), CASH, initial_deployment=True) == 1.0
    full = planned(buy("SPY", 25_000.0), buy("TLT", 25_000.0), buy("GLD", 25_000.0))
    check_orders(full, CASH, limits(), universe=UNIVERSE, initial_deployment=True)
    holding = account(50_000.0, {"SPY": (100.0, 500.0)})
    with pytest.raises(RiskLimitBreachError, match="initial-deployment refused"):
        turnover_limit(limits(), holding, initial_deployment=True)


def test_an_initial_deployment_refusal_is_listed_with_the_other_breaches() -> None:
    holding = account(50_000.0, {"SPY": (100.0, 500.0)})
    found = breaches(planned(buy("XYZ", 1_000.0)), holding, initial_deployment=True)
    assert any("initial-deployment refused" in b for b in found)
    assert "XYZ is not an allowed symbol" in found


# ------------------------------------------------------------------ planner + checks + broker

holdings = st.dictionaries(
    st.sampled_from(UNIVERSE),
    st.tuples(st.floats(0.01, 500.0), st.floats(1.0, 600.0)),
    max_size=len(UNIVERSE),
)


@settings(max_examples=200, deadline=None)
@given(
    cash=st.floats(0.0, 200_000.0),
    held=holdings,
    raw=st.lists(st.floats(0.0, 1.0), min_size=len(UNIVERSE), max_size=len(UNIVERSE)),
    band=st.sampled_from([0.0, 0.02, 0.05]),
    cap=st.floats(0.05, 1.0),
)
def test_planned_orders_pass_the_checks_and_a_cash_account_fills_them_all(
    cash: float,
    held: dict[str, tuple[float, float]],
    raw: list[float],
    band: float,
    cap: float,
) -> None:
    cash = round(cash, 2)  # brokers hold cash in whole cents
    snapshot = account(cash, held)
    assume(snapshot.nav > 1_000.0)
    total = max(sum(raw), 1.0)
    targets = {s: w / total for s, w in zip(UNIVERSE, raw, strict=True)}  # long/flat, sum <= 1

    trade = choose_trades(targets, snapshot, band)
    plan = plan_orders(targets, trade, snapshot, max_gross=1.0, max_turnover=cap, order_prefix="p")
    lim = limits(max_order_notional=1e12, max_daily_turnover=cap)
    check_orders(plan, snapshot, lim, universe=UNIVERSE)  # turnover and gross hold by design

    for order in plan.orders:
        if order.notional is not None:
            assert round(order.notional, 2) == order.notional  # whole cents
            assert order.notional >= 1.0
    broker = SimBroker(
        open_switch(),
        cash=cash,
        positions={s: q for s, (q, _) in held.items()},
        prices={s: p for s, (_, p) in held.items()} | {s: 100.0 for s in UNIVERSE if s not in held},
    )
    for order in plan.orders:
        broker.submit(order)  # never rejected: no oversell, buys fit the cash
    # Trading moves only money between cash and shares (sales are credited to the cent).
    assert abs(broker.account().nav - snapshot.nav) <= 0.01 * len(plan.orders) + 1e-9
