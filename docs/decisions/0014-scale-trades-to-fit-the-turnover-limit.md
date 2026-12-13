# 0014: Scale trades down to fit the daily turnover limit

- **Status:** accepted (Avi, 2026-12-05). Implemented in Phase 4 slice 2 (order planner and
  pre-trade checks) and slice 2b (backtest engine). Exits exempted from the order-size check
  on 2026-12-06 (below).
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
**(B).** If a rebalance's planned turnover $T = \sum \lvert \text{order notional} \rvert / \text{NAV}$
is above `max_daily_turnover` $L$, every order in it is multiplied by the same factor $f = L / T$. The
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
  $f \times$ the shares held, so it can never oversell, and the rest goes at the next rebalance (a
  full exit always trades).

## Settled in slice 2b (2026-12-06)
- **Where the backtest reads the limits from (Avi):** the strategy YAML, as fractions of NAV:
  `backtest.max_daily_turnover: 0.5` and `backtest.max_order_weight: 0.25`. They're part of the
  config hash and can be swept, and a test checks they still match paper.yaml at the $100,000
  starting capital. A fixed $25,000 would have shrunk to about 0.09 of NAV as the backtest grew
  to about $265,000. When unset they're left out of the hash, so configs from before them keep
  their ledger hash.
- **The first build from cash is exempt from the turnover cap** in the backtest, as ADR 0002
  exempts it live. That's only the same while paper's initial-deployment cap is at least
  `max_gross_leverage`; a test checks it.
- **Exits are exempt from the order-size check (Avi), in live and in the backtest.** This
  reverses the slice 2 decision for exits. Every rebalance the limit halted on 2008 to 2026
  was a full exit, selling a position held at the 25% cap that had drifted just above 0.25 of
  NAV (TIP, IEF, UUP, once SPY). The $25,000 limit equals the largest position, so the halt
  blocked risk-reducing exits. It also repeated week after week (up to 3 weeks running), since
  the position stayed too big to sell. Its effect on the backtest (Sharpe +0.04 without the
  turnover cap) was mostly luck: it kept TIP through March 2020, which then recovered. An exit
  is a share-count sell and can only sell what's held (the oversell check), so the limit still
  guards buys and dollar sells.
- **Measured** (2008-01-02 to 2026-11-20, net of costs):

  | Turnover cap | Order limit | Sharpe | Turnover | Costs | Scaled / halted |
  |---|---|---|---|---|---|
  | none | none | 0.758 | 13.9x a year | $19,840 | 0 / 0 |
  | 0.5 | none | 0.761 | 13.0x | $18,534 | 144 / 0 |
  | 0.5 | 0.25, exits halted (slice 2) | 0.783 | 12.8x | $18,950 | 146 / 6 |
  | 0.5 | 0.25, exits exempt (adopted) | 0.761 | 13.0x | $18,534 | 144 / 0 |

  The cap costs nothing measurable: the scaled weeks trade a median 80% of their plan and
  finish a week later, and the trend signals (1 to 12 month lookbacks) barely move in a week.
  It also saves about 7% of trading costs, because some postponed trades are never needed.

## Consequences
- In heavy weeks the portfolio reaches its targets over two or more rebalances. The backtest
  measures what that costs.
- The turnover check can no longer stop a runaway rebalance on its own; that job falls to the
  order-size, leverage and reconciliation checks.
- With positions capped at 0.25 and exits exempt, the order limit never binds in the backtest.
  It's purely a tripwire for errors, such as a buy sized from a wrong NAV.
