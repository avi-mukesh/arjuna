"""EWMA correlation for the portfolio overlay."""

from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

from arjuna.portfolio.correlation import PSD_FLOOR, CorrelationPanel, ewma_correlation, repair_psd
from arjuna.signals.volatility import TRADING_DAYS, ewma_vol


def correlated_returns(n: int, rho: float, seed: int = 0) -> pd.DataFrame:
    rng = np.random.default_rng(seed)
    z = rng.standard_normal((n, 2))
    a = z[:, 0]
    b = rho * z[:, 0] + np.sqrt(1 - rho**2) * z[:, 1]
    return pd.DataFrame({"A": 0.01 * a, "B": 0.02 * b})


@pytest.mark.parametrize("rho", [-0.5, 0.0, 0.6])
def test_recovers_the_true_correlation(rho: float) -> None:
    r = correlated_returns(5000, rho)
    corr = ewma_correlation(r, halflife=1000)
    assert corr.values[-1, 0, 1] == pytest.approx(rho, abs=0.07)


def test_matrices_are_symmetric_unit_diagonal_and_bounded() -> None:
    rng = np.random.default_rng(1)
    r = pd.DataFrame(rng.normal(0, 0.01, (500, 4)), columns=list("ABCD"))
    v = ewma_correlation(r, halflife=20).values[100:]
    np.testing.assert_allclose(v, v.transpose(0, 2, 1))
    np.testing.assert_allclose(np.diagonal(v, axis1=1, axis2=2), 1.0)
    assert np.abs(v).max() <= 1.0


def test_portfolio_variance_matches_ewma_of_portfolio_returns() -> None:
    """D rho D is the EWMA covariance: x' (D rho D) x equals the EWMA of (sum x_i r_i)^2."""
    rng = np.random.default_rng(2)
    r = pd.DataFrame(rng.normal(0, 0.01, (400, 3)) @ [[1, 0.5, 0], [0, 1, 0.3], [0, 0, 1]])
    x = np.array([0.5, -0.2, 0.7])
    corr = ewma_correlation(r, halflife=30).values[-1]
    vol = ewma_vol(r, halflife=30).iloc[-1].to_numpy()
    via_corr = (x * vol) @ corr @ (x * vol)
    pnl = pd.DataFrame({"p": r.to_numpy() @ x})
    direct = ewma_vol(pnl, halflife=30)["p"].iloc[-1] ** 2
    assert via_corr == pytest.approx(direct, rel=1e-10)
    assert direct == pytest.approx(
        TRADING_DAYS * (pnl["p"] ** 2).ewm(halflife=30).mean().iloc[-1], rel=1e-12
    )


def test_late_listing_pair_waits_for_common_history() -> None:
    rng = np.random.default_rng(3)
    values = rng.normal(0, 0.01, (300, 2))
    values[0, :] = np.nan
    values[:100, 1] = np.nan  # NEW has its first return on row 100
    r = pd.DataFrame(values, columns=["OLD", "NEW"])
    v = ewma_correlation(r, halflife=60).values
    # 60 returns: OLD is known from row 60, NEW and the pair from row 159.
    assert np.isnan(v[:60, 0, 0]).all()
    assert (v[60:, 0, 0] == 1.0).all()
    assert np.isnan(v[:159, 0, 1]).all()
    assert np.isfinite(v[159:, 0, 1]).all()
    assert np.isnan(v[:159, 1, 1]).all()
    assert (v[159:, 1, 1] == 1.0).all()


def test_panel_shape_is_checked_and_inspectable() -> None:
    idx = pd.RangeIndex(3)
    cols = pd.Index(["A", "B"])
    with pytest.raises(ValueError, match="shape"):
        CorrelationPanel(index=idx, columns=cols, values=np.zeros((3, 2, 3)))
    panel = CorrelationPanel(index=idx, columns=cols, values=np.ones((3, 2, 2)))
    assert panel.at(1).loc["A", "B"] == 1.0
    assert panel.to_frame().shape == (3, 4)


def test_rejects_bad_halflife() -> None:
    with pytest.raises(ValueError, match="halflife"):
        ewma_correlation(pd.DataFrame({"A": [0.01]}), halflife=0)


def test_panel_values_are_a_read_only_copy() -> None:
    source = np.ones((2, 2, 2))
    panel = CorrelationPanel(pd.RangeIndex(2), pd.Index(["A", "B"]), source)
    with pytest.raises(ValueError, match="read-only"):
        panel.values[0, 0, 1] = 0.5
    source[0, 0, 1] = 0.5  # editing the caller's array doesn't reach the panel
    assert panel.values[0, 0, 1] == 1.0


NOT_PSD = np.array([[1.0, 0.9, -0.9], [0.9, 1.0, 0.9], [-0.9, 0.9, 1.0]])
"""A up with B, B up with C, but A against C: impossible together (an eigenvalue is < 0)."""


def test_repair_psd_fixes_an_impossible_matrix() -> None:
    assert np.linalg.eigvalsh(NOT_PSD).min() < 0
    fixed = repair_psd(NOT_PSD[None])[0]
    assert np.linalg.eigvalsh(fixed).min() >= PSD_FLOOR * 0.5
    np.testing.assert_allclose(np.diag(fixed), 1.0)
    np.testing.assert_allclose(fixed, fixed.T)
    np.testing.assert_array_equal(np.sign(fixed), np.sign(NOT_PSD))  # same story, toned down


def test_repair_psd_leaves_valid_days_and_unknown_assets_alone() -> None:
    valid = np.array([[1.0, 0.3, np.nan], [0.3, 1.0, np.nan], [np.nan, np.nan, np.nan]])
    values = np.stack([valid, NOT_PSD])
    out = repair_psd(values)
    np.testing.assert_array_equal(out[0], valid)  # bit for bit, NaNs included
    assert np.linalg.eigvalsh(out[1]).min() > 0
    np.testing.assert_array_equal(values[1], NOT_PSD)  # input not modified
