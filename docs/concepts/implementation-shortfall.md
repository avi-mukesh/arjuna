# Implementation shortfall: paper fills against the backtest's prices

## Intuition
The backtest pretends every trade happens at the official opening price of the trade date,
then charges a modelled cost on top (half the bid-ask spread, slippage, and an allowance for
filling a few minutes after the open). Real orders fill at whatever the market price is when
they arrive. The **implementation shortfall** is the gap between the two: how much worse (or
better) the real fill was than the price the backtest assumed.

Measured over many fills, it answers the question paper trading exists for: **are the
backtest's cost assumptions honest?** If real fills cost more than the backtest charges, every
backtest Sharpe ratio was too high.

## The formula
For one fill, with $s = +1$ for a buy and $s = -1$ for a sell:

```math
\text{shortfall (bp)} = s \times \frac{\text{fill price} - \text{open}}{\text{open}} \times 10\,000
```

Positive means it cost money: a buy above the open, or a sell below it.

*Worked (learning log 2026-12-08):*
- Buy VNQ: open $90.00, filled at $90.09. Shortfall = +0.09 / 90 × 10,000 = **+10 bp** (a cost).
- Sell UUP: open $28.00, filled at $28.03. Shortfall = −0.03 / 28 × 10,000 = **−10.7 bp** (a
  gain: the sale got more than the open).

Across fills, weight each by its dollar size at the open:

```math
\begin{aligned}
\text{realised (bp)} &= \frac{\sum s \times (\text{fill} - \text{open}) \times \text{shares}}{\sum \text{open} \times \text{shares}} \times 10\,000
\\ &= \frac{\text{dollars lost against the open}}{\text{dollars traded}} \times 10\,000
\end{aligned}
```

*Worked:* a $1,000 fill at 30 bp and a $50,000 fill at 2 bp give

```math
\frac{1{,}000 \times 30 + 50{,}000 \times 2}{51{,}000} \approx 2.5 \text{ bp},
```

not the plain average of 16. It's the dollars that matter: the small fill cost $3, the big one
$10.

Compare this with what the backtest charges, weighted the same way. For VNQ the backtest
charges 1.0 (half spread) + 1.5 (slippage) + 2.0 (post-open allowance) = 4.5 bp. In
`arjuna shortfall` both figures are printed side by side.

## Assumptions
- **The open is the right yardstick.** The textbook definition (Perold, below) measures against
  the *decision* price, the close of day $t$. The backtest already includes the overnight move
  from the close to the next open, so here only the part the backtest *doesn't* model is
  measured: from the open to the fill.
- **Raw prices on both sides.** Fills and the cached open are both unadjusted for dividends and
  splits, so an ex-dividend day compares like with like.
- **Every order filled.** Orders that never filled (cancelled, expired) have no fill, so they
  cost nothing here. Perold counts them as an *opportunity cost*: the move you missed.

## How it breaks
- **Noise swamps the signal with few fills.** The price moves in the first minutes after the
  open by much more than the costs being measured. Suppose each fill's shortfall has a standard
  deviation of 20 bp. The average of $n$ fills then has a standard error of $20/\sqrt{n}$ bp.
  To tell a 2 bp gap from zero at about two standard errors you need $20/\sqrt{n} \approx 1$,
  so $n \approx 400$ fills: at 2 to 4 fills a week, that's years. A few months of paper trading can catch a large error (10
  bp or more), not fine-tune 2 bp.
- **Different data sources.** The open comes from Tiingo, the fills from Alpaca. If they
  disagree about the open (ADR 0004), that disagreement shows up as shortfall.
- **Accepted positions have no fills.** A batch adopted with `arjuna positions accept`
  saves no fills, so it's left out.
- **A trend in the gap matters more than its level.** One week's figure means little; a
  shortfall that's above the backtest's charge month after month means the costs are too low.

## Reference
- A. F. Perold, "The Implementation Shortfall: Paper versus Reality", *Journal of Portfolio
  Management* 14(3), 1988.
- In this repo: `live/shortfall.py`, `arjuna shortfall`, ADR 0019.
