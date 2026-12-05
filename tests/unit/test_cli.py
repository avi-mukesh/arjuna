from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from arjuna import __version__
from arjuna.cli import app
from arjuna.config import config_hash, load_strategy

runner = CliRunner()


def test_version() -> None:
    result = runner.invoke(app, ["version"])
    assert result.exit_code == 0
    assert __version__ in result.output


def test_validate_ok(strategy_path: Path) -> None:
    result = runner.invoke(app, ["validate", str(strategy_path)])
    assert result.exit_code == 0, result.output
    assert config_hash(load_strategy(strategy_path)) in result.output


def test_validate_invalid(tmp_path: Path) -> None:
    configs = tmp_path / "configs" / "strategies"
    configs.mkdir(parents=True)
    bad = configs / "bad.yaml"
    bad.write_text("name: x\n")
    result = runner.invoke(app, ["validate", str(bad)])
    assert result.exit_code == 1
    assert "INVALID" in result.output


# ------------------------------------------------------------------ data commands


def test_data_status_reports_cached_symbols(strategy_path: Path, tmp_path: Path) -> None:
    import datetime as dt

    from arjuna.data.cache import BarCache
    from tests.unit.bars_helpers import CAL, make_bars

    cache = BarCache(tmp_path, "tiingo", CAL)
    bars = make_bars(dt.date(2024, 1, 2), dt.date(2024, 3, 28))
    cache._write("SPY", bars, requested_start=dt.date(2024, 1, 2))

    result = runner.invoke(
        app, ["data", "status", str(strategy_path), "--cache-dir", str(tmp_path)]
    )
    assert "SPY" in result.output
    assert str(len(bars)) in result.output
    assert result.exit_code == 1  # the other 11 symbols have no data yet
    assert "no usable data" in result.output


