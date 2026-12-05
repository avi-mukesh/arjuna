"""Walk-forward: folds, choosing on past years only, stitching the out-of-sample years."""

from __future__ import annotations

import datetime as dt

import numpy as np
import pandas as pd
import pytest

from arjuna.backtest.engine import run_backtest
from arjuna.backtest.metrics import sharpe
from arjuna.data.panel import build_panel
from arjuna.research.sweep import Param
from arjuna.research.walk_forward import (
    FoldSpec,
    choose,
    fold_specs,
    render_walk_forward,
    walk_forward,
    walk_forward_hash,
)
from tests.unit.bars_helpers import CAL, make_panel_bars
from tests.unit.strategy_helpers import make_config

D = dt.date


# ------------------------------------------------------------------ folds


def test_anchored_folds_grow_and_rolling_folds_slide() -> None:
    years = [2008, 2009, 2010, 2011, 2012]
    assert fold_specs(years, "anchored", 2) == [
        FoldSpec(2010, 2008, 2009),
        FoldSpec(2011, 2008, 2010),
        FoldSpec(2012, 2008, 2011),
    ]
    assert fold_specs(years, "rolling", 2) == [
        FoldSpec(2010, 2008, 2009),
        FoldSpec(2011, 2009, 2010),
        FoldSpec(2012, 2010, 2011),
    ]
    assert fold_specs(years, "anchored", 5) == []  # no year has 5 years before it
    assert fold_specs([], "anchored", 1) == []


def test_fold_specs_rejects_bad_input() -> None:
    with pytest.raises(ValueError, match="train_years"):
        fold_specs([2008, 2009], "anchored", 0)
    with pytest.raises(ValueError, match="consecutive"):
        fold_specs([2008, 2010], "anchored", 1)


# ------------------------------------------------------------------ choosing

SESSIONS = CAL.sessions(D(2019, 1, 1), D(2021, 12, 31))


def _returns(seed: int, drift_by_year: dict[int, float]) -> pd.Series:
    rng = np.random.default_rng(seed)
    drift = np.array([drift_by_year[t.year] for t in SESSIONS])
    return pd.Series(drift + rng.normal(0.0, 0.01, len(SESSIONS)), index=SESSIONS)


def test_choose_picks_the_best_sharpe_in_the_training_years() -> None:
    good_early = _returns(1, {2019: 0.002, 2020: 0.002, 2021: -0.002})
    good_late = _returns(2, {2019: -0.002, 2020: -0.002, 2021: 0.002})
    best, score = choose([good_late, good_early], 2019, 2020)
    assert best == 1
    in_train = good_early[pd.DatetimeIndex(good_early.index).year <= 2020]
    assert score == pytest.approx(sharpe(in_train))
    assert choose([good_late, good_early], 2021, 2021)[0] == 0


def test_choose_ignores_everything_after_the_training_years() -> None:
    """The look-ahead guard for walk-forward: scrambling the test year never changes the pick."""
    rng = np.random.default_rng(0)
    configs = [_returns(s, {2019: 0.0005 * s, 2020: 0.0, 2021: 0.0}) for s in range(5)]
    expected = choose(configs, 2019, 2020)
    late = pd.DatetimeIndex(SESSIONS).year == 2021
    for _ in range(20):
        scrambled = []
        for r in configs:
            values = r.to_numpy().copy()
            values[late] = rng.normal(0.0, 0.05, late.sum())
            scrambled.append(pd.Series(values, index=r.index))
        assert choose(scrambled, 2019, 2020) == expected


def test_choose_breaks_ties_to_the_earlier_point_and_needs_a_sharpe() -> None:
    r = _returns(3, {2019: 0.001, 2020: 0.001, 2021: 0.001})
    assert choose([r, r.copy()], 2019, 2020)[0] == 0
    flat = pd.Series(0.0, index=SESSIONS)
    assert choose([flat, r], 2019, 2020)[0] == 1  # NaN Sharpe never wins
    with pytest.raises(ValueError, match="no config has a Sharpe"):
        choose([flat], 2019, 2020)


# ------------------------------------------------------------------ end to end

PANEL = build_panel(
    make_panel_bars(D(2017, 1, 3), D(2022, 12, 30), seed=5), CAL, D(2017, 1, 1), D(2022, 12, 31)
)
CONFIG = make_config(backtest={"start": "2018-06-01"})
PARAMS = [Param("rebalance.band", (0.0, 0.05)), Param("vol.halflife", (20.0, 60.0))]


