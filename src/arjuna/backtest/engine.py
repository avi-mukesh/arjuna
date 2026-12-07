"""Daily backtest engine (docs/concepts/backtest-engine.md, ADR 0008).

Timing (CLAUDE.md, ADR 0003): targets are computed on the close of a rebalance day t; trades
fill at the open of t+1. Each session is simulated as two legs:

1. **Overnight** (close of t-1 to open of t): the *old* holdings earn
   r_on = K * (open + div) / prev_close - 1, dividends and splits included (whoever held at the
   previous close receives the dividend).
2. **Trade at the open** (only the session after a rebalance day). For each asset:
       trade if |target - holding at the decision close| > band, or target == 0 != holding
   (a full exit always trades, however small). Traded assets move to their target weight of the
   NAV at the open; costs are paid from cash. If the buys would push sum(weights) above
   ``max_gross`` (cash below 0 when it is 1.0), all buys are scaled down by the same factor.
   The cap limits *buys* only: nothing is sold to undo drift, so with ``max_gross`` below 1 the
   book can drift above it. At 1.0 drift can't push it over (long-only, cash >= 0), so the
   engine never borrows.

   Then the live risk limits, modelled as the order planner and pre-trade checks apply them
   (ADR 0014):

   * **Turnover cap** (``max_turnover``): if sum |trades| is above it, every trade is scaled by
     one factor to fit. The rest waits for later rebalances (the band compares targets with
     what is held). The first build from cash is exempt: it has its own cap (ADR 0002).
   * **Order limit** (``max_order``): if any trade, after scaling, is bigger than this fraction
     of NAV, live halts the whole rebalance, so nothing trades at that open. Trades toward a
     target of 0 are exempt, as live exempts exits (ADR 0014, 2026-12-06).
3. **Intraday** (open to close of t): the *new* holdings earn r_id = close / open - 1.

Between rebalances weights drift with prices; nothing is traded. Uninvested NAV is cash earning
0%. Day t uses only targets and prices up to t, so the look-ahead tests apply to it as well.

**Shorts** (``allow_short=True``, research only; ADR 0013). A negative weight is a short: the
same return formulas apply with the sign flipped, so a short loses when the price rises and
pays the dividend (r_on includes it). Sale proceeds sit in cash, earning 0% like all cash (no
short rebate). A **borrow fee** of ``borrow_fee`` a year on the short value is charged at each
open, ``borrow_fee / 252`` per session, before trading. Cash stays >= 0 as before (the buy
scaling is on the net book); gross exposure sum |w| is bounded by the targets' own cap, but
drift between rebalances can take it a little above. With ``allow_short=False`` (the default)
negative targets are an error: a cash account can't short (PLAN.md section 1).
"""

from __future__ import annotations

import datetime as dt
from dataclasses import dataclass

import numpy as np
import pandas as pd

from arjuna.backtest.costs import CostModel
from arjuna.config.schema import StrategyConfig
from arjuna.data.calendar import Frequency, TradingCalendar
from arjuna.data.panel import PricePanel
from arjuna.portfolio.rebalance import band_mask, fit_buys, turnover_scale
from arjuna.signals.volatility import TRADING_DAYS
from arjuna.strategies.registry import get_strategy


@dataclass(frozen=True)
class BacktestResult:
    initial_capital: float
    nav: pd.Series
    """NAV at each close, in account currency."""
    returns: pd.Series
    """Daily net return, close to close (the first day is measured from initial_capital)."""
    weights: pd.DataFrame
    """Weights held at each close (after drift). Cash is 1 - row sum."""
    trades: pd.DataFrame
    """Weight bought (+) or sold (-) at each session's open, as a fraction of the NAV at the open
    *before* costs. ``weights`` are relative to NAV after costs, so drifted weights + trades
    differ from the post-trade weights by the (tiny) cost fraction."""
    costs: pd.Series
    """Trading costs paid at each session's open, in account currency."""
    borrow_costs: pd.Series
    """Borrow fees on short positions, charged at each session's open, in account currency."""
    turnover: pd.Series
    """Sum of |trades| per session."""
    turnover_scale: pd.Series
    """Factor every trade was multiplied by at each open to fit the turnover cap (ADR 0014):
    1.0 unless the cap bound."""
    halted: pd.Series
    """True on opens whose rebalance was skipped because a trade (not an exit) was above the
    order limit."""


def rebalance_flags(
    sessions: pd.DatetimeIndex, calendar: TradingCalendar, frequency: Frequency
) -> np.ndarray:
    """True on sessions whose close is a rebalance decision (last session of the week, etc.)."""
    return np.array([calendar.is_rebalance_day(s.date(), frequency) for s in sessions], dtype=bool)


