"""The paper/live runner: plan after the close, submit after the open (ADR 0003, ADR 0017).

Most tests swap the strategy for fixed targets, so each one controls exactly what should be
traded; the last test runs the real trend strategy over two rebalances.
"""

from __future__ import annotations

import datetime as dt
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field, replace
from typing import Any
from zoneinfo import ZoneInfo

import pandas as pd
import pytest

import arjuna.live.runner as runner_module
from arjuna.config.schema import EnvironmentConfig, StrategyConfig
from arjuna.data.panel import PanelGapError, PricePanel, build_panel
from arjuna.execution.broker import Order, OrderRejectedError, Side
from arjuna.execution.sim import SimBroker
from arjuna.live.runner import RunHaltedError, Runner, latest_closed_session
from arjuna.risk.kill_switch import KillSwitch
from arjuna.storage.base import ExpectedPositions, InMemoryRunStore, StoreError
from tests.unit.bars_helpers import CAL, make_panel_bars
from tests.unit.broker_helpers import open_switch
from tests.unit.strategy_helpers import make_config

NY = ZoneInfo("America/New_York")
THU, FRI = dt.date(2026, 12, 3), dt.date(2026, 12, 4)  # FRI ends its week: a rebalance day
MON = dt.date(2026, 12, 7)
NEXT_FRI, NEXT_MON = dt.date(2026, 12, 11), dt.date(2026, 12, 14)
PANEL = build_panel(make_panel_bars(dt.date(2024, 1, 2), dt.date(2026, 12, 31)), CAL,
                    dt.date(2024, 1, 2), dt.date(2026, 12, 31))  # fmt: skip
PRICES = {"AAA": 100.0, "BBB": 50.0, "CCC": 25.0}
RISK: dict[str, Any] = {
    "max_order_notional": 50_000,
    "max_daily_turnover": 0.5,
    "initial_deployment_max_turnover": 1.0,
    "max_gross_leverage": 1.0,
    "reconcile_tolerance": 0.01,
}


def at(day: dt.date, hour: int, minute: int = 0) -> dt.datetime:
    """New York wall-clock time, as the runner's clock gives it (UTC)."""
    return dt.datetime.combine(day, dt.time(hour, minute), tzinfo=NY).astimezone(dt.UTC)


def load_history(decision: dt.date) -> PricePanel:
    return PANEL.up_to(decision)


def paper(**risk: Any) -> EnvironmentConfig:
    return EnvironmentConfig.model_validate(
        {"env": "paper", "broker": "sim", "risk": {**RISK, **risk}}
    )


@dataclass
class FixedStrategy:
    """Targets set by the test (the registry's strategy is swapped for this one)."""

    weights: dict[str, float]
    name: str = "fixed"

    def target_weights(
        self, history: PricePanel, current_weights: pd.Series, config: StrategyConfig
    ) -> pd.Series:
        return pd.Series({s: self.weights.get(s, 0.0) for s in history.symbols}, dtype=float)

    def weight_history(self, history: PricePanel, config: StrategyConfig) -> pd.DataFrame:
        raise NotImplementedError


@dataclass
class Clock:
    now: dt.datetime

    def __call__(self) -> dt.datetime:
        return self.now


@dataclass
class Alerts:
    sent: list[tuple[str, str]] = field(default_factory=list)

    def alert(self, subject: str, body: str) -> None:
        self.sent.append((subject, body))

    @property
    def subjects(self) -> list[str]:
        return [s for s, _ in self.sent]


class HookedBroker(SimBroker):
    """A SimBroker with hooks around each send, to make it fail like a real one might.

    Its orders fill at once, but ``unfinished`` can report them as still open for the next
    ``open_for`` checks, like orders a real broker hasn't filled yet.
    """

    before: Callable[[Order], None] | None = None
    after: Callable[[Order], None] | None = None
    open_for: int = 0

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.polls: list[list[str]] = []

    def unfinished(self, client_order_ids: Iterable[str]) -> list[str]:
        ids = list(client_order_ids)
        self.polls.append(ids)
        if self.open_for > 0:
            self.open_for -= 1
            return ids
        return []

    def _send(self, order: Order) -> None:
        if self.before is not None:
            self.before(order)
        super()._send(order)
        if self.after is not None:
            self.after(order)


