"""Volatility-targeted position sizing (docs/concepts/volatility-targeting.md, PLAN.md section 1).

For each session t, with s_i the signal and sigma_i the floored annualised vol:

1. Equal risk per asset:  w_i = s_i * (target_vol / sqrt(N_t)) / sigma_i
   N_t is the number of assets with a signal at t (late listings join when they get one).
   sqrt(N_t) would hit target_vol exactly if the assets were uncorrelated.
2. Portfolio overlay (``sizing.portfolio_scaling``): with x_i = w_i * sigma_i (each position's
   vol) and rho the EWMA correlation, ex-ante portfolio vol is sigma_p = sqrt(x' rho x). Every
   weight is multiplied by k = min(target_vol / sigma_p, max_overlay_scale): down without limit,
   up at most 2x by default. Step 1 sets the *relative* sizes, this sets the *level*, correcting
   for the correlation step 1 ignores. The cap on k keeps signal strength meaningful when few
   assets are held: without it a lone +0.05 signal would be scaled to the same size as a +1.
3. Constraints (``constraints.py``): long-only, per-asset cap, gross leverage. They win over the
   target, so a capped portfolio runs below target_vol rather than breaking a limit.

Long-only is applied to the signal *before* step 2, so the overlay measures the risk of the
positions actually held. A row with no positions stays all zero (cash).
"""

from __future__ import annotations

import math

import numpy as np
import pandas as pd

from arjuna.config.schema import ConstraintsConfig, SizingConfig
from arjuna.portfolio.constraints import apply_constraints, long_only
from arjuna.portfolio.correlation import CorrelationPanel


def _check_aligned(a: pd.DataFrame, b: pd.DataFrame, names: str) -> None:
    if not (a.index.equals(b.index) and a.columns.equals(b.columns)):
        raise ValueError(f"{names} must share the same index and columns")


def _first_bad_row(index: pd.Index, mask: np.ndarray) -> str:
    """The first session where a (sessions, ...) boolean mask has any True."""
    rows = mask.reshape(len(mask), -1).any(axis=1)
    return str(index[np.flatnonzero(rows)[0]])


def vol_target_weights(signal: pd.DataFrame, vol: pd.DataFrame, target_vol: float) -> pd.DataFrame:
    """Step 1: w_i = s_i * (target_vol / sqrt(N_t)) / vol_i. No signal means weight 0."""
    _check_aligned(signal, vol, "signal and vol")
    if target_vol <= 0:
        raise ValueError(f"target_vol must be positive, got {target_vol}")
    if (vol <= 0).to_numpy().any():
        raise ValueError("vol must be positive where known; floor it with floor_vol")
    orphan = (signal.notna() & vol.isna()).to_numpy()
    if orphan.any():
        raise ValueError(
            f"signal without a vol estimate (first at {_first_bad_row(signal.index, orphan)})"
        )
    n_active = signal.notna().sum(axis=1)
    budget = target_vol / np.sqrt(n_active.where(n_active > 0))
    weights: pd.DataFrame = signal.mul(budget, axis=0) / vol
    return weights.fillna(0.0)


def portfolio_vol(weights: pd.DataFrame, vol: pd.DataFrame, corr: CorrelationPanel) -> pd.Series:
    """Ex-ante annualised portfolio vol sqrt(x' rho x), x_i = w_i * vol_i, per session."""
    _check_aligned(weights, vol, "weights and vol")
    if not (weights.index.equals(corr.index) and weights.columns.equals(corr.columns)):
        raise ValueError("weights and correlations must share the same index and columns")
    w = weights.to_numpy(dtype="float64")
    s = vol.to_numpy(dtype="float64")
    if np.isnan(w).any():
        raise ValueError("weights must not contain NaN; use 0 for 'hold none'")
    held = w != 0.0
    no_vol = held & np.isnan(s)
    if no_vol.any():
        raise ValueError(
            f"held asset without a vol estimate (first at {_first_bad_row(weights.index, no_vol)})"
        )
    x = np.where(held, w * np.nan_to_num(s), 0.0)
    needed = held[:, :, None] & held[:, None, :]
    no_corr = needed & np.isnan(corr.values)
    if no_corr.any():
        raise ValueError(
            "held assets without a correlation estimate "
            f"(first at {_first_bad_row(weights.index, no_corr)})"
        )
    rho = np.where(needed, corr.values, 0.0)
    var = np.einsum("ti,tij,tj->t", x, rho, x)
    bad = held.any(axis=1) & (var <= 0.0)
    if bad.any():
        raise ValueError(
            f"non-positive portfolio variance (first at {_first_bad_row(weights.index, bad)})"
        )
    return pd.Series(np.sqrt(np.clip(var, 0.0, None)), index=weights.index, name="portfolio_vol")


def scale_to_target_vol(
    weights: pd.DataFrame,
    vol: pd.DataFrame,
    corr: CorrelationPanel,
    target_vol: float,
    max_scale: float = math.inf,
) -> pd.DataFrame:
    """Step 2: scale each row towards ex-ante vol ``target_vol``, up by at most ``max_scale``.

    Rows that would need more than ``max_scale`` end below target. Cash stays cash.
    """
    if target_vol <= 0:
        raise ValueError(f"target_vol must be positive, got {target_vol}")
    if max_scale < 1:
        raise ValueError(f"max_scale must be >= 1, got {max_scale}")
    sigma_p = portfolio_vol(weights, vol, corr)
    scale = (target_vol / sigma_p).clip(upper=max_scale).where(sigma_p > 0, 1.0)
    return weights.mul(scale, axis=0)


def size_positions(
    signal: pd.DataFrame,
    vol: pd.DataFrame,
    corr: CorrelationPanel | None,
    sizing: SizingConfig,
    constraints: ConstraintsConfig,
) -> pd.DataFrame:
    """Signals to final target weights: steps 1-3 above. ``corr`` is needed for the overlay."""
    direction = signal if constraints.allow_short else long_only(signal)
    weights = vol_target_weights(direction, vol, sizing.target_vol)
    if sizing.portfolio_scaling:
        if corr is None:
            raise ValueError("sizing.portfolio_scaling needs a correlation panel")
        weights = scale_to_target_vol(
            weights, vol, corr, sizing.target_vol, sizing.max_overlay_scale
        )
    return apply_constraints(weights, constraints)
