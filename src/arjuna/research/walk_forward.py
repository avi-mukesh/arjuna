"""Walk-forward testing (PLAN.md section 3, docs/concepts/walk-forward.md, ADR 0011).

For each test year Y:

1. **Train (in-sample, IS):** pick the grid config with the best Sharpe over the training years,
   using only returns *before* Y. ``anchored``: every year from the first one; ``rolling``: the
   last ``train_years`` years.
2. **Test (out-of-sample, OOS):** take that config's returns during Y.

The OOS years are stitched into one track record, which no choice ever saw. Two comparisons:

* **OOS / IS Sharpe:** how much of the chosen configs' in-sample Sharpe survives.
* **Base config over the same years:** does tuning beat not tuning at all?

Each grid config is backtested once over the whole history, and folds read slices of those
returns. That is exact for every day except the first of a test year where the choice changes:
a real switch would trade from the old config's holdings to the new config's targets at the next
rebalance, a cost not charged here (about one extra rebalance per switch).
"""

from __future__ import annotations

import hashlib
import itertools
import json
import math
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Literal

import numpy as np
import pandas as pd

from arjuna.backtest.engine import BacktestResult, run_backtest
from arjuna.backtest.metrics import Summary, sharpe, summarize
from arjuna.config.loader import config_hash
from arjuna.config.schema import StrategyConfig
from arjuna.data.calendar import TradingCalendar
from arjuna.data.panel import PricePanel
from arjuna.research.sweep import Param, SweepPoint, SweepResult, fmt_value, run_sweep

Window = Literal["anchored", "rolling"]


@dataclass(frozen=True)
class FoldSpec:
    test_year: int
    train_first: int
    train_last: int
    """Inclusive calendar years of the training window."""


def fold_specs(years: Sequence[int], window: Window, train_years: int) -> list[FoldSpec]:
    """One fold per year with at least ``train_years`` years before it.

    ``years`` are the calendar years that have returns, in order and without gaps. A partial
    first year (``backtest.start`` after early January) counts as a whole training year, so
    start the backtest on a year boundary for exact training lengths.
    """
    if train_years < 1:
        raise ValueError(f"train_years must be >= 1, got {train_years}")
    if not years:
        return []
    if list(years) != list(range(years[0], years[0] + len(years))):
        raise ValueError(f"years must be consecutive, got {list(years)}")
    first = years[0]
    specs = []
    for y in years:
        if y - first < train_years:
            continue
        start = first if window == "anchored" else y - train_years
        specs.append(FoldSpec(test_year=y, train_first=start, train_last=y - 1))
    return specs


def _in_years(returns: pd.Series, first: int, last: int) -> pd.Series:
    years = pd.DatetimeIndex(returns.index).year
    out: pd.Series = returns[(years >= first) & (years <= last)]
    return out


def choose(returns_by_point: Sequence[pd.Series], first: int, last: int) -> tuple[int, float]:
    """Index and Sharpe of the config with the best Sharpe over years [first, last].

    Ties go to the earlier grid point. Uses nothing outside those years.
    """
    scores = [sharpe(_in_years(r, first, last)) for r in returns_by_point]
    finite = [s if math.isfinite(s) else -math.inf for s in scores]
    best = int(np.argmax(finite))
    if not math.isfinite(scores[best]):
        raise ValueError(f"no config has a Sharpe ratio over {first}-{last}")
    return best, scores[best]


@dataclass(frozen=True)
class Fold:
    spec: FoldSpec
    chosen: SweepPoint
    is_sharpe: float
    """The chosen config's Sharpe over the training years (what it was chosen on)."""
    oos_returns: pd.Series
    base_returns: pd.Series
    """The un-tuned base config over the same test year."""


@dataclass(frozen=True)
class WalkForwardResult:
    base: StrategyConfig
    params: tuple[Param, ...]
    window: Window
    train_years: int
    folds: tuple[Fold, ...]
    walk_forward_hash: str

    @property
    def oos_returns(self) -> pd.Series:
        out: pd.Series = pd.concat([f.oos_returns for f in self.folds]).rename("oos_return")
        return out

    @property
    def base_returns(self) -> pd.Series:
        out: pd.Series = pd.concat([f.base_returns for f in self.folds]).rename("base_return")
        return out

    @property
    def oos(self) -> Summary:
        return summarize(self.oos_returns)

    @property
    def mean_is_sharpe(self) -> float:
        return float(np.mean([f.is_sharpe for f in self.folds]))

    @property
    def oos_is_ratio(self) -> float:
        is_sharpe = self.mean_is_sharpe
        return self.oos.sharpe / is_sharpe if is_sharpe > 0 else math.nan


