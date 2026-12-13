# 0009: Metrics conventions, benchmarks through the engine, a JSONL trial ledger

- **Status:** accepted (engineering choices)
- **Date:** 2026-12-05

## Context
PLAN.md §2 lists the metrics and §1 the benchmarks. CLAUDE.md requires every backtest to be
appended to the trial ledger, which PLAN.md placed in Phase 3. `arjuna backtest` (Phase 2) is
the first thing that runs backtests from the command line, so it needs the ledger now.

## Decision
- **Risk-free rate 0** in Sharpe and Sortino, because the engine pays 0% on cash; both sides of
  the comparison then make the same assumption. Sortino's downside deviation uses target 0
  and all observations.
- **Benchmarks run through `simulate`** with the universe's costs: SPY buys once and holds;
  60/40 SPY/IEF and the equal-weight universe rebalance monthly with no band.
- **The report** shows strategy net and gross (zero-cost rerun), the benchmarks, trading stats,
  worst drawdown, crisis windows, rolling 1-year Sharpe and the monthly table.
- **Trial ledger:** `research/trial_ledger.py`, one JSON object per line in
  `data/trial_ledger.jsonl` (local, gitignored, like the cache). Each line has the run id, config
  hash, dates, $n$, Sharpe, skew and excess kurtosis. $N$ for the deflated Sharpe ratio = distinct
  config hashes. Append-only; there is deliberately no `--no-ledger` flag.
- **Panel range:** `arjuna backtest` builds the panel from each symbol's earliest cached bar (for
  warm-up) to `backtest.end` or the latest bar; any gap halts (ADR 0005).

## Consequences
- Phase 3 builds sweeps and the deflated Sharpe ratio on this ledger rather than creating one.
- The ledger lives on one machine; Phase 5 moves it to S3/DynamoDB with the rest of the state.
- A run that fails (e.g. a data gap) records nothing, since it produced no result.
