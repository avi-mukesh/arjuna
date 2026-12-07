"""The daily backtest engine: timing, drift, band, costs, cash limits."""

from __future__ import annotations

import datetime as dt

import numpy as np
import pandas as pd
import pytest

from arjuna.backtest.costs import CostModel
from arjuna.backtest.engine import BacktestResult, rebalance_flags, run_backtest, simulate
from arjuna.data.panel import PricePanel, build_panel
from arjuna.data.returns import total_return_index
from tests.unit.bars_helpers import CAL, make_panel_bars
from tests.unit.strategy_helpers import make_config

D = dt.date
SESSIONS = pd.DatetimeIndex(CAL.sessions(D(2024, 1, 2), D(2024, 3, 28)))


def panel_from(open_: dict[str, list[float]], close: dict[str, list[float]]) -> PricePanel:
    """Hand-built panel on the first len(values) sessions of 2024; no dividends or splits."""
    n = len(next(iter(close.values())))
    idx = SESSIONS[:n]
    c = pd.DataFrame(close, index=idx, dtype="float64")
    return PricePanel(
        open=pd.DataFrame(open_, index=idx, dtype="float64"),
        close=c,
        div_cash=pd.DataFrame(0.0, index=idx, columns=c.columns),
        split_factor=pd.DataFrame(1.0, index=idx, columns=c.columns),
    )


def flat(n: int, price: float = 100.0) -> list[float]:
    return [price] * n


def run(
    panel: PricePanel,
    targets: list[list[float]],
    decide: list[bool],
    *,
    band: float = 0.0,
    costs: CostModel | None = None,
    start_row: int = 1,
    allow_short: bool = False,
    borrow_fee: float = 0.0,
    max_turnover: float | None = None,
    max_order: float | None = None,
) -> BacktestResult:
    t = pd.DataFrame(targets, index=panel.sessions, columns=list(panel.symbols))
    return simulate(
        panel,
        t,
        np.array(decide),
        start=panel.sessions[start_row].date(),
        end=None,
        initial_capital=100.0,
        band=band,
        max_gross=1.0,
        costs=costs or CostModel.free(list(panel.symbols)),
        allow_short=allow_short,
        borrow_fee=borrow_fee,
        max_turnover=max_turnover,
        max_order=max_order,
    )


# ---------------------------------------------------------------- timing


def test_overnight_belongs_to_old_weights_intraday_to_new() -> None:
    """Learning log 2026-11-26: hold 50%, open 98, close 99, rebalance to 100% at the open."""
    panel = panel_from({"X": [100, 100, 98]}, {"X": [100, 100, 99]})
    res = run(panel, [[0.5], [1.0], [1.0]], [True, True, False])
    # Day 1: buy 0.5 at 100, flat. Day 2: overnight -2% on half -> 99, then 100% x 99/98.
    assert res.nav.iloc[0] == pytest.approx(100.0)
    assert res.nav.iloc[1] == pytest.approx(99 * 99 / 98)  # 100.0102, not the naive 99
    # The second buy is measured against the drifted weight at the open: 0.49 / 0.99.
    np.testing.assert_allclose(res.trades["X"], [0.5, 1 - 0.49 / 0.99])


def test_trades_only_on_the_session_after_a_decision() -> None:
    panel = panel_from({"X": flat(6)}, {"X": flat(6)})
    res = run(panel, [[0.3]] * 6, [False, False, True, False, False, False])
    assert res.trades["X"].tolist() == [0, 0, 0.3, 0, 0]


def test_fill_at_the_open_uses_the_previous_close_target() -> None:
    """Trading at the open of t on the target from the close of t would be look-ahead: that
    close hasn't happened yet. The scramble test can't see this one-day leak (both are <= t)."""
    panel = panel_from({"X": flat(5)}, {"X": flat(5)})
    res = run(panel, [[0.1], [0.2], [0.3], [0.4], [0.5]], [True] * 5)
    # Sessions 1..4 hold the targets decided at closes 0..3.
    np.testing.assert_allclose(res.weights["X"], [0.1, 0.2, 0.3, 0.4])


# ---------------------------------------------------------------- drift


