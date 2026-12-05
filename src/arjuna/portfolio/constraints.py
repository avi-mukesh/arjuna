"""Portfolio constraints, applied to target weights (fractions of NAV) row by row.

Order matters and is fixed (docs/concepts/volatility-targeting.md):

1. Long-only (``allow_short: false``): negative weights become 0 (flat, never short).
2. Per-asset cap: clip each weight to [-max_weight_per_asset, max_weight_per_asset].
3. Gross leverage: if sum |w| > max_gross_leverage, scale the *whole row* down by the same
   factor. Proportional scaling keeps the risk balance between assets; trimming only the
   biggest weights would cut the quietest assets (bonds) and tilt risk towards equities.

Step 3 only shrinks weights, so it never breaks steps 1 and 2.
"""

from __future__ import annotations

import pandas as pd

from arjuna.config.schema import ConstraintsConfig


def long_only(frame: pd.DataFrame) -> pd.DataFrame:
    """Negative values become 0. NaN stays NaN (so it works on signals as well as weights)."""
    return frame.clip(lower=0.0)


def cap_per_asset(weights: pd.DataFrame, max_weight: float) -> pd.DataFrame:
    if max_weight <= 0:
        raise ValueError(f"max_weight must be positive, got {max_weight}")
    return weights.clip(lower=-max_weight, upper=max_weight)


def cap_gross_leverage(weights: pd.DataFrame, max_gross: float) -> pd.DataFrame:
    """Scale each row down proportionally so that sum |w| <= ``max_gross``."""
    if max_gross <= 0:
        raise ValueError(f"max_gross must be positive, got {max_gross}")
    gross = weights.abs().sum(axis=1)
    factor = (max_gross / gross).clip(upper=1.0).where(gross > 0, 1.0)
    return weights.mul(factor, axis=0)


def apply_constraints(weights: pd.DataFrame, constraints: ConstraintsConfig) -> pd.DataFrame:
    """Long-only (if configured), then the per-asset cap, then the gross leverage cap."""
    if weights.isna().to_numpy().any():
        raise ValueError("weights must not contain NaN; use 0 for 'hold none'")
    capped = weights if constraints.allow_short else long_only(weights)
    capped = cap_per_asset(capped, constraints.max_weight_per_asset)
    return cap_gross_leverage(capped, constraints.max_gross_leverage)
