"""Arjuna command-line interface.

So far: ``validate``, ``version``, ``data update|status``, ``backtest``, ``sweep`` and
``walkforward``. ``run`` and ``status`` arrive in later phases (see docs/PLAN.md).
"""

from __future__ import annotations

import datetime as dt
from pathlib import Path
from typing import Annotated

import structlog
import typer
from pydantic import ValidationError

from arjuna import __version__
from arjuna.backtest.engine import BacktestResult
from arjuna.backtest.report import build_report, render
from arjuna.config import ConfigError, StrategyConfig, config_hash, load_strategy
from arjuna.data.cache import BarCache
from arjuna.data.calendar import TradingCalendar
from arjuna.data.panel import PricePanel, build_panel
from arjuna.data.provider import DataError
from arjuna.data.tiingo import TiingoProvider
from arjuna.logs import configure_logging
from arjuna.research.deflated_sharpe import deflated_sharpe, render_dsr
from arjuna.research.sweep import SweepPoint, parse_param, render_sweep, run_sweep
from arjuna.research.trial_ledger import (
    DEFAULT_LEDGER,
    distinct_configs,
    read_trials,
    record_run,
)
from arjuna.research.walk_forward import render_walk_forward, walk_forward
from arjuna.strategies.registry import get_strategy

app = typer.Typer(no_args_is_help=True, add_completion=False, help="Arjuna trading system.")
data_app = typer.Typer(no_args_is_help=True, help="Download and inspect cached market data.")
app.add_typer(data_app, name="data")

DEFAULT_CACHE_DIR = Path("data/cache")
DEFAULT_HISTORY_START = dt.datetime(2000, 1, 1)

ConfigArg = Annotated[
    Path, typer.Argument(help="Strategy config YAML.", exists=True, dir_okay=False)
]
CacheDirOpt = Annotated[Path, typer.Option(help="Root directory of the Parquet cache.")]


def _load_or_exit(path: Path) -> StrategyConfig:
    try:
        return load_strategy(path)
    except (ConfigError, ValidationError) as exc:
        typer.echo(f"INVALID: {path}\n{exc}", err=True)
        raise typer.Exit(code=1) from exc


@app.callback()
def main() -> None:
    """Arjuna: multi-asset trend following with volatility targeting."""


@app.command()
def version() -> None:
    """Print the installed Arjuna version."""
    typer.echo(__version__)


@app.command()
def validate(
    path: Annotated[
        Path, typer.Argument(help="Strategy config YAML.", exists=True, dir_okay=False)
    ],
) -> None:
    """Load and validate a strategy config, then print its config hash."""
    cfg = _load_or_exit(path)
    typer.echo(f"OK       {cfg.name} ({cfg.strategy})")
    typer.echo(f"universe {cfg.universe.name}: {', '.join(cfg.universe.symbols)}")
    typer.echo(f"hash     {config_hash(cfg)}")


@data_app.command("update")
def data_update(
    config: ConfigArg,
    start: Annotated[
        dt.datetime, typer.Option(formats=["%Y-%m-%d"], help="First date for a fresh download.")
    ] = DEFAULT_HISTORY_START,
    cache_dir: CacheDirOpt = DEFAULT_CACHE_DIR,
    refresh: Annotated[bool, typer.Option(help="Re-download everything from --start.")] = False,
) -> None:
    """Download Tiingo daily bars for the config's universe into the Parquet cache.

    Fetches up to the last *completed* session before today, so a partial intraday bar is
    never cached. Needs TIINGO_API_KEY (run with `uv run --env-file .env ...`).
    """
    configure_logging()
    cfg = _load_or_exit(config)
    calendar = TradingCalendar()
    try:
        provider = TiingoProvider.from_env()
    except DataError as exc:
        typer.echo(f"ERROR: {exc}", err=True)
        raise typer.Exit(code=1) from exc
    cache = BarCache(cache_dir, provider.name, calendar)
    end = calendar.previous_session(dt.date.today())

    failed: list[str] = []
    with provider:
        for symbol in cfg.universe.symbols:
            try:
                res = cache.update(provider, symbol, start.date(), end, refresh=refresh)
            except DataError as exc:
                typer.echo(f"{symbol:<6} FAILED  {exc}", err=True)
                failed.append(symbol)
                continue
            revised = f"  ({res.rows_revised} revised)" if res.rows_revised else ""
            typer.echo(f"{symbol:<6} +{res.rows_added:<5} {res.first} .. {res.last}{revised}")
    if failed:
        typer.echo(f"{len(failed)} symbol(s) failed: {', '.join(failed)}", err=True)
        raise typer.Exit(code=1)


