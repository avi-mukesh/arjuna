"""The backtest report: strategy net and gross of costs, against the benchmarks (PLAN.md section 2).

Plain text for the terminal. The numbers live in ``BacktestReport`` so the frontend can show the
same thing later.
"""

from __future__ import annotations

import datetime as dt
import math
from collections.abc import Callable
from dataclasses import dataclass

import pandas as pd

from arjuna.backtest import metrics
from arjuna.backtest.benchmarks import standard_benchmarks
from arjuna.backtest.engine import BacktestResult, run_backtest
from arjuna.config.loader import config_hash
from arjuna.config.schema import StrategyConfig
from arjuna.data.calendar import TradingCalendar
from arjuna.data.panel import PricePanel
from arjuna.signals.volatility import TRADING_DAYS

CRISES: dict[str, tuple[dt.date, dt.date]] = {
    "2008 financial crisis": (dt.date(2008, 1, 1), dt.date(2008, 12, 31)),
    "Covid crash (Feb-Mar 2020)": (dt.date(2020, 2, 19), dt.date(2020, 3, 23)),
    "2022 stocks and bonds down": (dt.date(2022, 1, 1), dt.date(2022, 12, 31)),
}


@dataclass(frozen=True)
class BacktestReport:
    config_name: str
    config_hash: str
    net: BacktestResult
    gross: BacktestResult
    benchmarks: dict[str, BacktestResult]
    max_daily_turnover: float | None = None
    """The turnover cap the strategy run used (ADR 0014); None if it had none."""
    max_order_weight: float | None = None
    """The order limit the strategy run used (ADR 0014); None if it had none."""

    @property
    def columns(self) -> dict[str, pd.Series]:
        """Daily net returns of every column in the report, strategy first."""
        cols = {"Strategy": self.net.returns, "Gross": self.gross.returns}
        cols.update({name: res.returns for name, res in self.benchmarks.items()})
        return cols

    @property
    def summaries(self) -> dict[str, metrics.Summary]:
        return {name: metrics.summarize(r) for name, r in self.columns.items()}

    @property
    def years(self) -> float:
        return len(self.net.returns) / TRADING_DAYS

    @property
    def cost_drag(self) -> float:
        """Gross CAGR minus net CAGR: return lost to trading costs (and borrow fees), per year."""
        return metrics.cagr(self.gross.returns) - metrics.cagr(self.net.returns)

    @property
    def annual_turnover(self) -> float:
        """Sum of |trades| per year (buys and sells both count), in multiples of NAV."""
        return float(self.net.turnover.sum()) / self.years


def build_report(
    config: StrategyConfig, panel: PricePanel, calendar: TradingCalendar
) -> BacktestReport:
    return BacktestReport(
        config_name=config.name,
        config_hash=config_hash(config),
        net=run_backtest(config, panel, calendar),
        gross=run_backtest(config, panel, calendar, with_costs=False),
        benchmarks=standard_benchmarks(config, panel, calendar),
        max_daily_turnover=config.backtest.max_daily_turnover,
        max_order_weight=config.backtest.max_order_weight,
    )


# ------------------------------------------------------------------ rendering


def _pct(x: float, digits: int = 1) -> str:
    return "n/a" if math.isnan(x) else f"{x * 100:.{digits}f}%"


def _num(x: float) -> str:
    return "n/a" if math.isnan(x) else f"{x:.2f}"


def _date(ts: pd.Timestamp | None) -> str:
    return "not yet" if ts is None else str(ts.date())


def _table(rows: list[tuple[str, list[str]]], header: list[str], label_width: int = 24) -> str:
    width = max(10, *(len(h) + 2 for h in header))
    lines = [" " * label_width + "".join(f"{h:>{width}}" for h in header)]
    lines += [
        f"{label:<{label_width}}" + "".join(f"{c:>{width}}" for c in cells) for label, cells in rows
    ]
    return "\n".join(lines)


