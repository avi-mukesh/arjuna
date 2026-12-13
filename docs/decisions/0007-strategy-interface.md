# 0007: Strategy interface: whole-history weights, schedule outside the strategy

- **Status:** accepted (engineering choice)
- **Date:** 2026-12-05

## Context

CLAUDE.md fixes the shape: `target_weights = strategy.target_weights(history_up_to_t,
current_weights, config)`, a pure function used unchanged in backtest, paper and live. Two
questions were open: how the backtest gets a target for every day without recomputing the whole
history each day, and where the weekly schedule and the no-trade band live.

## Decision

`strategies/base.py` defines a `Strategy` protocol with two methods:

- `weight_history(history, config) -> DataFrame`: targets for every session at once. Row $t$ may
  use only rows up to $t$. The backtest calls this once.
- `target_weights(history, current_weights, config) -> Series`: the last row of the above. The
  live runner calls this on history up to today.

They agree by construction, and two tests hold them to it: `test_target_weights_at_t_equals_the_history_row` and the
look-ahead guard (`strategy_trend_following` in `tests/test_no_lookahead.py`, including the
truncated-history check).

The strategy does **not** decide when to trade. The runner (PLAN.md §4 step 1) and the backtest
engine ask `TradingCalendar.is_rebalance_day`; the order planner applies the no-trade band.
`current_weights` stays in the signature for strategies that need it (e.g. turnover-aware ones);
trend following validates it but ignores it.

The panel's symbols must equal `config.universe.symbols`, in order; anything else raises.
`registry.get_strategy(config.strategy)` maps the config key to the strategy object.

## Consequences

- One full-history pass costs ~0.06 s on 12 ETFs × 5,500 sessions, so the backtest never needs a
  day-by-day loop for signals, and live recomputes from scratch each run (no state to corrupt).
- Live and backtest can't drift apart: the same function, and a test that the one-day answer
  equals the history row.
- Schedule changes (weekly vs monthly) don't touch strategy code.