@dataclass
class World:
    clock: Clock
    switch: KillSwitch
    broker: HookedBroker
    store: InMemoryRunStore
    alerts: Alerts
    strategy: FixedStrategy
    config: StrategyConfig = field(default_factory=make_config)
    env: EnvironmentConfig = field(default_factory=paper)

    def runner(self, **changes: Any) -> Runner:
        base = Runner(
            self.config,
            self.env,
            self.broker,
            self.switch,
            self.store,
            CAL,
            load_history,
            alerts=self.alerts,
            clock=self.clock,
            sleep=self.wait,
            run_id="test",
        )
        return replace(base, **changes)

    def wait(self, seconds: float) -> None:
        """The runner's sleep: time passes on the test clock."""
        self.clock.now += dt.timedelta(seconds=seconds)

    def hold(self, cash: float, positions: dict[str, float]) -> None:
        """Replace the account (and the broker with it)."""
        self.broker = HookedBroker(
            self.switch, cash=cash, positions=positions, prices=PRICES, clock=self.clock
        )

    def weights(self) -> dict[str, float]:
        return self.broker.account().weights()


@pytest.fixture
def world(monkeypatch: pytest.MonkeyPatch) -> World:
    strategy = FixedStrategy({"AAA": 0.3, "BBB": 0.2})
    monkeypatch.setattr(runner_module, "get_strategy", lambda name: strategy)
    clock = Clock(at(FRI, 17))
    switch = open_switch()
    broker = HookedBroker(switch, cash=100_000.0, prices=PRICES, clock=clock)
    return World(clock, switch, broker, InMemoryRunStore(), Alerts(), strategy)


def plan_then_submit(world: World, **submit: Any) -> runner_module.SubmitResult:
    world.clock.now = at(FRI, 17)
    assert world.runner().plan() is not None
    world.clock.now = at(MON, 9, 35)
    result = world.runner().submit(**submit)
    assert result is not None
    return result


# ------------------------------------------------------------------ the decision date


@pytest.mark.parametrize(
    ("now", "decision"),
    [
        (at(FRI, 15, 59), THU),  # before the close: Thursday is the latest complete session
        (at(FRI, 16, 0), FRI),
        (at(FRI, 23, 59), FRI),
        (at(dt.date(2026, 12, 5), 12), FRI),  # Saturday
        (at(MON, 9, 0), FRI),  # Monday morning, before the open
        (at(dt.date(2026, 11, 27), 13, 0), dt.date(2026, 11, 27)),  # early close at 13:00
        (at(dt.date(2026, 11, 27), 12, 59), dt.date(2026, 11, 25)),  # Thanksgiving before it
    ],
)
def test_the_decision_is_the_latest_closed_session(now: dt.datetime, decision: dt.date) -> None:
    assert latest_closed_session(CAL, now) == decision


# ------------------------------------------------------------------ plan


def test_not_a_rebalance_day_plans_nothing(world: World) -> None:
    world.clock.now = at(THU, 17)
    assert world.runner().plan() is None
    assert world.store.plans == {}
    assert world.alerts.sent == []


def test_the_plan_is_saved_for_the_next_session(world: World) -> None:
    result = world.runner().plan()
    assert result is not None
    record = world.store.plans[MON]
    assert result.record == record
    assert (record.decision_date, record.trade_date) == (FRI, MON)
    assert record.targets == {"AAA": 0.3, "BBB": 0.2, "CCC": 0.0}
    assert record.trade == ("AAA", "BBB")  # CCC: 0 held, 0 target, inside the band
    assert world.store.expected is not None
    assert world.store.expected.positions == {}


def test_the_band_leaves_small_moves_alone(world: World) -> None:
    world.hold(cash=70_500.0, positions={"AAA": 290.0, "BBB": 30.0})  # AAA 0.29, BBB 0.015
    world.store.expected = ExpectedPositions({"AAA": 290.0, "BBB": 30.0}, (), at(FRI, 1), "test")
    world.runner().plan()
    assert world.store.plans[MON].trade == ("BBB",)  # AAA is within 0.02 of its target


def test_an_engaged_kill_switch_halts_the_plan(world: World) -> None:
    world.switch.engage("test")
    with pytest.raises(RunHaltedError, match="kill switch engaged"):
        world.runner().plan()
    assert world.store.plans == {}
    assert world.alerts.subjects == ["HALT (paper): kill switch engaged or never set"]


