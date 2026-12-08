"""Arjuna command-line interface.

Research: ``validate``, ``version``, ``data update|status``, ``backtest``, ``sweep`` and
``walkforward``. Paper/live: ``run``, ``kill-switch status|engage|disengage``,
``positions show|accept`` (ADR 0017) and ``shortfall`` (ADR 0019). ``status`` arrives in a
later phase (docs/PLAN.md).
"""

from __future__ import annotations

import datetime as dt
import os
from collections.abc import Callable, Iterable
from enum import StrEnum
from pathlib import Path
from typing import Annotated

import pandas as pd
import structlog
import typer
from pydantic import ValidationError

from arjuna import __version__
from arjuna.backtest.engine import BacktestResult
from arjuna.backtest.report import build_report, render
from arjuna.config import ConfigError, StrategyConfig, config_hash, load_strategy
from arjuna.config.loader import load_environment
from arjuna.config.schema import BrokerKind, EnvironmentConfig, EnvName
from arjuna.data.cache import BarCache
from arjuna.data.calendar import TradingCalendar
from arjuna.data.panel import PricePanel, build_panel
from arjuna.data.provider import DataError
from arjuna.data.tiingo import TiingoProvider
from arjuna.execution.alpaca import AlpacaBroker
from arjuna.execution.broker import Broker, BrokerError
from arjuna.execution.sim import SimBroker
from arjuna.live.gates import LiveGateError, check_gates
from arjuna.live.runner import (
    PlanResult,
    RunHaltedError,
    Runner,
    SubmitResult,
    latest_closed_session,
)
from arjuna.live.shortfall import assumed_cost_bps, render_shortfall
from arjuna.live.shortfall import shortfall as measure_shortfall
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
from arjuna.risk.kill_switch import DEFAULT_KILL_SWITCH_PATH, FileKillSwitchStore, KillSwitch
from arjuna.storage.base import InMemoryRunStore, RunStore
from arjuna.storage.local import DEFAULT_STATE_DIR, LocalRunStore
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


# ------------------------------------------------------------------ paper / live (ADR 0017)

kill_app = typer.Typer(no_args_is_help=True, help="Stop or allow every order (fails closed).")
positions_app = typer.Typer(no_args_is_help=True, help="The runner's record of expected positions.")
app.add_typer(kill_app, name="kill-switch")
app.add_typer(positions_app, name="positions")

DEFAULT_STRATEGY = Path("configs/strategies/trend_multi_asset.yaml")
DEFAULT_ENV_DIR = Path("configs/environments")


class Step(StrEnum):
    PLAN = "plan"
    SUBMIT = "submit"
    BOTH = "both"


EnvOpt = Annotated[EnvName, typer.Option("--env", help="paper or live.")]
StrategyOpt = Annotated[
    Path, typer.Option("--config", help="Strategy config YAML.", exists=True, dir_okay=False)
]
EnvDirOpt = Annotated[Path, typer.Option(help="Directory of environment configs (<env>.yaml).")]
StateDirOpt = Annotated[
    Path, typer.Option(help="The runner's records; one sub-directory per environment.")
]
KillSwitchOpt = Annotated[Path, typer.Option("--kill-switch", help="Kill switch state file.")]
ConfirmLiveOpt = Annotated[
    bool,
    typer.Option(
        "--confirm-live", help="One of the three gates for --env live (CLAUDE.md rule 1)."
    ),
]


def _fail(message: str) -> typer.Exit:
    """Print to stderr; the caller raises the returned Exit (exit code 1)."""
    typer.echo(message, err=True)
    return typer.Exit(code=1)


def _load_env_or_exit(env: EnvName, env_dir: Path) -> EnvironmentConfig:
    if env is EnvName.BACKTEST:
        raise _fail("ERROR: --env must be paper or live (backtests use `arjuna backtest`)")
    path = env_dir / f"{env.value}.yaml"
    try:
        cfg = load_environment(path)
    except (ConfigError, ValidationError) as exc:
        raise _fail(f"INVALID: {path}\n{exc}") from exc
    if cfg.env is not env:
        raise _fail(f"ERROR: {path} is for env {cfg.env.value!r}, not {env.value!r}")
    return cfg


