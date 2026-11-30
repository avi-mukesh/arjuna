"""EWMA volatility (docs/concepts/ewma-volatility.md).

    sigma2_daily(t) = EWMA of r(s)^2 for s <= t        (zero-mean: returns are not demeaned)
    sigma(t)        = sqrt(252 * sigma2_daily(t))       (annualised, per CLAUDE.md conventions)

with decay set by a half-life h: a squared return h sessions old weighs half as much as today's.
Uses only returns up to and including t, so it is free of look-ahead.
"""

from __future__ import annotations

import math

import pandas as pd

TRADING_DAYS = 252


def ewma_vol(
    returns: pd.DataFrame,
    halflife: float,
    min_periods: int | None = None,
) -> pd.DataFrame:
    """Annualised zero-mean EWMA volatility of daily simple returns, per column.

    ``min_periods`` (default: the half-life, rounded up) is the number of non-NaN returns a
    column needs before its estimate is reported; earlier rows are NaN. Missing returns
    (gaps, pre-inception) are skipped, not treated as zero.
    """
    if halflife <= 0:
        raise ValueError(f"halflife must be positive, got {halflife}")
    periods = math.ceil(halflife) if min_periods is None else min_periods
    var_daily = (
        returns.pow(2)
        .ewm(halflife=halflife, min_periods=periods, adjust=True, ignore_na=True)
        .mean()
    )
    vol: pd.DataFrame = (var_daily * TRADING_DAYS).pow(0.5)
    # ewm carries the last estimate forward over NaN inputs; keep NaN where there was no data yet.
    return vol.where(returns.notna().cumsum() >= periods)


def floor_vol(vol: pd.DataFrame, min_vol: float) -> pd.DataFrame:
    """Floor annualised vol at ``min_vol`` so very quiet assets don't get huge positions.

    NaN (not enough data) stays NaN.
    """
    if min_vol <= 0:
        raise ValueError(f"min_vol must be positive, got {min_vol}")
    return vol.clip(lower=min_vol)
