# 0014: Scale trades down to fit the daily turnover limit

- **Status:** accepted (Avi, 2026-12-05). Implemented in Phase 4 slice 2 (order planner and
  pre-trade checks) and in the backtest engine.
- **Date:** 2026-12-05

## Context
`risk.max_daily_turnover` is 0.5 of NAV in paper and live. Checked against the backtest's own
rebalances (base config, 2008 to 2026), **16% of weekly rebalances trade more than 0.5** (142 of
889; median 0.25, worst week 1.23). The targets themselves jump that much (vol targeting and
the correlation overlay move several weights at once), so these are real rebalances, not errors.

If the check simply rejected them, live trading would skip about one week in six. Live would
then no longer be the strategy that was backtested.

Options considered:
- **(A) Halt the rebalance and alert.** Strictest, but live drifts from the backtest every
  skipped week.
- **(B) Scale every order down by one factor until the total fits.**
- **(C) Raise the limit** (e.g. to 1.0). That weakens a risk limit, and the check would then
  catch only very large errors.

## Decision
**(B).** If a rebalance's planned turnover T (the sum of |order notional| / NAV) is above
`max_daily_turnover` L, every order in it is multiplied by the same factor f = L / T. The
part not traded happens at later rebalances, because the band compares the new targets with
what is actually held.

The **backtest applies the same rule** with the same limit, so backtest and live stay the same
strategy and the cost of the cap shows up in the backtest's Sharpe.

The limit stays at 0.5. Scaling handles big *legitimate* weeks. The other checks still halt
on errors: `max_order_notional`, `max_gross_leverage`, the symbol whitelist and
reconciliation. The initial deployment from cash keeps its own cap (ADR 0002).

## Settled in slice 2
- **An order above `max_order_notional` after scaling halts the whole rebalance and alerts**
  (Avi, 2026-12-05). The order-size check stays a hard tripwire for errors. On the 2008 to 2026
  backtest it would have stopped 6 of 890 rebalances, about one every three years (largest
  order 0.26 of NAV against the 0.25 limit, mostly TIP, IEF and UUP). This count came from a
  later run on one more day of data, hence 890 rather than 889. Both counts include the first
  rebalance from cash, which ADR 0002 exempts from the normal turnover cap. The backtest models a
  halt by skipping that rebalance.
- **Full exits are scaled like every other order but stay share counts:** a scaled exit sells
  f × the shares held, so it can never oversell, and the rest goes at the next rebalance (a
  full exit always trades).
- Where the backtest reads the limits from: slice 2b, which adds the scaling and the halt to
  the engine.

## Consequences
- In heavy weeks the portfolio reaches its targets over two or more rebalances. The backtest
  measures what that costs.
- The turnover check can no longer stop a runaway rebalance on its own; that job falls to the
  order-size, leverage and reconciliation checks.