def _gates_or_exit(env_cfg: EnvironmentConfig, confirm_live: bool) -> None:
    try:
        check_gates(env_cfg, confirm_live=confirm_live, environ=os.environ)
    except LiveGateError as exc:
        raise _fail(f"REFUSED: {exc}") from exc


def _broker(env_cfg: EnvironmentConfig, kill_switch: KillSwitch) -> Broker:
    """The environment's real broker. Only Alpaca paper for now: live comes in Phase 8."""
    if env_cfg.broker is BrokerKind.SIM:
        raise _fail("ERROR: a sim broker keeps no account between runs; use --sim with --dry-run")
    if env_cfg.broker is BrokerKind.ALPACA_PAPER:
        try:
            return AlpacaBroker.paper_from_env(kill_switch)
        except BrokerError as exc:
            raise _fail(f"ERROR: {exc}") from exc
    raise _fail(
        f"ERROR: the {env_cfg.broker.value} broker comes in Phase 8, after the paper period and "
        "Avi's approval"
    )


def _history_loader(
    cfg: StrategyConfig, cache_dir: Path, source: str, calendar: TradingCalendar
) -> Callable[[dt.date], PricePanel]:
    """All cached history up to the decision session, or to the oldest latest bar if the
    data stops earlier (the runner then halts: stale data)."""
    cache = BarCache(cache_dir, source, calendar)

    def load(decision: dt.date) -> PricePanel:
        bars = {s: cache.load(s) for s in cfg.universe.symbols}
        empty = sorted(s for s, b in bars.items() if b.empty)
        if empty:
            raise DataError(f"no cached bars for {empty}; run `arjuna data update`")
        first = min(b.index[0] for b in bars.values()).date()
        last = min(decision, min(b.index[-1] for b in bars.values()).date())
        return build_panel(bars, calendar, first, last)

    return load


def _sim_broker(cfg: StrategyConfig, kill_switch: KillSwitch, history: PricePanel) -> SimBroker:
    """An all-cash account of ``backtest.initial_capital``, priced at the latest close."""
    closes = history.close.iloc[-1].dropna()
    return SimBroker(
        kill_switch,
        cash=round(cfg.backtest.initial_capital, 2),
        prices={str(s): float(p) for s, p in closes.items()},
    )


def _render_plan(result: PlanResult) -> str:
    plan, account = result.record, result.account
    weights = account.weights()
    lines = [
        f"Plan: decided at the close of {plan.decision_date}, "
        f"trades at the open of {plan.trade_date}",
        f"NAV {account.nav:,.2f}, config {plan.config_hash[:12]}",
        "",
        f"{'symbol':<7}{'held':>8}{'target':>8}  trade",
    ]
    for symbol in sorted(set(plan.targets) | set(weights)):
        held, target = weights.get(symbol, 0.0), plan.targets.get(symbol, 0.0)
        mark = "yes" if symbol in plan.trade else "-"
        lines.append(f"{symbol:<7}{held:>8.4f}{target:>8.4f}  {mark}")
    return "\n".join(lines)


def _render_orders(result: SubmitResult) -> str:
    plan = result.plan
    prices = {p.symbol: p.price for p in result.account.positions}
    scaled = (
        f", every trade scaled by {plan.turnover_scale:.4f} (turnover cap)"
        if plan.turnover_scale < 1.0
        else ""
    )
    lines = [f"Orders: {len(plan.orders)}, sized from NAV {plan.nav:,.2f}{scaled}"]
    for order in plan.orders:
        if order.qty is not None:
            size = f"{order.qty:.6f} shares (~{order.value_at(prices[order.symbol]):,.2f})"
        else:
            size = f"{order.notional:,.2f}"
        lines.append(
            f"  {order.side.value:<4} {order.symbol:<6} {size:>28}  {order.client_order_id}"
        )
    lines.append(f"Turnover {plan.turnover:.4f} of NAV")
    if plan.dropped:
        lines.append(f"Below the minimum order, not placed: {', '.join(plan.dropped)}")
    return "\n".join(lines)


