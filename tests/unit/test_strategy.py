"""The trend-following strategy and the strategy registry."""

from __future__ import annotations

import datetime as dt

import numpy as np
import pandas as pd
import pytest

from arjuna.data.panel import build_panel
from arjuna.strategies.registry import get_strategy
from arjuna.strategies.trend_following import TrendFollowing
from tests.unit.bars_helpers import CAL, make_panel_bars
from tests.unit.strategy_helpers import make_config

D = dt.date
PANEL = build_panel(
    make_panel_bars(D(2021, 1, 4), D(2023, 12, 29), seed=11), CAL, D(2021, 1, 1), D(2023, 12, 31)
)
CONFIG = make_config()
STRATEGY = TrendFollowing()
CASH = pd.Series(0.0, index=list(PANEL.symbols))


def test_weight_history_is_complete_and_within_limits() -> None:
    w = STRATEGY.weight_history(PANEL, CONFIG)
    assert w.index.equals(PANEL.sessions)
    assert tuple(w.columns) == PANEL.symbols
    assert not w.isna().to_numpy().any()
    assert (w.to_numpy() >= 0).all()  # long-only by default
    assert (w.to_numpy() <= CONFIG.constraints.max_weight_per_asset + 1e-12).all()
    assert (w.sum(axis=1) <= CONFIG.constraints.max_gross_leverage + 1e-12).all()
    # Cash until the 252-day lookback is full (row 0 has no return), then some positions.
    assert (w.iloc[:252].to_numpy() == 0).all()
    assert (w.iloc[252:].sum(axis=1) > 0).any()


@pytest.mark.parametrize("t", [D(2022, 6, 30), D(2023, 3, 15), D(2023, 12, 29)])
def test_target_weights_at_t_equals_the_history_row(t: dt.date) -> None:
    """Live computes one day from history up to t; the backtest takes row t of the history."""
    one_day = STRATEGY.target_weights(PANEL.up_to(t), CASH, CONFIG)
    row = STRATEGY.weight_history(PANEL, CONFIG).loc[pd.Timestamp(t)]
    pd.testing.assert_series_equal(one_day, row)


def test_current_weights_do_not_change_the_target() -> None:
    held = pd.Series([0.25, 0.1, 0.0], index=list(PANEL.symbols))
    pd.testing.assert_series_equal(
        STRATEGY.target_weights(PANEL, CASH, CONFIG), STRATEGY.target_weights(PANEL, held, CONFIG)
    )


def test_works_without_the_overlay() -> None:
    config = make_config(sizing={"target_vol": 0.10, "portfolio_scaling": False})
    w = STRATEGY.weight_history(PANEL, config)
    assert not w.isna().to_numpy().any()
    assert not w.equals(STRATEGY.weight_history(PANEL, CONFIG))


def test_rejects_a_panel_that_does_not_match_the_universe() -> None:
    other = make_config(
        universe={
            "name": "other",
            "currency": "USD",
            "assets": [
                {"symbol": s, "name": s, "asset_class": "equity"} for s in ("BBB", "AAA", "CCC")
            ],
        }
    )
    with pytest.raises(ValueError, match="do not match universe"):
        STRATEGY.weight_history(PANEL, other)
    with pytest.raises(ValueError, match="empty"):
        STRATEGY.weight_history(PANEL.up_to(D(2020, 1, 1)), CONFIG)


def test_rejects_bad_current_weights() -> None:
    with pytest.raises(ValueError, match="current_weights symbols"):
        STRATEGY.target_weights(PANEL, CASH.iloc[:2], CONFIG)
    with pytest.raises(ValueError, match="NaN"):
        STRATEGY.target_weights(PANEL, CASH.where(CASH.index != "BBB", np.nan), CONFIG)


def test_registry() -> None:
    assert isinstance(get_strategy("trend_following"), TrendFollowing)
    with pytest.raises(KeyError, match="known: \\['trend_following'\\]"):
        get_strategy("mean_reversion")
