# Order planning: from target weights to orders

## Intuition
The strategy says "hold 20% of NAV in SPY". The broker needs "buy $2,000 of SPY". In between,
the order planner decides four things: whether to trade at all (the no-trade band), how much
(all the way to target), how to stay inside the cash and the risk limits, and how to word each
order (dollars, or shares for a full exit). Then the pre-trade checks either pass the whole plan
or halt it.

## The steps
Notation: NAV $N$, held weight $w_i$ (market value / $N$), target $g_i$, band $b$, turnover
limit $L$.

1. **Choose, at the decision close:** trade asset $i$ if $\lvert g_i - w_i \rvert \gt b$, or if
   $g_i = 0$ and $w_i \ne 0$ (a full exit always trades).
   *Worked (learning log Q1):* $18,000 of SPY in $100,000 is a weight of 0.18. With target 0.20
   and band 0.02 the gap equals the band, so on paper nothing trades. In floats 0.20 − 0.18 is
   0.020000000000000018, so the code trades. The backtest and the planner call the same
   function (`portfolio/rebalance.py`), so they agree either way.
2. **Size, after the next open,** from the account as it is then: $\Delta_i = g_i - w_i$ for each
   chosen asset.
3. **Fit the buys into the cash:** with $H$ invested, $S$ sold and $B$ bought (as fractions of
   NAV), every buy is multiplied by $f_b = \min\left(1,\ (\text{max gross} - H + S) / B\right)$.
4. **Fit the turnover limit (ADR 0014):** if $T = \sum_i \lvert \Delta_i \rvert \gt L$, every trade
   is multiplied by $f = L / T$.
   *Worked:* from cash, targets 0.4, 0.3 and 0.2 give $T = 0.9$. With $L = 0.5$, $f = 0.556$, so
   the buys are $22,222.22, $16,666.66 and $11,111.11. The rest follows at the next rebalance.
   The backtest applies the same rule. On 2008 to 2026 it scaled 144 of 898 rebalances (median
   $f = 0.80$), and the Sharpe went from 0.758 to 0.761: the delay costs about what the trades it
   avoids would have cost.
5. **Word the orders:** a full exit sells $f \times$ the shares held (never a dollar amount; see
   below); every other trade is $\lvert \Delta_i \rvert \times N$ in dollars, rounded *down* to
   whole cents. Orders under $1 are dropped, and sells go first so their cash is there for the
   buys.
6. **Check:** any order above `max_order_notional` (except an exit: it can only sell what's
   held), a symbol outside the whitelist, a sell of
   something not held or of more than is held (in shares or in dollars), turnover or gross exposure above the limits, or a plan sized for a
   different NAV **halts the whole rebalance**. Nothing is adjusted at this stage.

**Why a full exit is in shares (learning log Q2):** hold 15 TLT at $100 and plan "sell $1,500".
If TLT opens at $102, that sells 14.71 shares and leaves 0.29 ($30). If it opens at $98, it's
15.31 shares, more than you own, and a cash account rejects it. "Sell 15 shares" is right at any
price.

## Assumptions
- Prices when the orders are sized (just after the open) are close to the fill prices.
- Sells fill before the buys need their cash.
- Trading costs show up in the fill price (Alpaca charges no commission), so the live buy fit
  uses zero cost rates. The backtest charges explicit costs.

## How it breaks
- **Edges are decided by rounding noise.** That's harmless only while backtest and live share
  the rule. Two copies of the rule could disagree.
- **Fully invested, prices move against you:** if the buys use every cent and a sell fills a
  little lower than planned, the last buy can be short of cash and gets rejected. The rebalance
  halts and alerts.
- **Scaling slows the strategy down.** In a heavy week the book reaches its targets over two or
  more rebalances. In a fast crash that also means de-risking more slowly, because exits are
  scaled too.
- **Dust:** drifts worth less than $1 never trade.

## Reference
Davis, M. H. A. and Norman, A. R. (1990), "Portfolio selection with transaction costs",
*Mathematics of Operations Research* 15(4). With costs proportional to the amount traded, the
best policy has a no-trade region around the target. It trades only to the *edge* of that region,
not to the target. Arjuna trades to target: fewer, larger trades, and simpler to reason about.