def _echo_notes(notes: Iterable[str]) -> None:
    for note in dict.fromkeys(notes):  # unique, in order
        typer.echo(f"note: {note}")


def _utc_now() -> dt.datetime:
    return dt.datetime.now(dt.UTC)


@app.command()
def run(
    env: EnvOpt,
    step: Annotated[
        Step,
        typer.Option(help="plan (after the close), submit (after the open), or both (dry runs)."),
    ] = Step.BOTH,
    dry_run: Annotated[
        bool, typer.Option("--dry-run", help="Do every step and print it; save and send nothing.")
    ] = False,
    sim: Annotated[
        bool,
        typer.Option(
            "--sim",
            help="Dry runs only: a simulated all-cash account of backtest.initial_capital, "
            "priced at the decision close, instead of the broker.",
        ),
    ] = False,
    as_of: Annotated[
        dt.datetime | None,
        typer.Option(formats=["%Y-%m-%d"], help="Dry runs only: decide at this session's close."),
    ] = None,
    initial_deployment: Annotated[
        bool,
        typer.Option(
            "--initial-deployment",
            help="Submit only: the one-off build from an all-cash account (ADR 0002).",
        ),
    ] = False,
    confirm_live: ConfirmLiveOpt = False,
    config: StrategyOpt = DEFAULT_STRATEGY,
    env_dir: EnvDirOpt = DEFAULT_ENV_DIR,
    state_dir: StateDirOpt = DEFAULT_STATE_DIR,
    kill_switch_path: KillSwitchOpt = DEFAULT_KILL_SWITCH_PATH,
    cache_dir: CacheDirOpt = DEFAULT_CACHE_DIR,
    source: SourceOpt = "tiingo",
) -> None:
    """Run the paper/live rebalance: plan after the close, submit after the open (ADR 0003).

    A real run is one step. A dry run does both by default and prints the plan and the
    orders; it saves nothing and sends nothing. Any halt (kill switch, a reconciliation
    mismatch, stale data, a breached limit) alerts and exits 1.
    """
    run_id = configure_logging()
    if not dry_run:
        dry_only = [f for f, on in (("--sim", sim), ("--as-of", as_of is not None)) if on]
        if dry_only:
            raise _fail(f"ERROR: {', '.join(dry_only)} only with --dry-run")
        if step is Step.BOTH:
            raise _fail(
                "ERROR: a real run is one step: --step plan (after the close) or "
                "--step submit (after the open)"
            )
    if sim and step is Step.SUBMIT:
        raise _fail("ERROR: --sim keeps no saved plan, so it needs the plan step too (--step both)")
    if initial_deployment and step is Step.PLAN:
        raise _fail("ERROR: --initial-deployment belongs to the submit step")
    cfg = _load_or_exit(config)
    env_cfg = _load_env_or_exit(env, env_dir)
    _gates_or_exit(env_cfg, confirm_live)

    calendar = TradingCalendar()
    kill_switch = KillSwitch(FileKillSwitchStore(kill_switch_path))
    load_history = _history_loader(cfg, cache_dir, source, calendar)
    clock: Callable[[], dt.datetime] = _utc_now
    if as_of is not None:
        session = as_of.date()
        if not calendar.is_session(session):
            raise _fail(f"ERROR: --as-of {session} is not a trading session")
        after_close = calendar.session_close(session).to_pydatetime() + dt.timedelta(minutes=1)
        clock = lambda: after_close  # noqa: E731
    store: RunStore
    broker: Broker
    if sim:
        try:
            history = load_history(latest_closed_session(calendar, clock()))
        except DataError as exc:
            raise _fail(f"ERROR: {exc}") from exc
        broker = _sim_broker(cfg, kill_switch, history)
        store = InMemoryRunStore()
    else:
        broker = _broker(env_cfg, kill_switch)
        store = LocalRunStore(state_dir / env.value)
    live_runner = Runner(
        cfg, env_cfg, broker, kill_switch, store, calendar, load_history, clock=clock, run_id=run_id
    )

    try:
        notes: list[str] = []
        planned: PlanResult | None = None
        if step in (Step.PLAN, Step.BOTH):
            planned = live_runner.plan(dry_run=dry_run)
            if planned is None:
                typer.echo("Not a rebalance day: nothing to plan.")
                return
            notes += planned.notes
            typer.echo(_render_plan(planned) + "\n")
        if step in (Step.SUBMIT, Step.BOTH):
            submitted = live_runner.submit(
                dry_run=dry_run,
                initial_deployment=initial_deployment,
                plan=planned.record if planned is not None else None,
            )
            if submitted is None:
                typer.echo("No plan for today: nothing to submit.")
                return
            notes += submitted.notes
            typer.echo(_render_orders(submitted))
            if not dry_run:
                sent, already = len(submitted.sent), len(submitted.already_sent)
                typer.echo(f"Sent {sent}; already sent by an earlier attempt {already}")
    except RunHaltedError as exc:
        raise _fail(f"HALTED: {exc.subject}\n{exc.detail}") from exc
    finally:
        broker.close()
    _echo_notes(notes)
    if sim:
        typer.echo(
            "note: simulated all-cash account priced at the decision close; a real submit sizes "
            "from the broker account after the open"
        )
    if dry_run:
        typer.echo("Dry run: nothing saved, nothing sent.")


