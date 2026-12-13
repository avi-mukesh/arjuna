# Walk-forward testing: choosing on the past, judged on the future

**Code:** `src/arjuna/research/walk_forward.py`, `arjuna walkforward` · **Tests:**
`tests/unit/test_walk_forward.py` · **Decision record:** ADR 0011

## Intuition
A sweep judges every setting on the same history it would be chosen on, so the winner's Sharpe
includes the luck that made it win (the *winner's curse*). Walk-forward replays the decision
the way you'd really make it: each year, choose the setting using only the years before, then
trade it for a year you haven't seen. Stitch those unseen years together and you have a track
record that no choice ever looked at.

- **In-sample (IS):** the training years, where the choice is made.
- **Out-of-sample (OOS):** the test year, where the choice is judged.
- **Anchored window:** train on every year from the start (the window grows). Stable choices,
  slow to adapt.
- **Rolling window:** train on the last $N$ years only. Adapts faster, but a 5-year Sharpe has a
  standard error of about $0.23 \times \sqrt{19/5} \approx$ **0.46**, so it chases noise.

## Formulas
For each test year $Y$ (with at least `train_years` years before it), the chosen config is

```math
c^\ast_Y = \operatorname*{arg\,max}_{c \,\in\, \text{grid}} \operatorname{Sharpe}\left(\text{returns of } c \text{ over the training years}\right)
```

and the out-of-sample track stitches the chosen configs' test years together:

```math
\text{OOS track} = \operatorname{concat}_{Y} \left(\text{returns of } c^\ast_Y \text{ during } Y\right)
```

The **OOS / IS Sharpe** is

```math
\frac{\operatorname{Sharpe}(\text{OOS track})}{\operatorname{mean}_{Y} \operatorname{Sharpe}\left(c^\ast_Y \text{ over its training years}\right)}
```

Near 1: what was chosen kept working. Well below 1: the choice fitted noise, *or* the strategy
got worse later. The ratio can't tell those apart, hence the next comparison.

- **Walk-forward vs base config** over the same OOS years: if walk-forward doesn't beat simply
  never tuning, tuning adds nothing.

## Real data: band × vol half-life grid (25 configs), test years 2013 to 2026

| | Anchored | Rolling 5y | Base config (never tuned) |
|---|---|---|---|
| OOS Sharpe | 0.79 | 0.80 | 0.78 |
| OOS CAGR | 5.4% | 5.6% | 5.3% |
| Max drawdown | −12.5% | −12.5% | −11.8% |
| Mean IS Sharpe of the choices | 0.80 | 0.80 | – |
| OOS / IS | 0.98 | 1.00 | – |
| Choice changed | 1 of 13 years | 5 of 13 years | – |

- **OOS / IS ≈ 1, as you predicted from the plateau.** On a plateau every choice is about
  equally good, so a lucky pick loses little. The strategy also didn't decay: the base config's
  Sharpe over 2013 to 2026 (0.78) matches its full-period 0.76.
- **Tuning adds nothing you could measure.** +0.01 to +0.02 over the base config is far inside
  the noise. The honest conclusion is "the defaults are fine", not "use band 0.03".
- **Anchored is steady, rolling jumps.** Anchored chose (0.08, 40) for 2013 to 2021, then
  (0.03, 20) from 2022. Rolling switched 5 times, and its in-sample Sharpes ranged from 0.39 to
  1.09: that's the $\pm 0.46$ noise of a 5-year window, visible in the table.
- **The "best" setting moves.** The full-sample sweep favoured a narrow band; the years before
  2013 favoured the widest (0.08). Another sign the differences are noise.

## Assumptions
- The grid's configs are backtested once over the whole history and folds read slices of the
  returns. A real switch would trade from the old config's holdings to the new one's targets,
  which isn't charged (about one extra rebalance per switch: 1 for anchored, 5 for rolling).
- Each fold judges configs by Sharpe alone over whole calendar years. A partial first year
  (a start after early January) counts as a whole training year.
- Indicators may look back into the training years when trading the test year. That's not a
  leak: those prices really are in the past. The leak to avoid is *choosing* with test-year data,
  which `tests/unit/test_walk_forward.py` guards (a planted one-year leak fails three tests).

## How it breaks
- **Few, short test periods:** each OOS year's Sharpe is very noisy; only the stitched track
  means much, and 14 years of it still has a standard error of ≈ 0.27.
- **Re-running walk-forwards until one looks good** is selection again. Each procedure is in the
  ledger (kind `walkforward`), so it counts towards $N$.
- **Regime changes inside a test year** aren't adapted to until the next fold.
- A flat plateau makes walk-forward look good almost automatically. It's a strong test of
  *fragile* parameters, a weak test of whether the strategy itself has an edge; that's the
  deflated Sharpe ratio's job.

## Reference
Pardo, R. (2008), *The Evaluation and Optimization of Trading Strategies*, 2nd ed., Wiley,
ch. 11 ("Walk-Forward Analysis").