def test_a_dry_run_notes_the_kill_switch_and_saves_nothing(world: World) -> None:
    world.switch.engage("test")
    world.clock.now = at(THU, 17)  # not a rebalance day either
    result = world.runner().plan(dry_run=True)
    assert result is not None
    assert len(result.notes) == 2
    assert "not a rebalance day" in result.notes[0]
    assert "kill switch" in result.notes[1]
    assert world.store == InMemoryRunStore()
    assert world.alerts.sent == []


def test_stale_data_halts(world: World) -> None:
    with pytest.raises(RunHaltedError, match="stale") as halted:
        world.runner(load_history=lambda d: PANEL.up_to(THU)).plan()
    assert "the latest bar is 2026-12-03, the decision needs 2026-12-04" in halted.value.detail
    assert world.store.plans == {}


def test_a_data_gap_halts(world: World) -> None:
    def gap(decision: dt.date) -> PricePanel:
        raise PanelGapError({"BBB": [THU]})

    with pytest.raises(RunHaltedError, match="price data problem"):
        world.runner(load_history=gap).plan()


def test_positions_with_no_record_halt_and_point_to_accept(world: World) -> None:
    world.hold(cash=98_500.0, positions={"AAA": 15.0})
    with pytest.raises(RunHaltedError, match="no record") as halted:
        world.runner().plan()
    assert "arjuna positions accept --env paper" in halted.value.detail
    assert world.store.expected is None


def test_a_mismatch_halts_and_trades_nothing(world: World) -> None:
    """As in the learning log (2026-12-07): $1,500 of unexplained shares on $100k is 0.015."""
    world.hold(cash=98_500.0, positions={"AAA": 15.0})
    world.store.expected = ExpectedPositions({}, (), at(THU, 17), "test")
    before = world.broker.account()
    with pytest.raises(RunHaltedError, match="don't match") as halted:
        world.runner().plan()
    assert "AAA: expected 0.000000 shares, broker has 15.000000 (gap 0.0150 of NAV)" in str(
        halted.value
    )
    assert world.broker.account() == before
    assert world.store.plans == {}
    assert world.alerts.subjects == ["HALT (paper): the broker's positions don't match the record"]


def test_a_store_error_halts(world: World) -> None:
    class Broken(InMemoryRunStore):
        def load_expected(self) -> ExpectedPositions | None:
            raise StoreError("malformed expected positions")

    with pytest.raises(RunHaltedError, match="can't be read or written"):
        world.runner(store=Broken()).plan()


def test_a_broker_that_cannot_be_read_halts(world: World) -> None:
    class Down(SimBroker):
        def account(self) -> Any:
            raise ConnectionError("broker unreachable")

    with pytest.raises(RunHaltedError, match="cannot read the broker account"):
        world.runner(broker=Down(world.switch, cash=0.0)).plan()


# ------------------------------------------------------------------ submit


def test_submit_sizes_from_the_open_and_records_before_sending(world: World) -> None:
    world.runner().plan()
    world.clock.now = at(MON, 9, 35)
    world.broker.set_prices({"AAA": 110.0, "BBB": 45.0})  # overnight moves

    def recorded_first(order: Order) -> None:
        ids = {o.client_order_id for b in world.store.batches.values() for o in b.orders}
        assert order.client_order_id in ids, "sent before it was recorded"

    world.broker.before = recorded_first
    result = world.runner().submit()
    assert result is not None
    assert result.sent == ("paper-20261207-AAA", "paper-20261207-BBB")
    assert [o.notional for o in result.plan.orders] == [30_000.0, 20_000.0]
    assert world.weights() == {"AAA": pytest.approx(0.3), "BBB": pytest.approx(0.2)}
    assert world.alerts.subjects == ["Rebalance sent (paper, 2026-12-07)"]


def test_no_plan_for_today_sends_nothing(world: World) -> None:
    world.clock.now = at(MON, 9, 35)
    assert world.runner().submit() is None
    assert world.broker.account().positions == ()


