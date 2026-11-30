"""EWMA volatility."""

from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

from arjuna.signals.volatility import TRADING_DAYS, ewma_vol, floor_vol

IDX = pd.RangeIndex(2000)


def frame(values: np.ndarray) -> pd.DataFrame:
    return pd.DataFrame({"X": values}, index=IDX[: len(values)])


def test_constant_size_returns_give_that_vol_annualised() -> None:
    r = frame(np.tile([0.01, -0.01], 200))
    vol = ewma_vol(r, halflife=20)
    assert vol["X"].iloc[-1] == pytest.approx(0.01 * np.sqrt(TRADING_DAYS))


def test_shock_variance_halves_after_one_halflife() -> None:
    # Long calm history so the EWMA weights have converged, then one shock, then calm again.
    calm, shock = 1e-4, 0.05
    values = np.full(1500, calm)
    values[1000] = shock
    vol = ewma_vol(frame(values), halflife=60)["X"]
    excess = vol.pow(2) - (calm**2) * TRADING_DAYS
    assert excess.iloc[1060] / excess.iloc[1000] == pytest.approx(0.5, rel=1e-3)
    assert excess.iloc[1120] / excess.iloc[1000] == pytest.approx(0.25, rel=1e-3)


def test_no_cliff_unlike_rolling_window() -> None:
    """Day 61 after a shock: rolling 60-day vol drops off a cliff; EWMA decays smoothly."""
    rng = np.random.default_rng(0)
    values = rng.normal(0, 0.01, 800)
    values[500] = -0.12
    r = frame(values)
    ewma = ewma_vol(r, halflife=60)["X"]
    rolling = r["X"].rolling(60).std(ddof=0) * np.sqrt(TRADING_DAYS)
    rolling_drop = rolling.iloc[559] / rolling.iloc[560]  # the shock leaves the window on row 560
    ewma_drop = ewma.iloc[559] / ewma.iloc[560]
    assert rolling_drop > 1.5
    assert ewma_drop < 1.02


def test_min_periods_and_late_listing() -> None:
    values = np.r_[np.full(100, np.nan), np.full(100, 0.01)]  # listed on row 100
    vol = ewma_vol(frame(values), halflife=10)["X"]
    assert vol.iloc[:109].isna().all()  # needs 10 returns: rows 100..109
    assert vol.iloc[109:].notna().all()


def test_gap_is_skipped_not_zero() -> None:
    values = np.full(300, 0.01)
    with_gap = values.copy()
    with_gap[200] = np.nan
    a = ewma_vol(frame(values), halflife=20)["X"]
    b = ewma_vol(frame(with_gap), halflife=20)["X"]
    # A zero would pull vol down; a skipped day leaves it unchanged.
    assert b.iloc[201] == pytest.approx(a.iloc[201])


def test_invalid_halflife() -> None:
    with pytest.raises(ValueError, match="halflife"):
        ewma_vol(frame(np.ones(5)), halflife=0)


def test_floor_vol() -> None:
    vol = pd.DataFrame({"X": [0.02, 0.10, np.nan]})
    out = floor_vol(vol, 0.05)["X"]
    assert out.iloc[0] == 0.05
    assert out.iloc[1] == 0.10
    assert np.isnan(out.iloc[2])
    with pytest.raises(ValueError, match="min_vol"):
        floor_vol(vol, 0.0)