@data_app.command("status")
def data_status(
    config: ConfigArg,
    cache_dir: CacheDirOpt = DEFAULT_CACHE_DIR,
    source: Annotated[str, typer.Option(help="Cache source sub-directory.")] = "tiingo",
) -> None:
    """Show cached history per symbol. Exits 1 if any symbol has no cached data."""
    cfg = _load_or_exit(config)
    cache = BarCache(cache_dir, source, TradingCalendar())
    typer.echo(f"{'symbol':<7}{'rows':>6}  {'first':<11} {'last':<11} gaps")
    empty: list[str] = []
    for symbol in cfg.universe.symbols:
        try:
            st = cache.status(symbol)
        except DataError as exc:
            typer.echo(f"{symbol:<7} CORRUPT  {exc}", err=True)
            empty.append(symbol)
            continue
        if st.rows == 0:
            empty.append(symbol)
        gaps = len(st.missing_sessions)
        gap_note = f"{gaps} (first {st.missing_sessions[0]})" if gaps else "0"
        typer.echo(f"{symbol:<7}{st.rows:>6}  {st.first!s:<11} {st.last!s:<11} {gap_note}")
    if empty:
        typer.echo(f"no usable data for: {', '.join(empty)}", err=True)
        raise typer.Exit(code=1)


SourceOpt = Annotated[str, typer.Option(help="Cache source sub-directory.")]
LedgerOpt = Annotated[Path, typer.Option(help="Trial ledger (JSON lines).")]


def _load_panel(
    cfg: StrategyConfig, cache_dir: Path, source: str, calendar: TradingCalendar
) -> PricePanel:
    """All cached history (for indicator warm-up) up to ``backtest.end`` or the latest bar.

    Raises DataError if a symbol has no bars or any symbol has a gap (ADR 0005)."""
    cache = BarCache(cache_dir, source, calendar)
    bars = {s: cache.load(s) for s in cfg.universe.symbols}
    empty = [s for s, b in bars.items() if b.empty]
    if empty:
        raise DataError(f"no cached bars for {empty}; run `arjuna data update`")
    first = min(b.index[0] for b in bars.values()).date()
    latest = max(b.index[-1] for b in bars.values()).date()
    last = min(cfg.backtest.end, latest) if cfg.backtest.end else latest
    return build_panel(bars, calendar, first, last)


def _ledger_note(ledger: Path, run_id: str) -> str:
    return (
        f"\nRecorded in {ledger} (run {run_id}); distinct configs tried so far: "
        f"{distinct_configs(ledger)}"
    )


@app.command()
def backtest(
    config: ConfigArg,
    cache_dir: CacheDirOpt = DEFAULT_CACHE_DIR,
    source: SourceOpt = "tiingo",
    ledger: LedgerOpt = DEFAULT_LEDGER,
) -> None:
    """Backtest a strategy on cached data, print the report, and record it in the trial ledger.

    Uses all cached history (for indicator warm-up) up to ``backtest.end`` or the latest bar.
    A gap in any symbol's data stops the run (ADR 0005).
    """
    run_id = configure_logging()
    log = structlog.get_logger("arjuna.backtest")
    cfg = _load_or_exit(config)
    calendar = TradingCalendar()
    try:
        get_strategy(cfg.strategy)  # fail fast on an unknown name
        panel = _load_panel(cfg, cache_dir, source, calendar)
        report = build_report(cfg, panel, calendar)
    except (DataError, ValueError, KeyError) as exc:
        typer.echo(f"ERROR: {exc}", err=True)
        raise typer.Exit(code=1) from exc

    trial = record_run(
        ledger,
        kind="backtest",
        run_id=run_id,
        config_name=cfg.name,
        config_hash=report.config_hash,
        returns=report.net.returns,
    )
    try:
        dsr = deflated_sharpe(report.net.returns, read_trials(ledger))
        dsr_text = render_dsr(dsr)
        dsr_value: float | None = round(dsr.dsr, 4)
    except ValueError as exc:  # e.g. a strategy that never left cash has no Sharpe
        dsr_text = f"Deflated Sharpe ratio: n/a ({exc})"
        dsr_value = None
    log.info(
        "backtest_done",
        config_hash=report.config_hash,
        sharpe=round(trial.sharpe, 3),
        dsr=dsr_value,
    )
    typer.echo(render(report))
    typer.echo("\n" + dsr_text)
    typer.echo(_ledger_note(ledger, run_id))


