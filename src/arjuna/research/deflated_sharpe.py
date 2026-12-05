"""Probabilistic and deflated Sharpe ratios (Bailey & Lopez de Prado, 2012 and 2014).

docs/concepts/deflated-sharpe.md, ADR 0012. All Sharpe ratios here are **per period** (daily),
not annualised: divide an annual Sharpe by sqrt(252) first.

Probabilistic Sharpe ratio: the probability that the true Sharpe exceeds a benchmark SR*,
given a measured SR over T observations with skew g3 and (full, not excess) kurtosis g4:

    PSR(SR*) = Phi( (SR - SR*) * sqrt(T - 1) / sqrt(1 - g3*SR + (g4 - 1)/4 * SR^2) )

Deflated Sharpe ratio: the PSR with SR* raised to the Sharpe you'd expect from luck alone as the
best of N trials whose Sharpes vary with standard deviation s:

    SR* = s * ( (1 - e) * Phi^-1(1 - 1/N) + e * Phi^-1(1 - 1/(N * E)) )

where e = 0.5772... (Euler-Mascheroni) and E = 2.718... The bracket is the expected largest of N
standard normal draws. If the trials are near-copies, s is small and so is SR*.
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass
from statistics import NormalDist

import numpy as np
import pandas as pd

from arjuna.backtest import metrics
from arjuna.research.trial_ledger import Trial
from arjuna.signals.volatility import TRADING_DAYS

EULER_GAMMA = 0.5772156649015329
_NORMAL = NormalDist()


def expected_max_z(n_trials: int) -> float:
    """Expected largest of ``n_trials`` independent standard normal draws (0 for one trial)."""
    if n_trials < 1:
        raise ValueError(f"n_trials must be >= 1, got {n_trials}")
    if n_trials == 1:
        return 0.0
    return (1.0 - EULER_GAMMA) * _NORMAL.inv_cdf(1.0 - 1.0 / n_trials) + EULER_GAMMA * (
        _NORMAL.inv_cdf(1.0 - 1.0 / (n_trials * math.e))
    )


def expected_max_sharpe(n_trials: int, sharpe_std: float) -> float:
    """SR*: the best Sharpe expected from luck alone among N trials (per period)."""
    if sharpe_std < 0 or math.isnan(sharpe_std):
        raise ValueError(f"sharpe_std must be >= 0, got {sharpe_std}")
    return sharpe_std * expected_max_z(n_trials)


def probabilistic_sharpe(
    sharpe: float, benchmark: float, n_obs: int, skew: float, kurtosis: float
) -> float:
    """P(true Sharpe > benchmark). Per-period Sharpes; ``kurtosis`` is full (3 = normal)."""
    if n_obs < 2:
        raise ValueError(f"need at least 2 observations, got {n_obs}")
    variance = 1.0 - skew * sharpe + (kurtosis - 1.0) / 4.0 * sharpe**2
    if not variance > 0:
        raise ValueError(f"the Sharpe ratio's variance term is not positive ({variance})")
    z = (sharpe - benchmark) * math.sqrt(n_obs - 1) / math.sqrt(variance)
    return _NORMAL.cdf(z)


@dataclass(frozen=True)
class DeflatedSharpe:
    sharpe_annual: float
    n_obs: int
    skew: float
    excess_kurtosis: float
    n_trials: int
    """Distinct configs in the ledger (the selection the result has to survive)."""
    trials_sharpe_std_annual: float
    """Spread of the annual Sharpe across those trials; small when they're near-copies."""
    benchmark_annual: float
    """SR*: best Sharpe expected from luck alone, annualised."""
    psr_vs_zero: float
    """P(true Sharpe > 0), ignoring selection."""
    dsr: float
    """P(true Sharpe > SR*): the deflated Sharpe ratio."""


def trial_sharpes(trials: Sequence[Trial]) -> dict[str, float]:
    """One annual Sharpe per distinct config hash (the latest run of each), NaN kept.

    Trials are compared as they are: a walk-forward's out-of-sample years or a sweep over
    ``backtest.start`` cover different periods, and regime differences then widen the spread
    (and so SR*) as if they came from the search. Filter the trials first if that matters.
    """
    latest: dict[str, float] = {}
    for t in trials:
        latest[t.config_hash] = t.sharpe
    return latest


def deflated_sharpe(returns: pd.Series, trials: Sequence[Trial]) -> DeflatedSharpe:
    """DSR of a strategy's daily returns, given every trial in the ledger (including its own)."""
    sharpe_annual = metrics.sharpe(returns)
    if not math.isfinite(sharpe_annual):
        raise ValueError("the returns have no Sharpe ratio (constant or too short)")
    by_config = trial_sharpes(trials)
    n_trials = max(len(by_config), 1)  # every config tried counts, even one with no Sharpe
    sharpes = [s for s in by_config.values() if math.isfinite(s)]
    std_annual = float(np.std(sharpes, ddof=1)) if len(sharpes) > 1 else 0.0
    root = math.sqrt(TRADING_DAYS)
    sr = sharpe_annual / root
    benchmark = expected_max_sharpe(n_trials, std_annual / root)
    skew, excess = metrics.skew(returns), metrics.excess_kurtosis(returns)
    n = len(returns)
    return DeflatedSharpe(
        sharpe_annual=sharpe_annual,
        n_obs=n,
        skew=skew,
        excess_kurtosis=excess,
        n_trials=n_trials,
        trials_sharpe_std_annual=std_annual,
        benchmark_annual=benchmark * root,
        psr_vs_zero=probabilistic_sharpe(sr, 0.0, n, skew, excess + 3.0),
        dsr=probabilistic_sharpe(sr, benchmark, n, skew, excess + 3.0),
    )


def render_dsr(d: DeflatedSharpe) -> str:
    return "\n".join(
        [
            "Deflated Sharpe ratio (strategy, net)",
            f"  Sharpe {d.sharpe_annual:.2f} over {d.n_obs} sessions, skew {d.skew:.2f}, "
            f"excess kurtosis {d.excess_kurtosis:.1f}",
            f"  Trials in the ledger    {d.n_trials} distinct configs, Sharpe spread "
            f"{d.trials_sharpe_std_annual:.3f}",
            f"  Luck bar SR*            {d.benchmark_annual:.2f} (best Sharpe expected by chance)",
            f"  P(true Sharpe > 0)      {d.psr_vs_zero:.1%}   (probabilistic Sharpe, no selection)",
            f"  P(true Sharpe > SR*)    {d.dsr:.1%}   (deflated Sharpe ratio)",
        ]
    )
