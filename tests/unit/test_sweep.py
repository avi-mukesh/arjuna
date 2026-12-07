"""Parameter sweeps: parsing, config overrides, neighbourhood Sharpe, the grid run."""

from __future__ import annotations

import datetime as dt
import math

import numpy as np
import pytest
from pydantic import ValidationError

from arjuna.backtest.engine import run_backtest
from arjuna.config.loader import config_hash
from arjuna.data.panel import build_panel
from arjuna.research.sweep import (
    Param,
    neighbourhood_mean,
    parse_param,
    render_sweep,
    run_sweep,
    with_overrides,
)
from tests.unit.bars_helpers import CAL, make_panel_bars
from tests.unit.strategy_helpers import make_config

D = dt.date
PANEL = build_panel(
    make_panel_bars(D(2021, 1, 4), D(2023, 12, 29), seed=11), CAL, D(2021, 1, 1), D(2023, 12, 31)
)
CONFIG = make_config()


# ------------------------------------------------------------------ parsing


def test_parse_param_reads_yaml_lists() -> None:
    assert parse_param("sizing.target_vol=[0.08, 0.1]") == Param("sizing.target_vol", (0.08, 0.1))
    lookbacks = parse_param("signal.lookbacks=[[63, 126], [21, 63, 126]]")
    assert lookbacks.values == ([63, 126], [21, 63, 126])
    assert parse_param("rebalance.frequency=[weekly, monthly]").values == ("weekly", "monthly")


@pytest.mark.parametrize(
    ("spec", "message"),
    [
        ("sizing.target_vol", "must look like"),
        ("=[1, 2]", "must look like"),
        ("sizing.target_vol=0.1", "non-empty YAML list"),
        ("sizing.target_vol=[]", "non-empty YAML list"),
        ("sizing.target_vol=[0.1, 0.1]", "twice"),
        ("sizing.target_vol=[0.1, ", "cannot parse"),
    ],
)
def test_parse_param_rejects_bad_specs(spec: str, message: str) -> None:
    with pytest.raises(ValueError, match=message):
        parse_param(spec)


# ------------------------------------------------------------------ overrides


def test_with_overrides_sets_nested_values_and_changes_the_hash() -> None:
    changed = with_overrides(CONFIG, {"sizing.target_vol": 0.12, "signal.lookbacks": [63, 252]})
    assert changed.sizing.target_vol == 0.12
    assert changed.signal.lookbacks == (63, 252)
    assert changed.rebalance == CONFIG.rebalance  # everything else untouched
    assert config_hash(changed) != config_hash(CONFIG)
    same = with_overrides(CONFIG, {"sizing.target_vol": CONFIG.sizing.target_vol})
    assert config_hash(same) == config_hash(CONFIG)  # rerunning the base is not a new trial


@pytest.mark.parametrize(
    ("path", "message"),
    [
        ("sizing.target_volatility", "unknown config path"),
        ("sizng.target_vol", "unknown config path"),
        ("sizing.target_vol.x", "unknown config path"),
        ("sizing", "is a section"),
        ("universe.name", "cannot change 'universe'"),
    ],
)
def test_with_overrides_rejects_bad_paths(path: str, message: str) -> None:
    with pytest.raises(ValueError, match=message):
        with_overrides(CONFIG, {path: 0.1})


def test_with_overrides_validates_values() -> None:
    with pytest.raises(ValidationError):
        with_overrides(CONFIG, {"sizing.target_vol": -0.1})


# ------------------------------------------------------------------ neighbourhood


def test_neighbourhood_mean_separates_a_peak_from_a_plateau() -> None:
    # Q2's two sweeps: B's 0.95 is a lone peak, A is a plateau.
    a = np.array([0.70, 0.72, 0.74, 0.73, 0.72, 0.71])
    b = np.array([0.55, 0.58, 0.95, 0.57, 0.54, 0.52])
    assert neighbourhood_mean(b)[2] == pytest.approx((0.58 + 0.95 + 0.57) / 3)  # 0.70
    assert neighbourhood_mean(a)[2] == pytest.approx((0.72 + 0.74 + 0.73) / 3)  # 0.73
    assert neighbourhood_mean(a)[0] == pytest.approx((0.70 + 0.72) / 2)  # clipped at the edge


def test_neighbourhood_mean_in_two_dimensions() -> None:
    grid = np.arange(9, dtype=float).reshape(3, 3)
    hood = neighbourhood_mean(grid)
    assert hood[1, 1] == pytest.approx(4.0)  # all nine cells
    assert hood[0, 0] == pytest.approx((0 + 1 + 3 + 4) / 4)  # corner: 2x2 box
    grid[0, 1] = math.nan
    assert neighbourhood_mean(grid)[0, 0] == pytest.approx((0 + 3 + 4) / 3)  # NaN ignored


