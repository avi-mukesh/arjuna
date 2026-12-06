"""Turn target weights into orders (PLAN.md section 4, ADR 0016, docs/concepts/order-planning.md).

Two steps, matching the backtest engine's timing (ADR 0003):

1. **At the decision close,** ``choose_trades`` applies the no-trade band to the account as it
   stands: which assets trade at all.
2. **After the next open,** ``plan_orders`` sizes those trades from the account as it is then
   (prices and NAV have moved overnight), with the engine's rules from
   ``portfolio/rebalance.py``:

   * each chosen asset moves all the way to its target;
   * buys are scaled down if they'd take the book above ``max_gross`` (cash stays >= 0);
   * every trade is scaled by one factor if the total is above the turnover limit (ADR 0014);
   * a **full exit** (target 0) sells a number of shares, never a dollar amount, so a price
     move can't leave a remainder or oversell;
   * dollar amounts are rounded *down* to whole cents (never trade more than planned), and an
     order below the minimum is dropped;
   * sells come first, so their cash is there for the buys.

Pure functions: no broker calls. ``risk/limits.py`` then checks the plan before anything is sent.
"""

from __future__ import annotations

import datetime as dt
import math
import re
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass, replace

import numpy as np

from arjuna.execution.broker import AccountSnapshot, Order, Side
from arjuna.portfolio.rebalance import band_mask, fit_buys, turnover_scale

MIN_NOTIONAL = 1.0
"""Smallest dollar order (Alpaca's minimum for a notional order). Smaller trades are dropped."""

ROUNDING_PER_SELL = 0.01
"""Dollars. Rounding a sell down to the cent can cost the buys up to this much cash."""


def rebalance_order_prefix(env: str, trade_date: dt.date) -> str:
    """Order-id prefix for one rebalance, e.g. ``paper-20261207``.

    It depends only on the environment and the trade date, so a retried submit for the same
    rebalance builds the same ids and the broker refuses any order already sent. (A run_id
    would change on every retry and let duplicates through.)
    """
    if not re.fullmatch(r"[a-z]+", env):
        raise ValueError(f"env must be lower-case letters, got {env!r}")
    return f"{env}-{trade_date:%Y%m%d}"


@dataclass(frozen=True)
class OrderPlan:
    orders: tuple[Order, ...]
    """Sells first, then buys; each group by symbol."""
    nav: float
    """The NAV the orders were sized from."""
    turnover: float
    """Total traded / NAV, after scaling and rounding."""
    turnover_scale: float
    """The factor every trade was multiplied by: 1.0 unless the turnover limit bound."""
    dropped: tuple[str, ...]
    """Symbols whose trade was below the minimum order, so not placed."""


def _symbols(targets: Mapping[str, float], account: AccountSnapshot) -> list[str]:
    bad = sorted(s for s, w in targets.items() if not (math.isfinite(w) and w >= 0.0))
    if bad:
        raise ValueError(f"targets must be finite and >= 0 (long/flat, ADR 0013): {bad}")
    missing = sorted({p.symbol for p in account.positions} - set(targets))
    if missing:
        raise ValueError(f"held symbols with no target: {missing} (reconcile first)")
    return sorted(targets)


def _arrays(
    targets: Mapping[str, float], account: AccountSnapshot, symbols: Sequence[str]
) -> tuple[np.ndarray, np.ndarray]:
    weights = account.weights()
    goal = np.array([targets[s] for s in symbols], dtype="float64")
    held = np.array([weights.get(s, 0.0) for s in symbols], dtype="float64")
    return goal, held


def choose_trades(
    targets: Mapping[str, float], account: AccountSnapshot, band: float
) -> frozenset[str]:
    """At the decision close: the symbols the band lets trade (the engine's rule, exactly)."""
    if band < 0:
        raise ValueError(f"band must be >= 0, got {band}")
    symbols = _symbols(targets, account)
    goal, held = _arrays(targets, account, symbols)
    mask = band_mask(goal, held, band)
    return frozenset(s for s, m in zip(symbols, mask, strict=True) if m)


