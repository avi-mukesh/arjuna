"""Time-series momentum (docs/concepts/time-series-momentum.md, docs/PLAN.md §1).

For each asset and each lookback L (trading days), with r(t-L, t) the total return from the
close of t-L to the close of t and sigma(t) the annualised vol known at t:

    sign:    s_L = sign(r(t-L, t))                                      in {-1, 0, +1}
    scaled:  s_L = clip(r(t-L, t) / (sigma(t) * sqrt(L / 252)), -2, 2) / 2   in [-1, 1]

The signal is the plain average of s_L over the lookbacks, so it lies in [-1, 1]. It is NaN
(no signal, so weight 0) unless *every* lookback has L returns and sigma(t) is known: never an
average over only the lookbacks that happen to be available. Uses only data up to t.
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from typing import Literal

import numpy as np
import pandas as pd

from arjuna.signals.volatility import TRADING_DAYS

SignalType = Literal["sign", "scaled"]

SCALED_CLIP = 2.0
"""Cap on the vol-scaled move, in standard deviations, before halving into [-1, 1]."""


def lookback_returns(returns: pd.DataFrame, lookback: int) -> pd.DataFrame:
    """Compounded total return over the last ``lookback`` daily returns, per column.

    Row t is prod(1 + r(s)) - 1 for the ``lookback`` rows ending at t, i.e. the return from the
    close ``lookback`` sessions before t to the close of t. NaN if any return in the window is
    missing (warm-up, pre-inception, a data gap).
    """
    if lookback < 1:
        raise ValueError(f"lookback must be >= 1, got {lookback}")
    log_growth = pd.DataFrame(
        np.log1p(returns.to_numpy(dtype="float64")), index=returns.index, columns=returns.columns
    )
    summed = log_growth.rolling(lookback, min_periods=lookback).sum()
    return pd.DataFrame(np.expm1(summed.to_numpy()), index=returns.index, columns=returns.columns)


def momentum_signal(
    returns: pd.DataFrame,
    vol: pd.DataFrame,
    lookbacks: Sequence[int],
    signal_type: SignalType,
) -> pd.DataFrame:
    """Average time-series momentum signal across ``lookbacks``, in [-1, 1].

    ``returns`` are daily simple total returns; ``vol`` is annualised vol on the same rows and
    columns. The strategy passes the floored vol (``floor_vol``), the same vol sizing uses
    (PLAN.md section 1). It must be positive wherever it is known: zero vol would turn any tiny
    move into a full-strength scaled signal. ``vol`` also gates the signal: no vol estimate at
    t means no signal at t, for both signal types.
    """
    if not lookbacks:
        raise ValueError("need at least one lookback")
    if not (returns.index.equals(vol.index) and returns.columns.equals(vol.columns)):
        raise ValueError("returns and vol must share the same index and columns")
    if (vol <= 0).to_numpy().any():
        raise ValueError("vol must be positive where known; floor it with floor_vol")

    parts: list[pd.DataFrame] = []
    for lookback in lookbacks:
        move = lookback_returns(returns, lookback)
        if signal_type == "sign":
            part = pd.DataFrame(np.sign(move.to_numpy()), index=move.index, columns=move.columns)
        elif signal_type == "scaled":
            # Typical size of an L-day move (not annualised): annual vol scaled by sqrt(time).
            vol_over_lookback = vol * math.sqrt(lookback / TRADING_DAYS)
            part = (move / vol_over_lookback).clip(-SCALED_CLIP, SCALED_CLIP) / SCALED_CLIP
        else:
            raise ValueError(f"unknown signal_type {signal_type!r}")
        parts.append(part)

    # Plain + propagates NaN: one missing lookback makes the whole signal missing.
    total = parts[0]
    for part in parts[1:]:
        total = total + part
    signal: pd.DataFrame = (total / len(parts)).where(vol.notna())
    return signal
