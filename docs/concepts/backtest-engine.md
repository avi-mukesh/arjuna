# Backtest engine: timing, drift, the no-trade band, costs

**Code:** `src/arjuna/backtest/engine.py`, `costs.py` · **Tests:** `tests/unit/test_engine.py`,
`tests/test_no_lookahead.py` (`backtest`) · **Decision record:** ADR 0008

## Intuition
A backtest replays history day by day and asks: *if we had run this strategy then, holding what
we would actually have held, paying what we would actually have paid, what would the account be
worth?* The traps are all about doing something the real account couldn't: trading on a price
before it exists, holding weights you never traded to, or trading for free.

## The day, in three legs
Targets are decided at the close of a rebalance day (the last session of the week) and filled at
the next open. For each session $t$, with $h$ the weights held at the previous close, $O_t$ and
$C_t$ the raw open and close, $D_t$ the dividend and $K$ the split factor:

1. **Overnight**, old weights: $r_{\text{on}} = K (O_t + D_t) / C_{t-1} - 1$ (the dividend goes
   to whoever held at the previous close).
2. **Trade at the open** (only after a decision): move the band-selected assets to target.
3. **Intraday**, new weights: $r_{\text{id}} = C_t / O_t - 1$.

So the NAV at the open is

```math
\text{NAV}_{\text{open}} = \text{NAV} \cdot \left(1 + \sum_i h_i\, r_{\text{on},i}\right),
```

and, once trading and costs leave $\text{NAV}'_{\text{open}}$ and weights $h'$, the NAV at the close is

```math
\text{NAV}_{\text{close}} = \text{NAV}'_{\text{open}} \cdot \left(1 + \sum_i h'_i\, r_{\text{id},i}\right).
```

**Worked (learning log 2026-11-26):** hold 50%, close 100, open 98, close 99, rebalance to 100%.
Overnight −2% on half → NAV 99, holding $0.49/0.99 = 0.495$; buy 0.505 at the open; intraday
$\times 99/98$ → **100.01**. A naive close-to-close backtest says 99.00.

## Drift
Between trades, weights move with prices:

```math
h'_i = \frac{h_i (1 + r_i)}{1 + \sum_j h_j r_j}
```

Cash is the "asset" with $r = 0$. **Worked:** 50% SPY, +10% in a week → $0.55/1.05 = 0.524$.
Rebalancing back to 0.50 sells 0.024. An engine that assumes weights sit at target every day is really backtesting
*daily rebalancing for free*. It misses these trades and their costs, and it trims winners every
day (five days of +1.92%: +5.00% held, +4.90% reset daily).

## The no-trade band
Trade asset $i$ only if $\lvert \text{target}_i - \text{holding}_i \rvert \gt 0.02$, judged at the decision close (what the live
planner sees), **or if the target is 0 and the holding isn't** (a full exit always trades).
Traded assets go to their target at the open; the rest keep their drifted weight.
**Worked:** IEF target 0.24 → 0.25 → 0.24 → 0.25: one trade (the entry) with the band, four
without. Without the exit rule, a 0.015 holding with target 0 would never be sold.

## Costs and cash
Each trade pays, with the spread and slippage rates in bps,

```math
\text{cost} = \frac{\text{half spread} + \text{slippage} + \text{extra slippage}}{10\,000} \times \text{notional} + \text{commission} \times \text{shares}.
```

extra_slippage (2 bps) covers live fills a few minutes after the official open (ADR 0003).
**Worked:** buy $50 at $100 with 2.5 bps + $0.01/share = 3.5 bps → $0.0175.
Costs come out of cash. If a buy would take total weights above 1.0 (borrowing), all buys that
day are scaled down by one factor. Cash earns 0%.

## Real data (12 ETFs, 2008-01-02 to 2026-11-20, sign signal, 2× overlay cap)
Development check only. The trial ledger (Phase 3) will record runs properly.

| | CAGR | vol | CAGR/vol | max drawdown |
|---|---|---|---|---|
| strategy, net of costs | 5.3% | 7.1% | 0.74 | −11.8% |
| strategy, no costs | 5.9% | 7.1% | 0.83 | −11.3% |
| SPY buy-and-hold | 10.6% | 19.7% | 0.54 | −51.9% |

- Crises: 2008 +8.7% (SPY −36.8%); Feb–Mar 2020 −5.6% (SPY −33.7%); 2022 −1.7% (SPY −18.2%).
- **Turnover ~14× NAV a year** (~207 trades/yr), costing ~0.65%/yr. It comes from the targets
  themselves: the weekly target vector moves a median 0.26. Worth attacking in Phase 3 (band
  width, signal type, overlay smoothing) before trusting the net number.
- Average invested 86%; the rest is cash at 0%, which understates returns when rates are high.

## Assumptions
- Fills at the official open (+2 bps), in any size, with no market impact. Fine at our size.
- Costs are fixed bps, the same in calm and panicked markets (they widen in crises).
- Cash earns nothing; no borrow, no margin, no shorting.
- Dividends are reinvested at the open on the ex-date, not the close (a difference of about $10^{-5}$).

## How it breaks
- **Look-ahead in timing:** using the close of $t$ to trade at the open of $t$. The scramble test
  can't see a leak inside the same day; `test_fill_at_the_open_uses_the_previous_close_target`
  does.
- **Optimistic costs:** spreads widen exactly when trend followers trade most (crashes).
- **Survivorship:** we test ETFs that exist today; that's mild for broad index ETFs.
- **Overfitting by rerunning:** every backtest is a trial. Running variations until one looks good
  inflates the Sharpe ratio, which is why the trial ledger and deflated Sharpe ratio exist.

## Reference
Bailey, Borwein, López de Prado & Zhu (2014), "Pseudo-Mathematics and Financial Charlatanism:
The Effects of Backtest Overfitting on Out-of-Sample Performance", *Notices of the AMS* 61(5).
