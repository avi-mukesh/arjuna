"""Look-ahead guard (CLAUDE.md: the #1 bug to prevent).

For each function that turns market data into signals, vol or weights: compute it on the full
panel, then again after scrambling every row *after* t. Rows up to and including t must be
identical. Every new signal must be registered in ``FUNCTIONS``.
"""

from __future__ import annotations

import datetime as dt
from collections.abc import Callable

import numpy as np
import pandas as pd
import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from arjuna.backtest.engine import run_backtest
from arjuna.config.schema import ConstraintsConfig, SizingConfig, StrategyConfig
from arjuna.data.panel import PricePanel, build_panel
from arjuna.portfolio.correlation import ewma_correlation
from arjuna.portfolio.sizing import size_positions
from arjuna.signals.momentum import SignalType, momentum_signal
from arjuna.signals.volatility import ewma_vol, floor_vol
from arjuna.strategies.trend_following import TrendFollowing
from tests.unit.bars_helpers import CAL, make_panel_bars
from tests.unit.strategy_helpers import make_config

PANEL = build_panel(
    make_panel_bars(dt.date(2021, 1, 4), dt.date(2023, 12, 29), seed=7),
    CAL,
    dt.date(2021, 1, 1),
    dt.date(2023, 12, 31),
)


def _momentum(panel: PricePanel, signal_type: SignalType) -> pd.DataFrame:
    returns = panel.total_returns()
    vol = floor_vol(ewma_vol(returns, halflife=60), min_vol=0.05)
    return momentum_signal(returns, vol, (21, 63, 126, 252), signal_type)


# Loose limits: with the real 0.25 cap the test panel's weights are almost always capped, which
# would hide a leak in the overlay. Here every sizing step shows in the output. Long-short
# matters too: long-only often holds a single asset, where correlation drops out entirely, so
# only the long-short variant reliably catches an overlay that peeks at tomorrow.
LOOSE = ConstraintsConfig(max_weight_per_asset=1.0, max_gross_leverage=3.0)


def _weights(panel: PricePanel, constraints: ConstraintsConfig) -> pd.DataFrame:
    returns = panel.total_returns()
    vol = floor_vol(ewma_vol(returns, halflife=60), min_vol=0.05)
    signal = momentum_signal(returns, vol, (21, 63, 126, 252), "scaled")
    corr = ewma_correlation(returns, halflife=60)
    return size_positions(signal, vol, corr, SizingConfig(), constraints)


# The whole strategy, end to end, with the same loose long-short limits as above.
STRATEGY_CONFIG = make_config(
    signal={"signal_type": "scaled"},
    constraints={"max_weight_per_asset": 1.0, "max_gross_leverage": 3.0, "allow_short": True},
)

BACKTEST_CONFIG = make_config(
    signal={"signal_type": "scaled"},
    constraints={"max_weight_per_asset": 1.0, "max_gross_leverage": 3.0},
    backtest={"start": "2021-03-01"},  # before every cut-off the truncation test uses
)


def _backtest(panel: PricePanel, config: StrategyConfig = BACKTEST_CONFIG) -> pd.DataFrame:
    """NAV, holdings and trades: a day's fill may use that day's open, never a later price."""
    res = run_backtest(config, panel, CAL)
    return pd.concat([res.nav, res.weights.add_prefix("w_"), res.trades.add_prefix("t_")], axis=1)


BACKTEST_LONG_SHORT = BACKTEST_CONFIG.model_copy(
    update={"constraints": BACKTEST_CONFIG.constraints.model_copy(update={"allow_short": True})}
)

# Tight risk limits (ADR 0014) on the loose sizing above, so the turnover scaling and the
# order-size halt both act often on the test panel even with exits exempt from the halt
# (test_the_capped_backtest_scales_and_halts checks they do).
BACKTEST_CAPPED = make_config(
    signal={"signal_type": "scaled"},
    constraints={"max_weight_per_asset": 1.0, "max_gross_leverage": 3.0},
    backtest={"start": "2021-03-01", "max_daily_turnover": 0.3, "max_order_weight": 0.15},
)


def _capped(panel: PricePanel) -> pd.DataFrame:
    res = run_backtest(BACKTEST_CAPPED, panel, CAL)
    return pd.concat(
        [_backtest(panel, BACKTEST_CAPPED), res.turnover_scale, res.halted.astype(float)], axis=1
    )


FUNCTIONS: dict[str, Callable[[PricePanel], pd.DataFrame]] = {
    "total_returns": lambda p: p.total_returns(),
    "ewma_vol": lambda p: ewma_vol(p.total_returns(), halflife=60),
    "ewma_vol_short": lambda p: ewma_vol(p.total_returns(), halflife=5),
    "momentum_sign": lambda p: _momentum(p, "sign"),
    "momentum_scaled": lambda p: _momentum(p, "scaled"),
    "ewma_correlation": lambda p: ewma_correlation(p.total_returns(), halflife=60).to_frame(),
    "weights_long_only": lambda p: _weights(p, LOOSE),
    "weights_long_short": lambda p: _weights(p, LOOSE.model_copy(update={"allow_short": True})),
    "strategy_trend_following": lambda p: TrendFollowing().weight_history(p, STRATEGY_CONFIG),
    "backtest": _backtest,
    "backtest_long_short": lambda p: _backtest(p, BACKTEST_LONG_SHORT),
    "backtest_capped": _capped,
}