def test_data_update_without_key_fails_cleanly(
    strategy_path: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("TIINGO_API_KEY", raising=False)
    result = runner.invoke(
        app, ["data", "update", str(strategy_path), "--cache-dir", str(tmp_path)]
    )
    assert result.exit_code == 1
    assert "TIINGO_API_KEY" in result.output


# ------------------------------------------------------------------ backtest


def _synthetic_setup(tmp_path: Path, drop: str | None = None) -> tuple[Path, Path]:
    """A copy of configs/ starting in 2020, and a cache of random-walk bars for its universe."""
    import datetime as dt
    import shutil

    from arjuna.data.cache import BarCache
    from tests.conftest import CONFIGS
    from tests.unit.bars_helpers import CAL, make_bars

    configs = tmp_path / "configs"
    shutil.copytree(CONFIGS, configs)
    strategy = configs / "strategies" / "trend_multi_asset.yaml"
    strategy.write_text(strategy.read_text().replace("start: 2008-01-01", "start: 2020-06-01"))
    cache = BarCache(tmp_path / "cache", "tiingo", CAL)
    for seed, symbol in enumerate(load_strategy(strategy).universe.symbols):
        bars = make_bars(dt.date(2019, 1, 2), dt.date(2021, 12, 31), seed=seed, calendar=CAL)
        if symbol == drop:
            bars = bars.drop(index=bars.index[300])
        cache._write(symbol, bars, requested_start=dt.date(2019, 1, 2))
    return strategy, tmp_path / "cache"


def test_backtest_prints_report_and_records_the_trial(tmp_path: Path) -> None:
    strategy, cache = _synthetic_setup(tmp_path)
    ledger = tmp_path / "ledger.jsonl"
    args = ["backtest", str(strategy), "--cache-dir", str(cache), "--ledger", str(ledger)]
    result = runner.invoke(app, args)
    assert result.exit_code == 0, result.output
    for text in (
        "Sharpe",
        "SPY",
        "60/40",
        "Equal wt",
        "Cost drag",
        "Monthly returns",
        "Deflated Sharpe ratio",
    ):
        assert text in result.output
    assert "distinct configs tried so far: 1" in result.output
    rerun = runner.invoke(app, args)
    assert "distinct configs tried so far: 1" in rerun.output  # same config, same trial
    assert len(ledger.read_text().splitlines()) == 2


def test_backtest_halts_on_a_data_gap(tmp_path: Path) -> None:
    strategy, cache = _synthetic_setup(tmp_path, drop="TLT")
    ledger = tmp_path / "ledger.jsonl"
    result = runner.invoke(
        app, ["backtest", str(strategy), "--cache-dir", str(cache), "--ledger", str(ledger)]
    )
    assert result.exit_code == 1
    assert "TLT: 1 missing" in result.output
    assert not ledger.exists()  # nothing ran, so nothing is recorded


def test_backtest_end_after_the_latest_bar_uses_the_data_available(tmp_path: Path) -> None:
    strategy, cache = _synthetic_setup(tmp_path)
    text = strategy.read_text().replace("end: null", "end: 2030-01-01")
    strategy.write_text(text)
    ledger = tmp_path / "ledger.jsonl"
    result = runner.invoke(
        app, ["backtest", str(strategy), "--cache-dir", str(cache), "--ledger", str(ledger)]
    )
    assert result.exit_code == 0, result.output
    assert "2021-12-31" in result.output  # the last cached bar


def test_backtest_unknown_strategy_fails_cleanly(tmp_path: Path) -> None:
    strategy, cache = _synthetic_setup(tmp_path)
    text = strategy.read_text()
    strategy.write_text(text.replace("strategy: trend_following", "strategy: trend_follow"))
    ledger = tmp_path / "ledger.jsonl"
    result = runner.invoke(
        app, ["backtest", str(strategy), "--cache-dir", str(cache), "--ledger", str(ledger)]
    )
    assert result.exit_code == 1
    assert "ERROR" in result.output
    assert "trend_follow" in result.output
    assert not ledger.exists()


def test_sweep_prints_a_heatmap_and_records_every_point(tmp_path: Path) -> None:
    strategy, cache = _synthetic_setup(tmp_path)
    ledger = tmp_path / "ledger.jsonl"
    result = runner.invoke(
        app,
        [
            "sweep",
            str(strategy),
            "--param",
            "rebalance.band=[0.01, 0.03]",
            "--param",
            "sizing.target_vol=[0.08, 0.10, 0.12]",
            "--cache-dir",
            str(cache),
            "--ledger",
            str(ledger),
        ],
    )
    assert result.exit_code == 0, result.output
    assert "Neighbourhood Sharpe" in result.output
    lines = ledger.read_text().splitlines()
    assert len(lines) == 6
    assert all('"kind": "sweep"' in line for line in lines)
    assert "distinct configs tried so far: 6" in result.output


def test_sweep_with_an_invalid_value_records_nothing(tmp_path: Path) -> None:
    strategy, cache = _synthetic_setup(tmp_path)
    ledger = tmp_path / "ledger.jsonl"
    result = runner.invoke(
        app,
        [
            "sweep",
            str(strategy),
            "--param",
            "sizing.target_vol=[0.1, 2.0]",
            "--cache-dir",
            str(cache),
            "--ledger",
            str(ledger),
        ],
    )
    assert result.exit_code == 1
    assert "not a valid config" in result.output
    assert not ledger.exists()


def test_walkforward_prints_the_oos_report_and_records_the_runs(tmp_path: Path) -> None:
    strategy, cache = _synthetic_setup(tmp_path)
    ledger = tmp_path / "ledger.jsonl"
    result = runner.invoke(
        app,
        [
            "walkforward",
            str(strategy),
            "--param",
            "rebalance.band=[0.01, 0.03]",
            "--train-years",
            "1",
            "--cache-dir",
            str(cache),
            "--ledger",
            str(ledger),
        ],
    )
    assert result.exit_code == 0, result.output
    assert "OOS / IS Sharpe" in result.output
    kinds = [line.split('"kind": "')[1].split('"')[0] for line in ledger.read_text().splitlines()]
    assert kinds == ["sweep", "sweep", "backtest", "walkforward"]


def test_walkforward_rejects_an_unknown_window(tmp_path: Path) -> None:
    strategy, cache = _synthetic_setup(tmp_path)
    ledger = tmp_path / "ledger.jsonl"
    result = runner.invoke(
        app,
        [
            "walkforward",
            str(strategy),
            "--param",
            "rebalance.band=[0.01, 0.03]",
            "--window",
            "expanding",
            "--cache-dir",
            str(cache),
            "--ledger",
            str(ledger),
        ],
    )
    assert result.exit_code == 1
    assert "anchored or rolling" in result.output
    assert not ledger.exists()


def test_backtest_that_never_invests_still_prints_its_report(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A strategy that stays in cash has no Sharpe, so no DSR, but the report still prints."""
    import arjuna.cli as cli_module

    strategy, cache = _synthetic_setup(tmp_path)
    real = cli_module.build_report

    def cash_only(*args: Any, **kwargs: Any) -> Any:
        report = real(*args, **kwargs)
        report.net.returns.loc[:] = 0.0  # as if it never left cash
        return report

    monkeypatch.setattr(cli_module, "build_report", cash_only)
    ledger = tmp_path / "ledger.jsonl"
    result = runner.invoke(
        app, ["backtest", str(strategy), "--cache-dir", str(cache), "--ledger", str(ledger)]
    )
    assert result.exit_code == 0, result.output
    assert "Deflated Sharpe ratio: n/a" in result.output
    assert "Monthly returns" in result.output
