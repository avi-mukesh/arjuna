"""The paper/live runner: two scheduled steps around the overnight gap (PLAN.md section 4,
ADR 0003, ADR 0017).

**plan**, after the decision close:

1. The decision date is the latest completed session. Not a rebalance day: nothing to do.
2. Kill switch engaged: halt.
3. Settle and reconcile: apply the fills of finished order batches to the expected positions,
   then compare the broker with them. A gap above ``reconcile_tolerance`` halts.
4. Price history up to the decision close (a gap or stale data halts), the strategy's target
   weights, and the band's choice of symbols to trade (``choose_trades``).
5. Save the plan for the next session.

**submit**, after the next open (about 09:31 New York time):

1. Load today's plan. Before the open, within 30 minutes of the close, or with a strategy
   config that changed since the plan: halt.
2. Kill switch, settle and reconcile again.
3. Size the orders from the account as it is now (``plan_orders``), then the pre-trade checks
   (``check_orders``, and the broker's own: every symbol tradable and fractionable). Any
   breach halts. On a retry, what the earlier attempt traded counts against the day's
   turnover cap.
4. Record the orders, then send them one at a time; the broker checks the kill switch before
   each. Sells go first, and the buys wait until the sells have filled, so the buys never
   need cash that hasn't arrived yet (ADR 0018). An order the broker already has (same id)
   counts as sent, so retrying a failed submit is safe: it builds the same ids (ADR 0016).
   The first refused order stops the rest.

A halt alerts and raises ``RunHaltedError``; nothing after it runs. A dry run does every step but
saves and sends nothing, and reports (rather than stops for) the kill switch and the schedule.
"""

from __future__ import annotations

import datetime as dt
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from typing import NoReturn
from zoneinfo import ZoneInfo

import pandas as pd
import structlog

from arjuna.config.loader import config_hash
from arjuna.config.schema import EnvironmentConfig, StrategyConfig
from arjuna.data.calendar import TradingCalendar
from arjuna.data.panel import PricePanel
from arjuna.data.provider import DataError
from arjuna.execution.broker import (
    AccountSnapshot,
    Broker,
    DuplicateOrderError,
    Fill,
    Order,
    OrderRejectedError,
    Side,
)
from arjuna.execution.order_planner import (
    OrderPlan,
    choose_trades,
    plan_orders,
    rebalance_order_prefix,
)
from arjuna.live.alerts import Alerter, LogAlerter
from arjuna.live.reconcile import apply_fills, reconcile
from arjuna.risk.kill_switch import KillSwitch, KillSwitchEngagedError
from arjuna.risk.limits import RiskLimitBreachError, check_orders, turnover_limit
from arjuna.storage.base import ExpectedPositions, OrderBatch, PlanRecord, RunStore, StoreError
from arjuna.strategies.registry import get_strategy

log = structlog.get_logger(__name__)

NEW_YORK = ZoneInfo("America/New_York")
SUBMIT_AFTER_OPEN = pd.Timedelta(minutes=1)
"""Orders are sized from prices after the open, never from the previous close (ADR 0003)."""
SUBMIT_BEFORE_CLOSE = pd.Timedelta(minutes=30)
"""Too close to the close, a day order might not fill before it expires."""
TURNOVER_EPSILON = 1e-6
"""Fraction of NAV. Less cap than this left over is none."""
SELL_FILL_WAIT = pd.Timedelta(minutes=2)
"""How long the buys wait for the sells to fill before the run halts (ADR 0018)."""
POLL_SECONDS = 5.0
"""Between checks on the sells: about 12 requests a minute per sell, well inside Alpaca's
rate limit."""


def _utc_now() -> dt.datetime:
    return dt.datetime.now(dt.UTC)


def latest_closed_session(calendar: TradingCalendar, now: dt.datetime) -> dt.date:
    """The most recent session whose close is at or before ``now`` (timezone-aware)."""
    stamp = pd.Timestamp(now)
    day = stamp.tz_convert(NEW_YORK).date()
    if calendar.is_session(day) and stamp >= calendar.session_close(day):
        return day
    return calendar.previous_session(day)


class RunHaltedError(RuntimeError):
    """The run stopped on purpose (and alerted). Nothing after the halt ran."""

    def __init__(self, subject: str, detail: str) -> None:
        self.subject = subject
        self.detail = detail
        super().__init__(f"{subject}: {detail}")


