# Short selling: what it adds to trend following, and what it costs

**Code:** `src/arjuna/backtest/engine.py` (`allow_short`, `borrow_fee`) · **Tests:**
`tests/unit/test_engine.py` (shorts section), `tests/test_no_lookahead.py`
(`backtest_long_short`) · **Decision record:** ADR 0013

## Intuition
To **short** is to borrow shares you don't own, sell them, and buy them back later to return.
You gain if the price falls and lose if it rises. Example: borrow and sell 10 shares at $100
($1,000). At $90 you buy them back for $900 (+$100); at $150 it costs $1,500 (−$500, with no
upper limit in principle).

Trend followers short because trends go both ways: a long/short book can *earn* in a sell-off,
where a long/flat one can at best sit in cash. That's where their reputation for "crisis alpha"
and positive skew comes from. The price is that most assets drift **up** over time (equities,
and bonds for much of 2008 to 2020 — investors are paid a premium to hold them), so shorts on
brief dips get run over when the trend resumes (a *whipsaw*).

## Formulas
- A short is a negative weight $w \lt 0$. The same daily return formulas apply, so the P&L is
  $w \times r$: a +10% day on $w = -0.5$ costs 5% of NAV.
- **Dividends:** the lender still gets them, so the short pays them. The total-return formula
  already does this: $(O_t + D_t)/C_{t-1} - 1$ (open plus dividend over the previous close),
  times a negative weight.
  Worked: short 0.2 of $100,000 at $100; a $0.30 dividend is +0.3%, × −0.2 = −0.06% = −$60.
- **Borrow fee:** an annual rate on the value borrowed, charged each session:
  $\text{fee} = \text{short value} \times \text{borrow fee} / 252$. At 0.5% a year on an average
  0.27 of NAV short, that's ≈ 0.14% of NAV a year. At 3% (hard to borrow) it would be ≈ 0.8%.
- **Gross vs net:** gross exposure $= \sum_i \lvert w_i \rvert$ (longs plus shorts), net
  $= \sum_i w_i$ (longs minus shorts).
  Arjuna caps *gross* at 1.0, so shorts don't add leverage: every unit short is a unit not long.

## Real data (2008 to 2026, same config except `allow_short`, net of all costs)

| | Long/flat | Long/short |
|---|---|---|
| CAGR | **5.3%** | 2.9% |
| Volatility | 7.1% | 7.5% |
| Sharpe (net / gross of costs) | **0.76** / 0.84 | 0.42 / 0.55 |
| Max drawdown | −11.8% | −14.9% |
| Skew, daily / monthly | −0.55 / −0.19 | −0.20 / **+0.05** |
| Correlation to SPY | 0.26 | **−0.25** |
| 2008 | +8.7% | **+18.1%** |
| Covid crash (Feb–Mar 2020) | −5.5% | **+3.5%** |
| 2022 | −1.7% | **+3.1%** |
| Turnover | 13.9× | 18.6× |
| Trading costs + borrow fees | 0.63%/yr | 0.85% + 0.14%/yr |
| Average long / short / net | 0.86 / 0 / 0.86 | 0.69 / 0.27 / 0.41 |

Where the difference comes from:
- **The short side lost about 1.2% a year on average.** It made money in the big sell-offs
  (2008 +12.5% from shorts, 2022 +4.1%) and lost in most other years (2019 −6.1%, 2023 −6.9%).
  Every asset's shorts lost money except commodities (DBC) and emerging markets (EEM), the two
  with the weakest long-run drift. Real estate (VNQ) and small caps (IWM) were the worst.
- **Shorts crowd out longs.** With gross capped at 1.0, the average long fell from 0.86 to 0.69,
  so less of the upward drift is harvested.
- **More trading.** Flipping long to short trades through zero (e.g. +0.3 to −0.3 is a 0.6
  trade), so turnover rose from 13.9× to 18.6× and costs from 0.63% to 0.85% a year.
- **The borrow fee is minor at 0.5%** (Sharpe 0.44 at 0% vs 0.42); at 3% it would be 0.33.

What long/short *does* buy is the classic trend-following shape: positive monthly skew,
**negative** correlation to stocks, and gains in all three crises. In a portfolio that matters
more than standalone Sharpe. Blending 30% of each version into a 60/40 mix (rebalanced daily,
costs of the blend ignored):

| | 60/40 alone | + 30% long/flat | + 30% long/short |
|---|---|---|---|
| Sharpe | 0.73 | 0.84 | 0.87 |
| CAGR | 7.8% | 7.2% | 6.6% |
| Max drawdown | −31.8% | −22.9% | −18.7% |

The 0.03 Sharpe gap between the blends is noise; the drawdown gap (−22.9% vs −18.7%) is the
real difference. Long/short is better *insurance*; long/flat is the better *standalone* strategy.

## Assumptions
- Short sale proceeds earn 0%, like all cash (retail brokers rarely pay a short rebate).
- One borrow fee for every ETF (0.5% a year); all ten are liquid and usually easy to borrow, but
  rates can jump and shares can be recalled, which the backtest doesn't model.
- Margin: gross $\le 1.0$ is far inside typical margin requirements (US Reg T asks for 150% of a
  short's value at the start: the proceeds plus 50% of your own money), so margin calls aren't
  modelled.
- The same signal, sizing and costs as long/flat. A long/short version might deserve its own
  design (e.g. shorting only on the slowest lookbacks), but each variant tried is another trial.

## How it breaks
- **Short squeezes and recalls:** a hard-to-borrow ETF can become very expensive or be recalled,
  forcing a buy-back at a bad moment.
- **Unlimited loss:** a long can fall at most 100%; a short can lose more than its size.
- **Regime dependence:** the result above is one 19-year history with a long equity bull market
  and falling rates until 2020. In a long bear market the comparison would flip.

## Reference
Hurst, B., Ooi, Y. H. and Pedersen, L. H. (2017), "A Century of Evidence on Trend-Following
Investing", *Journal of Portfolio Management* 44(1), 15–29.