def test_weights_drift_and_rebalance_trims_the_winner() -> None:
    """Learning log Q1: 50% SPY, +10% over the week, back to 50% means selling 0.024."""
    up = [100 * 1.1 ** (k / 5) for k in range(6)]
    closes = [100.0, *up]
    opens = [100.0, 100.0, *up[:-1]]  # each open equals the previous close
    panel = panel_from({"SPY": opens}, {"SPY": closes})
    decide = [True, False, False, False, False, False, True]
    res = run(panel, [[0.5]] * 7, decide)
    held = 0.55 / 1.05
    assert res.weights["SPY"].iloc[-1] == pytest.approx(held)
    assert res.nav.iloc[-1] == pytest.approx(105.0)  # buy-and-hold: +5%, not +4.90%
    # Next decision trades at the following open: extend by one flat day.
    panel2 = panel_from({"SPY": [*opens, closes[-1]]}, {"SPY": [*closes, closes[-1]]})
    res2 = run(panel2, [[0.5]] * 8, [*decide, False])
    assert res2.trades["SPY"].iloc[-1] == pytest.approx(0.5 - held)  # -0.0238


# ---------------------------------------------------------------- band


@pytest.mark.parametrize(("band", "n_trades"), [(0.02, 1), (0.0, 4)])
def test_band_ignores_small_target_changes(band: float, n_trades: int) -> None:
    """Learning log Q2a: 0.24 -> 0.25 -> 0.24 -> 0.25. Only the entry from cash trades."""
    panel = panel_from({"IEF": flat(5)}, {"IEF": flat(5)})
    targets = [[0.24], [0.25], [0.24], [0.25], [0.25]]
    res = run(panel, targets, [True] * 4 + [False], band=band)
    assert (res.trades["IEF"] != 0).sum() == n_trades


def test_target_zero_always_exits_even_inside_the_band() -> None:
    """Learning log Q2b: holding 0.015, target 0. The band alone would strand it."""
    panel = panel_from({"DBC": flat(4)}, {"DBC": flat(4)})
    res = run(panel, [[0.5], [0.015], [0.0], [0.0]], [True, True, True, False], band=0.02)
    np.testing.assert_allclose(res.trades["DBC"], [0.5, -0.485, -0.015])
    assert res.weights["DBC"].iloc[-1] == 0.0


# ---------------------------------------------------------------- costs and cash


def test_costs_are_charged_on_notional_traded() -> None:
    panel = panel_from({"X": flat(3)}, {"X": flat(3)})
    costs = CostModel(
        rate=pd.Series([2.5e-4], index=["X"]), commission_per_share=pd.Series([0.01], index=["X"])
    )
    res = run(panel, [[0.5]] * 3, [True, False, False], costs=costs)
    # $50 traded at $100: 2.5 bps + $0.01/share (1 bp at $100) = 3.5 bps = $0.0175.
    assert res.costs.iloc[0] == pytest.approx(50 * 3.5e-4)
    assert res.nav.iloc[-1] == pytest.approx(100 - 50 * 3.5e-4)


def test_buys_are_scaled_so_cash_never_goes_negative() -> None:
    """A drifted asset stays (inside the band) while another buys: the buy must fit the cash."""
    prices = {"A": [100, 100, 103, 103], "B": flat(4)}
    panel = panel_from(prices, prices)
    costs = CostModel(
        rate=pd.Series(5e-4, index=["A", "B"]),
        commission_per_share=pd.Series(0.0, index=["A", "B"]),
    )
    # 0.45 + 0.45 leaves 10% cash. A rallies 3% (drifts to ~0.457, inside the band); then B's
    # target jumps to 0.56, which needs ~0.116 but only ~0.099 of cash is left.
    targets = [[0.45, 0.45], [0.45, 0.45], [0.45, 0.56], [0.45, 0.56]]
    res = run(panel, targets, [True, False, True, False], band=0.02, costs=costs)
    end = res.weights.iloc[-1]
    assert end["A"] > 0.45  # drifted, untouched
    assert 0.5 < end["B"] < 0.56  # bought, but cut back to the cash available
    assert end.sum() == pytest.approx(1.0, abs=1e-12)  # all cash used, none borrowed


# ---------------------------------------------------------------- corporate actions