def walk_forward_hash(
    base: StrategyConfig, params: Sequence[Param], window: Window, train_years: int
) -> str:
    """Identifies the walk-forward *procedure* (base, grid, window) in the trial ledger."""
    spec = {
        "base": config_hash(base),
        "params": [[p.path, list(p.values)] for p in params],
        "window": window,
        "train_years": train_years,
    }
    canonical = json.dumps(spec, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def walk_forward(
    base: StrategyConfig,
    params: Sequence[Param],
    panel: PricePanel,
    calendar: TradingCalendar,
    *,
    window: Window = "anchored",
    train_years: int = 5,
    on_point: Callable[[SweepPoint, BacktestResult], None] | None = None,
    on_base: Callable[[BacktestResult], None] | None = None,
) -> WalkForwardResult:
    """Backtest the grid once over all history, then choose and test year by year.

    The settings are checked before any backtest runs, so a bad one records nothing.
    """
    if train_years < 1:
        raise ValueError(f"train_years must be >= 1, got {train_years}")
    dated = [p.path for p in params if p.path.startswith("backtest.")]
    if dated:
        raise ValueError(
            f"walk-forward can't sweep {dated}: it varies the period itself, and configs must be "
            "compared over the same training years"
        )
    sessions = panel.sessions
    in_range = sessions[sessions >= pd.Timestamp(base.backtest.start)]
    if base.backtest.end is not None:
        in_range = in_range[in_range <= pd.Timestamp(base.backtest.end)]
    n_years = len(set(in_range.year))
    if n_years <= train_years:
        raise ValueError(
            f"need more than {train_years} years of backtest returns for a walk-forward, "
            f"have {n_years}"
        )
    returns_by_point: list[pd.Series] = []

    def keep(point: SweepPoint, result: BacktestResult) -> None:
        returns_by_point.append(result.returns)
        if on_point is not None:
            on_point(point, result)

    grid: SweepResult = run_sweep(base, params, panel, calendar, on_point=keep)
    base_result = run_backtest(base, panel, calendar)
    if on_base is not None:
        on_base(base_result)

    years = sorted(set(pd.DatetimeIndex(base_result.returns.index).year))
    specs = fold_specs(years, window, train_years)
    if not specs:
        raise ValueError(
            f"need more than {train_years} years of backtest returns for a walk-forward, "
            f"have {len(years)}"
        )
    folds = []
    for spec in specs:
        best, is_sharpe = choose(returns_by_point, spec.train_first, spec.train_last)
        folds.append(
            Fold(
                spec=spec,
                chosen=grid.points[best],
                is_sharpe=is_sharpe,
                oos_returns=_in_years(returns_by_point[best], spec.test_year, spec.test_year),
                base_returns=_in_years(base_result.returns, spec.test_year, spec.test_year),
            )
        )
    return WalkForwardResult(
        base=base,
        params=tuple(params),
        window=window,
        train_years=train_years,
        folds=tuple(folds),
        walk_forward_hash=walk_forward_hash(base, params, window, train_years),
    )


# ------------------------------------------------------------------ rendering


def _pct(x: float) -> str:
    return "n/a" if math.isnan(x) else f"{x * 100:.1f}%"


def _num(x: float) -> str:
    return "n/a" if math.isnan(x) else f"{x:.2f}"


def render_walk_forward(wf: WalkForwardResult) -> str:
    folds = wf.folds
    window = (
        "anchored (all years before the test year)"
        if wf.window == "anchored"
        else f"rolling ({wf.train_years} years before the test year)"
    )
    grid = " x ".join(f"{p.path} {fmt_value(list(p.values))}" for p in wf.params)
    out = [
        f"Walk-forward: {wf.base.name}   net of costs",
        f"Grid:   {grid}",
        f"Train:  {window}, choose the best Sharpe",
        f"Test:   each calendar year {folds[0].spec.test_year}..{folds[-1].spec.test_year}",
        "",
    ]
    names = [p.path.split(".")[-1] for p in wf.params]
    head = (
        f"{'Year':<6}{'Train':<11}"
        + "".join(f"{n:>14}" for n in names)
        + f"{'IS Sharpe':>11}{'OOS ret':>10}{'Base ret':>10}"
    )
    out.append(head)
    for f in folds:
        oos = float(np.prod(1.0 + f.oos_returns.to_numpy()) - 1.0)
        base = float(np.prod(1.0 + f.base_returns.to_numpy()) - 1.0)
        out.append(
            f"{f.spec.test_year:<6}{f'{f.spec.train_first}-{f.spec.train_last}':<11}"
            + "".join(f"{fmt_value(v):>14}" for v in f.chosen.values)
            + f"{_num(f.is_sharpe):>11}{_pct(oos):>10}{_pct(base):>10}"
        )

    s, b = wf.oos, summarize(wf.base_returns)
    switches = sum(1 for a, c in itertools.pairwise(folds) if a.chosen.values != c.chosen.values)
    out += [
        "",
        f"{'':<34}{'Walk-forward OOS':>18}{'Base config':>14}",
        f"{'CAGR':<34}{_pct(s.cagr):>18}{_pct(b.cagr):>14}",
        f"{'Volatility':<34}{_pct(s.vol):>18}{_pct(b.vol):>14}",
        f"{'Sharpe':<34}{_num(s.sharpe):>18}{_num(b.sharpe):>14}",
        f"{'Max drawdown':<34}{_pct(s.max_drawdown.depth):>18}{_pct(b.max_drawdown.depth):>14}",
        "",
        f"Mean IS Sharpe of the chosen configs   {_num(wf.mean_is_sharpe)}",
        f"OOS / IS Sharpe                        {_num(wf.oos_is_ratio)}",
        f"Choice changed                         {switches} of {len(folds) - 1} year boundaries"
        " (switch costs not charged)",
        "",
        "OOS / IS near 1: what was chosen kept working. Well below 1: the choice fitted noise,",
        "or the strategy got worse. Walk-forward below the base config: tuning didn't help.",
    ]
    return "\n".join(out)
