from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
import typer
from typer.testing import CliRunner

from arjuna import __version__
from arjuna.cli import app
from arjuna.config import config_hash, load_strategy
from arjuna.execution.alpaca import KEY_ENV, SECRET_ENV
from arjuna.risk.kill_switch import InMemoryKillSwitchStore, KillSwitch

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


# ------------------------------------------------------------------ paper / live (ADR 0017)


def test_the_kill_switch_commands(tmp_path: Path) -> None:
    switch = ["--kill-switch", str(tmp_path / "kill_switch.json")]
    status = runner.invoke(app, ["kill-switch", "status", *switch])
    assert status.exit_code == 0
    assert "ENGAGED (never set" in status.output

    blank = runner.invoke(app, ["kill-switch", "disengage", "--reason", "  ", *switch])
    assert blank.exit_code == 1
    assert "say why" in blank.output

    assert (
        runner.invoke(app, ["kill-switch", "disengage", "--reason", "checked", *switch]).exit_code
        == 0
    )
    assert "disengaged since" in runner.invoke(app, ["kill-switch", "status", *switch]).output
    assert runner.invoke(app, ["kill-switch", "engage", *switch]).exit_code == 0  # no reason needed
    status = runner.invoke(app, ["kill-switch", "status", *switch])
    assert "ENGAGED since" in status.output
    assert "engaged with no reason given" in status.output


def test_an_unreadable_kill_switch_shows_as_engaged(tmp_path: Path) -> None:
    path = tmp_path / "kill_switch.json"
    path.write_text("{not json")
    result = runner.invoke(app, ["kill-switch", "status", "--kill-switch", str(path)])
    assert "ENGAGED (the file can't be read" in result.output


def _run_args(tmp_path: Path, strategy: Path, cache: Path, *extra: str) -> list[str]:
    return [
        "run",
        "--config", str(strategy),
        "--env-dir", str(strategy.parents[1] / "environments"),
        "--state-dir", str(tmp_path / "state"),
        "--kill-switch", str(tmp_path / "kill_switch.json"),
        "--cache-dir", str(cache),
        *extra,
    ]  # fmt: skip


def test_a_simulated_dry_run_prints_the_plan_and_the_orders(tmp_path: Path) -> None:
    strategy, cache = _synthetic_setup(tmp_path)
    args = _run_args(tmp_path, strategy, cache, "--env", "paper", "--dry-run", "--sim")
    result = runner.invoke(app, [*args, "--as-of", "2021-12-31"])
    assert result.exit_code == 0, result.output
    assert (
        "Plan: decided at the close of 2021-12-31, trades at the open of 2022-01-03"
        in result.output
    )
    assert "Orders: " in result.output
    assert "paper-20220103-" in result.output
    assert "note: the kill switch is engaged or has never been set" in result.output
    assert "Dry run: nothing saved, nothing sent." in result.output
    assert not (tmp_path / "state").exists()


def test_a_dry_run_on_stale_data_halts(tmp_path: Path) -> None:
    strategy, cache = _synthetic_setup(tmp_path)  # bars end 2021-12-31
    result = runner.invoke(
        app, _run_args(tmp_path, strategy, cache, "--env", "paper", "--dry-run", "--sim")
    )
    assert result.exit_code == 1
    assert "HALTED: price data is stale" in result.output


@pytest.mark.parametrize(
    ("extra", "message"),
    [
        (["--env", "paper"], "a real run is one step"),
        (["--env", "paper", "--step", "plan", "--sim"], "--sim only with --dry-run"),
        (["--env", "paper", "--step", "submit", "--dry-run", "--sim"], "needs the plan step"),
        (
            ["--env", "paper", "--step", "plan", "--initial-deployment"],
            "belongs to the submit step",
        ),
        (["--env", "backtest", "--dry-run", "--sim"], "--env must be paper or live"),
        (
            ["--env", "paper", "--dry-run", "--sim", "--as-of", "2021-12-25"],
            "not a trading session",
        ),
        (["--env", "paper", "--step", "plan"], f"{KEY_ENV} and {SECRET_ENV} not set"),
        (["--env", "paper", "--dry-run", "--sim", "--confirm-live"], "only for --env live"),
        (["--env", "live", "--dry-run", "--sim"], "live trading needs all three gates"),
    ],
)
def test_run_refuses(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, extra: list[str], message: str
) -> None:
    strategy, cache = _synthetic_setup(tmp_path)
    result = runner.invoke(app, _run_args(tmp_path, strategy, cache, *extra))
    assert result.exit_code == 1
    assert message in result.output
    assert not (tmp_path / "state").exists()


