"""Volatility-targeted sizing and the portfolio overlay."""

from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

from arjuna.config.schema import ConstraintsConfig, SizingConfig
from arjuna.portfolio.correlation import CorrelationPanel
from arjuna.portfolio.sizing import (
    portfolio_vol,
    scale_to_target_vol,
    size_positions,
    vol_target_weights,
)

COLS = ["IEF", "TLT", "SPY", "DBC"]
VOLS = [0.05, 0.10, 0.20, 0.25]


def one_row(values: list[float]) -> pd.DataFrame:
    return pd.DataFrame([values], columns=COLS)


def const_corr(like: pd.DataFrame, rho: float) -> CorrelationPanel:
    n = len(like.columns)
    m = np.full((n, n), rho)
    np.fill_diagonal(m, 1.0)
    return CorrelationPanel(like.index, like.columns, np.broadcast_to(m, (len(like), n, n)).copy())


# ---------------------------------------------------------------- step 1: equal risk


def test_worked_example() -> None:
    """target 10%, N = 4: each asset gets 10% / sqrt(4) = 5% vol, so w = 5% / vol."""
    w = vol_target_weights(one_row([1, 1, 1, 0.5]), one_row(VOLS), 0.10)
    np.testing.assert_allclose(w.iloc[0], [1.0, 0.5, 0.25, 0.1])


def test_each_full_signal_carries_the_same_risk() -> None:
    w = vol_target_weights(one_row([1, 1, 1, 1]), one_row(VOLS), 0.12)
    risk = w.iloc[0].to_numpy() * VOLS
    np.testing.assert_allclose(risk, 0.12 / 2)


def test_assets_without_a_signal_get_zero_and_do_not_count_in_n() -> None:
    w = vol_target_weights(one_row([1, np.nan, np.nan, np.nan]), one_row(VOLS), 0.10)
    np.testing.assert_allclose(w.iloc[0], [2.0, 0, 0, 0])  # N = 1: all 10% in IEF


def test_no_signals_at_all_is_cash() -> None:
    w = vol_target_weights(one_row([np.nan] * 4), one_row([np.nan] * 4), 0.10)
    assert (w.to_numpy() == 0).all()


def test_rejects_signal_without_vol_and_non_positive_vol() -> None:
    with pytest.raises(ValueError, match="without a vol estimate"):
        vol_target_weights(one_row([1, 1, 1, 1]), one_row([0.1, np.nan, 0.1, 0.1]), 0.10)
    with pytest.raises(ValueError, match="vol must be positive"):
        vol_target_weights(one_row([1, 1, 1, 1]), one_row([0.1, 0.0, 0.1, 0.1]), 0.10)
    with pytest.raises(ValueError, match="same index"):
        vol_target_weights(one_row([1, 1, 1, 1]), one_row(VOLS).iloc[:, :2], 0.10)


@pytest.mark.parametrize("k", [0.5, 2.0, 5.0, 10.0])
def test_vol_target_weights_are_linear_in_target_vol(k: float) -> None:
    sig, vol = one_row([1, 1, 1, 0.5]), one_row(VOLS)
    base = vol_target_weights(sig, vol, 0.10)
    np.testing.assert_allclose(vol_target_weights(sig, vol, 0.10 * k), base * k)


# ---------------------------------------------------------------- step 2: overlay


@pytest.mark.parametrize(
    ("rho", "expected"),
    [
        (0.0, 0.10),  # uncorrelated: sqrt(N) is exactly right
        (1.0, 0.20),  # perfectly correlated: vols add, 4 x 5% = 20%
        (0.3, 0.10 / 2 * np.sqrt(4 + 12 * 0.3)),  # the general formula
    ],
)
def test_portfolio_vol_of_equal_risk_book(rho: float, expected: float) -> None:
    sig = one_row([1, 1, 1, 1])
    vol = one_row(VOLS)
    w = vol_target_weights(sig, vol, 0.10)
    assert portfolio_vol(w, vol, const_corr(w, rho)).iloc[0] == pytest.approx(expected)


@pytest.mark.parametrize("rho", [-0.2, 0.0, 0.3, 1.0])
def test_overlay_hits_target_and_keeps_ratios(rho: float) -> None:
    vol = one_row(VOLS)
    w = vol_target_weights(one_row([1, 0.5, 1, 1]), vol, 0.10)
    corr = const_corr(w, rho)
    scaled = scale_to_target_vol(w, vol, corr, 0.10)
    assert portfolio_vol(scaled, vol, corr).iloc[0] == pytest.approx(0.10)
    ratio = scaled.iloc[0] / w.iloc[0]
    np.testing.assert_allclose(ratio, ratio.iloc[0])


