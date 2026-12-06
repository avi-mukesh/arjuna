"""Trade rules shared by the backtest engine and the live order planner.

Both import these functions, so a backtest and a live rebalance make the same choice even on
edge cases (a gap exactly equal to the band is decided by floating-point rounding, the same way
in both). docs/concepts/order-planning.md, ADRs 0008 and 0014.

Weights and trades are fractions of NAV, one array entry per asset.
"""

from __future__ import annotations

import numpy as np


def band_mask(goal: np.ndarray, held: np.ndarray, band: float) -> np.ndarray:
    """Which assets trade: those more than ``band`` from their target, and every full exit."""
    mask: np.ndarray = (np.abs(goal - held) > band) | ((goal == 0.0) & (held != 0.0))
    return mask


def fit_buys(
    delta: np.ndarray, weights: np.ndarray, rate: np.ndarray, max_gross: float
) -> np.ndarray:
    """Scale all buys by one factor f in [0, 1] so invested <= max_gross x (NAV after costs).

    With H = current invested, S/B = sells/buys and Cs/Cb their costs (all per unit NAV):
        H - S + f*B <= max_gross * (1 - Cs - f*Cb)
    """
    buys = np.clip(delta, 0.0, None)
    sells = np.clip(-delta, 0.0, None)
    b = buys.sum()
    if b == 0.0:
        return delta
    s, cs, cb = sells.sum(), (rate * sells).sum(), (rate * buys).sum()
    with np.errstate(over="ignore"):  # a vanishingly small buy gives f = inf, clipped to 1
        f = (max_gross * (1.0 - cs) - weights.sum() + s) / (b + max_gross * cb)
    f = min(max(f, 0.0), 1.0)
    out: np.ndarray = np.where(delta > 0, delta * f, delta)
    return out


def turnover_scale(delta: np.ndarray, max_turnover: float) -> float:
    """One factor f in (0, 1] for every trade, so that sum(|f x delta|) <= max_turnover (ADR 0014).

    1.0 when the trades already fit.
    """
    if not max_turnover > 0:
        raise ValueError(f"max_turnover must be > 0, got {max_turnover}")
    turnover = float(np.abs(delta).sum())
    return 1.0 if turnover <= max_turnover else max_turnover / turnover