def test_buy_and_hold_tracks_the_total_return_index_through_split_and_dividends() -> None:
    bars = make_panel_bars(D(2023, 1, 3), D(2024, 12, 31))
    panel = build_panel(bars, CAL, D(2023, 1, 1), D(2024, 12, 31))
    targets = pd.DataFrame(0.0, index=panel.sessions, columns=list(panel.symbols))
    targets["AAA"] = 1.0
    res = simulate(
        panel,
        targets,
        np.ones(len(panel.sessions), dtype=bool),
        start=D(2023, 1, 4),
        end=None,
        initial_capital=100.0,
        band=0.0,
        max_gross=1.0,
        costs=CostModel.free(list(panel.symbols)),
    )
    tri = total_return_index(bars["AAA"]).reindex(res.nav.index)
    # Bought at the first open, so compare from the first close on. Dividends are reinvested at
    # the open rather than the close: a tiny difference.
    np.testing.assert_allclose(res.nav / res.nav.iloc[0], tri / tri.iloc[0], rtol=1e-3)
    assert res.returns.abs().max() < 0.1  # the 2-for-1 split is not a -50% day


# ---------------------------------------------------------------- input checks


def test_input_checks() -> None:
    panel = panel_from({"X": flat(3)}, {"X": flat(3)})
    with pytest.raises(ValueError, match="long/flat"):
        run(panel, [[-0.1]] * 3, [True, False, False])
    with pytest.raises(ValueError, match="NaN"):
        run(panel, [[np.nan]] * 3, [True, False, False])
    with pytest.raises(ValueError, match="start before"):
        run(panel, [[0.1]] * 3, [True, False, False], start_row=0)
    missing_open = panel_from({"X": [100, np.nan, 100]}, {"X": flat(3)})
    with pytest.raises(ValueError, match="no open price to trade"):
        run(missing_open, [[0.1]] * 3, [True, False, False])
    with pytest.raises(ValueError, match="max_turnover must be > 0"):
        run(panel, [[0.1]] * 3, [True, False, False], max_turnover=0.0)
    with pytest.raises(ValueError, match="max_order must be > 0"):
        run(panel, [[0.1]] * 3, [True, False, False], max_order=-1.0)


# ---------------------------------------------------------------- risk limits (ADR 0014)

TWO = {"X": flat(5), "Y": flat(5)}
THREE = {"X": flat(5), "Y": flat(5), "Z": flat(5)}
WEEKS_1_TO_3 = [True, True, True, False, False]


def test_turnover_above_the_cap_scales_every_trade_by_one_factor() -> None:
    """Cap 0.4. Week 1 builds 0.6 of X from cash: exempt, it has its own cap (ADR 0002).
    Week 2 switches X for Y: turnover 1.2, so every trade x 1/3. Week 3 has the same targets:
    the rest of the switch is 0.8, x 1/2. The target is reached over several rebalances."""
    panel = panel_from(TWO, TWO)
    res = run(panel, [[0.6, 0.0]] + [[0.0, 0.6]] * 4, WEEKS_1_TO_3, max_turnover=0.4)
    np.testing.assert_allclose(
        res.trades.to_numpy(), [[0.6, 0.0], [-0.2, 0.2], [-0.2, 0.2], [0.0, 0.0]]
    )
    np.testing.assert_allclose(res.turnover_scale, [1.0, 1 / 3, 0.5, 1.0])
    np.testing.assert_allclose(res.weights.iloc[-1], [0.2, 0.4])
    assert not res.halted.any()


def test_an_order_above_the_limit_skips_the_whole_rebalance() -> None:
    """Limit 0.5. Week 2 would buy 0.55 more of X and exit Y: live halts the whole rebalance,
    so neither trades and nothing is paid. Week 3 asks for less, and trades."""
    panel = panel_from(TWO, TWO)
    costs = CostModel(
        rate=pd.Series(5e-4, index=["X", "Y"]),
        commission_per_share=pd.Series(0.0, index=["X", "Y"]),
    )
    targets = [[0.4, 0.4], [0.95, 0.0], [0.6, 0.0], [0.6, 0.0], [0.6, 0.0]]
    res = run(panel, targets, WEEKS_1_TO_3, costs=costs, max_order=0.5)
    assert res.halted.tolist() == [False, True, False, False]
    np.testing.assert_allclose(res.trades.iloc[1], [0.0, 0.0])
    assert res.costs.iloc[1] == 0.0
    np.testing.assert_allclose(res.trades.iloc[2], [0.2, -0.4], rtol=1e-3)


