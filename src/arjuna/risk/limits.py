"""Pre-trade risk checks (PLAN.md section 4 step 5, ADRs 0002 and 0014).

``check_orders`` runs on the whole plan before *any* order is sent. A breach halts the whole
rebalance (the runner alerts); nothing here adjusts an order. The one adjustment the limits
allow, scaling every trade to fit the turnover limit (ADR 0014), is made by the order planner,
and this check confirms it held.

The checks:

* every order is for an allowed symbol (``allowed_symbols``, or else the strategy's universe),
  and there's at most one order per symbol;
* no order is larger than ``max_order_notional`` (ADR 0014: halt, don't shrink), except an
  exit: a share-count sell can only sell what's held (checked below), and the positions the
  limit would catch are full-size ones leaving the book (ADR 0014, 2026-12-06);
* every sell is of a symbol held, for no more than is held (shares, or dollars of market value):
  a cash account can't go short;
* total traded / NAV is within the day's turnover limit (``turnover_limit``);
* gross exposure after the trades is within ``max_gross_leverage``;
* the plan was sized from this account's NAV (not a stale snapshot).
"""

from __future__ import annotations

from collections.abc import Collection, Sequence

import structlog

from arjuna.config.schema import RiskLimits
from arjuna.execution.broker import QTY_TOLERANCE, AccountSnapshot, Side
from arjuna.execution.order_planner import OrderPlan

log = structlog.get_logger(__name__)

ROUNDING_PER_ORDER = 0.01
"""Dollars. Orders are rounded to cents, so totals may differ from exact weights by this much."""


class RiskLimitBreachError(RuntimeError):
    """A pre-trade check failed: halt the rebalance, send nothing, alert."""

    def __init__(self, breaches: Sequence[str]) -> None:
        self.breaches = tuple(breaches)
        super().__init__("pre-trade checks failed, nothing sent:\n- " + "\n- ".join(breaches))


def turnover_limit(
    limits: RiskLimits, account: AccountSnapshot, *, initial_deployment: bool = False
) -> float:
    """The day's turnover cap, as a fraction of NAV.

    The initial-deployment cap (ADR 0002) applies only when the operator asks for it *and* the
    account holds nothing; asking for it with positions held is itself a breach.
    """
    if not initial_deployment:
        return limits.max_daily_turnover
    if account.positions:
        held = sorted(p.symbol for p in account.positions)
        raise RiskLimitBreachError([f"--initial-deployment refused: the account holds {held}"])
    log.warning("initial_deployment_cap", max_turnover=limits.initial_deployment_max_turnover)
    return limits.initial_deployment_max_turnover


def check_orders(
    plan: OrderPlan,
    account: AccountSnapshot,
    limits: RiskLimits,
    *,
    universe: Collection[str],
    initial_deployment: bool = False,
) -> None:
    """Raise ``RiskLimitBreachError`` listing every breach, or return if the plan may be sent."""
    nav = account.nav
    if not nav > 0:
        raise RiskLimitBreachError([f"the account's NAV is {nav:,.2f}"])
    breaches: list[str] = []
    try:
        cap = turnover_limit(limits, account, initial_deployment=initial_deployment)
    except RiskLimitBreachError as exc:  # list it with the rest, and check the normal cap
        breaches.extend(exc.breaches)
        cap = limits.max_daily_turnover
    if abs(plan.nav - nav) > ROUNDING_PER_ORDER:
        breaches.append(
            f"the plan was sized for NAV {plan.nav:,.2f} but the account's is {nav:,.2f}: "
            "plan again"
        )
    allowed = set(limits.allowed_symbols if limits.allowed_symbols is not None else universe)
    positions = {p.symbol: p for p in account.positions}
    after = account.weights()
    seen: set[str] = set()
    traded = 0.0

    for order in plan.orders:
        if order.symbol in seen:
            breaches.append(f"more than one order for {order.symbol}")
        seen.add(order.symbol)
        if order.symbol not in allowed:
            breaches.append(f"{order.symbol} is not an allowed symbol")
        position = positions.get(order.symbol)
        if order.side is Side.SELL and position is None:
            breaches.append(
                f"sells {order.symbol}, which isn't held (a cash account can't go short)"
            )
            continue
        notional, qty = order.notional, order.qty
        if qty is not None and position is not None:  # an exit, in shares
            if qty > position.qty + QTY_TOLERANCE:
                breaches.append(
                    f"sells {qty:.6f} shares of {order.symbol} but {position.qty:.6f} are held"
                )
                continue
            value = qty * position.price
        elif notional is not None:
            value = notional
            held_value = position.market_value if position is not None else 0.0
            if order.side is Side.SELL and value > held_value + ROUNDING_PER_ORDER:
                breaches.append(
                    f"sells {order.symbol} for {value:,.2f} but only {held_value:,.2f} is held"
                )
                continue
        else:
            raise AssertionError("unreachable: an Order has a notional or a qty")
        is_exit = qty is not None  # exits only: Order allows qty for sells alone
        if value > limits.max_order_notional and not is_exit:
            breaches.append(
                f"{order.side.value} {order.symbol} for {value:,.2f} is above the "
                f"{limits.max_order_notional:,.2f} order limit"
            )
        traded += value
        sign = 1.0 if order.side is Side.BUY else -1.0
        after[order.symbol] = after.get(order.symbol, 0.0) + sign * value / nav

    allowance = ROUNDING_PER_ORDER * len(plan.orders) / nav
    turnover = traded / nav
    if turnover > cap + allowance:
        breaches.append(f"turnover {turnover:.4f} of NAV is above the {cap} limit")
    gross = sum(abs(w) for w in after.values())
    if gross > limits.max_gross_leverage + allowance:
        breaches.append(
            f"gross exposure after trading {gross:.4f} is above the "
            f"{limits.max_gross_leverage} limit"
        )

    if breaches:
        log.error("pre_trade_checks_failed", breaches=breaches)
        raise RiskLimitBreachError(breaches)
    log.info(
        "pre_trade_checks_passed",
        orders=len(plan.orders),
        turnover=round(turnover, 4),
        gross=round(gross, 4),
    )
