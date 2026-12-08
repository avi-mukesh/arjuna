"""Implementation shortfall: paper fills against the prices the backtest assumes (ADR 0019,
docs/concepts/implementation-shortfall.md).

The backtest trades at the official open of the trade date and charges a modelled cost on top
(``half_spread_bps + slippage_bps + extra_slippage_bps``, plus commission). For each real fill:

    shortfall_bps = s x (fill price - open) / open x 10,000      s = +1 for a buy, -1 for a sell

Positive is a cost: a buy above the open, or a sell below it. The summary weights each fill by
its dollar size at the open, so it is simply

    (dollars lost against the open) / (dollars traded at the open) x 10,000

and it is compared with the backtest's modelled cost, weighted the same way. If the realised
figure is persistently above the modelled one, the backtest is too optimistic about costs.
"""

from __future__ import annotations

import datetime as dt
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass

from arjuna.config.schema import StrategyConfig
from arjuna.execution.broker import Fill, Side

BPS = 1e4
FEW_FILLS = 30
"""Below this many fills, one day's noise can swamp the average."""


@dataclass(frozen=True)
class FillShortfall:
    trade_date: dt.date
    fill: Fill
    open_price: float
    """The official open of the trade date: the price the backtest trades at."""
    assumed_bps: float
    """What the backtest charges this trade, on top of trading at the open."""

    @property
    def sign(self) -> float:
        return 1.0 if self.fill.side is Side.BUY else -1.0

    @property
    def shortfall_bps(self) -> float:
        return self.sign * (self.fill.price - self.open_price) / self.open_price * BPS

    @property
    def at_open(self) -> float:
        """The fill's dollar size at the open price: its weight in the summary."""
        return self.fill.qty * self.open_price

    @property
    def cost(self) -> float:
        """Dollars lost against the open (negative: better than the open)."""
        return self.sign * (self.fill.price - self.open_price) * self.fill.qty


@dataclass(frozen=True)
class ShortfallReport:
    fills: tuple[FillShortfall, ...]
    waiting: tuple[tuple[dt.date, Fill], ...]
    """Fills whose trade date has no cached opening price yet."""

    @property
    def traded(self) -> float:
        return sum(f.at_open for f in self.fills)

    @property
    def cost(self) -> float:
        return sum(f.cost for f in self.fills)

    @property
    def realised_bps(self) -> float:
        """Dollar-weighted shortfall, bp. NaN with no fills."""
        return self.cost / self.traded * BPS if self.fills else float("nan")

    @property
    def assumed_bps(self) -> float:
        """The backtest's modelled cost, dollar-weighted the same way, bp."""
        if not self.fills:
            return float("nan")
        return sum(f.assumed_bps * f.at_open for f in self.fills) / self.traded


def assumed_cost_bps(config: StrategyConfig) -> Callable[[str, float], float]:
    """The backtest's cost per trade in bp for a symbol trading at a price (``backtest/costs``)."""
    extra = config.backtest.extra_slippage_bps
    costs = {a.symbol: a.costs for a in config.universe.assets}

    def bps(symbol: str, price: float) -> float:
        if symbol not in costs:
            raise ValueError(f"{symbol} has a fill but isn't in the universe: no cost model")
        c = costs[symbol]
        return c.half_spread_bps + c.slippage_bps + extra + c.commission_per_share / price * BPS

    return bps


def shortfall(
    fills: Mapping[dt.date, Sequence[Fill]],
    open_price: Callable[[str, dt.date], float | None],
    assumed_bps: Callable[[str, float], float],
) -> ShortfallReport:
    """Each fill against its trade date's open. ``open_price`` gives None when the bar for that
    session isn't cached yet; those fills wait."""
    measured: list[FillShortfall] = []
    waiting: list[tuple[dt.date, Fill]] = []
    for trade_date in sorted(fills):
        for fill in fills[trade_date]:
            price = open_price(fill.symbol, trade_date)
            if price is None:
                waiting.append((trade_date, fill))
                continue
            if not price > 0:
                raise ValueError(f"open of {fill.symbol} on {trade_date} is {price}")
            measured.append(FillShortfall(trade_date, fill, price, assumed_bps(fill.symbol, price)))
    return ShortfallReport(tuple(measured), tuple(waiting))


def _count(n: int, noun: str) -> str:
    return f"{n} {noun}" if n == 1 else f"{n} {noun}s"


def render_shortfall(report: ShortfallReport, env: str) -> str:
    if not report.fills and not report.waiting:
        return (
            f"No fills recorded for {env} yet: a batch's fills are saved when a later run settles "
            "it (the next rebalance's plan step)."
        )
    lines: list[str] = []
    if report.fills:
        dates = sorted({f.trade_date for f in report.fills})
        lines += [
            f"Implementation shortfall, {env}: {_count(len(report.fills), 'fill')} on "
            f"{_count(len(dates), 'trade day')} ({dates[0]} to {dates[-1]}), "
            f"{report.traded:,.2f} traded",
            "",
            f"{'date':<11}{'symbol':<7}{'side':<5}{'shares':>14}{'fill':>11}{'open':>11}"
            f"{'shortfall':>12}{'assumed':>10}",
        ]
        for f in report.fills:
            lines.append(
                f"{f.trade_date!s:<11}{f.fill.symbol:<7}{f.fill.side.value:<5}"
                f"{f.fill.qty:>14.6f}{f.fill.price:>11.4f}{f.open_price:>11.4f}"
                f"{f.shortfall_bps:>9.1f} bp{f.assumed_bps:>7.1f} bp"
            )
        gap = report.realised_bps - report.assumed_bps
        if round(abs(gap), 1) == 0:
            verdict = "in line with what it assumes"
        else:
            verdict = f"{abs(gap):.1f} bp {'worse' if gap > 0 else 'better'} than it assumes"
        lines += [
            "",
            f"Dollar-weighted: {report.realised_bps:.1f} bp realised vs "
            f"{report.assumed_bps:.1f} bp the backtest charges: {verdict} "
            f"({report.cost:,.2f} lost against the open).",
        ]
        if (n := len(report.fills)) < FEW_FILLS:
            lines.append(
                f"note: {_count(n, 'fill')} {'is' if n == 1 else 'are'} too few to judge the "
                "backtest by; the price a few minutes after the open moves by more than the "
                "costs being measured."
            )
    if report.waiting:
        waiting = ", ".join(f"{d} {f.symbol}" for d, f in report.waiting)
        lines.append(
            f"Waiting for the opening price (run `arjuna data update` after the trade day): "
            f"{waiting}"
        )
    return "\n".join(lines)