def test_overlay_leaves_cash_alone_and_ignores_unheld_assets() -> None:
    vol = pd.DataFrame([[0.1, np.nan], [0.1, np.nan]], columns=["A", "B"])
    w = pd.DataFrame([[0.0, 0.0], [0.5, 0.0]], columns=["A", "B"])
    values = np.full((2, 2, 2), np.nan)
    values[1, 0, 0] = 1.0  # only A's own entry is known; B is not held
    corr = CorrelationPanel(w.index, w.columns, values)
    out = scale_to_target_vol(w, vol, corr, 0.10)
    np.testing.assert_allclose(out.to_numpy(), [[0, 0], [1.0, 0]])


def test_overlay_rejects_missing_correlation_between_held_assets() -> None:
    vol = one_row(VOLS)
    w = vol_target_weights(one_row([1, 1, 1, 1]), vol, 0.10)
    values = const_corr(w, 0.2).values.copy()
    values[0, 1, 2] = np.nan
    corr = CorrelationPanel(w.index, w.columns, values)
    with pytest.raises(ValueError, match="without a correlation estimate"):
        portfolio_vol(w, vol, corr)


@pytest.mark.parametrize("signal", [0.05, 1.0])
def test_overlay_scale_up_is_capped_so_signal_strength_survives(signal: float) -> None:
    """A lone held asset: uncapped, +0.05 and +1 would both be scaled to target_vol / vol."""
    sig = one_row([signal, np.nan, np.nan, np.nan])
    vol = one_row(VOLS)
    corr = const_corr(sig, 0.0)
    w = vol_target_weights(sig, vol, 0.10)  # N = 1, so risk = signal * 10%
    uncapped = scale_to_target_vol(w, vol, corr, 0.10)
    capped = scale_to_target_vol(w, vol, corr, 0.10, max_scale=2.0)
    assert uncapped.iloc[0, 0] == pytest.approx(0.10 / 0.05)  # signal no longer matters
    assert capped.iloc[0, 0] == pytest.approx(min(2 * signal, 1.0) * 0.10 / 0.05)


def test_overlay_scale_down_is_not_capped() -> None:
    vol = one_row(VOLS)
    w = vol_target_weights(one_row([1, 1, 1, 1]), vol, 0.10)
    corr = const_corr(w, 1.0)  # 20% vol: needs k = 0.5
    out = scale_to_target_vol(w, vol, corr, 0.10, max_scale=2.0)
    assert portfolio_vol(out, vol, corr).iloc[0] == pytest.approx(0.10)


def test_rejects_max_scale_below_one() -> None:
    w = one_row([1, 1, 1, 1])
    with pytest.raises(ValueError, match="max_scale"):
        scale_to_target_vol(w, one_row(VOLS), const_corr(w, 0.0), 0.10, max_scale=0.5)


# ---------------------------------------------------------------- full pipeline


def test_size_positions_long_only_overlay_then_caps() -> None:
    sig = one_row([1, 1, -1, 0.5])
    vol = one_row(VOLS)
    corr = const_corr(sig, 0.0)
    out = size_positions(sig, vol, corr, SizingConfig(target_vol=0.10), ConstraintsConfig())
    # Long-only zeroes SPY before sizing; N is still 4 (SPY has a signal, it's just flat).
    # Step 1: IEF 1.0, TLT 0.5, DBC 0.1 -> risk 5%, 5%, 2.5% -> sigma_p = 7.5%, so x 4/3.
    # Caps: IEF 1.33 -> 0.25, TLT 0.67 -> 0.25, DBC 0.133 stays.
    np.testing.assert_allclose(out.iloc[0], [0.25, 0.25, 0.0, 0.4 / 3])


def test_size_positions_applies_the_configured_scale_cap() -> None:
    sig = one_row([np.nan, np.nan, 0.5, np.nan])  # SPY alone, vol 20%
    vol = one_row(VOLS)
    corr = const_corr(sig, 0.0)
    sizing = SizingConfig(max_overlay_scale=1.5)
    # Step 1 (N = 1): 0.5 * 10% / 20% = 0.25, i.e. 5% vol. The overlay wants x2, gets x1.5.
    loose = ConstraintsConfig(max_weight_per_asset=1.0, max_gross_leverage=1.0)
    assert size_positions(sig, vol, corr, sizing, loose).iloc[0, 2] == pytest.approx(0.375)
    # With the default 0.25 cap the asset cap binds instead.
    assert size_positions(sig, vol, corr, sizing, ConstraintsConfig()).iloc[0, 2] == 0.25


def test_size_positions_without_overlay_and_with_shorts() -> None:
    sig = one_row([-1, 1, -1, 0.5])
    vol = one_row(VOLS)
    cfg = ConstraintsConfig(max_weight_per_asset=1.0, max_gross_leverage=3.0, allow_short=True)
    out = size_positions(sig, vol, None, SizingConfig(portfolio_scaling=False), cfg)
    np.testing.assert_allclose(out.iloc[0], [-1.0, 0.5, -0.25, 0.1])


def test_overlay_needs_correlations() -> None:
    sig = one_row([1, 1, 1, 1])
    with pytest.raises(ValueError, match="needs a correlation panel"):
        size_positions(sig, one_row(VOLS), None, SizingConfig(), ConstraintsConfig())
