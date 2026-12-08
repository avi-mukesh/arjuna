"""Implementation shortfall: fills against the opening price the backtest assumes (ADR 0019)."""

from __future__ import annotations

import datetime as dt
import math

import pytest

from arjuna.execution.broker import Fill, Side
from arjuna.live.shortfall import (
    FEW_FILLS,
    ShortfallReport,
    assumed_cost_bps,
    render_shortfall,
    shortfall,
)
from tests.unit.strategy_helpers import make_config

MON, NEXT_MON = dt.date(2026, 12, 14), dt.date(2026, 12, 21)
AT = dt.datetime(2026, 12, 14, 14, 31, 5, tzinfo=dt.UTC)
OPENS = {("VNQ", MON): 90.0, ("UUP", MON): 28.0, ("SPY", MON): 600.0}


def fill(symbol: str, side: Side, qty: float, price: float) -> Fill:
    return Fill(f"paper-20261214-{symbol}", symbol, side, qty, price, AT)


def opens(symbol: str, day: dt.date) -> float | None:
    return OPENS.get((symbol, day))


def flat(bps: float) -> object:
    return lambda symbol, price: bps


def test_the_teaching_examples() -> None:
    """Learning log 2026-12-08: a buy above the open costs, a sell above the open gains."""
    report = shortfall(
        {MON: [fill("VNQ", Side.BUY, 100, 90.09), fill("UUP", Side.SELL, 100, 28.03)]},
        opens,
        flat(5.0),  # type: ignore[arg-type]
    )
    vnq, uup = report.fills
    assert vnq.shortfall_bps == pytest.approx(10.0)
    assert uup.shortfall_bps == pytest.approx(-0.03 / 28 * 1e4)  # about -10.7: better than open
    assert vnq.cost == pytest.approx(9.0)  # 100 shares x $0.09 more
    assert uup.cost == pytest.approx(-3.0)  # 100 shares x $0.03 more received


def test_the_summary_weights_each_fill_by_its_dollar_size() -> None:
    """Learning log 2026-12-08: $1,000 at 30 bp and $50,000 at 2 bp is about 2.5 bp, not 16."""
    small = fill("VNQ", Side.BUY, 1_000 / 90.0, 90.0 * 1.0030)  # $1,000 at the open, 30 bp
    big = fill("SPY", Side.BUY, 50_000 / 600.0, 600.0 * 1.0002)  # $50,000 at the open, 2 bp
    report = shortfall({MON: [small, big]}, opens, flat(4.5))  # type: ignore[arg-type]
    assert report.traded == pytest.approx(51_000)
    assert report.realised_bps == pytest.approx((1_000 * 30 + 50_000 * 2) / 51_000)
    assert report.assumed_bps == pytest.approx(4.5)


def test_assumed_cost_is_the_backtests_cost_model() -> None:
    config = make_config()
    bps = assumed_cost_bps(config)
    asset = config.universe.assets[0]
    c = asset.costs
    expected = (
        c.half_spread_bps
        + c.slippage_bps
        + config.backtest.extra_slippage_bps
        + c.commission_per_share / 50.0 * 1e4
    )
    assert bps(asset.symbol, 50.0) == pytest.approx(expected)
    with pytest.raises(ValueError, match="isn't in the universe"):
        bps("NOPE", 50.0)


def test_fills_wait_until_their_opening_price_is_cached() -> None:
    later = fill("VNQ", Side.BUY, 10, 91.0)
    report = shortfall(
        {NEXT_MON: [later], MON: [fill("VNQ", Side.BUY, 10, 90.0)]},
        opens,
        flat(4.5),  # type: ignore[arg-type]
    )
    assert [f.trade_date for f in report.fills] == [MON]
    assert report.waiting == ((NEXT_MON, later),)
    text = render_shortfall(report, "paper")
    assert "Waiting for the opening price" in text
    assert "2026-12-21 VNQ" in text


def test_no_fills_reads_as_nothing_yet() -> None:
    report = ShortfallReport((), ())
    assert math.isnan(report.realised_bps)
    assert math.isnan(report.assumed_bps)
    assert "No fills recorded for paper yet" in render_shortfall(report, "paper")


def test_the_report_compares_with_the_backtest_and_warns_with_few_fills() -> None:
    report = shortfall(
        {MON: [fill("VNQ", Side.BUY, 100, 90.09), fill("UUP", Side.SELL, 100, 28.03)]},
        opens,
        flat(5.0),  # type: ignore[arg-type]
    )
    text = render_shortfall(report, "paper")
    # (9.00 - 3.00) / (9,000 + 2,800) = 5.08 bp realised, vs 5.0 bp assumed
    assert "Dollar-weighted: 5.1 bp realised vs 5.0 bp the backtest charges" in text
    assert "0.1 bp worse than it assumes (6.00 lost against the open)" in text
    assert "2 fills are too few" in text
    assert "VNQ    buy      100.000000    90.0900    90.0000     10.0 bp    5.0 bp" in text


def test_many_fills_drop_the_warning() -> None:
    many = [fill("VNQ", Side.BUY, 1, 90.0) for _ in range(FEW_FILLS)]
    text = render_shortfall(shortfall({MON: many}, opens, flat(4.5)), "paper")  # type: ignore[arg-type]
    assert "too few" not in text
    assert "better than it assumes" in text  # 0 bp realised vs 4.5 assumed


def test_a_gap_within_rounding_reads_as_in_line_and_counts_are_singular() -> None:
    report = shortfall({MON: [fill("VNQ", Side.BUY, 100, 90.0405)]}, opens, flat(4.5))  # type: ignore[arg-type]
    text = render_shortfall(report, "paper")  # 4.5 bp realised vs 4.5 bp assumed
    assert "in line with what it assumes" in text
    assert "worse than" not in text
    assert "better than" not in text
    assert "1 fill on 1 trade day (2026-12-14 to 2026-12-14)" in text
    assert "1 fill is too few" in text


def test_a_bad_open_price_is_an_error() -> None:
    with pytest.raises(ValueError, match="open of VNQ"):
        shortfall({MON: [fill("VNQ", Side.BUY, 1, 90.0)]}, lambda s, d: 0.0, flat(4.5))  # type: ignore[arg-type]