@kill_app.command("status")
def kill_switch_status(kill_switch_path: KillSwitchOpt = DEFAULT_KILL_SWITCH_PATH) -> None:
    """Show the kill switch. Unset or unreadable counts as engaged (fail closed)."""
    try:
        state = FileKillSwitchStore(kill_switch_path).read()
    except Exception as exc:  # unreadable: counts as engaged, like KillSwitch.is_engaged
        typer.echo(f"ENGAGED (the file can't be read, so it counts as engaged): {exc}")
        return
    if state is None:
        typer.echo("ENGAGED (never set: counts as engaged until disengaged with a reason)")
        return
    word = "ENGAGED" if state.engaged is not False else "disengaged"
    typer.echo(f"{word} since {state.changed_at.isoformat()}: {state.reason}")


@kill_app.command("engage")
def kill_switch_engage(
    reason: Annotated[str, typer.Option(help="Why (optional: stopping always works).")] = "",
    kill_switch_path: KillSwitchOpt = DEFAULT_KILL_SWITCH_PATH,
) -> None:
    """Stop every order, in every environment, until disengaged."""
    configure_logging()
    KillSwitch(FileKillSwitchStore(kill_switch_path)).engage(reason)
    typer.echo("ENGAGED: no order will be sent")


@kill_app.command("disengage")
def kill_switch_disengage(
    reason: Annotated[str, typer.Option(help="Why it is safe to send orders again.")],
    kill_switch_path: KillSwitchOpt = DEFAULT_KILL_SWITCH_PATH,
) -> None:
    """Allow orders again. Needs a reason: this is the step that lets money move."""
    configure_logging()
    try:
        KillSwitch(FileKillSwitchStore(kill_switch_path)).disengage(reason)
    except ValueError as exc:
        raise _fail(f"ERROR: {exc}") from exc
    typer.echo("disengaged: orders are allowed")


