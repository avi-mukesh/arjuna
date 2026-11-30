"""Helpers for building synthetic bar frames in tests."""

from __future__ import annotations

import datetime as dt

import numpy as np
import pandas as pd

from arjuna.data.calendar import TradingCalendar
from arjuna.data.provider import BAR_COLUMNS, as_float_frame

CAL = TradingCalendar()


def make_bars(
    start: dt.date,
    end: dt.date,
    *,
    seed: int = 0,
    start_price: float = 100.0,
    calendar: TradingCalendar = CAL,
) -> pd.DataFrame:
    """Random-walk raw bars on real sessions, with no dividends or splits."""
    idx = calendar.sessions(start, end)
    rng = np.random.default_rng(seed)
    close = start_price * np.exp(np.cumsum(rng.normal(0, 0.01, len(idx))))
    open_ = close * (1 + rng.normal(0, 0.002, len(idx)))
    high = np.maximum(open_, close) * 1.005
    low = np.minimum(open_, close) * 0.995
    df = pd.DataFrame(
        {
            "open": open_,
            "high": high,
            "low": low,
            "close": close,
            "volume": rng.integers(1_000_000, 5_000_000, len(idx)).astype(float),
            "div_cash": 0.0,
            "split_factor": 1.0,
        },
        index=pd.DatetimeIndex(idx, name="date"),
    )
    assert tuple(df.columns) == BAR_COLUMNS
    return as_float_frame(df)


class FakeProvider:
    """In-memory ``DataProvider`` that records the ranges it was asked for."""

    name = "fake"

    def __init__(self, bars: dict[str, pd.DataFrame]) -> None:
        self._bars = bars
        self.calls: list[tuple[str, dt.date, dt.date]] = []

    def daily_bars(self, symbol: str, start: dt.date, end: dt.date) -> pd.DataFrame:
        self.calls.append((symbol, start, end))
        df = self._bars[symbol]
        return df[(df.index >= pd.Timestamp(start)) & (df.index <= pd.Timestamp(end))]


def add_split(bars: pd.DataFrame, on: pd.Timestamp, ratio: float) -> None:
    """Apply a ``ratio``-for-1 split in place, effective at the open of ``on``.

    From ``on`` onward prices and per-share dividends shrink by ``ratio`` and volume grows by it;
    ``split_factor`` is ``ratio`` on ``on`` only. The total return is unchanged.
    """
    after = bars.index >= on
    bars.loc[after, ["open", "high", "low", "close", "div_cash"]] /= ratio
    bars.loc[after, "volume"] *= ratio
    bars.loc[on, "split_factor"] = ratio


def make_panel_bars(
    start: dt.date,
    end: dt.date,
    symbols: tuple[str, ...] = ("AAA", "BBB", "CCC"),
    *,
    seed: int = 0,
) -> dict[str, pd.DataFrame]:
    """Bars for several symbols with a few dividends.

    The first symbol has a 2-for-1 split halfway through; the last symbol lists ~1/3 of the way in.
    """
    out: dict[str, pd.DataFrame] = {}
    for i, sym in enumerate(symbols):
        bars = make_bars(start, end, seed=seed + i, start_price=50.0 + 25 * i, calendar=CAL)
        bars.loc[bars.index[::63], "div_cash"] = 0.2 + 0.1 * i  # quarterly-ish dividends
        if i == 0:
            add_split(bars, bars.index[len(bars) // 2], ratio=2.0)
        if i == len(symbols) - 1:
            bars = bars.iloc[len(bars) // 3 :]
        out[sym] = bars
    return out