@pytest.mark.parametrize(
    ("now", "match"),
    [(at(MON, 9, 30), "too early"), (at(MON, 15, 31), "too late")],
)
def test_submit_outside_its_window_halts(world: World, now: dt.datetime, match: str) -> None:
    world.runner().plan()
    world.clock.now = now
    with pytest.raises(RunHaltedError, match=match):
        world.runner().submit()
    assert world.store.batches == {}
    assert world.broker.account().positions == ()


def test_a_dry_run_submit_outside_its_window_notes_it(world: World) -> None:
    world.runner().plan()
    world.clock.now = at(MON, 8)
    result = world.runner().submit(dry_run=True)
    assert result is not None
    assert "too early to submit: a real submit would stop here" in result.notes
    assert world.store.batches == {}


def test_replanning_after_orders_went_out_halts(world: World) -> None:
    """A re-plan would see a part-traded account and could change what a retry trades."""
    world.runner().plan()
    world.clock.now = at(MON, 9, 35)
    world.runner().submit()
    saved = world.store.plans[MON]
    with pytest.raises(RunHaltedError, match="orders for 2026-12-07 were already sent"):
        world.runner().plan()
    assert world.store.plans[MON] == saved
    dry = world.runner().plan(dry_run=True)
    assert dry is not None
    assert "orders for 2026-12-07 were already sent: a real plan would stop here" in dry.notes


def test_a_config_changed_since_the_plan_halts(world: World) -> None:
    world.runner().plan()
    world.clock.now = at(MON, 9, 35)
    changed = make_config(rebalance={"band": 0.03})
    with pytest.raises(RunHaltedError, match="config changed"):
        world.runner(config=changed).submit()
    assert world.broker.account().positions == ()


def test_the_kill_switch_engaged_overnight_halts_the_submit(world: World) -> None:
    world.runner().plan()
    world.switch.engage("overnight news")
    world.clock.now = at(MON, 9, 35)
    with pytest.raises(RunHaltedError, match="kill switch engaged"):
        world.runner().submit()
    assert world.store.batches == {}


def test_a_breached_limit_sends_nothing(world: World) -> None:
    world.runner().plan()
    world.clock.now = at(MON, 9, 35)
    with pytest.raises(RunHaltedError, match="pre-trade checks") as halted:
        world.runner(env=paper(max_order_notional=25_000)).submit()
    assert "buy AAA for 30,000.00 is above the 25,000.00 order limit" in halted.value.detail
    assert world.store.batches == {}
    assert world.broker.account().positions == ()


def test_the_turnover_cap_scales_every_trade(world: World) -> None:
    world.strategy.weights = {"AAA": 0.25, "BBB": 0.25, "CCC": 0.25}
    result = plan_then_submit(world)
    assert result.plan.turnover_scale == pytest.approx(0.5 / 0.75)
    assert sum(world.weights().values()) == pytest.approx(0.5, abs=1e-6)


def test_initial_deployment_uses_the_one_off_cap_and_alerts(world: World) -> None:
    world.strategy.weights = {"AAA": 0.25, "BBB": 0.25, "CCC": 0.25}
    result = plan_then_submit(world, initial_deployment=True)
    assert result.plan.turnover_scale == 1.0
    assert sum(world.weights().values()) == pytest.approx(0.75, abs=1e-6)
    assert world.alerts.subjects == [
        "Initial deployment (paper)",
        "Rebalance sent (paper, 2026-12-07)",
    ]


def test_initial_deployment_with_positions_held_halts(world: World) -> None:
    world.hold(cash=99_000.0, positions={"AAA": 10.0})
    world.store.expected = ExpectedPositions({"AAA": 10.0}, (), at(THU, 17), "test")
    world.runner().plan()
    world.clock.now = at(MON, 9, 35)
    with pytest.raises(RunHaltedError, match="pre-trade checks") as halted:
        world.runner().submit(initial_deployment=True)
    assert "--initial-deployment refused" in halted.value.detail
    assert "Initial deployment (paper)" not in world.alerts.subjects


def test_a_refused_order_stops_the_rest(world: World) -> None:
    def refuse_aaa(order: Order) -> None:
        if order.symbol == "AAA":
            raise OrderRejectedError("symbol not tradable")

    world.broker.before = refuse_aaa
    with pytest.raises(RunHaltedError, match="refused an order") as halted:
        plan_then_submit(world)
    assert "not sent ['paper-20261207-AAA', 'paper-20261207-BBB']" in halted.value.detail
    assert world.broker.account().positions == ()


