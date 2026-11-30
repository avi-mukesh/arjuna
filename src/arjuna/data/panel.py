"""Wide (session x symbol) price panels: the shape signals and the backtest work with.

Rows are every exchange session in the requested range; columns are symbols. Values are
**raw** (unadjusted) prices and events, reindexed onto the calendar without forward-filling,
so a session before an ETF existed, or a gap in the data, is NaN, never a copied price
(see docs/concepts/trading-calendar.md for why forward-filling is dangerous).

A missing session *after* a symbol's first bar (a vendor gap, or data that stops before ``end``)
is not tolerated: ``build_panel`` raises ``PanelGapError`` and nothing downstream runs (ADR 0005).
A NaN there would silently blank every lookback window containing it, forcing the asset to
weight 0 for up to a year.
"""

from __future__ import annotations

import datetime as dt
from collections.abc import Mapping, Sequence
from dataclasses import dataclass

import pandas as pd
import structlog

from arjuna.data.cache import BarCache
from arjuna.data.calendar import TradingCalendar
from arjuna.data.provider import DataError
from arjuna.data.returns import total_returns_frame

log = structlog.get_logger(__name__)


class PanelGapError(DataError):
    """A symbol is missing sessions after its first bar. Halt: fix the data, don't trade."""

    def __init__(self, gaps: Mapping[str, Sequence[dt.date]]) -> None:
        self.gaps = {sym: list(dates) for sym, dates in gaps.items()}
        detail = "; ".join(
            f"{sym}: {len(dates)} missing, first {dates[0]}" for sym, dates in self.gaps.items()
        )
        super().__init__(
            f"missing sessions after listing ({detail}). Run `arjuna data update` "
            "(with --refresh if the vendor has since filled them) and check `arjuna data status`."
        )


@dataclass(frozen=True)
class PricePanel:
    open: pd.DataFrame
    close: pd.DataFrame
    div_cash: pd.DataFrame
    split_factor: pd.DataFrame

    def __post_init__(self) -> None:
        # pandas aligns frames by label, so a mismatch would become silent NaNs, not an error.
        for name in ("open", "div_cash", "split_factor"):
            frame: pd.DataFrame = getattr(self, name)
            if not frame.index.equals(self.close.index):
                raise ValueError(f"PricePanel.{name} has different sessions from close")
            if not frame.columns.equals(self.close.columns):
                raise ValueError(f"PricePanel.{name} has different symbols from close")

    @property
    def sessions(self) -> pd.DatetimeIndex:
        return pd.DatetimeIndex(self.close.index)

    @property
    def symbols(self) -> tuple[str, ...]:
        return tuple(str(c) for c in self.close.columns)

    def total_returns(self) -> pd.DataFrame:
        """Daily close-to-close total returns (dividends and splits included)."""
        return total_returns_frame(self.close, self.div_cash, self.split_factor)

    def up_to(self, t: dt.date) -> PricePanel:
        """Only the rows on or before ``t``: exactly what was known at the close of ``t``."""
        ts = pd.Timestamp(t)
        return PricePanel(
            open=self.open.loc[:ts],
            close=self.close.loc[:ts],
            div_cash=self.div_cash.loc[:ts],
            split_factor=self.split_factor.loc[:ts],
        )


def build_panel(
    bars_by_symbol: Mapping[str, pd.DataFrame],
    calendar: TradingCalendar,
    start: dt.date,
    end: dt.date,
) -> PricePanel:
    """Reindex per-symbol bar frames onto the calendar's sessions in [start, end].

    No forward-filling. Sessions before a symbol's first bar stay NaN (not listed yet). Any
    session missing *after* it raises ``PanelGapError``.
    """
    sessions = calendar.sessions(start, end)
    symbols = list(bars_by_symbol)

    def wide(column: str) -> pd.DataFrame:
        cols = {s: bars_by_symbol[s][column].reindex(sessions) for s in symbols}
        frame = pd.DataFrame(cols, index=sessions, columns=symbols, dtype="float64")
        frame.index.name = "date"
        return frame

    close = wide("close")
    gaps = find_gaps(close)
    if gaps:
        log.error(
            "panel_gaps",
            symbols=sorted(gaps),
            first={sym: str(dates[0]) for sym, dates in gaps.items()},
        )
        raise PanelGapError(gaps)
    return PricePanel(
        open=wide("open"),
        close=close,
        div_cash=wide("div_cash"),
        split_factor=wide("split_factor"),
    )


def find_gaps(close: pd.DataFrame) -> dict[str, list[dt.date]]:
    """Sessions with no close after each symbol's first close. Pre-listing rows aren't gaps."""
    listed = close.notna().cummax()
    missing = listed & close.isna()
    return {
        str(sym): [ts.date() for ts in close.index[missing[sym].to_numpy()]]
        for sym in close.columns
        if missing[sym].any()
    }


def load_panel(
    cache: BarCache,
    symbols: Sequence[str],
    start: dt.date,
    end: dt.date,
) -> PricePanel:
    """Load cached bars for ``symbols`` and build a panel on the cache's calendar."""
    bars = {s: cache.load(s) for s in symbols}
    return build_panel(bars, cache.calendar, start, end)
