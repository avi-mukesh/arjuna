# Reconciliation: does the broker hold what we think it holds?

## Intuition
Before it trades, the runner compares two lists of shares:
- **The broker's**: what the account actually holds.
- **Arjuna's own record** (the *expected positions*): what it should hold, given what Arjuna
  started with and every order it has sent.

If they agree, Arjuna's view of the account is right and it's safe to trade on. If they don't,
something happened that Arjuna doesn't know about: a trade by hand, a partial fill it missed, a
corporate action, a bug, or someone else using the account. Trading on a wrong picture of the
account compounds the error. So the runner **halts and alerts**, and a person finds out which
side is wrong.

It never "fixes" the gap by trading it away (CLAUDE.md rule 6). If the record is wrong (say,
shares were moved in by hand), trading would undo a real decision. If the account is wrong
(say, an order Arjuna didn't send), trading would hide the evidence.

## The formula
For each symbol, with $N$ the account's NAV and $p$ the current price:

```math
\text{gap} = \frac{\lvert \text{broker shares} - \text{expected shares} \rvert \times p}{N}
```

The runner halts if $\text{gap} \gt \text{tolerance}$ (`risk.reconcile_tolerance`, 0.01 in paper
and live) for any symbol.

*Worked (learning log 2026-12-07):*
- The record says 100 SPY. The broker has 103. SPY is $500 and NAV is $100,000.
- gap = 3 × $500 / $100,000 = 0.015. That's above 0.01: halt.
- At 101 shares the gap would be 0.005, inside the tolerance. The runner carries on, and the
  next rebalance sizes its trades from the broker's real 101 shares.

Expected shares come from two parts:
- **The record:** a baseline plus the fills of every *finished* order batch. A batch is
  finished once its trade date's close has passed, because day orders expire at the close.
- **Provisional fills:** today's orders may still be filling, so their fills so far count for
  this one comparison and aren't saved yet.

## Assumptions
- **Shares, not weights.** A deposit or withdrawal changes every weight but no share count, so
  it isn't a mismatch. Weights would flag every deposit.
- **Every change to the account is either an Arjuna order (whose fills the broker reports) or
  a mistake.** Dividends paid in cash change cash, not shares, so they don't matter here.
- **Splits are a known gap.** After a 2-for-1 split the broker holds twice the shares and the
  record doesn't know why. Today that halts, and a person accepts the new count
  (`arjuna positions accept`). Handling splits automatically would need the split data from
  Tiingo.
- **The tolerance is per asset**, so many small gaps can pass while adding up to more than any
  one of them.

## How it breaks
- **A missing position is always a mismatch.** If the record has shares the broker doesn't, the
  runner halts even for a tiny amount: there's no broker price to value the gap, and a
  vanished position needs a human anyway.
- **Too tight a tolerance** halts on noise. Floating-point noise in fractional shares (around
  $10^{-9}$ shares) is far inside 0.01, but a much tighter setting could trip on it.
- **Too loose a tolerance** lets a real error trade on. At 0.01, an unexplained position of up
  to 1% of NAV passes, and then the planner trades it toward target as if Arjuna had chosen it.
- **A gap inside the tolerance doesn't go away.** The record keeps its own count. In the
  101-share example, if SPY is later sold in full (101 shares), the record is left at −1 share,
  and the next reconciliation halts: the broker holds none of a position the record expects.
  That's deliberate. A small unexplained difference still gets a human's attention, just later.
- **A wrong record is worse than none.** If someone accepts the broker's positions without
  checking them, a real problem gets baked into the baseline. That's why accepting needs a
  reason and sends an alert.

## Reference
- Position reconciliation is a standard operations control in banks and funds; operations
  texts such as D. Loader, *Clearing and Settlement of Derivatives* (Elsevier, 2005) cover it.
- In this repo: `live/reconcile.py`, `live/runner.py` (`_settle`, `_reconcile`) and ADR 0017.
