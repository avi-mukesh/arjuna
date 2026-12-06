"""Trade rules shared by the backtest engine and the live order planner."""

from __future__ import annotations

import numpy as np
import pytest

from arjuna.backtest import engine
from arjuna.execution import order_planner
from arjuna.portfolio.rebalance import band_mask, fit_buys, turnover_scale


def test_the_engine_and_the_planner_use_the_same_rules() -> None:
    assert engine.band_mask is band_mask
    assert order_planner.band_mask is band_mask
    assert engine.fit_buys is fit_buys
    assert order_planner.fit_buys is fit_buys


def test_the_band_trades_beyond_its_width_and_always_exits() -> None:
    goal = np.array([0.25, 0.21, 0.0, 0.0])
    held = np.array([0.20, 0.20, 0.01, 0.0])
    assert band_mask(goal, held, 0.02).tolist() == [True, False, True, False]


def test_a_gap_equal_to_the_band_is_decided_by_float_rounding() -> None:
    """Learning log 2026-12-05, Q1. On paper both gaps equal the band, so neither trades."""
    assert 0.20 - 0.18 == 0.020000000000000018  # a hair above 0.02: trades
    assert band_mask(np.array([0.20]), np.array([0.18]), 0.02).tolist() == [True]
    assert 0.30 - 0.25 == 0.04999999999999999  # a hair below 0.05: doesn't
    assert band_mask(np.array([0.30]), np.array([0.25]), 0.05).tolist() == [False]


def test_turnover_scale_is_one_factor_that_makes_the_total_fit() -> None:
    delta = np.array([0.4, -0.3, 0.2])
    f = turnover_scale(delta, 0.5)
    assert f == pytest.approx(0.5 / 0.9)
    assert np.abs(delta * f).sum() == pytest.approx(0.5)
    assert turnover_scale(np.array([0.1, -0.1]), 0.5) == 1.0
    with pytest.raises(ValueError, match="max_turnover"):
        turnover_scale(delta, 0.0)


def test_fit_buys_keeps_cash_from_going_negative() -> None:
    """0.6 held and left alone; a 0.5 buy elsewhere fits only 0.4 under max_gross 1."""
    out = fit_buys(np.array([0.0, 0.5]), np.array([0.6, 0.0]), np.zeros(2), 1.0)
    np.testing.assert_allclose(out, [0.0, 0.4])