# ------------------------------------------------------------------ the grid


def test_run_sweep_backtests_every_combination_in_order() -> None:
    params = [
        Param("rebalance.band", (0.0, 0.05)),
        Param("sizing.target_vol", (0.08, 0.1, 0.12)),
    ]
    seen: list[tuple[object, ...]] = []
    result = run_sweep(CONFIG, params, PANEL, CAL, on_point=lambda p, _: seen.append(p.values))
    assert result.shape == (2, 3)
    assert seen == [(0.0, 0.08), (0.0, 0.1), (0.0, 0.12), (0.05, 0.08), (0.05, 0.1), (0.05, 0.12)]
    # Each point is exactly the backtest of its own config.
    point = result.points[4]
    expected = run_backtest(point.config, PANEL, CAL)
    assert point.summary.sharpe == pytest.approx(
        float(expected.returns.mean() / expected.returns.std() * math.sqrt(252))
    )
    assert result.sharpe[1, 1] == point.summary.sharpe
    # A wider band trades less.
    assert result.points[3].annual_turnover < result.points[0].annual_turnover
    text = render_sweep(result)
    for part in ("Sharpe", "Neighbourhood Sharpe", "Best cell", "rebalance.band", "Turnover"):
        assert part in text


def test_run_sweep_validates_the_whole_grid_before_running() -> None:
    calls: list[object] = []
    params = [Param("sizing.target_vol", (0.1, -0.1))]
    with pytest.raises(ValidationError):
        run_sweep(CONFIG, params, PANEL, CAL, on_point=lambda p, _: calls.append(p))
    assert calls == []  # nothing ran, so nothing would be recorded


@pytest.mark.parametrize(
    "params",
    [
        [],
        [
            Param("rebalance.band", (0.0,)),
            Param("sizing.target_vol", (0.1,)),
            Param("vol.halflife", (60.0,)),
        ],
        [Param("rebalance.band", (0.0,)), Param("rebalance.band", (0.1,))],
    ],
)
def test_run_sweep_takes_one_or_two_distinct_params(params: list[Param]) -> None:
    with pytest.raises(ValueError, match="parameter"):
        run_sweep(CONFIG, params, PANEL, CAL)


def test_run_sweep_rejects_values_that_give_the_same_config() -> None:
    params = [Param("vol.halflife", (60, 60.0, 90))]
    with pytest.raises(ValueError, match="give the same config"):
        run_sweep(CONFIG, params, PANEL, CAL)


def test_a_sweep_cannot_move_the_backtest_end() -> None:
    with pytest.raises(ValueError, match=r"cannot change 'backtest\.end'"):
        with_overrides(CONFIG, {"backtest.end": "2023-06-30"})


def test_sweeping_a_backtest_date_says_the_period_varies() -> None:
    result = run_sweep(CONFIG, [Param("backtest.start", ("2022-01-03", "2022-06-01"))], PANEL, CAL)
    assert "Period: varies by grid point" in render_sweep(result)


def test_sweeping_another_backtest_setting_keeps_the_period() -> None:
    """Only start and end move the dates; the limits, costs and capital live in backtest too."""
    params = [Param("backtest.max_daily_turnover", (None, 0.5))]
    rendered = render_sweep(run_sweep(CONFIG, params, PANEL, CAL))
    assert "Period: 2022-01-03 .. latest" in rendered


def test_a_sweep_cannot_rename_the_config() -> None:
    """The name labels the run in the ledger; sweeping it would only duplicate the base."""
    with pytest.raises(ValueError, match="cannot change 'name'"):
        with_overrides(CONFIG, {"name": "other"})


@pytest.mark.parametrize("start", ["2020-06-01", "2021-01-04", "2024-06-03"])
def test_a_start_with_no_data_before_or_after_it_fails_before_anything_runs(start: str) -> None:
    calls: list[object] = []
    params = [Param("backtest.start", ("2022-01-03", start))]
    with pytest.raises(ValueError, match="needs price data before it and after it"):
        run_sweep(CONFIG, params, PANEL, CAL, on_point=lambda p, _: calls.append(p))
    assert calls == []  # the good first point didn't run either


def test_an_unknown_strategy_fails_before_anything_runs() -> None:
    calls: list[object] = []
    params = [Param("strategy", ("trend_following", "no_such_strategy"))]
    with pytest.raises(KeyError, match="unknown strategy"):
        run_sweep(CONFIG, params, PANEL, CAL, on_point=lambda p, _: calls.append(p))
    assert calls == []


def test_a_two_value_sweep_skips_the_plateau_check() -> None:
    result = run_sweep(CONFIG, [Param("rebalance.frequency", ("weekly", "monthly"))], PANEL, CAL)
    text = render_sweep(result)
    assert "Neighbourhood Sharpe" not in text
    assert "Nbhd" not in text
    assert "No plateau check" in text
