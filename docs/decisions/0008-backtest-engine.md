# 0008: Backtest engine: two-leg days, band at the decision close, full exits, cash limits

- **Status:** accepted (exit rule: Avi, 2026-12-05; the rest are engineering choices)
- **Date:** 2026-12-05

## Context
PLAN.md §1 fixes the timing (decide at the close of $t$, fill at the open of $t+1$), the weekly
schedule, the 2% band and per-asset costs. The engine also needs rules PLAN.md doesn't give:
how a day is split, which holding the band is judged against, what happens to small leftover
positions, and how to stay within cash. Concept: docs/concepts/backtest-engine.md.

## Decision
- **Weights, not shares.** Live orders are fractional notional orders (ADR 0003), so the engine
  tracks weights and NAV. No lot rounding or min-notional rule here; the order planner has those.
- **Two legs per day.** Overnight returns (with dividends and splits) go to the old weights,
  intraday returns to the new ones. Weights drift every day; nothing trades between decisions.
- **Band judged at the decision close, trade sized at the open.** This mirrors the live runner:
  the plan job sees the close, and the submit job recomputes notionals from NAV at the open.
- **Full exits always trade** (target 0, holding $\ne 0$), even inside the band (Avi, 2026-12-05).
- **No borrowing.** If buys would push the sum of weights over `max_gross_leverage` after costs,
  all buys that day are scaled by one factor $f \in [0, 1]$, solved in closed form. The cap limits
  buys only; nothing is sold to undo drift. At 1.0 that still guarantees cash $\ge 0$; a cap below
  1.0 could be exceeded by drift until the next trade.
- **Costs** = (half_spread + slippage + `backtest.extra_slippage_bps`) bps + commission/share,
  paid from cash. extra_slippage defaults to 2 bps until Phase 7 measures the real gap.
- **Long/flat only.** Negative targets raise; shorting would need borrow costs and margin.
- **Cash earns 0%.** Simple and conservative. Revisit if rates matter to the comparison.
- **Gross vs net:** `run_backtest(..., with_costs=False)` reruns with zero costs; the report
  compares the two for the cost drag.

## Consequences
- Day $t$ uses only targets up to $t-1$ and prices up to $t$. The engine is in the look-ahead guard,
  and a separate test pins the one-day timing the scramble test can't see.
- A full 2008–2026 run (12 ETFs) takes ~0.15 s, so sweeps can afford thousands of runs.
- Turnover is ~14×/yr on real data. That's the strategy's targets, not the engine (see concept
  note). The band and the exit rule are where Phase 3 will look first.