def _check_targets(targets: pd.DataFrame, panel: PricePanel, allow_short: bool) -> None:
    if not (targets.index.equals(panel.sessions) and tuple(targets.columns) == panel.symbols):
        raise ValueError("targets must have the price panel's sessions and symbols")
    if targets.isna().to_numpy().any():
        raise ValueError("targets must not contain NaN; use 0 for 'hold none'")
    if not allow_short and (targets.to_numpy() < 0).any():
        raise ValueError("long/flat only unless allow_short is set: targets must be >= 0")


def _fail(what: str, session: pd.Timestamp, symbols: list[str], bad: np.ndarray) -> None:
    names = [s for s, b in zip(symbols, bad, strict=True) if b]
    raise ValueError(f"{what} on {session.date()} for {names}")


def simulate(
    panel: PricePanel,
    targets: pd.DataFrame,
    decide: np.ndarray,
    *,
    start: dt.date,
    end: dt.date | None,
    initial_capital: float,
    band: float,
    max_gross: float,
    costs: CostModel,
    allow_short: bool = False,
    borrow_fee: float = 0.0,
    max_turnover: float | None = None,
    max_order: float | None = None,
) -> BacktestResult:
    """Run the day loop. ``decide[i]`` marks sessions whose close is a rebalance decision.

    The simulation begins in cash at the close of the last session before ``start``; a decision
    on that close trades at the open of the first session. ``max_turnover`` and ``max_order``
    are fractions of NAV; ``None`` means no limit (the benchmarks use none).
    """
    _check_targets(targets, panel, allow_short)
    if decide.shape != (len(panel.sessions),):
        raise ValueError("decide must have one flag per session")
    if band < 0 or max_gross <= 0 or initial_capital <= 0 or borrow_fee < 0:
        raise ValueError("need band >= 0, max_gross > 0, initial_capital > 0, borrow_fee >= 0")
    for name, limit in (("max_turnover", max_turnover), ("max_order", max_order)):
        if limit is not None and not limit > 0:
            raise ValueError(f"{name} must be > 0 (or None for no limit), got {limit}")
    if not (costs.rate.index.equals(targets.columns)):
        raise ValueError("cost model symbols must match the panel's")

    sessions = panel.sessions
    first = int(sessions.searchsorted(pd.Timestamp(start), side="left"))
    last = (
        len(sessions) - 1
        if end is None
        else int(sessions.searchsorted(pd.Timestamp(end), side="right") - 1)
    )
    if first < 1:
        raise ValueError(f"the price panel must start before the backtest start {start}")
    if last < first:
        raise ValueError(f"no sessions between {start} and {end} in the price panel")

    symbols = list(panel.symbols)
    open_ = panel.open.to_numpy(dtype="float64")
    close = panel.close.to_numpy(dtype="float64")
    div = panel.div_cash.to_numpy(dtype="float64")
    split = panel.split_factor.to_numpy(dtype="float64")
    target = targets.to_numpy(dtype="float64")
    n_days, n_assets = last - first + 1, len(symbols)

    nav_out = np.empty(n_days)
    weights_out = np.empty((n_days, n_assets))
    trades_out = np.zeros((n_days, n_assets))
    costs_out = np.zeros(n_days)
    borrow_out = np.zeros(n_days)
    scale_out = np.ones(n_days)
    halted_out = np.zeros(n_days, dtype=bool)
    daily_fee = borrow_fee / TRADING_DAYS

    nav = float(initial_capital)
    held = np.zeros(n_assets)  # weights at the latest close
    deployed = False  # the first build from cash has happened (ADR 0002)
    pending: tuple[np.ndarray, np.ndarray] | None = None
    if decide[first - 1]:
        pending = (target[first - 1], band_mask(target[first - 1], held, band))

    with np.errstate(invalid="ignore", divide="ignore"):
        for k, i in enumerate(range(first, last + 1)):
            day = sessions[i]
            # 1. Overnight: old holdings, dividends and splits included.
            r_on = split[i] * (open_[i] + div[i]) / close[i - 1] - 1.0
            is_held = held != 0.0
            if not np.isfinite(r_on[is_held]).all():
                _fail(
                    "no overnight price for a held asset",
                    day,
                    symbols,
                    is_held & ~np.isfinite(r_on),
                )
            growth = np.where(is_held, held * (1.0 + r_on), 0.0)
            nav_open = nav * growth.sum() + nav * (1.0 - held.sum())
            _check_nav(nav_open, day, "open")
            weights = growth * nav / nav_open

            # Borrow fee on shorts held overnight, paid from cash before trading.
            short_value = float(np.clip(-weights, 0.0, None).sum()) * nav_open
            if short_value > 0.0 and daily_fee > 0.0:
                fee = short_value * daily_fee
                dollars_held = weights * nav_open
                nav_open -= fee
                weights = dollars_held / nav_open
                borrow_out[k] = fee

            # 2. Trade at the open, if yesterday's close was a rebalance decision.
            if pending is not None:
                goal, mask = pending
                delta = np.where(mask, goal - weights, 0.0)
                trading = delta != 0.0
                price_ok = np.isfinite(open_[i]) & (open_[i] > 0)
                if not price_ok[trading].all():
                    _fail("no open price to trade", day, symbols, trading & ~price_ok)
                rate = np.where(trading, costs.rates_at(open_[i]), 0.0)
                delta = fit_buys(delta, weights, rate, max_gross)
                pending = None
                if max_turnover is not None and deployed:
                    scale_out[k] = turnover_scale(delta, max_turnover)
                    delta = delta * scale_out[k]
                checked = np.where(goal == 0.0, 0.0, np.abs(delta))  # exits are exempt
                if max_order is not None and (checked > max_order).any():
                    halted_out[k] = True  # live halts the whole rebalance: nothing trades
                else:
                    cost = float((rate * np.abs(delta)).sum() * nav_open)
                    dollars = (weights + delta) * nav_open
                    nav_open -= cost
                    weights = dollars / nav_open
                    trades_out[k] = delta
                    costs_out[k] = cost
                    deployed = deployed or bool(trading.any())

            # 3. Intraday: new holdings.
            r_id = close[i] / open_[i] - 1.0
            is_held = weights != 0.0
            if not np.isfinite(r_id[is_held]).all():
                _fail(
                    "no intraday price for a held asset", day, symbols, is_held & ~np.isfinite(r_id)
                )
            growth = np.where(is_held, weights * (1.0 + r_id), 0.0)
            nav = nav_open * (growth.sum() + 1.0 - weights.sum())
            _check_nav(nav, day, "close")
            held = growth * nav_open / nav

            nav_out[k] = nav
            weights_out[k] = held
            if decide[i] and i < last:
                pending = (target[i], band_mask(target[i], held, band))

    index = sessions[first : last + 1]
    nav_series = pd.Series(nav_out, index=index, name="nav")
    previous = np.concatenate([[initial_capital], nav_out[:-1]])
    trades = pd.DataFrame(trades_out, index=index, columns=symbols)
    return BacktestResult(
        initial_capital=float(initial_capital),
        nav=nav_series,
        returns=pd.Series(nav_out / previous - 1.0, index=index, name="return"),
        weights=pd.DataFrame(weights_out, index=index, columns=symbols),
        trades=trades,
        costs=pd.Series(costs_out, index=index, name="costs"),
        borrow_costs=pd.Series(borrow_out, index=index, name="borrow_costs"),
        turnover=trades.abs().sum(axis=1).rename("turnover"),
        turnover_scale=pd.Series(scale_out, index=index, name="turnover_scale"),
        halted=pd.Series(halted_out, index=index, name="halted"),
    )


