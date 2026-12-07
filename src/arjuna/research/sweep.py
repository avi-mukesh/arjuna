"""Parameter sweeps (PLAN.md section 3, docs/concepts/parameter-sweeps.md, ADR 0010).

Run the backtest over a grid of one or two config values and judge the result by its
*neighbourhood*, not its best cell: a robust setting sits on a plateau, where nearby values
do about as well, while an overfitted one is a lone peak among worse neighbours.

    neighbourhood Sharpe of a cell = mean Sharpe of the cell and every cell next to it
                                     (diagonals included, clipped at the grid's edges)

Neighbours only mean something if each parameter's values are listed in a sensible order
(e.g. ascending), so list them that way.

Every grid point is a backtest, so every point goes into the trial ledger (the caller
supplies ``on_point`` to record it). The deflated Sharpe ratio later reads N from there.
"""

from __future__ import annotations

import itertools
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Any

import numpy as np
import pandas as pd
import yaml

from arjuna.backtest.engine import BacktestResult, run_backtest
from arjuna.backtest.metrics import Summary, summarize
from arjuna.config.loader import config_hash
from arjuna.config.schema import StrategyConfig
from arjuna.data.calendar import TradingCalendar
from arjuna.data.panel import PricePanel
from arjuna.signals.volatility import TRADING_DAYS
from arjuna.strategies.registry import get_strategy

MAX_PARAMS = 2
"""One parameter gives a row of results, two give a heatmap; more can't be shown as either."""

FIXED_SECTIONS = ("universe",)
"""Config sections a sweep may not change: the price panel is loaded once for the universe."""

FIXED_PATHS = ("backtest.end", "name")
"""``backtest.end``: the panel is loaded up to the base config's end, so a later end would be
silently cut short (use walk-forward to test different periods). ``name``: a label that doesn't
change the backtest, so sweeping it would only add fake trials to the ledger."""


@dataclass(frozen=True)
class Param:
    path: str
    """Dotted config path, e.g. ``sizing.target_vol``."""
    values: tuple[Any, ...]


def parse_param(spec: str) -> Param:
    """``PATH=YAML_LIST``, e.g. ``sizing.target_vol=[0.08, 0.10, 0.12]`` or
    ``signal.lookbacks=[[63, 126, 252], [21, 63, 126, 252]]``."""
    path, sep, raw = spec.partition("=")
    path = path.strip()
    if not sep or not path:
        raise ValueError(f"--param must look like path=[v1, v2, ...], got {spec!r}")
    try:
        values = yaml.safe_load(raw)
    except yaml.YAMLError as exc:
        raise ValueError(f"cannot parse the values of --param {path}: {exc}") from exc
    if not isinstance(values, list) or not values:
        raise ValueError(f"--param {path} needs a non-empty YAML list, got {raw.strip()!r}")
    if len({yaml.safe_dump(v) for v in values}) != len(values):
        raise ValueError(f"--param {path} lists a value twice: {values}")
    return Param(path, tuple(values))


def with_overrides(config: StrategyConfig, overrides: dict[str, Any]) -> StrategyConfig:
    """A copy of ``config`` with dotted paths set, re-validated (so bad values fail loudly)."""
    data = config.model_dump()
    for path, value in overrides.items():
        keys = path.split(".")
        if keys[0] in FIXED_SECTIONS:
            raise ValueError(f"a sweep cannot change {keys[0]!r} ({path})")
        if path in FIXED_PATHS:
            raise ValueError(f"a sweep cannot change {path!r}")
        node = data
        for i, key in enumerate(keys):
            if not isinstance(node, dict) or key not in node:
                raise ValueError(f"unknown config path {path!r} (no {'.'.join(keys[: i + 1])!r})")
            if i == len(keys) - 1:
                if isinstance(node[key], dict):
                    raise ValueError(f"{path!r} is a section; sweep one of its fields")
                node[key] = value
            else:
                node = node[key]
    return StrategyConfig.model_validate(data)


@dataclass(frozen=True)
class SweepPoint:
    values: tuple[Any, ...]
    """One value per parameter, in the order the parameters were given."""
    config: StrategyConfig
    config_hash: str
    summary: Summary
    annual_turnover: float


