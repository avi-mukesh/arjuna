# 0013: Short positions in the backtest engine, as a research option

- **Status:** accepted (engineering). Using shorts in the strategy: **no, long/flat for now** (Avi, 2026-12-05).
- **Date:** 2026-12-05

## Context
Avi asked what shorting would add. The strategy already produced short weights when
`constraints.allow_short` was true, but the engine rejected negative targets (long/flat cash
account, PLAN.md §1). Measuring needed the engine to model shorts.

## Decision
- `simulate(..., allow_short=False, borrow_fee=0.0)`. With `allow_short` negative targets are
  allowed; otherwise they're an error as before. `run_backtest` passes
  `config.constraints.allow_short` and `config.backtest.borrow_fee`.
- A short is a negative weight under the existing formulas, so price moves and dividends work
  unchanged (a short pays the dividend). Proceeds sit in cash at 0%.
- **Borrow fee:** new `backtest.borrow_fee` (annual fraction of short value, default 0.005),
  charged at each open as $\text{short value} \times \text{borrow fee} / 252$, before trading, and reported as
  `BacktestResult.borrow_costs`. The gross (zero-cost) run charges no borrow fee.
- The buy scaling still keeps the *net* book $\le$ `max_gross` (cash $\ge 0$). Gross exposure is
  bounded by the targets' $\sum \lvert w \rvert$ cap; drift can take it slightly above (1.16 at most on real data).
- Benchmarks stay long-only.
- The look-ahead guard has a long/short backtest case.

## Consequences
- Adding `backtest.borrow_fee` changed every config's hash (ADR 0001), so the base config was
  counted as a new trial once (ledger $N$ 28 → 29), plus the long/short run (→ 30).
- `configs/strategies/trend_multi_asset.yaml` keeps `allow_short: false`. Turning it on changes
  the strategy spec and the live risk profile, and needs a broker route for shorts (margin
  account, futures or CFDs); that's a separate decision for Avi.
