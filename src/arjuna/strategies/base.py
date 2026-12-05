"""The strategy interface: one pure function of the data known at t (CLAUDE.md, ADR 0007).

    target_weights = strategy.target_weights(history_up_to_t, current_weights, config)

The same code runs in backtest, paper and live; only the data source and broker change. A
strategy does no I/O and keeps no state. It also doesn't decide *when* to trade: the live runner
and the backtest engine ask the calendar (``TradingCalendar.is_rebalance_day``), and the order
planner applies the no-trade band.

``weight_history`` gives the target for every session at once, which is how the backtest
avoids recomputing the whole history each day. Row t must use only rows up to t, so
``target_weights(history.up_to(t))`` equals ``weight_history(history).loc[t]``; the look-ahead
tests check exactly that.
"""

from __future__ import annotations

from typing import Protocol

import pandas as pd

from arjuna.config.schema import StrategyConfig
from arjuna.data.panel import PricePanel


class Strategy(Protocol):
    name: str

    def weight_history(self, history: PricePanel, config: StrategyConfig) -> pd.DataFrame:
        """Target weights (fractions of NAV, no NaN) for every session in ``history``."""
        ...

    def target_weights(
        self, history: PricePanel, current_weights: pd.Series, config: StrategyConfig
    ) -> pd.Series:
        """Target weights at the last session of ``history``, indexed by symbol."""
        ...


def check_inputs(history: PricePanel, config: StrategyConfig) -> None:
    """The panel must hold exactly the configured universe, in order, and at least one session."""
    if history.symbols != config.universe.symbols:
        raise ValueError(
            f"price panel symbols {history.symbols} do not match universe "
            f"{config.universe.name!r} {config.universe.symbols}"
        )
    if len(history.sessions) == 0:
        raise ValueError("price history is empty")


def check_current_weights(current_weights: pd.Series, history: PricePanel) -> None:
    if tuple(str(s) for s in current_weights.index) != history.symbols:
        raise ValueError(
            f"current_weights symbols {tuple(current_weights.index)} do not match the price "
            f"panel {history.symbols}"
        )
    if current_weights.isna().any():
        raise ValueError("current_weights must not contain NaN; use 0 for 'hold none'")
