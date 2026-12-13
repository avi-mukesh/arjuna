# 0012: Deflated Sharpe ratio from the ledger, shown on every backtest

- **Status:** accepted (engineering choices)
- **Date:** 2026-12-05

## Context
PLAN.md §3: the DSR uses N from the trial ledger plus the skew and kurtosis of returns. It
also needs the spread of Sharpe across trials, which PLAN.md doesn't specify.

## Decision
- **$N$** = distinct config hashes in the ledger (all kinds: backtest, sweep, walkforward).
- **Spread $s$** = sample standard deviation of the trials' annual Sharpes, one per distinct hash
  (its latest run), NaN dropped from $s$ but still counted in $N$. One trial: $s = 0$, so
  $\mathrm{SR}^\ast = 0$ and DSR = PSR. Trials are compared as recorded, even when their periods
  differ (walk-forward OOS years, a sweep over `backtest.start`); regime differences then widen $s$. A filter by
  period or kind can come later if that bites.
- **Normal maths** from `statistics.NormalDist` in the standard library; no SciPy dependency.
- Sharpe ratios inside the formulas are **daily** (annual / $\sqrt{252}$); the report shows annual ones.
- **Where it shows:** `arjuna backtest` prints a DSR section after recording the run, so the
  current run is in $N$. Both $P(\text{true Sharpe} \gt 0)$ and the DSR are shown, so the cost of selection
  is visible.

## Consequences
- The DSR of a config falls as the ledger grows. Re-running an old config later can give a
  lower DSR than before; that's intended.
- A second strategy family will need a ledger filter (by strategy name) so its trials don't
  inflate $s$ for this one.