def test_the_kill_switch_engaged_mid_batch_stops_the_rest(world: World) -> None:
    world.broker.after = lambda order: world.switch.engage("pulled mid-batch")
    with pytest.raises(RunHaltedError, match="mid-rebalance") as halted:
        plan_then_submit(world)
    assert "sent ['paper-20261207-AAA']; not sent ['paper-20261207-BBB']" in halted.value.detail
    assert set(world.weights()) == {"AAA"}


def sell_ccc_buy_aaa_bbb(world: World) -> None:
    """Hold 400 CCC ($10,000 of a $100,000 NAV); the targets sell it all and buy AAA and BBB."""
    world.hold(cash=90_000.0, positions={"CCC": 400.0})
    world.store.expected = ExpectedPositions({"CCC": 400.0}, (), at(THU, 17), "test")
    world.strategy.weights = {"AAA": 0.2, "BBB": 0.1}


def test_the_buys_wait_until_the_sells_have_filled(world: World) -> None:
    """In a cash account a buy sent before the sells fill can be refused for cash (ADR 0018)."""
    sell_ccc_buy_aaa_bbb(world)
    world.broker.open_for = 2  # the CCC sell is still open at the first two checks
    sent: list[tuple[str, dt.datetime]] = []
    world.broker.before = lambda order: sent.append((order.symbol, world.clock.now))
    result = plan_then_submit(world)
    assert [symbol for symbol, _ in sent] == ["CCC", "AAA", "BBB"]
    assert world.broker.polls == [["paper-20261207-CCC"]] * 3
    assert sent[1][1] - sent[0][1] == dt.timedelta(seconds=10)  # two waits of 5 seconds
    assert result.sent == ("paper-20261207-CCC", "paper-20261207-AAA", "paper-20261207-BBB")


def test_buys_alone_wait_for_nothing(world: World) -> None:
    plan_then_submit(world)
    assert world.broker.polls == []


def test_sells_that_dont_fill_in_time_halt_before_the_buys(world: World) -> None:
    sell_ccc_buy_aaa_bbb(world)
    world.broker.open_for = 1_000
    with pytest.raises(RunHaltedError, match="the sells haven't filled") as halted:
        plan_then_submit(world)
    detail = halted.value.detail
    assert "still open after 2 minutes: ['paper-20261207-CCC']" in detail
    assert "Sent: ['paper-20261207-CCC']; already sent earlier: []" in detail
    assert "buys not sent: ['paper-20261207-AAA', 'paper-20261207-BBB']" in detail
    assert world.clock.now == at(MON, 9, 37)
    assert world.broker.account().positions == ()  # CCC sold, nothing bought
    [batch] = world.store.batches.values()
    assert [o.symbol for o in batch.orders] == ["CCC", "AAA", "BBB"]  # all recorded first

    world.broker.open_for = 0  # the sell has filled: a retry sends the buys
    world.clock.now = at(MON, 9, 45)
    result = world.runner().submit()
    assert result is not None
    assert result.sent == ("paper-20261207-AAA", "paper-20261207-BBB")
    assert world.weights() == {"AAA": pytest.approx(0.2), "BBB": pytest.approx(0.1)}


def test_a_failed_check_on_the_sells_halts_before_the_buys(world: World) -> None:
    sell_ccc_buy_aaa_bbb(world)

    def down(client_order_ids: Iterable[str]) -> list[str]:
        raise ConnectionError("broker unreachable")

    world.broker.unfinished = down  # type: ignore[method-assign]
    with pytest.raises(RunHaltedError, match="cannot check whether the sells") as halted:
        plan_then_submit(world)
    assert "buys not sent: ['paper-20261207-AAA', 'paper-20261207-BBB']" in halted.value.detail


def test_an_untradable_symbol_halts_before_anything_is_sent(world: World) -> None:
    world.broker.untradable = lambda symbols: {"BBB": "not fractionable"}  # type: ignore[method-assign]
    with pytest.raises(RunHaltedError, match="pre-trade checks failed") as halted:
        plan_then_submit(world)
    assert halted.value.detail == "BBB: not fractionable"
    assert world.store.batches == {}
    assert world.broker.account().positions == ()


