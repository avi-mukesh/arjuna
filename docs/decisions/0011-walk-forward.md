# 0011: Walk-forward by calendar year, from one backtest per grid config

- **Status:** accepted (engineering choices)
- **Date:** 2026-12-05

## Context
PLAN.md §3 asks for rolling or anchored train/test windows, choosing parameters in-sample,
applying them out-of-sample, stitching the OOS returns and reporting OOS/IS Sharpe.

## Decision
- **Calendar-year folds.** Test windows are whole calendar years (the last may be partial);
  train windows are the `train_years` years before (`rolling`) or every year from the first
  (`anchored`). Years come from the trading sessions in the returns, so only real sessions count.
- **Choose by net Sharpe** over the training years; ties go to the earlier grid point.
- **One backtest per grid config,** reused across folds: the strategy is a pure function of
  history, so a config's returns in year Y don't depend on which config ran before. The only
  thing not modelled is the switch itself (one extra rebalance when the choice changes), which
  the report states with the number of switches.
- **Base config alongside:** the un-tuned config over the same OOS years, so the report answers
  "does tuning help?" and not just "how much did the IS Sharpe shrink?".
- **Ledger:** each grid run is recorded as `sweep` (same hashes as an equivalent sweep, so no
  double counting), the base run as `backtest`, and the stitched OOS track as `walkforward`
  with a hash of the procedure (base config hash, grid, window, train years).
- **CLI:** `arjuna walkforward CONFIG --param PATH=YAML_LIST [--param ...] --window
  anchored|rolling --train-years 5`.

## Consequences
- Fast: 25 configs over 19 years take ≈ 5 s.
- Charging switch costs exactly would need the engine to change band and targets mid-run; not
  worth it while switches are rare.