def _cents_down(dollars: float) -> float:
    """Round down to whole cents. The 1e-6 absorbs float noise (0.29 * 100 = 28.999...96)."""
    return math.floor(dollars * 100.0 + 1e-6) / 100.0


def plan_orders(
    targets: Mapping[str, float],
    trade: Collection[str],
    account: AccountSnapshot,
    *,
    max_gross: float,
    max_turnover: float,
    order_prefix: str,
    min_notional: float = MIN_NOTIONAL,
) -> OrderPlan:
    """After the open: orders that move the chosen symbols to target, sized from ``account``.

    ``trade`` comes from ``choose_trades`` at the decision close. ``max_turnover`` comes from
    ``risk.limits.turnover_limit``. Order ids are ``{order_prefix}-{symbol}``; build the prefix
    with ``rebalance_order_prefix`` so that retrying a rebalance can't duplicate its orders.

    Raises ValueError if the buys need more cash than the account has beyond rounding: a cash
    account can't borrow, so ``max_gross`` above 1 can only be planned while cash lasts.
    """
    if not order_prefix:
        raise ValueError("order_prefix is empty")
    if min_notional < 0.01:
        raise ValueError(f"min_notional must be at least one cent, got {min_notional}")
    symbols = _symbols(targets, account)
    unknown = sorted(set(trade) - set(symbols))
    if unknown:
        raise ValueError(f"symbols to trade have no target: {unknown}")
    nav = account.nav
    goal, held = _arrays(targets, account, symbols)  # raises unless NAV > 0

    chosen = np.array([s in trade for s in symbols])
    delta = np.where(chosen, goal - held, 0.0)
    delta = fit_buys(delta, held, np.zeros(len(symbols)), max_gross)
    scale = turnover_scale(delta, max_turnover)
    delta = delta * scale

    prices = {p.symbol: p.price for p in account.positions}
    held_qty = {p.symbol: p.qty for p in account.positions}
    sells: list[Order] = []
    buys: list[Order] = []
    dropped: list[str] = []
    unsold = 0.0  # cash fit_buys counted on from sells too small to place
    for symbol, target, d in zip(symbols, goal, delta, strict=True):
        if d == 0.0:
            continue
        cid = f"{order_prefix}-{symbol}"
        if target == 0.0 and symbol in held_qty:  # full exit: shares, scaled like the rest
            sells.append(Order(cid, symbol, Side.SELL, qty=held_qty[symbol] * scale))
            continue
        notional = _cents_down(abs(float(d)) * nav)
        if notional < min_notional:
            dropped.append(symbol)
            if d < 0:
                unsold += abs(float(d)) * nav
            continue
        side = Side.BUY if d > 0 else Side.SELL
        (buys if side is Side.BUY else sells).append(Order(cid, symbol, side, notional=notional))

    def value(order: Order) -> float:
        return order.value_at(prices.get(order.symbol, 0.0))

    def proceeds(order: Order) -> float:  # a broker credits a sale of shares to the cent
        return order.notional if order.notional is not None else _cents_down(value(order))

    # When fit_buys left no cash spare, the buys can come up a little short: each sell rounded
    # down to the cent, and each sell too small to place, raises less than it counted on. Trim
    # that off the largest buy. A bigger shortfall means borrowing (max_gross above 1, or
    # negative cash): refuse it rather than silently drop a position.
    excess = sum(value(b) for b in buys) - (account.cash + sum(proceeds(o) for o in sells))
    if excess > ROUNDING_PER_SELL * len(sells) + unsold + 1e-6:
        raise ValueError(
            f"the buys need {excess:,.2f} more cash than the account has: a cash account can't "
            f"borrow (max_gross is {max_gross})"
        )
    if excess > 0 and buys:
        k = max(range(len(buys)), key=lambda i: value(buys[i]))
        trimmed = _cents_down(value(buys[k]) - excess)
        if trimmed >= min_notional:
            buys[k] = replace(buys[k], notional=trimmed)
        else:
            dropped.append(buys.pop(k).symbol)

    orders = tuple(sells + buys)
    return OrderPlan(
        orders=orders,
        nav=nav,
        turnover=sum(value(o) for o in orders) / nav,
        turnover_scale=scale,
        dropped=tuple(sorted(dropped)),
    )
