"""Probabilistic and deflated Sharpe ratios."""

from __future__ import annotations

import datetime as dt
import math
from statistics import NormalDist

import numpy as np
import pandas as pd
import pytest

from arjuna.research.deflated_sharpe import (
    deflated_sharpe,
    expected_max_sharpe,
    expected_max_z,
    probabilistic_sharpe,
    render_dsr,
    trial_sharpes,
)
from arjuna.research.trial_ledger import Trial
from tests.unit.bars_helpers import CAL

SESSIONS = CAL.sessions(dt.date(2010, 1, 1), dt.date(2019, 12, 31))


def trial(config_hash: str, sharpe: float) -> Trial:
    return Trial(
        timestamp="t",
        run_id="r",
        kind="sweep",
        config_name="x",
        config_hash=config_hash,
        start="2010-01-04",
        end="2019-12-31",
        n_obs=len(SESSIONS),
        sharpe=sharpe,
        skew=0.0,
        excess_kurtosis=0.0,
    )


# ------------------------------------------------------------------ best of N


def test_expected_max_z_matches_monte_carlo() -> None:
    rng = np.random.default_rng(0)
    assert expected_max_z(1) == 0.0
    for n in (20, 100):
        simulated = rng.standard_normal((20_000, n)).max(axis=1).mean()
        assert expected_max_z(n) == pytest.approx(simulated, abs=0.05)


def test_the_luck_bar_grows_with_trials_and_their_spread() -> None:
    assert expected_max_z(2) < expected_max_z(28) < expected_max_z(1000)
    assert expected_max_sharpe(28, 0.0) == 0.0  # identical trials: searching adds nothing
    assert expected_max_sharpe(28, 0.2) == pytest.approx(0.2 * expected_max_z(28))
    with pytest.raises(ValueError, match="n_trials"):
        expected_max_z(0)
    with pytest.raises(ValueError, match="sharpe_std"):
        expected_max_sharpe(5, -0.1)


# ------------------------------------------------------------------ PSR


def test_psr_by_hand_for_normal_returns() -> None:
    # Normal returns: skew 0, kurtosis 3, so the variance term is 1 + SR^2 / 2.
    z = 0.05 * math.sqrt(1000) / math.sqrt(1 + 0.05**2 / 2)
    assert probabilistic_sharpe(0.05, 0.0, 1001, 0.0, 3.0) == pytest.approx(NormalDist().cdf(z))
    assert probabilistic_sharpe(0.05, 0.05, 1001, 0.0, 3.0) == pytest.approx(0.5)


def test_negative_skew_and_fat_tails_make_us_less_sure() -> None:
    normal = probabilistic_sharpe(0.05, 0.0, 1001, 0.0, 3.0)
    assert probabilistic_sharpe(0.05, 0.0, 1001, -0.5, 3.0) < normal
    assert probabilistic_sharpe(0.05, 0.0, 1001, 0.0, 10.0) < normal
    assert probabilistic_sharpe(0.05, 0.0, 1001, 0.5, 3.0) > normal  # positive skew helps
    assert probabilistic_sharpe(0.05, 0.0, 4001, 0.0, 3.0) > normal  # more data helps
    with pytest.raises(ValueError, match="observations"):
        probabilistic_sharpe(0.05, 0.0, 1, 0.0, 3.0)


# ------------------------------------------------------------------ DSR


def _returns(seed: int = 1) -> pd.Series:
    rng = np.random.default_rng(seed)
    return pd.Series(0.0004 + rng.normal(0.0, 0.01, len(SESSIONS)), index=SESSIONS)


def test_one_trial_means_no_deflation() -> None:
    d = deflated_sharpe(_returns(), [trial("a", 0.6)])
    assert d.n_trials == 1
    assert d.benchmark_annual == 0.0
    assert d.dsr == pytest.approx(d.psr_vs_zero)


def test_more_varied_trials_deflate_more() -> None:
    r = _returns()
    near_copies = [trial(str(i), 0.60 + 0.01 * i) for i in range(28)]
    varied = [trial(str(i), 0.1 * i - 0.8) for i in range(28)]
    a, b = deflated_sharpe(r, near_copies), deflated_sharpe(r, varied)
    assert a.n_trials == b.n_trials == 28
    assert a.benchmark_annual < b.benchmark_annual
    assert b.dsr < a.dsr < a.psr_vs_zero
    expected = np.std([0.1 * i - 0.8 for i in range(28)], ddof=1) * expected_max_z(28)
    assert b.benchmark_annual == pytest.approx(expected)
    assert "deflated Sharpe ratio" in render_dsr(b)


def test_trial_sharpes_take_the_latest_run_per_config() -> None:
    trials = [trial("a", 0.5), trial("b", math.nan), trial("a", 0.7), trial("c", 0.2)]
    got = trial_sharpes(trials)
    assert got["a"] == 0.7
    assert got["c"] == 0.2
    assert math.isnan(got["b"])


def test_a_config_with_no_sharpe_still_counts_as_a_trial() -> None:
    trials = [trial("a", 0.5), trial("b", math.nan), trial("c", 0.7)]
    d = deflated_sharpe(_returns(), trials)
    assert d.n_trials == 3
    assert d.trials_sharpe_std_annual == pytest.approx(float(np.std([0.5, 0.7], ddof=1)))


def test_constant_returns_have_no_dsr() -> None:
    with pytest.raises(ValueError, match="no Sharpe"):
        deflated_sharpe(pd.Series(0.0, index=SESSIONS), [trial("a", 0.5)])
