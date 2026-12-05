"""Portfolio constraints: long-only, per-asset cap, gross leverage."""

from __future__ import annotations

import numpy as np
import pandas as pd
import pytest
from hypothesis import given
from hypothesis import strategies as st
from hypothesis.extra.numpy import arrays

from arjuna.config.schema import ConstraintsConfig
from arjuna.portfolio.constraints import apply_constraints, cap_gross_leverage

LONG_ONLY = ConstraintsConfig(max_weight_per_asset=0.25, max_gross_leverage=1.0, allow_short=False)
LONG_SHORT = ConstraintsConfig(max_weight_per_asset=0.25, max_gross_leverage=1.0, allow_short=True)

weight_rows = arrays(np.float64, (20, 8), elements=st.floats(-3.0, 3.0))


@given(values=weight_rows, allow_short=st.booleans())
def test_output_always_satisfies_every_limit(values: np.ndarray, allow_short: bool) -> None:
    cfg = LONG_SHORT if allow_short else LONG_ONLY
    out = apply_constraints(pd.DataFrame(values), cfg).to_numpy()
    assert (np.abs(out) <= cfg.max_weight_per_asset + 1e-12).all()
    assert (np.abs(out).sum(axis=1) <= cfg.max_gross_leverage + 1e-12).all()
    if not allow_short:
        assert (out >= 0).all()


@given(values=weight_rows)
def test_rows_within_limits_are_untouched(values: np.ndarray) -> None:
    small = pd.DataFrame(values / 100)  # every |w| <= 0.03, gross <= 0.24
    pd.testing.assert_frame_equal(apply_constraints(small, LONG_SHORT), small)


def test_gross_cap_scales_every_weight_by_the_same_factor() -> None:
    """Weights sum to 1.6: all are multiplied by 1/1.6, so ratios (risk balance) are kept."""
    w = pd.DataFrame([[0.2, 0.4, 0.6, 0.4]])
    out = cap_gross_leverage(w, 1.0)
    np.testing.assert_allclose(out.to_numpy(), w.to_numpy() / 1.6)
    assert out.abs().sum(axis=1).iloc[0] == pytest.approx(1.0)


def test_order_is_long_only_then_asset_cap_then_gross() -> None:
    w = pd.DataFrame([[0.9, 0.5, 0.25, 0.2, -0.4]])
    out = apply_constraints(w, LONG_ONLY).iloc[0].to_numpy()
    # long-only: -0.4 -> 0; cap: 0.9, 0.5 -> 0.25; gross 0.95 <= 1, so no scaling.
    np.testing.assert_allclose(out, [0.25, 0.25, 0.25, 0.2, 0.0])


def test_all_cash_row_stays_cash() -> None:
    w = pd.DataFrame([[0.0, 0.0], [0.0, -0.3]])
    assert (apply_constraints(w, LONG_ONLY).to_numpy() == 0).all()


def test_rejects_nan_weights() -> None:
    with pytest.raises(ValueError, match="NaN"):
        apply_constraints(pd.DataFrame([[0.1, np.nan]]), LONG_ONLY)