def test_an_exit_above_the_order_limit_still_trades() -> None:
    """ADR 0014 (2026-12-06): X bought at 0.5 rises 20% to 0.545 of NAV, then its target goes
    to 0. Selling it all is an exit, exempt from the 0.5 limit. Cutting it to 0.01 instead
    isn't an exit, and halts."""
    prices = {"X": [100, 100, 120, 120, 120], "Y": flat(5)}
    panel = panel_from(prices, prices)
    decide = [True, False, True, False, False]
    exits = run(panel, [[0.5, 0.0]] * 2 + [[0.0, 0.0]] * 3, decide, max_order=0.5)
    assert not exits.halted.any()
    assert exits.trades["X"].iloc[2] == pytest.approx(-0.6 / 1.1)
    assert exits.weights["X"].iloc[-1] == 0.0
    trims = run(panel, [[0.5, 0.0]] * 2 + [[0.01, 0.0]] * 3, decide, max_order=0.5)
    assert trims.halted.tolist() == [False, False, True, False]


def test_the_order_limit_is_judged_after_the_turnover_scaling() -> None:
    """Switching 0.3 of X and 0.3 of Y into 0.6 of Z needs a 0.6 order, above the 0.3 limit.
    With the 0.5 turnover cap the trades are scaled by 0.5 / 1.2 first (Z +0.25), so the
    rebalance goes ahead, as it would in the order planner."""
    panel = panel_from(THREE, THREE)
    targets = [[0.3, 0.3, 0.0]] + [[0.0, 0.0, 0.6]] * 4
    decide = [True, True, False, False, False]
    unscaled = run(panel, targets, decide, max_order=0.3)
    assert unscaled.halted.tolist() == [False, True, False, False]
    scaled = run(panel, targets, decide, max_turnover=0.5, max_order=0.3)
    assert not scaled.halted.any()
    np.testing.assert_allclose(scaled.trades.iloc[1], [-0.125, -0.125, 0.25])


# ---------------------------------------------------------------- shorts


def test_a_short_loses_when_the_price_rises() -> None:
    """Short half the book at 100; the price closes at 110: NAV 100 - 0.5 x 10% x 100 = 95."""
    panel = panel_from({"X": [100, 100]}, {"X": [100, 110]})
    res = run(panel, [[-0.5], [-0.5]], [True, False], allow_short=True)
    assert res.nav.iloc[0] == pytest.approx(95.0)
    assert res.weights["X"].iloc[0] == pytest.approx(-55.0 / 95.0)  # the short grew


def test_a_short_pays_the_dividend() -> None:
    """Short 0.2 of NAV 100 at 100; a 0.30 dividend costs 0.2 x 0.3% x 100 = 0.06."""
    panel = panel_from({"X": flat(3)}, {"X": flat(3)})
    div = panel.div_cash.copy()
    div.iloc[2, 0] = 0.30
    panel = PricePanel(panel.open, panel.close, div, panel.split_factor)
    res = run(panel, [[-0.2]] * 3, [True, False, False], allow_short=True)
    assert res.nav.iloc[1] == pytest.approx(100.0 - 0.06)


def test_borrow_fee_is_charged_on_shorts_held_overnight() -> None:
    """2.52% a year is 0.01% a session; on a 50 short that's 0.005 per session."""
    panel = panel_from({"X": flat(4)}, {"X": flat(4)})
    res = run(panel, [[-0.5]] * 4, [True, False, False, False], allow_short=True, borrow_fee=0.0252)
    # Day 1 trades into the short at the open: nothing held overnight yet, so no fee.
    # The fee is on the short's dollar value, which stays 50 while the price is flat.
    np.testing.assert_allclose(res.borrow_costs, [0.0, 0.005, 0.005])
    assert res.nav.iloc[-1] == pytest.approx(100.0 - res.borrow_costs.sum())
    longs = run(panel, [[0.5]] * 4, [True, False, False, False], borrow_fee=0.0252)
    assert longs.borrow_costs.sum() == 0.0  # longs never pay it


def test_flipping_from_long_to_short_trades_through_zero() -> None:
    panel = panel_from({"X": flat(4)}, {"X": flat(4)})
    res = run(panel, [[0.3], [0.3], [-0.3], [-0.3]], [True, True, True, False], allow_short=True)
    np.testing.assert_allclose(res.trades["X"], [0.3, 0.0, -0.6])
    np.testing.assert_allclose(res.weights["X"], [0.3, 0.3, -0.3])