@dataclass(frozen=True)
class PlanResult:
    record: PlanRecord
    account: AccountSnapshot
    """The account at the decision close, as the band saw it."""
    notes: tuple[str, ...]
    """What a dry run noticed but didn't stop for (schedule, kill switch)."""


@dataclass(frozen=True)
class SubmitResult:
    plan: OrderPlan
    account: AccountSnapshot
    """The account the orders were sized from."""
    sent: tuple[str, ...]
    """Ids sent in this run."""
    already_sent: tuple[str, ...]
    """Ids the broker already had: sent by an earlier attempt at this rebalance."""
    notes: tuple[str, ...]


@dataclass(frozen=True)
class Runner:
    config: StrategyConfig
    env: EnvironmentConfig
    broker: Broker
    kill_switch: KillSwitch
    store: RunStore
    calendar: TradingCalendar
    load_history: Callable[[dt.date], PricePanel]
    """Price history up to and including the given session."""
    alerts: Alerter = field(default_factory=LogAlerter)
    clock: Callable[[], dt.datetime] = _utc_now
    sleep: Callable[[float], None] = time.sleep
    run_id: str = ""

    # ------------------------------------------------------------------ the two steps

    def plan(self, *, dry_run: bool = False) -> PlanResult | None:
        """After the decision close: save which symbols trade at the next open, and their
        targets. Returns None when it isn't a rebalance day (a dry run plans anyway)."""
        notes: list[str] = []
        now = self._now()
        decision = latest_closed_session(self.calendar, now)
        if not self.calendar.is_rebalance_day(decision, self.config.rebalance.frequency):
            if not dry_run:
                log.info("not_a_rebalance_day", decision_date=str(decision))
                return None
            notes.append(f"{decision} is not a rebalance day: the scheduled runner would skip it")
        trade_date = self.calendar.next_session(decision)
        if any(b.trade_date == trade_date for b in self._store(self.store.load_batches)):
            # Re-planning now would see a part-traded account and could change what a retry
            # of the submit trades.
            if not dry_run:
                self._halt(
                    f"orders for {trade_date} were already sent",
                    "the plan they came from stays as it is; to finish the rebalance, retry "
                    "`--step submit`",
                )
            notes.append(f"orders for {trade_date} were already sent: a real plan would stop here")
        self._check_kill_switch(dry_run, notes)
        account = self._account()
        expected, _ = self._settle(now, account, save=not dry_run)
        self._reconcile(expected, account)
        history = self._history(decision)

        weights = account.weights()
        symbols = list(history.symbols)
        current = pd.Series([weights.get(s, 0.0) for s in symbols], index=symbols, dtype=float)
        try:
            strategy = get_strategy(self.config.strategy)
            raw = strategy.target_weights(history, current, self.config)
            targets = {str(s): float(w) for s, w in raw.items()}
            trade = choose_trades(targets, account, self.config.rebalance.band)
        except (ValueError, KeyError) as exc:
            self._halt("cannot compute the targets", str(exc))
        record = PlanRecord(
            decision_date=decision,
            trade_date=trade_date,
            targets=targets,
            trade=tuple(sorted(trade)),
            config_hash=config_hash(self.config),
            run_id=self.run_id,
            created_at=now.to_pydatetime(),
        )
        if not dry_run:
            self._store(lambda: self.store.save_plan(record))
            log.info(
                "plan_saved",
                decision_date=str(decision),
                trade_date=str(record.trade_date),
                trade=list(record.trade),
            )
        return PlanResult(record, account, tuple(notes))

    def submit(
        self,
        *,
        dry_run: bool = False,
        initial_deployment: bool = False,
        plan: PlanRecord | None = None,
    ) -> SubmitResult | None:
        """After the open: size today's planned trades from the account now, check them, send
        them. Returns None when there's nothing to do (not a session, no plan for today).

        ``plan`` is only for dry runs (plan and size in one go); a real submit loads today's.
        """
        notes: list[str] = []
        now = self._now()
        if plan is not None and not dry_run:
            raise ValueError("a plan is passed in only for dry runs; a submit loads today's plan")
        if plan is None:
            today = now.tz_convert(NEW_YORK).date()
            if not self.calendar.is_session(today):
                log.info("not_a_session", date=str(today))
                return None
            plan = self._store(lambda: self.store.load_plan(today))
            if plan is None:
                log.info("no_plan_for_today", date=str(today))
                return None
            self._check_window(today, now, dry_run, notes)
            if plan.config_hash != config_hash(self.config):
                self._halt(
                    "the strategy config changed since the plan",
                    f"the plan for {plan.trade_date} was made with config {plan.config_hash[:12]}, "
                    f"now it is {config_hash(self.config)[:12]}. Nothing sent; the next plan "
                    "uses the new config.",
                )

        self._check_kill_switch(dry_run, notes)
        account = self._account()
        expected, provisional = self._settle(now, account, save=not dry_run)
        self._reconcile(expected, account)
        limits = self.env.risk
        try:
            cap = turnover_limit(limits, account, initial_deployment=initial_deployment)
        except RiskLimitBreachError as exc:
            self._halt("pre-trade checks failed", "\n".join(exc.breaches))
        # A retry: what the earlier attempt already traded today counts against today's cap.
        done = sum(f.notional for f in provisional.get(plan.trade_date, ())) / account.nav
        if done:
            notes.append(f"orders sent earlier today traded {done:.4f} of NAV")
            if not cap - done > TURNOVER_EPSILON:
                self._halt(
                    "today's turnover cap is used up",
                    f"orders sent earlier today traded {done:.4f} of NAV; the cap is {cap}. "
                    "Nothing more sent.",
                )
        try:
            order_plan = plan_orders(
                plan.targets,
                plan.trade,
                account,
                max_gross=min(
                    self.config.constraints.max_gross_leverage, limits.max_gross_leverage
                ),
                max_turnover=cap - done,
                order_prefix=rebalance_order_prefix(self.env.env.value, plan.trade_date),
            )
        except ValueError as exc:
            self._halt("cannot size the orders", str(exc))
        try:
            check_orders(
                order_plan,
                account,
                limits,
                universe=self.config.universe.symbols,
                initial_deployment=initial_deployment,
            )
        except RiskLimitBreachError as exc:
            self._halt("pre-trade checks failed", "\n".join(exc.breaches))
        self._check_tradable(order_plan.orders)
        if initial_deployment:
            message = f"turnover cap {cap} of NAV for this rebalance (ADR 0002)"
            if dry_run:
                notes.append(f"initial deployment: {message}")
            else:
                self.alerts.alert(f"Initial deployment ({self.env.env.value})", message)
        if dry_run:
            return SubmitResult(order_plan, account, (), (), tuple(notes))

        sent, already = self._send_batch(plan.trade_date, order_plan.orders)
        self.alerts.alert(
            f"Rebalance sent ({self.env.env.value}, {plan.trade_date})",
            f"{len(sent)} orders sent, {len(already)} already sent earlier; "
            f"turnover {order_plan.turnover:.4f} of NAV {order_plan.nav:,.2f}",
        )
        return SubmitResult(order_plan, account, sent, already, tuple(notes))

    def accept_positions(self, reason: str) -> ExpectedPositions:
        """A human's decision that the broker's positions are right: copy them into the record.

        Used for the first run on an account that already holds shares, or after a
        reconciliation halt has been investigated. The runner never calls this itself
        (CLAUDE.md rule 6).
        """
        reason = reason.strip()
        if not reason:
            raise ValueError("say why the broker's positions are being accepted")
        now = self._now()
        account = self._account()
        batches = self._store(self.store.load_batches)
        unfinished = [b.trade_date for b in batches if now < self._close(b.trade_date)]
        if unfinished:
            raise ValueError(f"orders for {unfinished} may still fill: accept after that close")
        record = ExpectedPositions(
            positions={p.symbol: p.qty for p in account.positions},
            applied=tuple(sorted({b.trade_date for b in batches})),
            updated_at=now.to_pydatetime(),
            note=f"accepted from the broker: {reason}",
        )
        self._store(lambda: self.store.save_expected(record))
        held = ", ".join(f"{s} {q:.6f}" for s, q in sorted(record.positions.items())) or "nothing"
        self.alerts.alert(
            f"Expected positions accepted ({self.env.env.value})", f"{reason}\nNow: {held}"
        )
        return record

    # ------------------------------------------------------------------ steps' parts

    def _halt(self, subject: str, detail: str) -> NoReturn:
        self.alerts.alert(f"HALT ({self.env.env.value}): {subject}", detail)
        log.error("run_halted", subject=subject, detail=detail)
        raise RunHaltedError(subject, detail)

    def _store[T](self, action: Callable[[], T]) -> T:
        try:
            return action()
        except (StoreError, OSError) as exc:
            self._halt("the run's records can't be read or written", repr(exc))

    def _now(self) -> pd.Timestamp:
        now = pd.Timestamp(self.clock())
        if now.tzinfo is None:
            raise ValueError("the clock must give timezone-aware times")
        return now.tz_convert("UTC")

    def _close(self, session: dt.date) -> pd.Timestamp:
        return self.calendar.session_close(session)

    def _check_window(
        self, today: dt.date, now: pd.Timestamp, dry_run: bool, notes: list[str]
    ) -> None:
        earliest = self.calendar.session_open(today) + SUBMIT_AFTER_OPEN
        latest = self._close(today) - SUBMIT_BEFORE_CLOSE
        if now < earliest:
            subject = "too early to submit"
            detail = (
                f"orders are sized from prices after the open (ADR 0003); not before {earliest}"
            )
        elif now > latest:
            subject = "too late to submit"
            detail = (
                f"after {latest}, a day order might not fill. Nothing sent; today's rebalance is "
                "skipped and the next plan starts afresh."
            )
        else:
            return
        if dry_run:
            notes.append(f"{subject}: a real submit would stop here")
            return
        self._halt(subject, detail)

    def _check_kill_switch(self, dry_run: bool, notes: list[str]) -> None:
        if self.kill_switch.is_engaged():
            if dry_run:
                notes.append(
                    "the kill switch is engaged or has never been set: a real run would stop here"
                )
                return
            self._halt(
                "kill switch engaged or never set",
                "nothing planned or sent. Disengage it with "
                "`arjuna kill-switch disengage --reason ...` once it's safe.",
            )

    def _account(self) -> AccountSnapshot:
        try:
            return self.broker.account()
        except Exception as exc:  # any broker failure: we can't see the account, so stop
            self._halt("cannot read the broker account", repr(exc))

    def _check_tradable(self, orders: Sequence[Order]) -> None:
        symbols = sorted({o.symbol for o in orders})
        if not symbols:
            return
        try:
            problems = self.broker.untradable(symbols)
        except Exception as exc:
            self._halt("cannot check the symbols at the broker", repr(exc))
        if problems:
            self._halt(
                "pre-trade checks failed",
                "\n".join(f"{s}: {why}" for s, why in sorted(problems.items())),
            )

    def _fills(self, batch: OrderBatch) -> list[Fill]:
        try:
            return self.broker.fills([o.client_order_id for o in batch.orders])
        except Exception as exc:
            self._halt(f"cannot read the fills of {batch.trade_date}", repr(exc))

    def _settle(
        self, now: pd.Timestamp, account: AccountSnapshot, *, save: bool
    ) -> tuple[dict[str, float], dict[dt.date, list[Fill]]]:
        """The expected positions to reconcile against now.

        A batch whose trade day has closed is finished (day orders end at the close), so its
        fills go into the record for good, saved in one write with the list of applied dates.
        The fills themselves are saved first, for the shortfall report (ADR 0019); a crash in
        between only means they are fetched and saved again next time. Today's batch may still
        fill: its fills so far count for this comparison only. Returns the expected positions
        and those provisional fills, by trade date.
        """
        record = self._store(self.store.load_expected)
        batches = self._store(self.store.load_batches)
        changed = False
        if record is None:
            if account.positions:
                held = sorted(p.symbol for p in account.positions)
                self._halt(
                    "no record of expected positions",
                    f"the broker holds {held}. Check the account, then run "
                    f"`arjuna positions accept --env {self.env.env.value} --reason ...`",
                )
            record = ExpectedPositions({}, (), now.to_pydatetime(), "started from an empty account")
            changed = True
        final = dict(record.positions)
        applied = set(record.applied)
        newly: dict[dt.date, list[Fill]] = {}
        provisional: dict[dt.date, list[Fill]] = {}
        for batch in batches:
            if batch.trade_date in applied:
                continue
            fills = self._fills(batch)
            if now >= self._close(batch.trade_date):
                final = apply_fills(final, fills)
                applied.add(batch.trade_date)
                newly[batch.trade_date] = fills
            else:
                provisional[batch.trade_date] = fills
        if save:
            for trade_date, fills in newly.items():
                self._save_fills(trade_date, fills)
        if (changed or newly) and save:
            note = f"fills of {', '.join(map(str, newly))} applied" if newly else record.note
            updated = ExpectedPositions(final, tuple(sorted(applied)), now.to_pydatetime(), note)
            self._store(lambda: self.store.save_expected(updated))
        pending = [f for fills in provisional.values() for f in fills]
        return apply_fills(final, pending), provisional

    def _save_fills(self, trade_date: dt.date, fills: list[Fill]) -> None:
        self._store(lambda: self.store.save_fills(trade_date, fills))

    def _reconcile(self, expected: dict[str, float], account: AccountSnapshot) -> None:
        try:
            mismatches = reconcile(expected, account, self.env.risk.reconcile_tolerance)
        except ValueError as exc:  # NAV <= 0
            self._halt("cannot reconcile", str(exc))
        if mismatches:
            self._halt(
                "the broker's positions don't match the record",
                "\n".join(m.describe() for m in mismatches)
                + "\nNothing was traded. Find out why; if the broker is right, run "
                f"`arjuna positions accept --env {self.env.env.value} --reason ...`",
            )

    def _history(self, decision: dt.date) -> PricePanel:
        try:
            history = self.load_history(decision)
        except DataError as exc:  # includes PanelGapError (ADR 0005)
            self._halt("price data problem", str(exc))
        last = history.sessions[-1].date() if len(history.sessions) else None
        if last != decision:
            self._halt(
                "price data is stale",
                f"the latest bar is {last}, the decision needs {decision}: "
                "run `arjuna data update` first",
            )
        return history

    def _send_batch(
        self, trade_date: dt.date, orders: Sequence[Order]
    ) -> tuple[tuple[str, ...], tuple[str, ...]]:
        """Record the orders (merged with any earlier attempt's), then send them: the sells,
        then, once those have filled, the buys."""
        batches = self._store(self.store.load_batches)
        earlier = next((b.orders for b in batches if b.trade_date == trade_date), ())
        known = {o.client_order_id for o in earlier}
        batch = OrderBatch(
            trade_date, (*earlier, *(o for o in orders if o.client_order_id not in known))
        )
        self._store(lambda: self.store.save_batch(batch))

        sells = [o for o in orders if o.side is Side.SELL]
        ordered = [*sells, *(o for o in orders if o.side is Side.BUY)]
        sent: list[str] = []
        already: list[str] = []
        for i, order in enumerate(ordered):
            unsent = [o.client_order_id for o in ordered[i:]]
            if sells and i == len(sells):  # the first buy
                self._wait_for_sells([o.client_order_id for o in sells], sent, already, unsent)
            try:
                self.broker.submit(order)
            except DuplicateOrderError:
                log.info("order_already_sent", client_order_id=order.client_order_id)
                already.append(order.client_order_id)
                continue
            except KillSwitchEngagedError:
                self._halt("kill switch engaged mid-rebalance", f"sent {sent}; not sent {unsent}")
            except OrderRejectedError as exc:
                self._halt(
                    "the broker refused an order",
                    f"{order.client_order_id}: {exc}. Sent before it: {sent}; not sent {unsent}",
                )
            except Exception as exc:  # e.g. a network error: it may or may not have arrived
                self._halt(
                    "sending an order failed",
                    f"{order.client_order_id}: {exc!r}. Sent before it: {sent}. A retry is safe: "
                    "the same ids can't be sent twice.",
                )
            sent.append(order.client_order_id)
        return tuple(sent), tuple(already)

    def _wait_for_sells(
        self, ids: list[str], sent: list[str], already: list[str], unsent: list[str]
    ) -> None:
        """Wait until none of these sells can fill any more, or halt after ``SELL_FILL_WAIT``.

        A sell refused or cancelled after it was accepted also counts as finished: if its cash
        is then missing, the buy that needed it is refused and the run halts.
        """
        deadline = self._now() + SELL_FILL_WAIT
        progress = f"Sent: {sent}; already sent earlier: {already}; buys not sent: {unsent}."
        pending = ids
        while True:
            try:
                pending = self.broker.unfinished(pending)
            except Exception as exc:
                self._halt(
                    "cannot check whether the sells have filled",
                    f"{exc!r}. {progress} A retry is safe.",
                )
            if not pending:
                return
            if self._now() >= deadline:
                minutes = SELL_FILL_WAIT.total_seconds() / 60
                self._halt(
                    "the sells haven't filled",
                    f"still open after {minutes:g} minutes: {pending}. {progress} Once they fill, "
                    "a retry sends the buys.",
                )
            log.info("waiting_for_sells", open=pending)
            self.sleep(POLL_SECONDS)
