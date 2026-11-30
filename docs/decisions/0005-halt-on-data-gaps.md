# 0005: Halt on data gaps instead of trading around them

- **Status:** accepted (Avi, 2026-11-30)
- **Date:** 2026-11-30

## Context

The price panel never forward-fills, so a missing session is NaN. The momentum signal needs every
return in each lookback window (PLAN.md §1). A single missing bar therefore makes the 252-day
lookback NaN for 252 sessions: the asset is forced to weight 0 for about a year. In live trading,
a vendor glitch would sell the whole position the next day. Decision (a) in PLAN.md §1 covered
assets too new to have full history, not gaps in the middle of an asset's history.

Options considered:
- **Span the gap:** take each lookback return from the total-return index at its two endpoints.
  The move between closes is known, but a dividend paid on the missing day would be silently lost.
- **Halt and alert:** refuse to build the panel and fix the data.

## Decision

Halt and alert. `build_panel` raises `PanelGapError`, a `DataError`, if any symbol is missing a
session after its first bar. That includes data that stops before the panel's end date, such as a
cache not updated today. Rows before an asset's first bar stay NaN: that's "not listed yet", not a gap.

- Backtest/sweep/walk-forward: the run fails with the symbols and first missing dates.
- Live/paper runner: halt without trading and alert (PLAN.md §4 step 3).
- The fix is a data fix: `arjuna data update` (with `--refresh` if the vendor has filled the row),
  then check `arjuna data status`.

## Consequences

- Nothing is ever traded on invented or partial data. Failing loudly matches the reconcile rule.
- A gap the vendor never fills blocks all runs until it is handled by hand. That will need a
  deliberate, recorded override (e.g. a reviewed patch to the cached bar), never an automatic fill.
- Today's Tiingo data for all 12 ETFs has no gaps, so this costs nothing now.
- `momentum_signal` still returns NaN across a gap: a second line of defence if a gap ever
  reaches it some other way.
