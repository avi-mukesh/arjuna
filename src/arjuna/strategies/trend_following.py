"""Multi-asset trend following with volatility targeting (PLAN.md section 1).

returns -> floored EWMA vol -> time-series momentum signal -> EWMA correlation -> sizing and
constraints (docs/concepts: total-returns, ewma-volatility, time-series-momentum,
volatility-targeting). Every step uses only data up to each session.
"""

from __future__ import annotations

import pandas as pd

from arjuna.config.schema import StrategyConfig
from arjuna.data.panel import PricePanel
from arjuna.portfolio.correlation import ewma_correlation
from arjuna.portfolio.sizing import size_positions
from arjuna.signals.momentum import momentum_signal
from arjuna.signals.volatility import ewma_vol, floor_vol
from arjuna.strategies.base import check_current_weights, check_inputs


class TrendFollowing:
    name: str = "trend_following"

    def weight_history(self, history: PricePanel, config: StrategyConfig) -> pd.DataFrame:
        check_inputs(history, config)
        returns = history.total_returns()
        # One vol everywhere: the floored vol drives both the scaled signal and sizing.
        vol = floor_vol(ewma_vol(returns, config.vol.halflife), config.vol.min_vol)
        signal = momentum_signal(returns, vol, config.signal.lookbacks, config.signal.signal_type)
        corr = (
            ewma_correlation(returns, config.vol.halflife)
            if config.sizing.portfolio_scaling
            else None
        )
        return size_positions(signal, vol, corr, config.sizing, config.constraints)

    def target_weights(
        self, history: PricePanel, current_weights: pd.Series, config: StrategyConfig
    ) -> pd.Series:
        # current_weights is part of the shared interface; trend following doesn't need it
        # (the no-trade band lives in the order planner), but it is still validated.
        check_current_weights(current_weights, history)
        return self.weight_history(history, config).iloc[-1]
