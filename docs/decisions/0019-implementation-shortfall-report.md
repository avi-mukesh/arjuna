# 0019: The implementation-shortfall report

- **Status:** accepted, before the first paper rebalance (Avi asked for it, 2026-12-08).
  Engineering choices below.
- **Date:** 2026-12-08

## Context
PLAN.md section 4 names the tracking-error report the key output of paper trading: real fills
against the prices the backtest assumes. ADR 0003 left the post-open slippage allowance
(`backtest.extra_slippage_bps`, 2 bp) to be calibrated from it in Phase 7. The runner fetched
fills from the broker to settle batches but didn't keep them.

## Decision
- **Fills are saved** when a batch is settled (after its trade day's close), in the run store:
  `fills/YYYY-MM-DD.json` locally. They are saved before the expected positions, so a crash in
  between only means fetching and saving them again. Dry runs save nothing.
- **Yardstick: the official open** of the trade date, from the price cache: the price the
  backtest trades at. Not the decision close, because the backtest already includes the
  overnight move (docs/concepts/implementation-shortfall.md).
- **Per fill:** $s \times (\text{fill} - \text{open}) / \text{open} \times 10{,}000$ bp, with
  $s = +1$ for a buy and $-1$ for a sell; positive is a cost.
- **Summary:** dollar-weighted (dollars lost against the open / dollars traded at the open),
  next to the backtest's modelled cost for the same fills (`backtest/costs.py`: half spread +
  slippage + extra slippage + commission), weighted the same way.
- **`arjuna shortfall --env paper`** reads only the saved fills and the price cache: no broker,
  no keys. A fill waits until its trade day's bar is cached (`arjuna data update` the next
  morning). Under 30 fills it says they're too few to judge by.
- It's a report, not a backtest, so it isn't recorded in the trial ledger.

## Consequences
- **When fills appear:** a batch is settled by the next real run that gets past the
  rebalance-day check, i.e. the next rebalance's plan step (a plan on any other day stops
  before settling). So the fills of Mon 14 Dec 2026 are saved by the plan step on Mon 21 Dec
  and measured from then on. Phase 5's daily job can settle sooner.
- Calibrating `extra_slippage_bps` needs hundreds of fills to resolve a couple of bp; months of
  paper can catch a large error, not fine-tune.
- Batches adopted with `arjuna positions accept` have no saved fills and are left out.
- Phase 5 runs it daily and stores the result; Phase 6 shows it on the orders page.