def test_walk_forward_stitches_the_chosen_configs_out_of_sample() -> None:
    points: list[object] = []
    bases: list[object] = []
    wf = walk_forward(
        CONFIG,
        PARAMS,
        PANEL,
        CAL,
        window="rolling",
        train_years=2,
        on_point=lambda p, _: points.append(p),
        on_base=bases.append,
    )
    assert len(points) == 4
    assert len(bases) == 1
    assert [f.spec.test_year for f in wf.folds] == [2020, 2021, 2022]
    for fold in wf.folds:
        # Re-derive the pick independently: best Sharpe over the training years only.
        own = run_backtest(fold.chosen.config, PANEL, CAL).returns
        years = pd.DatetimeIndex(own.index).year
        in_train = own[(years >= fold.spec.train_first) & (years <= fold.spec.train_last)]
        assert fold.is_sharpe == pytest.approx(sharpe(in_train))
        pd.testing.assert_series_equal(
            fold.oos_returns, own[years == fold.spec.test_year], check_names=False
        )
    stitched = wf.oos_returns
    assert stitched.index.is_monotonic_increasing
    assert set(pd.DatetimeIndex(stitched.index).year) == {2020, 2021, 2022}
    base = run_backtest(CONFIG, PANEL, CAL).returns
    pd.testing.assert_series_equal(
        wf.base_returns, base[pd.DatetimeIndex(base.index).year >= 2020], check_names=False
    )
    text = render_walk_forward(wf)
    for part in ("Walk-forward OOS", "Base config", "OOS / IS Sharpe", "2021"):
        assert part in text


def test_each_fold_picks_the_best_grid_point_in_its_window() -> None:
    wf = walk_forward(CONFIG, PARAMS, PANEL, CAL, window="anchored", train_years=2)
    grid = {
        (b, h): run_backtest(
            make_config(
                backtest={"start": "2018-06-01"},
                rebalance={"band": b},
                vol={"halflife": h},
            ),
            PANEL,
            CAL,
        ).returns
        for b in (0.0, 0.05)
        for h in (20.0, 60.0)
    }
    for fold in wf.folds:
        scores = {
            k: sharpe(r[pd.DatetimeIndex(r.index).year.isin(range(2018, fold.spec.test_year))])
            for k, r in grid.items()
        }
        assert fold.chosen.values == max(scores, key=lambda k: scores[k])


def test_walk_forward_needs_enough_years() -> None:
    with pytest.raises(ValueError, match="need more than 9 years"):
        walk_forward(CONFIG, PARAMS, PANEL, CAL, train_years=9)


def test_walk_forward_hash_identifies_the_procedure() -> None:
    h = walk_forward_hash(CONFIG, PARAMS, "anchored", 5)
    assert h == walk_forward_hash(CONFIG, PARAMS, "anchored", 5)
    assert h != walk_forward_hash(CONFIG, PARAMS, "rolling", 5)
    assert h != walk_forward_hash(CONFIG, PARAMS, "anchored", 4)
    assert h != walk_forward_hash(CONFIG, PARAMS[:1], "anchored", 5)


def test_bad_settings_fail_before_anything_runs() -> None:
    calls: list[object] = []
    for years in (0, 9):
        with pytest.raises(ValueError, match=r"train_years|need more than"):
            walk_forward(
                CONFIG,
                PARAMS,
                PANEL,
                CAL,
                train_years=years,
                on_point=lambda p, _: calls.append(p),
                on_base=calls.append,
            )
    assert calls == []  # nothing ran, so nothing would be recorded


@pytest.mark.parametrize("path", ["backtest.start", "backtest.initial_capital"])
def test_walk_forward_cannot_sweep_backtest_settings(path: str) -> None:
    calls: list[object] = []
    values = ("2022-01-03", "2023-01-03") if path == "backtest.start" else (1e5, 2e5)
    with pytest.raises(ValueError, match="walk-forward can't sweep"):
        walk_forward(
            CONFIG,
            [Param(path, values)],
            PANEL,
            CAL,
            train_years=1,
            on_point=lambda p, _: calls.append(p),
            on_base=calls.append,
        )
    assert calls == []
