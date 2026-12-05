"""Benchmarks (PLAN.md section 1): SPY buy-and-hold, 60/40 SPY/IEF, equal-weight universe.

All three run through the same engine as the strategy, so they get the same open-price fills,
dividends and per-asset costs: only the target weights differ. Mixes rebalance monthly with no
band; buy-and-hold buys once, at the first open, and never trades again.
"""

from __future__ import annotations

import datetime as dt
from collections.abc import Mapping

import numpy as np
import pandas as pd

from arjuna.backtest.costs import CostModel
from arjuna.backtest.engine import BacktestResult, rebalance_flags, simulate
from arjuna.config.schema import StrategyConfig
from arjuna.data.calendar import TradingCalendar
from arjuna.data.panel import PricePanel


def fixed_targets(panel: PricePanel, weights: Mapping[str, float]) -> pd.DataFrame:
    """The same weights every session. Every named symbol must be listed for the whole panel."""
    missing = [s for s in weights if s not in panel.symbols]
    if missing:
        raise ValueError(f"benchmark symbols not in the panel: {missing}")
    targets = pd.DataFrame(0.0, index=panel.sessions, columns=list(panel.symbols))
    for symbol, w in weights.items():
        targets[symbol] = w
    return targets


def equal_weight_targets(panel: PricePanel) -> pd.DataFrame:
    """1/N of NAV in each symbol that has a close that session (late listings join later)."""
    listed = panel.close.notna()
    n = listed.sum(axis=1)
    targets: pd.DataFrame = listed.astype("float64").div(n.where(n > 0), axis=0).fillna(0.0)
    return targets


def _run(
    panel: PricePanel,
    targets: pd.DataFrame,
    decide: np.ndarray,
    config: StrategyConfig,
    costs: CostModel,
) -> BacktestResult:
    return simulate(
        panel,
        targets,
        decide,
        start=config.backtest.start,
        end=config.backtest.end,
        initial_capital=config.backtest.initial_capital,
        band=0.0,
        max_gross=1.0,
        costs=costs,
    )


def buy_once(panel: PricePanel, config: StrategyConfig) -> np.ndarray:
    """A single decision at the close before the backtest start: buy, then hold."""
    decide = np.zeros(len(panel.sessions), dtype=bool)
    first = int(panel.sessions.searchsorted(pd.Timestamp(config.backtest.start), side="left"))
    decide[max(first - 1, 0)] = True
    return decide


def _check_listed(panel: PricePanel, symbols: list[str], start: dt.date) -> None:
    """Fixed-weight benchmarks trade at the first open, so their symbols need prices from the
    close before ``start`` onwards."""
    first = int(panel.sessions.searchsorted(pd.Timestamp(start), side="left"))
    for symbol in symbols:
        close = panel.close[symbol]
        if close.iloc[max(first - 1, 0) :].isna().any():
            known = panel.sessions[close.notna().to_numpy()]
            when = "never" if len(known) == 0 else f"only from {known[0].date()}"
            raise ValueError(
                f"benchmark symbol {symbol} has prices {when}; the backtest starts {start}"
            )


def standard_benchmarks(
    config: StrategyConfig, panel: PricePanel, calendar: TradingCalendar
) -> dict[str, BacktestResult]:
    """The benchmarks the universe allows: SPY ones need SPY (and IEF for 60/40)."""
    costs = CostModel.from_universe(config.universe, config.backtest.extra_slippage_bps)
    monthly = rebalance_flags(panel.sessions, calendar, "monthly")
    out: dict[str, BacktestResult] = {}
    if "SPY" in panel.symbols:
        _check_listed(
            panel, ["SPY", "IEF"] if "IEF" in panel.symbols else ["SPY"], config.backtest.start
        )
        spy = fixed_targets(panel, {"SPY": 1.0})
        out["SPY"] = _run(panel, spy, buy_once(panel, config), config, costs)
        if "IEF" in panel.symbols:
            mix = fixed_targets(panel, {"SPY": 0.6, "IEF": 0.4})
            out["60/40"] = _run(panel, mix, monthly, config, costs)
    out["Equal wt"] = _run(panel, equal_weight_targets(panel), monthly, config, costs)
    return out