@app.command("shortfall")
def shortfall_report(
    env: EnvOpt,
    config: StrategyOpt = DEFAULT_STRATEGY,
    state_dir: StateDirOpt = DEFAULT_STATE_DIR,
    cache_dir: CacheDirOpt = DEFAULT_CACHE_DIR,
    source: SourceOpt = "tiingo",
) -> None:
    """Compare paper fills with the opening prices the backtest assumes (ADR 0019).

    Reads only the runner's saved fills and the price cache: no broker, no keys. A batch's
    fills are saved when a later run settles it (the next rebalance's plan step), and each is
    measured once its trade day's bar is cached (`arjuna data update`).
    """
    if env is EnvName.BACKTEST:
        raise _fail("ERROR: --env must be paper or live")
    cfg = _load_or_exit(config)
    try:
        fills = LocalRunStore(state_dir / env.value).load_fills()
    except Exception as exc:
        raise _fail(f"ERROR: {exc}") from exc
    cache = BarCache(cache_dir, source, TradingCalendar())
    bars: dict[str, pd.DataFrame | None] = {}

    def open_price(symbol: str, day: dt.date) -> float | None:
        if symbol not in bars:
            # No file yet: the fill waits. A file that won't load is an error, not a wait.
            bars[symbol] = cache.load(symbol) if cache.path(symbol).exists() else None
        frame = bars[symbol]
        stamp = pd.Timestamp(day)
        if frame is None or stamp not in frame.index:
            return None
        opens: pd.Series = frame["open"]
        return float(opens[stamp])

    try:
        report = measure_shortfall(fills, open_price, assumed_cost_bps(cfg))
    except (DataError, ValueError) as exc:
        raise _fail(f"ERROR: {exc}") from exc
    typer.echo(render_shortfall(report, env.value))


@positions_app.command("show")
def positions_show(env: EnvOpt, state_dir: StateDirOpt = DEFAULT_STATE_DIR) -> None:
    """Print the expected positions the runner reconciles the broker against."""
    if env is EnvName.BACKTEST:
        raise _fail("ERROR: --env must be paper or live")
    try:
        record = LocalRunStore(state_dir / env.value).load_expected()
    except Exception as exc:
        raise _fail(f"ERROR: {exc}") from exc
    if record is None:
        typer.echo("No record yet: the first run starts from an empty account.")
        return
    typer.echo(f"Updated {record.updated_at.isoformat()}: {record.note}")
    for symbol, qty in sorted(record.positions.items()):
        typer.echo(f"  {symbol:<6} {qty:>16.6f} shares")
    if not record.positions:
        typer.echo("  (no positions)")
    applied = ", ".join(map(str, record.applied[-5:])) or "none"
    typer.echo(f"Order batches applied (latest): {applied}")


@positions_app.command("accept")
def positions_accept(
    env: EnvOpt,
    reason: Annotated[str, typer.Option(help="Why the broker's positions are right.")],
    confirm_live: ConfirmLiveOpt = False,
    config: StrategyOpt = DEFAULT_STRATEGY,
    env_dir: EnvDirOpt = DEFAULT_ENV_DIR,
    state_dir: StateDirOpt = DEFAULT_STATE_DIR,
    kill_switch_path: KillSwitchOpt = DEFAULT_KILL_SWITCH_PATH,
    cache_dir: CacheDirOpt = DEFAULT_CACHE_DIR,
    source: SourceOpt = "tiingo",
) -> None:
    """Make the broker's positions the expected ones, after a person has checked them.

    For a first run on an account that already holds shares, or after investigating a
    reconciliation halt. Logged and alerted; the runner never does this by itself.
    """
    run_id = configure_logging()
    cfg = _load_or_exit(config)
    env_cfg = _load_env_or_exit(env, env_dir)
    _gates_or_exit(env_cfg, confirm_live)
    calendar = TradingCalendar()
    kill_switch = KillSwitch(FileKillSwitchStore(kill_switch_path))
    broker = _broker(env_cfg, kill_switch)
    live_runner = Runner(
        cfg,
        env_cfg,
        broker,
        kill_switch,
        LocalRunStore(state_dir / env.value),
        calendar,
        _history_loader(cfg, cache_dir, source, calendar),
        run_id=run_id,
    )
    try:
        record = live_runner.accept_positions(reason)
    except (ValueError, RunHaltedError) as exc:
        raise _fail(f"ERROR: {exc}") from exc
    finally:
        broker.close()
    typer.echo(f"Accepted: {record.note}")
    for symbol, qty in sorted(record.positions.items()):
        typer.echo(f"  {symbol:<6} {qty:>16.6f} shares")


if __name__ == "__main__":
    app()
