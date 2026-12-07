"""Benchmarks and the backtest report."""

from __future__ import annotations

import datetime as dt

import numpy as np
import pandas as pd
import pytest

from arjuna.backtest.benchmarks import (
    buy_once,
    equal_weight_targets,
    fixed_targets,
    standard_benchmarks,
)
from arjuna.backtest.costs import CostModel
from arjuna.backtest.engine import rebalance_flags, simulate
from arjuna.backtest.report import build_report, render
from arjuna.data.panel import build_panel
from tests.unit.bars_helpers import CAL, make_panel_bars
from tests.unit.strategy_helpers import make_config

D = dt.date
PANEL = build_panel(
    make_panel_bars(D(2021, 1, 4), D(2023, 12, 29), seed=11), CAL, D(2021, 1, 1), D(2023, 12, 31)
)
CONFIG = make_config()


def test_equal_weight_splits_over_listed_symbols() -> None:
    t = equal_weight_targets(PANEL)
    assert (t.sum(axis=1).round(12) == 1.0).all()
    before_ccc = PANEL.close["CCC"].isna()
    assert (t.loc[before_ccc, "CCC"] == 0).all()
    assert np.allclose(t.loc[before_ccc, "AAA"], 0.5)


def test_fixed_mix_rebalances_monthly_back_to_target() -> None:
    targets = fixed_targets(PANEL, {"AAA": 0.6, "BBB": 0.4})
    monthly = rebalance_flags(PANEL.sessions, CAL, "monthly")
    res = simulate(
        PANEL,
        targets,
        monthly,
        start=D(2022, 1, 3),
        end=None,
        initial_capital=1.0,
        band=0.0,
        max_gross=1.0,
        costs=CostModel.free(list(PANEL.symbols)),
    )
    after = (
        pd.Series(monthly, index=PANEL.sessions).shift(1, fill_value=False).loc[res.trades.index]
    )
    trades_on = res.turnover > 0
    assert (trades_on == after).all()  # trades only on the first session of each month
    # Holdings right after a rebalance are close to 60/40 (they drift during the day).
    w = res.weights.loc[after]
    assert np.allclose(w["AAA"], 0.6, atol=0.02)
    with pytest.raises(ValueError, match="not in the panel"):
        fixed_targets(PANEL, {"SPY": 1.0})


def test_buy_and_hold_trades_once() -> None:
    targets = fixed_targets(PANEL, {"AAA": 1.0})
    res = simulate(
        PANEL,
        targets,
        buy_once(PANEL, CONFIG),
        start=CONFIG.backtest.start,
        end=None,
        initial_capital=1.0,
        band=0.0,
        max_gross=1.0,
        costs=CostModel.free(list(PANEL.symbols)),
    )
    assert int((res.turnover > 0).sum()) == 1
    assert res.turnover.iloc[0] == pytest.approx(1.0)


def test_report_runs_end_to_end_without_spy() -> None:
    report = build_report(CONFIG, PANEL, CAL)
    assert list(report.benchmarks) == ["Equal wt"]  # no SPY/IEF in this universe
    assert report.cost_drag > 0
    assert report.annual_turnover > 0
    text = render(report)
    for section in (
        "Sharpe",
        "Max drawdown",
        "Turnover",
        "Cost drag",
        "Crisis periods",
        "Monthly returns",
        "Equal wt",
        report.config_hash,
    ):
        assert section in text
    assert "Correlation to SPY" in text  # shown as "-" without SPY


def test_report_counts_shorts_in_exposure_and_shows_borrow_fees() -> None:
    report = build_report(make_config(constraints={"allow_short": True}), PANEL, CAL)
    weights = report.net.weights
    assert (weights.to_numpy() < 0).any()
    text = render(report)
    assert "Borrow fees on shorts" in text
    gross = float(weights.abs().sum(axis=1).mean())
    net = float(weights.sum(axis=1).mean())
    assert f"{gross * 100:.0f}%" != f"{net * 100:.0f}%"  # longs and shorts don't cancel out
    assert f"average exposure {gross * 100:.0f}% of NAV" in text


def test_long_only_report_has_no_borrow_fee_line() -> None:
    assert "Borrow fees" not in render(build_report(CONFIG, PANEL, CAL))


def test_standard_benchmarks_use_spy_and_ief_when_present() -> None:
    renamed = {"AAA": "SPY", "BBB": "IEF", "CCC": "GLD"}
    bars = {renamed[s]: b for s, b in make_panel_bars(D(2021, 1, 4), D(2023, 12, 29)).items()}
    panel = build_panel(bars, CAL, D(2021, 1, 1), D(2023, 12, 31))
    config = make_config(
        universe={
            "name": "t",
            "currency": "USD",
            "assets": [
                {"symbol": s, "name": s, "asset_class": "equity"} for s in ("SPY", "IEF", "GLD")
            ],
        }
    )
    out = standard_benchmarks(config, panel, CAL)
    assert list(out) == ["SPY", "60/40", "Equal wt"]
    assert int((out["SPY"].turnover > 0).sum()) == 1


def test_benchmark_symbol_listed_after_the_start_is_a_clear_error() -> None:
    renamed = {"AAA": "SPY", "BBB": "GLD", "CCC": "IEF"}  # the last symbol lists late
    bars = {renamed[s]: b for s, b in make_panel_bars(D(2021, 1, 4), D(2023, 12, 29)).items()}
    panel = build_panel(bars, CAL, D(2021, 1, 1), D(2023, 12, 31))
    config = make_config(
        backtest={"start": "2021-03-01"},
        universe={
            "name": "t",
            "currency": "USD",
            "assets": [
                {"symbol": s, "name": s, "asset_class": "equity"} for s in ("SPY", "GLD", "IEF")
            ],
        },
    )
    with pytest.raises(ValueError, match="benchmark symbol IEF has prices only from"):
        standard_benchmarks(config, panel, CAL)


def test_report_lines_for_the_risk_limits_count_each_rebalance_once() -> None:
    """ADR 0014: a rebalance that was scaled and then halted traded nothing, so it counts as
    skipped, not as scaled. No limits in the config, no lines."""
    assert "Turnover cap" not in render(build_report(CONFIG, PANEL, CAL))
    config = make_config(  # big weights, so some scaled rebalances still have a big buy
        signal={"signal_type": "scaled"},
        constraints={"max_weight_per_asset": 1.0, "max_gross_leverage": 3.0},
        backtest={"start": "2022-01-03", "max_daily_turnover": 0.3, "max_order_weight": 0.2},
    )
    report = build_report(config, PANEL, CAL)
    net = report.net
    both = int(((net.turnover_scale < 1.0) & net.halted).sum())
    assert both > 0  # the case this test is about happens here
    scaled_only = int(((net.turnover_scale < 1.0) & ~net.halted).sum())
    text = render(report)
    assert f"{scaled_only} rebalances scaled down to fit 0.3 of NAV" in text
    assert f"{int(net.halted.sum())} rebalances skipped" in text