def test_a_retry_after_a_lost_reply_sends_nothing_twice(world: World) -> None:
    """AAA reached the broker but the reply was lost; BBB was never sent. Retry the submit."""

    def lose_the_reply(order: Order) -> None:
        world.broker.after = None
        raise ConnectionError("connection reset")

    world.broker.after = lose_the_reply
    with pytest.raises(RunHaltedError, match="sending an order failed") as halted:
        plan_then_submit(world)
    assert "A retry is safe" in halted.value.detail
    assert set(world.weights()) == {"AAA"}

    world.clock.now = at(MON, 9, 50)
    world.broker.set_prices({"AAA": 101.0})  # AAA is now a little over target: a small sell
    result = world.runner().submit()
    assert result is not None
    assert (result.already_sent, result.sent) == (("paper-20261207-AAA",), ("paper-20261207-BBB",))
    assert {p.symbol: p.qty for p in world.broker.account().positions}["AAA"] == 300.0  # once
    assert world.weights() == {
        "AAA": pytest.approx(0.302, abs=1e-3),
        "BBB": pytest.approx(0.2, abs=2e-3),
    }
    [batch] = world.store.batches.values()
    assert [o.symbol for o in batch.orders] == ["AAA", "BBB"]


def test_a_retry_counts_what_was_already_traded_against_the_cap(world: World) -> None:
    """Without that, a retry could trade up to another full cap on the same day."""
    world.strategy.weights = {"AAA": 0.4, "BBB": 0.4}  # 0.8 of turnover: scaled to 0.5

    def fail_bbb(order: Order) -> None:
        if order.symbol == "BBB":
            world.broker.before = None
            raise ConnectionError("timeout")

    world.broker.before = fail_bbb
    with pytest.raises(RunHaltedError):
        plan_then_submit(world)
    assert world.weights()["AAA"] == pytest.approx(0.25)

    world.clock.now = at(MON, 9, 50)
    result = world.runner().submit()
    assert result is not None
    assert result.sent == ("paper-20261207-BBB",)
    assert result.already_sent == ("paper-20261207-AAA",)  # its small top-up shares AAA's id
    assert "orders sent earlier today traded 0.2500 of NAV" in result.notes
    assert sum(world.weights().values()) <= 0.5 + 1e-6


def test_a_passed_in_plan_is_for_dry_runs_only(world: World) -> None:
    planned = world.runner().plan(dry_run=True)
    assert planned is not None
    with pytest.raises(ValueError, match="only for dry runs"):
        world.runner().submit(plan=planned.record)
    result = world.runner().submit(plan=planned.record, dry_run=True)
    assert result is not None
    assert len(result.plan.orders) == 2
    assert world.store == InMemoryRunStore()
    assert world.broker.account().positions == ()


# ------------------------------------------------------------------ settling fills


def test_fills_count_provisionally_until_the_close_then_for_good(world: World) -> None:
    plan_then_submit(world)
    world.clock.now = at(MON, 12)  # the batch may still fill: counted, not saved
    assert world.runner().plan(dry_run=True) is not None
    assert world.store.expected is not None
    assert world.store.expected.applied == ()

    world.clock.now = at(NEXT_FRI, 17)  # Monday's close has passed: applied for good
    assert world.runner().plan() is not None
    expected = world.store.expected
    assert expected is not None
    assert expected.applied == (MON,)
    assert expected.note == "fills of 2026-12-07 applied"
    held = {p.symbol: p.qty for p in world.broker.account().positions}
    assert dict(expected.positions) == pytest.approx(held)


def test_a_finished_batchs_fills_are_saved_for_the_shortfall_report(world: World) -> None:
    plan_then_submit(world)
    assert world.store.fills == {}  # the day's orders may still fill until the close
    world.clock.now = at(NEXT_FRI, 17)
    world.runner().plan(dry_run=True)
    assert world.store.fills == {}  # a dry run saves nothing
    world.runner().plan()
    [(trade_date, fills)] = world.store.fills.items()
    assert trade_date == MON
    assert [(f.symbol, f.side, f.qty) for f in fills] == [
        ("AAA", Side.BUY, 300.0),
        ("BBB", Side.BUY, 400.0),
    ]


