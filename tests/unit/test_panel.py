"""Wide price panels built from per-symbol bars."""

from __future__ import annotations

import datetime as dt
from dataclasses import replace

import numpy as np
import pandas as pd
import pytest

from arjuna.data.panel import PanelGapError, build_panel, find_gaps
from arjuna.data.returns import total_returns
from tests.unit.bars_helpers import CAL, make_panel_bars

D = dt.date
BARS = make_panel_bars(D(2023, 1, 3), D(2024, 12, 31))


def test_panel_is_on_calendar_sessions_without_ffill() -> None:
    panel = build_panel(BARS, CAL, D(2023, 1, 1), D(2024, 12, 31))
    assert panel.sessions.equals(pd.DatetimeIndex(CAL.sessions(D(2023, 1, 1), D(2024, 12, 31))))
    assert panel.symbols == ("AAA", "BBB", "CCC")
    first_ccc = BARS["CCC"].index[0]
    assert panel.close.loc[: first_ccc - pd.Timedelta(days=1), "CCC"].isna().all()
    assert panel.close.loc[first_ccc:, "CCC"].notna().all()


def test_gap_after_listing_halts() -> None:
    """A vendor gap must stop the run, not silently blank a year of signals (ADR 0005)."""
    gap = pd.Timestamp("2024-03-05")
    bars = {**BARS, "AAA": BARS["AAA"].drop(index=gap)}
    with pytest.raises(PanelGapError, match="AAA: 1 missing, first 2024-03-05") as exc:
        build_panel(bars, CAL, D(2023, 1, 1), D(2024, 12, 31))
    assert exc.value.gaps == {"AAA": [D(2024, 3, 5)]}


def test_data_ending_before_the_panel_end_halts() -> None:
    """Stale data (e.g. cache not updated today) is a gap too: live must not trade on it."""
    bars = {**BARS, "BBB": BARS["BBB"].loc[:"2024-12-20"]}
    with pytest.raises(PanelGapError) as exc:
        build_panel(bars, CAL, D(2023, 1, 1), D(2024, 12, 31))
    assert exc.value.gaps["BBB"][0] == D(2024, 12, 23)
    assert list(exc.value.gaps) == ["BBB"]  # CCC's pre-listing NaNs are not gaps


def test_find_gaps_ignores_pre_listing_rows() -> None:
    idx = pd.DatetimeIndex(CAL.sessions(D(2024, 3, 1), D(2024, 3, 8)))
    close = pd.DataFrame(
        {
            "OLD": [10.0, 10.1, np.nan, 10.3, 10.4, 10.5],
            "NEW": [np.nan, np.nan, np.nan, 5.0, 5.1, 5.2],
        },
        index=idx,
    )
    assert find_gaps(close) == {"OLD": [D(2024, 3, 5)]}


def test_returns_never_span_a_gap() -> None:
    """Defence in depth: if a gap ever reaches a panel, no return is computed across it."""
    panel = build_panel(BARS, CAL, D(2023, 1, 1), D(2024, 12, 31))
    gap = pd.Timestamp("2024-03-05")
    close = panel.close.copy()
    close.loc[gap, "AAA"] = np.nan
    r = replace(panel, close=close).total_returns()
    assert np.isnan(r.loc[gap, "AAA"])
    assert np.isnan(r.loc[pd.Timestamp("2024-03-06"), "AAA"])


def test_wide_total_returns_match_per_symbol() -> None:
    # returns.total_returns(bars) works on one ETF
    # panel.total_returns works on the wide table, one col per ETF - what the backtest uses
    panel = build_panel(BARS, CAL, D(2023, 1, 1), D(2024, 12, 31))
    wide = panel.total_returns()
    for sym, bars in BARS.items():
        expected = total_returns(bars).reindex(panel.sessions)
        np.testing.assert_allclose(wide[sym].to_numpy(), expected.to_numpy(), equal_nan=True)
    # AAA has a 2-for-1 split: its close halves that day, but the total return must stay a
    # normal ~1% move, not -50%.
    split_day = BARS["AAA"].index[BARS["AAA"]["split_factor"] != 1.0]
    assert len(split_day) == 1
    assert abs(wide.loc[split_day[0], "AAA"]) < 0.1


@pytest.mark.parametrize(
    ("t", "last_session"),
    [
        (D(2024, 4, 18), D(2024, 4, 18)),  # ordinary Thursday: t itself is the last row
        (D(2024, 4, 20), D(2024, 4, 19)),  # Saturday: last row is Friday's close
        (D(2024, 3, 29), D(2024, 3, 28)),  # Good Friday (NYSE closed): last row is Thursday
    ],
)
def test_up_to_keeps_only_known_rows(t: dt.date, last_session: dt.date) -> None:
    panel = build_panel(BARS, CAL, D(2023, 1, 1), D(2024, 12, 31))
    past = panel.up_to(t)
    assert past.sessions[-1] == pd.Timestamp(last_session)
    # Every field is cut at the same row and is exactly the full panel's rows up to t, so no
    # field can carry a future dividend or split next to today's close.
    for field in ("open", "close", "div_cash", "split_factor"):
        pd.testing.assert_frame_equal(
            getattr(past, field), getattr(panel, field).loc[: pd.Timestamp(last_session)]
        )


@pytest.mark.parametrize("field", ["open", "div_cash", "split_factor"])
def test_panel_rejects_frames_that_do_not_match_close(field: str) -> None:
    panel = build_panel(BARS, CAL, D(2023, 1, 1), D(2024, 12, 31))
    short = getattr(panel, field).iloc[:-1]
    with pytest.raises(ValueError, match=f"{field} has different sessions"):
        replace(panel, **{field: short})
    renamed = getattr(panel, field).rename(columns={"BBB": "ZZZ"})
    with pytest.raises(ValueError, match=f"{field} has different symbols"):
        replace(panel, **{field: renamed})