def render(report: BacktestReport) -> str:
    net = report.net
    names = list(report.columns)
    summaries = report.summaries
    spy = report.columns.get("SPY")
    out: list[str] = []

    out.append(f"Backtest: {report.config_name}   config hash {report.config_hash}")
    out.append(
        f"Period:   {net.returns.index[0].date()} .. {net.returns.index[-1].date()}  "
        f"({len(net.returns)} sessions, {report.years:.1f} years)   "
        f"risk-free rate 0%, cash earns 0%"
    )
    out.append("Strategy = net of costs; Gross = same strategy with zero costs.\n")

    def row(label: str, fmt: Callable[[metrics.Summary], str]) -> tuple[str, list[str]]:
        return label, [fmt(summaries[n]) for n in names]

    def corr(name: str) -> str:
        if spy is None or name == "SPY":
            return "-"
        return _num(float(report.columns[name].corr(spy)))

    rows = [
        row("CAGR", lambda s: _pct(s.cagr)),
        row("Volatility", lambda s: _pct(s.vol)),
        row("Sharpe", lambda s: _num(s.sharpe)),
        row("Sortino", lambda s: _num(s.sortino)),
        row("Max drawdown", lambda s: _pct(s.max_drawdown.depth)),
        row(
            "Longest underwater (y)",
            lambda s: f"{s.max_drawdown.longest_underwater / TRADING_DAYS:.1f}",
        ),
        row("Calmar", lambda s: _num(s.calmar)),
        row("Skew", lambda s: _num(s.skew)),
        ("Correlation to SPY", [corr(n) for n in names]),
    ]
    out.append(_table(rows, names))

    exposure = net.weights.abs().sum(axis=1)  # gross: longs and shorts both count
    rebalances = int((net.turnover > 0).sum())
    out.append("\nTrading (strategy)")
    out.append(
        f"  Turnover                {report.annual_turnover:.1f}x NAV per year (buys + sells)"
    )
    out.append(
        f"  Cost drag               {_pct(report.cost_drag, 2)} per year "
        f"(trading costs {net.costs.sum():,.0f} on {net.initial_capital:,.0f} start)"
    )
    borrow = float(net.borrow_costs.sum())
    if borrow > 0:
        out.append(
            f"  Borrow fees on shorts   {borrow:,.0f} in total (included in the cost drag above)"
        )
    out.append(f"  Trading days            {rebalances} ({rebalances / report.years:.0f} per year)")
    if report.max_daily_turnover is not None:
        out.append(
            f"  {'Turnover cap':<24}{int(((net.turnover_scale < 1.0) & ~net.halted).sum())} "
            "rebalances scaled "
            f"down to fit {report.max_daily_turnover:g} of NAV (ADR 0014)"
        )
    if report.max_order_weight is not None:
        out.append(
            f"  {'Order limit':<24}{int(net.halted.sum())} rebalances skipped: an order (not an "
            f"exit) above {report.max_order_weight:g} of NAV (live halts them)"
        )
    out.append(
        f"  Time invested           {_pct(float((exposure > 0).mean()), 0)} of sessions, "
        f"average exposure {_pct(float(exposure.mean()), 0)} of NAV"
    )

    dd = summaries["Strategy"].max_drawdown
    out.append("\nWorst drawdown (strategy)")
    out.append(
        f"  {_pct(dd.depth)}: peak {_date(dd.peak)}, trough {_date(dd.trough)}, "
        f"recovered {_date(dd.recovery)}"
    )

    crisis_rows = [
        (label, [_pct(metrics.period_return(report.columns[n], a, b)) for n in names])
        for label, (a, b) in CRISES.items()
    ]
    out.append("\nCrisis periods")
    out.append(_table(crisis_rows, names, label_width=28))

    rolling = metrics.rolling_sharpe(net.returns).dropna()
    if len(rolling):
        out.append("\nRolling 1-year Sharpe (strategy)")
        out.append(
            f"  min {rolling.min():.2f}   median {rolling.median():.2f}   "
            f"max {rolling.max():.2f}   positive {_pct(float((rolling > 0).mean()), 0)} of the time"
        )

    table = metrics.monthly_table(net.returns)
    out.append("\nMonthly returns (strategy, %)")
    header = "Year " + "".join(f"{c:>7}" for c in table.columns)
    out.append(header)
    for year, values in table.iterrows():
        cells = "".join("       " if pd.isna(v) else f"{v * 100:7.1f}" for v in values)
        out.append(f"{year} {cells}")
    return "\n".join(out)