def test_a_short_that_loses_more_than_the_account_stops_the_backtest() -> None:
    """Short 1 share (all of NAV 100) at 100; it closes at 210: NAV 200 - 210 = -10."""
    panel = panel_from({"X": [100, 100]}, {"X": [100, 210]})
    with pytest.raises(ValueError, match=r"NAV fell to -10\.00 at the close"):
        run(panel, [[-1.0], [-1.0]], [True, False], allow_short=True)


def test_a_gap_up_overnight_that_wipes_out_the_short_is_caught_at_the_open() -> None:
    """Hold the short overnight; the next open is 250: NAV 200 - 250 = -50 before any trade."""
    panel = panel_from({"X": [100, 100, 250]}, {"X": [100, 100, 250]})
    with pytest.raises(ValueError, match="at the open"):
        run(panel, [[-1.0]] * 3, [True, False, False], allow_short=True)


def test_run_backtest_long_short_holds_shorts_and_gross_run_pays_no_fee() -> None:
    panel = build_panel(
        make_panel_bars(D(2021, 1, 4), D(2023, 12, 29), seed=11),
        CAL,
        D(2021, 1, 1),
        D(2023, 12, 31),
    )
    config = make_config(constraints={"allow_short": True})
    net = run_backtest(config, panel, CAL)
    assert (net.weights.to_numpy() < 0).any()
    assert net.borrow_costs.sum() > 0
    assert (net.weights.abs().sum(axis=1) <= 1.0 + 0.05).all()  # gross cap, plus a little drift
    gross = run_backtest(config, panel, CAL, with_costs=False)
    assert gross.borrow_costs.sum() == 0.0
    long_only = run_backtest(make_config(), panel, CAL)
    assert long_only.borrow_costs.sum() == 0.0


# ---------------------------------------------------------------- full run


def test_run_backtest_end_to_end() -> None:
    panel = build_panel(
        make_panel_bars(D(2021, 1, 4), D(2023, 12, 29), seed=11),
        CAL,
        D(2021, 1, 1),
        D(2023, 12, 31),
    )
    config = make_config()
    net = run_backtest(config, panel, CAL)
    gross = run_backtest(config, panel, CAL, with_costs=False)
    assert net.nav.index[0] == pd.Timestamp("2022-01-03")
    assert net.costs.sum() > 0
    assert gross.costs.sum() == 0
    assert net.nav.iloc[-1] < gross.nav.iloc[-1]
    assert (net.weights.sum(axis=1) <= 1 + 1e-12).all()
    # Trades happen only on the session after a weekly decision.
    decide = pd.Series(rebalance_flags(panel.sessions, CAL, "weekly"), index=panel.sessions)
    after_decision = decide.shift(1, fill_value=False).loc[net.trades.index]
    assert not (net.turnover[~after_decision] > 0).any()
    assert (net.turnover[after_decision] > 0).any()
    # No limits in the config: nothing scaled or skipped.
    assert (net.turnover_scale == 1.0).all()
    assert not net.halted.any()


def test_run_backtest_applies_the_configs_limits() -> None:
    panel = build_panel(
        make_panel_bars(D(2021, 1, 4), D(2023, 12, 29), seed=11),
        CAL,
        D(2021, 1, 1),
        D(2023, 12, 31),
    )
    start = "2022-01-03"
    capped = run_backtest(
        make_config(backtest={"start": start, "max_daily_turnover": 0.1}), panel, CAL
    )
    first_build = capped.turnover.gt(0).idxmax()  # exempt (ADR 0002)
    assert capped.turnover[first_build] > 0.1
    assert (capped.turnover.drop(first_build) <= 0.1 + 1e-12).all()
    assert (capped.turnover_scale < 1.0).any()
    limited = run_backtest(
        make_config(backtest={"start": start, "max_order_weight": 0.05}), panel, CAL
    )
    assert limited.halted.any()
    assert (limited.trades.abs().to_numpy() <= 0.05 + 1e-12).all()


def test_cost_model_rejects_misaligned_series() -> None:
    with pytest.raises(ValueError, match="same symbols"):
        CostModel(
            rate=pd.Series(1e-4, index=["A", "B"]),
            commission_per_share=pd.Series([0.0, 0.05], index=["B", "A"]),
        )
