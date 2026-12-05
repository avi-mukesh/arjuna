"""EWMA correlation between assets, for the portfolio vol overlay.

See docs/concepts/volatility-targeting.md.

For each pair (i, j), on the sessions where *both* have a return:

    c_ij(t)   = EWMA of r_i * r_j                      (zero-mean, like ewma_vol)
    rho_ij(t) = c_ij(t) / sqrt(EWMA of r_i^2 * EWMA of r_j^2)

All three averages use the same rows and weights, so |rho| <= 1 (Cauchy-Schwarz). Pairs whose
assets listed at different times use different rows, so a day's matrix is not guaranteed to be
positive semi-definite (PSD); if one isn't, it is repaired by clipping its eigenvalues (see
``repair_psd``). On the real 12-ETF data no day needs it (smallest eigenvalue 0.005). Only the
correlation comes from here. The vols come from the floored ``ewma_vol`` (PLAN.md section 1: one
vol everywhere), so the covariance the overlay uses is D * rho * D with D = diag(vol).
Uses only returns up to and including t.
"""

from __future__ import annotations

import math
from dataclasses import dataclass

import numpy as np
import pandas as pd


@dataclass(frozen=True)
class CorrelationPanel:
    """One correlation matrix per session: ``values[t, i, j]``. NaN means no estimate yet.

    ``values`` is a read-only copy, so a panel shared between users can't be edited in place.
    """

    index: pd.Index
    columns: pd.Index
    values: np.ndarray

    def __post_init__(self) -> None:
        n = len(self.columns)
        if self.values.shape != (len(self.index), n, n):
            raise ValueError(
                f"correlation values have shape {self.values.shape}, "
                f"expected {(len(self.index), n, n)}"
            )
        frozen = np.array(self.values, dtype="float64", copy=True)
        frozen.flags.writeable = False
        object.__setattr__(self, "values", frozen)

    def at(self, t: object) -> pd.DataFrame:
        """The matrix at session ``t``, labelled (for inspection and tests)."""
        pos = self.index.get_loc(t)
        if not isinstance(pos, int):
            raise KeyError(f"{t!r} is not a single session in the index")
        return pd.DataFrame(self.values[pos], index=self.columns, columns=self.columns)

    def to_frame(self) -> pd.DataFrame:
        """Flattened to one column per (i, j) pair, e.g. for the look-ahead test."""
        pairs = pd.MultiIndex.from_product([self.columns, self.columns])
        flat = self.values.reshape(len(self.index), -1)
        return pd.DataFrame(flat, index=self.index, columns=pairs)


def ewma_correlation(
    returns: pd.DataFrame,
    halflife: float,
    min_periods: int | None = None,
) -> CorrelationPanel:
    """Zero-mean EWMA correlation of daily returns for every pair of columns.

    A pair needs ``min_periods`` (default: the half-life, rounded up) sessions where both
    have a return before it gets an estimate, matching ``ewma_vol``. The diagonal is 1 once
    the asset's own vol is known.
    """
    if halflife <= 0:
        raise ValueError(f"halflife must be positive, got {halflife}")
    periods = math.ceil(halflife) if min_periods is None else min_periods
    data = returns.to_numpy(dtype="float64")
    n_rows, n_cols = data.shape
    present = ~np.isnan(data)
    out = np.full((n_rows, n_cols, n_cols), np.nan)

    def ewm_mean(x: np.ndarray) -> np.ndarray:
        ewm = pd.Series(x).ewm(halflife=halflife, adjust=True, ignore_na=True).mean()
        result: np.ndarray = ewm.to_numpy()
        return result

    for i in range(n_cols):
        own_known = np.cumsum(present[:, i]) >= periods
        out[own_known, i, i] = 1.0
        for j in range(i + 1, n_cols):
            both = present[:, i] & present[:, j]
            a = np.where(both, data[:, i], np.nan)
            b = np.where(both, data[:, j], np.nan)
            with np.errstate(invalid="ignore", divide="ignore"):
                rho = ewm_mean(a * b) / np.sqrt(ewm_mean(a * a) * ewm_mean(b * b))
            rho = np.clip(rho, -1.0, 1.0)  # rounding only: Cauchy-Schwarz bounds it already
            rho[np.cumsum(both) < periods] = np.nan
            out[:, i, j] = rho
            out[:, j, i] = rho
    return CorrelationPanel(index=returns.index, columns=returns.columns, values=repair_psd(out))


PSD_FLOOR = 1e-8
"""Smallest eigenvalue a repaired matrix keeps, so portfolio variance stays strictly positive."""


def repair_psd(values: np.ndarray) -> np.ndarray:
    """Make every day's matrix of known correlations PSD; returns a new array.

    For each day, take the block of assets whose own estimate is known (non-NaN diagonal). If its
    smallest eigenvalue is negative, clip the eigenvalues at ``PSD_FLOOR``, rebuild it, and rescale
    back to a unit diagonal. Days that are already PSD are returned unchanged, bit for bit.
    """
    out = np.array(values, dtype="float64", copy=True)
    known = ~np.isnan(np.diagonal(out, axis1=1, axis2=2))
    for mask in np.unique(known, axis=0):
        if mask.sum() < 2:
            continue
        rows = np.flatnonzero((known == mask).all(axis=1))
        idx = np.flatnonzero(mask)
        block = out[np.ix_(rows, idx, idx)]
        complete = ~np.isnan(block).any(axis=(1, 2))
        if not complete.any():
            continue
        eigval, eigvec = np.linalg.eigh(block[complete])
        negative = eigval.min(axis=1) < 0
        if not negative.any():
            continue
        vec = eigvec[negative]
        clipped = np.clip(eigval[negative], PSD_FLOOR, None)
        fixed = vec @ (clipped[:, :, None] * vec.transpose(0, 2, 1))
        d = np.sqrt(np.diagonal(fixed, axis1=1, axis2=2))
        fixed = fixed / d[:, :, None] / d[:, None, :]
        targets = rows[np.flatnonzero(complete)[negative]]
        out[np.ix_(targets, idx, idx)] = fixed
    return out