def test_positions_show_and_accept(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import arjuna.cli as cli
    from arjuna.execution.sim import SimBroker

    state = ["--state-dir", str(tmp_path / "state")]
    empty = runner.invoke(app, ["positions", "show", "--env", "paper", *state])
    assert "No record yet" in empty.output

    strategy, _cache = _synthetic_setup(tmp_path)
    accept = [
        "positions", "accept", "--env", "paper", "--config", str(strategy),
        "--env-dir", str(strategy.parents[1] / "environments"), *state,
    ]  # fmt: skip
    no_reason = runner.invoke(app, accept)
    assert no_reason.exit_code == 2  # --reason is required
    no_keys = runner.invoke(app, [*accept, "--reason", "checked"])
    assert no_keys.exit_code == 1
    assert f"{KEY_ENV} and {SECRET_ENV} not set" in no_keys.output

    def broker(env_cfg: object, kill_switch: object) -> SimBroker:
        return SimBroker(kill_switch, cash=1_000.0, positions={"SPY": 2.5}, prices={"SPY": 500.0})  # type: ignore[arg-type]

    monkeypatch.setattr(cli, "_broker", broker)
    accepted = runner.invoke(app, [*accept, "--reason", "moved in by hand"])
    assert accepted.exit_code == 0, accepted.output
    assert "Accepted: accepted from the broker: moved in by hand" in accepted.output
    shown = runner.invoke(app, ["positions", "show", "--env", "paper", *state])
    assert "SPY" in shown.output
    assert "2.500000 shares" in shown.output


def test_the_paper_broker_is_alpaca_and_the_live_one_waits_for_phase_8(
    monkeypatch: pytest.MonkeyPatch, configs_dir: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    import arjuna.cli as cli
    from arjuna.config.loader import load_environment
    from arjuna.execution.alpaca import AlpacaBroker

    monkeypatch.setenv(KEY_ENV, "test-key-not-real")
    monkeypatch.setenv(SECRET_ENV, "test-secret-not-real")
    switch = KillSwitch(InMemoryKillSwitchStore())
    paper = cli._broker(load_environment(configs_dir / "environments" / "paper.yaml"), switch)
    assert isinstance(paper, AlpacaBroker)  # made without any request
    paper.close()
    with pytest.raises(typer.Exit):
        cli._broker(load_environment(configs_dir / "environments" / "live.yaml"), switch)
    assert "comes in Phase 8" in capsys.readouterr().err


def test_shortfall_measures_saved_fills_against_the_cached_open(tmp_path: Path) -> None:
    import datetime as dt

    from arjuna.data.cache import BarCache
    from arjuna.execution.broker import Fill, Side
    from arjuna.storage.local import LocalRunStore
    from tests.unit.bars_helpers import CAL

    strategy, cache = _synthetic_setup(tmp_path)  # bars end 2021-12-31
    args = [
        "shortfall", "--env", "paper", "--config", str(strategy),
        "--state-dir", str(tmp_path / "state"), "--cache-dir", str(cache),
    ]  # fmt: skip
    empty = runner.invoke(app, args)
    assert empty.exit_code == 0, empty.output
    assert "No fills recorded for paper yet" in empty.output

    day, later = dt.date(2021, 12, 31), dt.date(2022, 1, 3)
    spy_open = float(BarCache(cache, "tiingo", CAL).load("SPY")["open"].iloc[-1])
    at = dt.datetime(2021, 12, 31, 14, 31, tzinfo=dt.UTC)
    store = LocalRunStore(tmp_path / "state" / "paper")
    store.save_fills(day, [Fill("paper-20211231-SPY", "SPY", Side.BUY, 10.0, spy_open * 1.001, at)])
    store.save_fills(later, [Fill("paper-20220103-GLD", "GLD", Side.SELL, 5.0, 170.0, at)])
    result = runner.invoke(app, args)
    assert result.exit_code == 0, result.output
    assert "1 fill on 1 trade day (2021-12-31 to 2021-12-31)" in result.output
    assert "10.0 bp" in result.output  # bought 0.1% above the open
    assert "Waiting for the opening price" in result.output
    assert "2022-01-03 GLD" in result.output

    # A cache file that won't load is an error, not a fill waiting for its price.
    BarCache(cache, "tiingo", CAL).path("SPY").write_bytes(b"not parquet")
    broken = runner.invoke(app, args)
    assert broken.exit_code == 1
    assert "unreadable cache file" in broken.output