def _check_nav(nav: float, day: pd.Timestamp, when: str) -> None:
    """Long-only NAV can't reach zero, but shorts can lose more than their size."""
    if not nav > 0.0:
        raise ValueError(
            f"NAV fell to {nav:,.2f} at the {when} on {day.date()}: the account is wiped out "
            "(shorts lost more than it held)"
        )


def run_backtest(
    config: StrategyConfig,
    panel: PricePanel,
    calendar: TradingCalendar,
    *,
    with_costs: bool = True,
) -> BacktestResult:
    """Strategy targets for every session, then the day loop with the config's schedule,
    band, leverage cap, risk limits and costs. ``with_costs=False`` gives the gross run for the
    cost drag (the limits still apply: they aren't costs)."""
    targets = get_strategy(config.strategy).weight_history(panel, config)
    costs = (
        CostModel.from_universe(config.universe, config.backtest.extra_slippage_bps)
        if with_costs
        else CostModel.free(list(panel.symbols))
    )
    return simulate(
        panel,
        targets,
        rebalance_flags(panel.sessions, calendar, config.rebalance.frequency),
        start=config.backtest.start,
        end=config.backtest.end,
        initial_capital=config.backtest.initial_capital,
        band=config.rebalance.band,
        max_gross=config.constraints.max_gross_leverage,
        costs=costs,
        allow_short=config.constraints.allow_short,
        borrow_fee=config.backtest.borrow_fee if with_costs else 0.0,
        max_turnover=config.backtest.max_daily_turnover,
        max_order=config.backtest.max_order_weight,
    )
