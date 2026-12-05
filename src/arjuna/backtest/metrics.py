"""Performance metrics on daily simple returns (docs/concepts/performance-metrics.md).

Conventions: 252 sessions a year; the risk-free rate is 0 (the engine's cash earns 0%, so the
same assumption on both sides keeps comparisons fair); vol and ratios are annualised:

    vol     = std(r, ddof=1) * sqrt(252)
    sharpe  = mean(r) / std(r) * sqrt(252)
    sortino = mean(r) / sqrt(mean(min(r, 0)^2)) * sqrt(252)      (downside deviation, target 0)
    cagr    = (prod(1 + r)) ^ (252 / n) - 1
    calmar  = cagr / |max drawdown|

Drawdowns are measured from the running peak of the NAV, starting from the initial capital, so a
loss on day one counts.
"""

from __future__ import annotations

import datetime as dt
import math
from dataclasses import dataclass
from typing import cast

import numpy as np
import pandas as pd

from arjuna.signals.volatility import TRADING_DAYS

MIN_STD = 1e-12
"""Below this a daily std is treated as zero: a constant series' std is ~1e-18 in floating point,
which would otherwise give a Sharpe ratio of ~1e16."""


def _clean(returns: pd.Series) -> pd.Series:
    if returns.isna().any():
        raise ValueError("returns must not contain NaN")
    return returns


def _values(returns: pd.Series) -> np.ndarray:
    values: np.ndarray = _clean(returns).to_numpy(dtype="float64")
    return values


def growth(returns: pd.Series) -> pd.Series:
    """Value of 1 invested at the start, after each session."""
    return (1.0 + _clean(returns)).cumprod()


def cagr(returns: pd.Series) -> float:
    r = _values(returns)
    if len(r) == 0:
        return math.nan
    return float(np.prod(1.0 + r) ** (TRADING_DAYS / len(r)) - 1.0)


def ann_vol(returns: pd.Series) -> float:
    r = _values(returns)
    return float(np.std(r, ddof=1) * math.sqrt(TRADING_DAYS)) if len(r) > 1 else math.nan


def sharpe(returns: pd.Series) -> float:
    r = _values(returns)
    sd = float(np.std(r, ddof=1)) if len(r) > 1 else math.nan
    if not sd > MIN_STD:
        return math.nan
    return float(np.mean(r) / sd * math.sqrt(TRADING_DAYS))


def sortino(returns: pd.Series) -> float:
    r = _values(returns)
    downside = math.sqrt(float(np.mean(np.minimum(r, 0.0) ** 2))) if len(r) else math.nan
    if not downside > 0:
        return math.nan
    return float(np.mean(r) / downside * math.sqrt(TRADING_DAYS))


def skew(returns: pd.Series) -> float:
    return float(cast(float, _clean(returns).skew()))  # sample (bias-adjusted) skew


def excess_kurtosis(returns: pd.Series) -> float:
    """Fisher (excess) kurtosis: 0 for a normal distribution, > 0 for fat tails."""
    return float(cast(float, _clean(returns).kurt()))


@dataclass(frozen=True)
class Drawdown:
    depth: float
    """Worst fall from a running peak, as a negative fraction (e.g. -0.33)."""
    peak: pd.Timestamp | None
    """Last session at the peak before the worst fall (None: the peak was the initial capital)."""
    trough: pd.Timestamp | None
    recovery: pd.Timestamp | None
    """First session back at or above that peak; None if it hasn't recovered."""
    longest_underwater: int
    """Longest spell of sessions below a previous peak, for any drawdown (not just the worst)."""


def drawdown_series(returns: pd.Series) -> pd.Series:
    """NAV / running peak - 1 for each session (0 at a new high), peak starting at 1."""
    g = growth(returns)
    peak = np.maximum.accumulate(np.concatenate([[1.0], g.to_numpy()]))[1:]
    return pd.Series(g.to_numpy() / peak - 1.0, index=returns.index, name="drawdown")


def max_drawdown(returns: pd.Series) -> Drawdown:
    dd = drawdown_series(returns)
    if len(dd) == 0 or dd.min() >= 0:
        return Drawdown(0.0, None, None, None, 0)
    values = dd.to_numpy()
    trough_pos = int(values.argmin())
    at_peak = np.flatnonzero(values[:trough_pos] >= 0)
    peak = dd.index[at_peak[-1]] if len(at_peak) else None
    after = np.flatnonzero(values[trough_pos:] >= 0)
    recovery = dd.index[trough_pos + after[0]] if len(after) else None
    return Drawdown(
        depth=float(values[trough_pos]),
        peak=peak,
        trough=dd.index[trough_pos],
        recovery=recovery,
        longest_underwater=_longest_run(values < 0),
    )


def _longest_run(flags: np.ndarray) -> int:
    best = run = 0
    for f in flags:
        run = run + 1 if f else 0
        best = max(best, run)
    return best


def calmar(returns: pd.Series) -> float:
    depth = max_drawdown(returns).depth
    return cagr(returns) / abs(depth) if depth < 0 else math.nan


def period_return(returns: pd.Series, start: dt.date, end: dt.date) -> float:
    """Compounded return over sessions in [start, end]; NaN if none fall inside."""
    r = _clean(returns).loc[pd.Timestamp(start) : pd.Timestamp(end)].to_numpy(dtype="float64")
    return float(np.prod(1.0 + r) - 1.0) if len(r) else math.nan


def calendar_returns(returns: pd.Series, freq: str) -> pd.Series:
    """Compounded return per calendar period ("YE" years, "ME" months)."""
    r = _clean(returns)
    out: pd.Series = (1.0 + r).resample(freq).prod() - 1.0
    return out


def monthly_table(returns: pd.Series) -> pd.DataFrame:
    """Year x month grid of monthly returns, plus a full-year column (the 'heatmap')."""
    monthly = calendar_returns(returns, "ME")
    months = pd.DatetimeIndex(monthly.index)
    grid = pd.DataFrame(
        {"year": months.year, "month": months.month, "r": monthly.to_numpy()}
    ).pivot(index="year", columns="month", values="r")
    grid.columns = [dt.date(2000, int(m), 1).strftime("%b") for m in grid.columns]
    yearly = calendar_returns(returns, "YE")
    grid["Year"] = pd.Series(yearly.to_numpy(), index=pd.DatetimeIndex(yearly.index).year)
    return grid


def rolling_sharpe(returns: pd.Series, window: int = TRADING_DAYS) -> pd.Series:
    r = _clean(returns)
    mean = r.rolling(window).mean()
    sd = r.rolling(window).std(ddof=1)
    out: pd.Series = (mean / sd.where(sd > MIN_STD)) * math.sqrt(TRADING_DAYS)
    return out.rename("rolling_sharpe")


@dataclass(frozen=True)
class Summary:
    cagr: float
    vol: float
    sharpe: float
    sortino: float
    max_drawdown: Drawdown
    calmar: float
    skew: float
    excess_kurtosis: float
    n_obs: int


def summarize(returns: pd.Series) -> Summary:
    return Summary(
        cagr=cagr(returns),
        vol=ann_vol(returns),
        sharpe=sharpe(returns),
        sortino=sortino(returns),
        max_drawdown=max_drawdown(returns),
        calmar=calmar(returns),
        skew=skew(returns),
        excess_kurtosis=excess_kurtosis(returns),
        n_obs=len(returns),
    )
