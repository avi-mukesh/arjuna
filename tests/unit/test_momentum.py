"""Time-series momentum signal."""

from __future__ import annotations

import datetime as dt

import numpy as np
import pandas as pd
import pytest

from arjuna.data.returns import total_return_index, total_returns
from arjuna.signals.momentum import SignalType, lookback_returns, momentum_signal
from tests.unit.bars_helpers import CAL, make_bars

LOOKBACKS = (21, 63, 126, 252)


def frame(values: np.ndarray, column: str = "X") -> pd.DataFrame:
    return pd.DataFrame({column: values}, index=pd.RangeIndex(len(values)))


def const_vol(like: pd.DataFrame, sigma: float) -> pd.DataFrame:
    return pd.DataFrame(sigma, index=like.index, columns=like.columns)


def returns_with_first_nan(daily: np.ndarray) -> pd.DataFrame:
    """Like panel returns: row 0 has no previous close, so its return is NaN."""
    values = np.asarray(daily, dtype=float).copy()
    values[0] = np.nan
    return frame(values)


# ---------------------------------------------------------------- lookback returns


def test_lookback_return_matches_total_return_index_with_dividends() -> None:
    bars = make_bars(dt.date(2022, 1, 3), dt.date(2023, 12, 29), seed=3, calendar=CAL)
    bars.loc[bars.index[::40], "div_cash"] = 0.5
    r = total_returns(bars).to_frame("X")
    tri = total_return_index(bars)
    got = lookback_returns(r, 63)["X"]
    expected = tri / tri.shift(63) - 1.0
    # Row 0 has no return (no previous close), so the first full window is rows 1..63:
    # the 63-day return from the close of row 0 to the close of row 63.
    np.testing.assert_allclose(got.iloc[63:], expected.iloc[63:], rtol=1e-12, atol=1e-12)
    assert got.iloc[:63].isna().all()


def test_gap_in_window_blanks_that_lookback() -> None:
    values = np.full(100, 0.001)
    values[50] = np.nan
    got = lookback_returns(frame(values), 10)["X"]
    assert got.iloc[50:60].isna().all()  # every window that contains row 50
    assert got.iloc[[49, 60]].notna().all()


# ---------------------------------------------------------------- sign signal


def test_sign_signal_takes_only_five_values() -> None:
    rng = np.random.default_rng(0)
    r = returns_with_first_nan(rng.normal(0, 0.01, 2000))
    sig = momentum_signal(r, const_vol(r, 0.15), LOOKBACKS, "sign")["X"].dropna()
    assert set(np.unique(sig)) <= {-1.0, -0.5, 0.0, 0.5, 1.0}
    assert len(np.unique(sig)) >= 4  # random walk visits most of them


def test_sign_signal_steady_trends() -> None:
    up = returns_with_first_nan(np.full(400, 0.001))
    down = returns_with_first_nan(np.full(400, -0.001))
    assert momentum_signal(up, const_vol(up, 0.1), LOOKBACKS, "sign")["X"].iloc[-1] == 1.0
    assert momentum_signal(down, const_vol(down, 0.1), LOOKBACKS, "sign")["X"].iloc[-1] == -1.0


def test_sign_signal_long_uptrend_with_recent_pullback_is_half() -> None:
    """Up a lot over 3/6/12 months, down over the last month: 3 of 4 lookbacks agree."""
    daily = np.full(400, 0.002)
    daily[-21:] = -0.002
    r = returns_with_first_nan(daily)
    assert momentum_signal(r, const_vol(r, 0.1), LOOKBACKS, "sign")["X"].iloc[-1] == 0.5


# ---------------------------------------------------------------- scaled signal


