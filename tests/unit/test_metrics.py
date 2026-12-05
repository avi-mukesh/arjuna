"""Performance metrics. Several cases are the worked examples from the learning log."""

from __future__ import annotations

import datetime as dt
import math

import numpy as np
import pandas as pd
import pytest

from arjuna.backtest import metrics
from tests.unit.bars_helpers import CAL

DAYS = pd.DatetimeIndex(CAL.sessions(dt.date(2022, 1, 3), dt.date(2024, 12, 31)))


def series(values: list[float] | np.ndarray) -> pd.Series:
    return pd.Series(np.asarray(values, dtype=float), index=DAYS[: len(values)])


def from_nav(path: list[float]) -> pd.Series:
    nav = np.asarray(path, dtype=float)
    return series(nav[1:] / nav[:-1] - 1.0)


def exact(mean: float, sd: float, n: int = 500, seed: int = 0) -> pd.Series:
    """Returns with exactly this sample mean and std (ddof=1)."""
    z = np.random.default_rng(seed).standard_normal(n)
    z = (z - z.mean()) / z.std(ddof=1)
    return series(mean + sd * z)


def test_sharpe_annualises_with_root_252() -> None:
    r = exact(0.0004, 0.01)
    assert metrics.sharpe(r) == pytest.approx(0.04 * math.sqrt(252))  # 0.63
    assert metrics.ann_vol(r) == pytest.approx(0.01 * math.sqrt(252))


def test_leverage_doubles_vol_but_not_sharpe() -> None:
    """Learning log Q1b: 2x the position, 2x every daily move."""
    r = exact(0.0004, 0.01)
    assert metrics.ann_vol(2 * r) == pytest.approx(2 * metrics.ann_vol(r))
    assert metrics.sharpe(2 * r) == pytest.approx(metrics.sharpe(r))


def test_cagr_compounds() -> None:
    assert metrics.cagr(series([0.001] * 252)) == pytest.approx(1.001**252 - 1)
    assert metrics.cagr(series([0.001] * 126)) == pytest.approx(1.001**252 - 1)  # annualised


def test_max_drawdown_of_the_worked_path() -> None:
    """Learning log Q2a: 100 -> 120 -> 90 -> 110 -> 80 -> 130."""
    r = from_nav([100, 120, 90, 110, 80, 130])
    dd = metrics.max_drawdown(r)
    assert dd.depth == pytest.approx(80 / 120 - 1)  # -33.3%, the 110 never regains 120
    assert (dd.peak, dd.trough, dd.recovery) == (r.index[0], r.index[3], r.index[4])
    assert dd.longest_underwater == 3  # 90, 110, 80
    assert metrics.calmar(r) == pytest.approx(metrics.cagr(r) / (1 / 3))


def test_drawdown_counts_a_loss_from_the_start_and_open_drawdowns() -> None:
    dd = metrics.max_drawdown(from_nav([100, 90, 95]))
    assert dd.depth == pytest.approx(-0.10)
    assert dd.peak is None  # the peak was the initial capital
    assert dd.recovery is None  # still underwater
    assert metrics.max_drawdown(series([0.01, 0.02])).depth == 0.0


def test_sortino_and_skew_tell_apart_what_sharpe_cannot() -> None:
    """Learning log Q2b: A loses a little often and wins big rarely; B is the mirror image."""
    a = series([-0.01] * 9 + [0.10] * 1)
    b = -a + 2 * a.mean()  # same mean, same std
    assert metrics.sharpe(a) == pytest.approx(metrics.sharpe(b))
    assert metrics.sortino(a) > 2 * metrics.sortino(b)
    assert metrics.skew(a) > 0 > metrics.skew(b)


def test_calendar_tables_and_periods() -> None:
    r = pd.Series(
        0.001, index=pd.DatetimeIndex(CAL.sessions(dt.date(2023, 1, 3), dt.date(2024, 12, 31)))
    )
    table = metrics.monthly_table(r)
    assert list(table.index) == [2023, 2024]
    assert list(table.columns)[:2] == ["Jan", "Feb"]
    assert table.columns[-1] == "Year"
    n_jan = len(r.loc["2023-01"])
    assert table.loc[2023, "Jan"] == pytest.approx(1.001**n_jan - 1)
    assert table.loc[2023, "Year"] == pytest.approx(1.001 ** len(r.loc["2023"]) - 1)
    assert metrics.period_return(r, dt.date(2023, 1, 1), dt.date(2023, 1, 31)) == pytest.approx(
        1.001**n_jan - 1
    )
    assert math.isnan(metrics.period_return(r, dt.date(2030, 1, 1), dt.date(2030, 2, 1)))


def test_rolling_sharpe_needs_a_full_window() -> None:
    rs = metrics.rolling_sharpe(exact(0.0004, 0.01, n=300))
    assert rs.iloc[:251].isna().all()
    assert rs.iloc[251:].notna().all()


def test_degenerate_inputs() -> None:
    assert math.isnan(metrics.sharpe(series([0.01] * 10)))  # zero vol
    assert math.isnan(metrics.sortino(series([0.01] * 10)))  # no down days
    with pytest.raises(ValueError, match="NaN"):
        metrics.sharpe(series([0.01, np.nan]))