def test_fills_are_saved_before_the_record_so_a_crash_between_resaves_them(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    plan_then_submit(world)
    world.clock.now = at(NEXT_FRI, 17)
    saved = world.store.save_expected

    def crash(expected: ExpectedPositions) -> None:
        raise StoreError("disk full")

    monkeypatch.setattr(world.store, "save_expected", crash)
    with pytest.raises(RunHaltedError, match="can't be read or written"):
        world.runner().plan()
    assert list(world.store.fills) == [MON]  # saved before the record
    assert MON not in world.store.load_expected().applied  # type: ignore[union-attr]
    world.store.fills.clear()
    monkeypatch.setattr(world.store, "save_expected", saved)
    world.runner().plan()  # the batch is still unapplied, so its fills are fetched again
    assert list(world.store.fills) == [MON]
    assert MON in world.store.load_expected().applied  # type: ignore[union-attr]


def test_fills_are_applied_once_however_often_the_plan_runs(world: World) -> None:
    plan_then_submit(world)
    world.clock.now = at(NEXT_FRI, 17)
    world.runner().plan()
    first = world.store.expected
    world.runner().plan()  # e.g. rerun by hand
    assert world.store.expected is not None
    assert first is not None
    assert world.store.expected.positions == first.positions


def test_an_unexpected_trade_by_hand_halts_the_next_plan(world: World) -> None:
    plan_then_submit(world)
    world.broker.submit(Order("by-hand", "CCC", Side.BUY, notional=2_000.0))
    world.clock.now = at(NEXT_FRI, 17)
    with pytest.raises(RunHaltedError, match="don't match") as halted:
        world.runner().plan()
    assert "CCC: expected 0.000000 shares, broker has 80.000000" in halted.value.detail


# ------------------------------------------------------------------ accepting positions


def test_accept_copies_the_broker_and_alerts(world: World) -> None:
    world.hold(cash=98_500.0, positions={"AAA": 15.0})
    record = world.runner().accept_positions("  moved shares in from another account ")
    assert dict(record.positions) == {"AAA": 15.0}
    assert record.note == "accepted from the broker: moved shares in from another account"
    assert world.store.expected == record
    assert world.alerts.subjects == ["Expected positions accepted (paper)"]
    assert world.runner().plan() is not None  # reconciles now


def test_accept_needs_a_reason(world: World) -> None:
    with pytest.raises(ValueError, match="say why"):
        world.runner().accept_positions("  ")
    assert world.store.expected is None


def test_accept_waits_until_the_day_orders_are_done(world: World) -> None:
    plan_then_submit(world)
    with pytest.raises(ValueError, match="may still fill"):
        world.runner().accept_positions("checked")
    world.clock.now = at(MON, 16, 1)
    record = world.runner().accept_positions("checked")
    assert record.applied == (MON,)  # the broker's shares already include Monday's fills


# ------------------------------------------------------------------ end to end


def test_two_rebalances_with_the_real_strategy() -> None:
    """Plan, submit, settle, plan, submit: every reconcile passes and the book follows."""
    clock = Clock(at(FRI, 17))
    switch = open_switch()
    broker = SimBroker(switch, cash=100_000.0, prices=PRICES, clock=clock)
    store = InMemoryRunStore()
    alerts = Alerts()
    config = make_config()

    def runner() -> Runner:
        return Runner(config, paper(), broker, switch, store, CAL, load_history,
                      alerts=alerts, clock=clock)  # fmt: skip

    for decision, trade in ((FRI, MON), (NEXT_FRI, NEXT_MON)):
        clock.now = at(decision, 17)
        planned = runner().plan()
        assert planned is not None
        assert planned.record.trade_date == trade
        last = PANEL.close.loc[pd.Timestamp(decision)]
        broker.set_prices({s: float(p) for s, p in last.items()})
        clock.now = at(trade, 9, 35)
        result = runner().submit(initial_deployment=decision == FRI)
        assert result is not None
        assert result.sent
        weights = broker.account().weights()
        if result.plan.turnover_scale == 1.0:
            for symbol in planned.record.trade:
                target = planned.record.targets[symbol]
                assert weights.get(symbol, 0.0) == pytest.approx(target, abs=1e-4)
        else:
            assert result.plan.turnover == pytest.approx(0.5, abs=1e-4)
    assert store.expected is not None
    assert store.expected.applied == (MON,)
    assert not [s for s in alerts.subjects if s.startswith("HALT")]