@pytest.mark.parametrize(
    ("sigma", "expected"),
    [
        (0.06, 5 / 3 / 2),  # IEF-like: 5% vs a typical 3% move over 63 days -> 1.67 sd -> 0.83
        (0.15, 2 / 3 / 2),  # GLD-like: 5% vs a typical 7.5% move -> 0.67 sd -> 0.33
    ],
)
def test_scaled_signal_same_move_means_more_in_a_quiet_asset(sigma: float, expected: float) -> None:
    daily = (1.05) ** (1 / 63) - 1  # compounds to exactly +5% over 63 days
    r = returns_with_first_nan(np.full(100, daily))
    sig = momentum_signal(r, const_vol(r, sigma), (63,), "scaled")["X"]
    assert sig.iloc[-1] == pytest.approx(expected)


def test_scaled_signal_is_clipped_at_two_sd() -> None:
    r = returns_with_first_nan(np.full(100, 0.01))  # +87% over 63 days
    sig = momentum_signal(r, const_vol(r, 0.10), (63,), "scaled")["X"]
    assert sig.iloc[-1] == 1.0
    r_down = returns_with_first_nan(np.full(100, -0.01))
    sig_down = momentum_signal(r_down, const_vol(r_down, 0.10), (63,), "scaled")["X"]
    assert sig_down.iloc[-1] == -1.0


# ---------------------------------------------------------------- insufficient history


@pytest.mark.parametrize("signal_type", ["sign", "scaled"])
def test_no_signal_until_the_longest_lookback_is_full(signal_type: SignalType) -> None:
    r = returns_with_first_nan(np.full(400, 0.001))
    sig = momentum_signal(r, const_vol(r, 0.1), LOOKBACKS, signal_type)["X"]
    # 252 returns are rows 1..252, so the first signal is on row 252.
    assert sig.iloc[:252].isna().all()
    assert sig.iloc[252:].notna().all()


@pytest.mark.parametrize("signal_type", ["sign", "scaled"])
def test_no_signal_without_a_vol_estimate(signal_type: SignalType) -> None:
    r = returns_with_first_nan(np.full(400, 0.001))
    vol = const_vol(r, 0.1)
    vol.iloc[300:310] = np.nan
    sig = momentum_signal(r, vol, LOOKBACKS, signal_type)["X"]
    assert sig.iloc[300:310].isna().all()
    assert sig.iloc[[299, 310]].notna().all()


def test_late_listing_asset_waits_while_others_trade() -> None:
    values = np.full((400, 2), 0.001)
    values[0, :] = np.nan
    values[:100, 1] = np.nan  # "NEW" has its first return on row 100
    r = pd.DataFrame(values, columns=["OLD", "NEW"])
    sig = momentum_signal(r, const_vol(r, 0.1), LOOKBACKS, "sign")
    assert sig["OLD"].first_valid_index() == 252
    assert sig["NEW"].first_valid_index() == 100 + 251  # rows 100..351 = 252 returns


# ---------------------------------------------------------------- input checks


def test_rejects_mismatched_vol_and_empty_lookbacks() -> None:
    r = frame(np.full(10, 0.001))
    with pytest.raises(ValueError, match="same index"):
        momentum_signal(r, const_vol(r, 0.1).iloc[:5], (3,), "sign")
    with pytest.raises(ValueError, match="at least one"):
        momentum_signal(r, const_vol(r, 0.1), (), "sign")
    with pytest.raises(ValueError, match=">= 1"):
        lookback_returns(r, 0)


@pytest.mark.parametrize("bad_vol", [0.0, -0.1])
def test_rejects_non_positive_vol(bad_vol: float) -> None:
    """Zero vol would turn a 0.01% move into a full +1 scaled signal."""
    r = frame(np.full(10, 0.001))
    vol = const_vol(r, 0.1)
    vol.iloc[5] = bad_vol
    with pytest.raises(ValueError, match="vol must be positive"):
        momentum_signal(r, vol, (3,), "scaled")


def test_nan_vol_is_allowed() -> None:
    """NaN means "no estimate yet" (warm-up), which is not an error."""
    r = frame(np.full(10, 0.001))
    vol = const_vol(r, 0.1)
    vol.iloc[:5] = np.nan
    assert momentum_signal(r, vol, (3,), "scaled")["X"].iloc[:5].isna().all()