@dataclass(frozen=True)
class SweepResult:
    base: StrategyConfig
    params: tuple[Param, ...]
    points: tuple[SweepPoint, ...]
    """Row-major over the grid: the last parameter changes fastest."""

    @property
    def shape(self) -> tuple[int, ...]:
        return tuple(len(p.values) for p in self.params)

    def grid(self, metric: Callable[[SweepPoint], float]) -> np.ndarray:
        return np.array([metric(p) for p in self.points], dtype="float64").reshape(self.shape)

    @property
    def sharpe(self) -> np.ndarray:
        return self.grid(lambda p: p.summary.sharpe)

    @property
    def neighbourhood_sharpe(self) -> np.ndarray:
        return neighbourhood_mean(self.sharpe)


def neighbourhood_mean(grid: np.ndarray) -> np.ndarray:
    """Mean of each cell and its neighbours (a 3x3 box in 2-D, 3 cells in 1-D), ignoring NaN
    and clipped at the edges."""
    out = np.full(grid.shape, np.nan)
    for idx in np.ndindex(grid.shape):
        box = tuple(slice(max(i - 1, 0), i + 2) for i in idx)
        cells = grid[box]
        if np.isfinite(cells).any():
            out[idx] = float(np.nanmean(cells))
    return out


def _check_runnable(config: StrategyConfig, panel: PricePanel, combo: tuple[Any, ...]) -> None:
    """Errors the schema can't see, caught before anything runs (and is recorded)."""
    get_strategy(config.strategy)  # KeyError for an unknown name
    sessions = panel.sessions
    first = int(sessions.searchsorted(pd.Timestamp(config.backtest.start), side="left"))
    if not 1 <= first < len(sessions):
        raise ValueError(
            f"values {combo}: backtest.start {config.backtest.start} needs price data before it "
            f"and after it (the panel covers {sessions[0].date()} to {sessions[-1].date()})"
        )


def run_sweep(
    base: StrategyConfig,
    params: Sequence[Param],
    panel: PricePanel,
    calendar: TradingCalendar,
    on_point: Callable[[SweepPoint, BacktestResult], None] | None = None,
) -> SweepResult:
    """Backtest every combination of the parameters' values (net of costs).

    All grid configs are built and validated before the first backtest runs, so a bad value
    stops the sweep before anything is recorded. ``on_point`` is called after each backtest.
    """
    if not 1 <= len(params) <= MAX_PARAMS:
        raise ValueError(f"a sweep takes 1 to {MAX_PARAMS} parameters, got {len(params)}")
    paths = [p.path for p in params]
    if len(set(paths)) != len(paths):
        raise ValueError(f"a parameter is given twice: {paths}")
    combos = list(itertools.product(*(p.values for p in params)))
    configs = [with_overrides(base, dict(zip(paths, c, strict=True))) for c in combos]
    for combo, config in zip(combos, configs, strict=True):
        _check_runnable(config, panel, combo)
    hashes = [config_hash(c) for c in configs]
    if len(set(hashes)) != len(hashes):
        seen: dict[str, tuple[Any, ...]] = {}
        for combo, h in zip(combos, hashes, strict=True):
            if h in seen:
                raise ValueError(f"values {seen[h]} and {combo} give the same config")
            seen[h] = combo

    points: list[SweepPoint] = []
    for values, config, hash_ in zip(combos, configs, hashes, strict=True):
        result = run_backtest(config, panel, calendar)
        years = len(result.returns) / TRADING_DAYS
        point = SweepPoint(
            values=tuple(values),
            config=config,
            config_hash=hash_,
            summary=summarize(result.returns),
            annual_turnover=float(result.turnover.sum()) / years,
        )
        if on_point is not None:
            on_point(point, result)
        points.append(point)
    return SweepResult(base=base, params=tuple(params), points=tuple(points))


# ------------------------------------------------------------------ rendering


def fmt_value(value: Any) -> str:
    if isinstance(value, list | tuple):
        return "[" + ",".join(fmt_value(v) for v in value) + "]"
    return f"{value:g}" if isinstance(value, float) else str(value)


