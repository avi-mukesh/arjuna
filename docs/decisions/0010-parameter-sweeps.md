# 0010: Parameter sweeps on the command line, one ledger line per grid point

- **Status:** accepted (engineering choices)
- **Date:** 2026-12-05

## Context
PLAN.md §3 asks for a sweep over any config path(s) with a Sharpe heatmap. The grid values have
to come from somewhere, and every grid point is a backtest that must reach the trial ledger.

## Decision
- **Values on the command line:** `--param PATH=YAML_LIST`, e.g.
  `--param 'rebalance.band=[0.01, 0.02, 0.03]'`. The list is parsed as YAML, so nested lists
  (`signal.lookbacks=[[63, 126, 252], [21, 63, 126, 252]]`) and strings work. No schema change,
  and a grid is visible in the shell history and the log. One or two parameters only (a row or a
  heatmap); duplicated values or paths are errors.
- **Overrides re-validate:** each point is the base config dumped to a dict, the paths set, and
  `StrategyConfig` validated again, so an out-of-range value fails exactly as it would in YAML.
  Unknown paths and whole sections are errors. `universe.*` can't be swept (the panel is loaded
  once for the universe).
- **Validate the whole grid before running any of it,** so a bad value records nothing.
- **Ledger:** every point is appended with `kind: "sweep"` and its own config hash, as it runs.
  A point equal to the base config has the base's hash, so it isn't a new trial.
- **Net of costs only;** no benchmarks or gross run per point (they don't change across the grid).
- **Plateau metric:** each cell's neighbourhood Sharpe (mean over the cell and its adjacent cells,
  NaN ignored, clipped at edges), shown as a second heatmap with the best cell and best
  neighbourhood.
- Sequential runs: one real backtest takes ≈ 0.2 s, so a 25-point grid takes ≈ 5 s.

## Consequences
- `arjuna sweep` and `arjuna backtest` share the panel loader in `cli.py`.
- Walk-forward (next slice) can reuse `with_overrides` and `run_sweep` to choose parameters
  in-sample.