@app.command()
def sweep(
    config: ConfigArg,
    param: Annotated[
        list[str],
        typer.Option(
            "--param",
            help="PATH=YAML_LIST, e.g. 'sizing.target_vol=[0.08, 0.10, 0.12]'. "
            "Give one (a row) or two (a heatmap).",
        ),
    ],
    cache_dir: CacheDirOpt = DEFAULT_CACHE_DIR,
    source: SourceOpt = "tiingo",
    ledger: LedgerOpt = DEFAULT_LEDGER,
) -> None:
    """Backtest every combination of the given parameter values and print a Sharpe heatmap.

    Every grid point is recorded in the trial ledger. Look for a plateau, not a peak.
    """
    run_id = configure_logging()
    log = structlog.get_logger("arjuna.sweep")
    cfg = _load_or_exit(config)
    calendar = TradingCalendar()

    def record(point: SweepPoint, result: BacktestResult) -> None:
        record_run(
            ledger,
            kind="sweep",
            run_id=run_id,
            config_name=cfg.name,
            config_hash=point.config_hash,
            returns=result.returns,
        )
        log.info("sweep_point", values=[str(v) for v in point.values], sharpe=point.summary.sharpe)

    try:
        params = [parse_param(p) for p in param]
        get_strategy(cfg.strategy)
        panel = _load_panel(cfg, cache_dir, source, calendar)
        result = run_sweep(cfg, params, panel, calendar, on_point=record)
    except ValidationError as exc:
        typer.echo(f"ERROR: a sweep value is not a valid config:\n{exc}", err=True)
        raise typer.Exit(code=1) from exc
    except (DataError, ValueError, KeyError) as exc:
        typer.echo(f"ERROR: {exc}", err=True)
        raise typer.Exit(code=1) from exc

    typer.echo(render_sweep(result))
    typer.echo(_ledger_note(ledger, run_id))


@app.command()
def walkforward(
    config: ConfigArg,
    param: Annotated[
        list[str],
        typer.Option("--param", help="PATH=YAML_LIST, as for `arjuna sweep` (one or two)."),
    ],
    window: Annotated[
        str, typer.Option(help="anchored: train on all earlier years; rolling: the last N.")
    ] = "anchored",
    train_years: Annotated[
        int, typer.Option(help="Years before the first test year (and the rolling length).")
    ] = 5,
    cache_dir: CacheDirOpt = DEFAULT_CACHE_DIR,
    source: SourceOpt = "tiingo",
    ledger: LedgerOpt = DEFAULT_LEDGER,
) -> None:
    """Choose the best grid config on past years, test it on the next year, roll forward.

    Every grid backtest is recorded in the trial ledger (kind "sweep"), and the stitched
    out-of-sample result once more (kind "walkforward").
    """
    run_id = configure_logging()
    log = structlog.get_logger("arjuna.walkforward")
    cfg = _load_or_exit(config)
    calendar = TradingCalendar()

    def record(point: SweepPoint, result: BacktestResult) -> None:
        record_run(
            ledger,
            kind="sweep",
            run_id=run_id,
            config_name=cfg.name,
            config_hash=point.config_hash,
            returns=result.returns,
        )

    def record_base(result: BacktestResult) -> None:
        record_run(
            ledger,
            kind="backtest",
            run_id=run_id,
            config_name=cfg.name,
            config_hash=config_hash(cfg),
            returns=result.returns,
        )

    try:
        if window not in ("anchored", "rolling"):
            raise ValueError(f"--window must be anchored or rolling, got {window!r}")
        params = [parse_param(p) for p in param]
        get_strategy(cfg.strategy)
        panel = _load_panel(cfg, cache_dir, source, calendar)
        result = walk_forward(
            cfg,
            params,
            panel,
            calendar,
            window="anchored" if window == "anchored" else "rolling",
            train_years=train_years,
            on_point=record,
            on_base=record_base,
        )
    except ValidationError as exc:
        typer.echo(f"ERROR: a grid value is not a valid config:\n{exc}", err=True)
        raise typer.Exit(code=1) from exc
    except (DataError, ValueError, KeyError) as exc:
        typer.echo(f"ERROR: {exc}", err=True)
        raise typer.Exit(code=1) from exc

    trial = record_run(
        ledger,
        kind="walkforward",
        run_id=run_id,
        config_name=cfg.name,
        config_hash=result.walk_forward_hash,
        returns=result.oos_returns,
    )
    log.info("walkforward_done", oos_sharpe=round(trial.sharpe, 3), ratio=result.oos_is_ratio)
    typer.echo(render_walk_forward(result))
    typer.echo(_ledger_note(ledger, run_id))


if __name__ == "__main__":
    app()