def scramble_after(panel: PricePanel, t: pd.Timestamp, seed: int) -> PricePanel:
    """Replace everything after t with wild, shuffled data; leave rows <= t untouched."""
    rng = np.random.default_rng(seed)
    future = panel.close.index > t
    n = int(future.sum())

    def mess(frame: pd.DataFrame, low: float, high: float, offset: float = 0.0) -> pd.DataFrame:
        out = frame.copy()
        shuffled = out.loc[future].to_numpy()[rng.permutation(n)] + offset
        out.loc[future] = shuffled * rng.uniform(low, high, size=shuffled.shape)
        return out

    return PricePanel(
        open=mess(panel.open, 0.2, 5.0),
        close=mess(panel.close, 0.2, 5.0),
        div_cash=mess(panel.div_cash, 0.0, 3.0, offset=0.5),
        split_factor=mess(panel.split_factor, 1.0, 3.0),
    )


# Checked below with the scrambled run stopped at t (a scrambled future can wipe out shorts).
STOPPED_AT_T = ("backtest_long_short",)


@pytest.mark.parametrize("name", [n for n in FUNCTIONS if n not in STOPPED_AT_T])
@settings(max_examples=15, deadline=None)
@given(pos=st.integers(min_value=5, max_value=len(PANEL.sessions) - 2), seed=st.integers(0, 10_000))
def test_output_at_t_ignores_the_future(name: str, pos: int, seed: int) -> None:
    # for each registered function, hypothesis picks a random cut-off date t and a random
    # seed, 15 times. It runs the function on the real panel and again on a panel where
    # every row after t is scrambled. The output up to t must be identical.
    fn = FUNCTIONS[name]
    t = PANEL.sessions[pos]
    original = fn(PANEL).loc[:t]
    scrambled = fn(scramble_after(PANEL, t, seed)).loc[:t]
    pd.testing.assert_frame_equal(original, scrambled)


LONG_SHORT_START = int(
    PANEL.sessions.searchsorted(pd.Timestamp(BACKTEST_LONG_SHORT.backtest.start))
)


@settings(max_examples=15, deadline=None)
@given(
    pos=st.integers(min_value=LONG_SHORT_START + 1, max_value=len(PANEL.sessions) - 2),
    seed=st.integers(0, 10_000),
)
def test_long_short_backtest_at_t_ignores_the_future(pos: int, seed: int) -> None:
    """The check above, with the scrambled run ending at t.

    A short can lose more than the whole account. The scrambled future (prices shuffled and
    scaled by up to 5x) often does exactly that, and the engine then stops with an error, so
    there'd be no output to compare. Ending at t avoids it without weakening the check: the day
    loop still has the whole scrambled panel in its arrays, so reading any row after t changes
    the output and fails the test.
    """
    t = PANEL.sessions[pos]
    original = _backtest(PANEL, BACKTEST_LONG_SHORT).loc[:t]
    ends_at_t = BACKTEST_LONG_SHORT.model_copy(
        update={"backtest": BACKTEST_LONG_SHORT.backtest.model_copy(update={"end": t.date()})}
    )
    scrambled = _backtest(scramble_after(PANEL, t, seed), ends_at_t)
    pd.testing.assert_frame_equal(original, scrambled)


@pytest.mark.parametrize("name", list(FUNCTIONS))
def test_truncated_history_gives_same_answer(name: str) -> None:
    """Computing on data up to t (as live does) equals the full-history result at t."""
    fn = FUNCTIONS[name]
    for t in PANEL.sessions[[100, 400, 700]]:
        # backtest style - compute on full history, then keep rows up to t
        full = fn(PANEL).loc[:t]
        # live-style - compute on history that ends at t
        truncated = fn(PANEL.up_to(t.date()))
        # the two must match - this catches results that depend on how much data comes after t
        # such as length-based rules or dropped empty columns
        # also catches code that breaks on short history, as live trading would on day one
        pd.testing.assert_frame_equal(full, truncated)


def test_the_capped_backtest_scales_and_halts() -> None:
    """Guard the guard: the capped backtest above must exercise both rules, and still trade."""
    res = run_backtest(BACKTEST_CAPPED, PANEL, CAL)
    assert (res.turnover_scale < 1.0).sum() >= 10
    assert res.halted.sum() >= 3
    assert ((res.turnover > 0) & ~res.halted).sum() >= 10


def test_scramble_changes_only_the_future() -> None:
    """Guard the guard: rows after t must change and rows up to t must not."""
    t = PANEL.sessions[300]
    scrambled = scramble_after(PANEL, t, seed=1)
    after = PANEL.close.index > t
    for name in ("open", "close", "div_cash", "split_factor"):
        original, messed = getattr(PANEL, name), getattr(scrambled, name)
        pd.testing.assert_frame_equal(
            # getattr(PANEL, "close") is the same as PANEL.close: rows <=t must match exactly
            original.loc[:t],
            messed.loc[:t],
        )
        # at least one future value of this field differs (fillna: NaN != NaN in allclose)
        assert not np.allclose(
            original.loc[after].fillna(0).to_numpy(),
            messed.loc[after].fillna(0).to_numpy(),
        ), f"scramble_after left future {name} unchanged"