def _heatmap(grid: np.ndarray, sweep: SweepResult, title: str) -> str:
    rows_param = sweep.params[0]
    if len(sweep.params) == 1:
        frame = pd.DataFrame(grid[:, None], columns=["Sharpe"])
    else:
        frame = pd.DataFrame(grid, columns=[fmt_value(v) for v in sweep.params[1].values])
    frame.index = pd.Index([fmt_value(v) for v in rows_param.values])
    label_width = max(len(rows_param.path), *(len(i) for i in frame.index)) + 2
    width = max(8, *(len(str(c)) + 2 for c in frame.columns))
    across = f"   ({sweep.params[1].path} across)" if len(sweep.params) == 2 else ""
    lines = [f"{title}{across}"]
    lines.append(f"{rows_param.path:<{label_width}}" + "".join(f"{c:>{width}}" for c in frame))
    for label, row in frame.iterrows():
        cells = "".join(f"{'n/a' if np.isnan(v) else f'{v:.2f}':>{width}}" for v in row)
        lines.append(f"{label!s:<{label_width}}" + cells)
    return "\n".join(lines)


def _argmax(grid: np.ndarray) -> tuple[int, ...] | None:
    if not np.isfinite(grid).any():
        return None
    flat = int(np.nanargmax(grid))
    return tuple(int(i) for i in np.unravel_index(flat, grid.shape))


def render_sweep(sweep: SweepResult) -> str:
    sharpe, hood = sweep.sharpe, sweep.neighbourhood_sharpe
    first = sweep.points[0]
    period = (
        "varies by grid point (a backtest date is swept)"
        if any(p.path in ("backtest.start", "backtest.end") for p in sweep.params)
        else f"{first.config.backtest.start} .. {first.config.backtest.end or 'latest'}   "
        f"({first.summary.n_obs} sessions)"
    )
    # A plateau needs neighbours: with only two values per parameter every cell's
    # neighbourhood is the whole grid, so the check says nothing (e.g. true/false switches).
    plateau = any(len(p.values) >= 3 for p in sweep.params)
    out = [
        f"Sweep: {sweep.base.name}   {len(sweep.points)} backtests, net of costs",
        f"Period: {period}",
        "",
        _heatmap(sharpe, sweep, "Sharpe"),
    ]
    if plateau:
        out += [
            "",
            _heatmap(hood, sweep, "Neighbourhood Sharpe (mean of each cell and its neighbours)"),
        ]

    def describe(idx: tuple[int, ...]) -> str:
        values = [sweep.params[k].values[i] for k, i in enumerate(idx)]
        return ", ".join(
            f"{p.path}={fmt_value(v)}" for p, v in zip(sweep.params, values, strict=True)
        )

    best, best_hood = _argmax(sharpe), _argmax(hood)
    if not plateau:
        out.append("")
        out.append("No plateau check: it needs 3 or more values of a parameter.")
    elif best is not None and best_hood is not None:
        out.append("")
        out.append(f"Best cell:          {describe(best)}  Sharpe {sharpe[best]:.2f}")
        out.append(
            f"Best neighbourhood: {describe(best_hood)}  neighbourhood {hood[best_hood]:.2f} "
            f"(own {sharpe[best_hood]:.2f})"
        )
        out.append(
            "A best cell far above its neighbourhood is a peak (likely luck); prefer a plateau."
        )

    out.append("")
    metric_names = ["CAGR", "Vol", "Sharpe", "Nbhd", "MaxDD", "Turnover"]
    if not plateau:
        metric_names.remove("Nbhd")
    header = [p.path for p in sweep.params] + metric_names
    widths = [max(len(h), 10) + 2 for h in header]
    out.append("".join(f"{h:>{w}}" for h, w in zip(header, widths, strict=True)))
    for point, nb in zip(sweep.points, hood.ravel(), strict=True):
        s = point.summary
        metrics_cells = [
            f"{s.cagr * 100:.1f}%",
            f"{s.vol * 100:.1f}%",
            f"{s.sharpe:.2f}",
            *([f"{nb:.2f}"] if plateau else []),
            f"{s.max_drawdown.depth * 100:.1f}%",
            f"{point.annual_turnover:.1f}x",
        ]
        cells = [fmt_value(v) for v in point.values] + metrics_cells
        out.append("".join(f"{c:>{w}}" for c, w in zip(cells, widths, strict=True)))
    return "\n".join(out)
