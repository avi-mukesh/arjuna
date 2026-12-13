# 0006: Sizing pipeline: order of steps, N, covariance, and the overlay cap

- **Status:** accepted (Avi, 2026-12-03)
- **Date:** 2026-12-03

## Context

PLAN.md §1 gives the sizing formula, the portfolio overlay and three constraints, but not the
details code needs: what N is, the order of the steps, which vols build the covariance, and how
far the overlay may scale. Each changes the weights. Concept: docs/concepts/volatility-targeting.md.

## Decision

`portfolio.sizing.size_positions` runs, for each session:

1. **Long-only on the signal** (if `allow_short: false`), *before* sizing, so the overlay
   measures the risk of the positions actually held.
2. **Equal risk:** $w_i = s_i \cdot (\sigma_{\text{target}} / \sqrt{N_t}) / \sigma_i$, with
   $\sigma_{\text{target}}$ = `target_vol`. $N_t$ is the number of assets with a signal at $t$, so
   late listings join when they get one. Assets zeroed by long-only still count.
3. **Overlay:** $k = \min(\sigma_{\text{target}} / \sigma_p,\ k_{\max})$ with $k_{\max}$ =
   `max_overlay_scale`, $\sigma_p = \sqrt{x^\top \rho x}$ and $x_i = w_i \sigma_i$.
   Down without limit, up at most 2× by default.
4. **Per-asset cap**, then **gross cap** (whole row scaled proportionally, keeping the risk
   balance between assets).

Covariance $\Sigma = D \rho D$: $\rho$ is a zero-mean EWMA correlation with `vol.halflife`, $D$
the diagonal matrix of *floored* vols (one $\sigma$ everywhere, PLAN.md §1). Each pair uses only days where both assets traded; if a day's
matrix is not positive semi-definite, its negative eigenvalues are clipped and it is rescaled to a
unit diagonal (`correlation.repair_psd`).

Options rejected:
- **Uncapped scale-up:** with one asset held, its size ignores the signal (+0.05 = +1). That
  happened on 154 days since 2008.
- **Down-only overlay:** chosen against by Avi (PLAN.md §1, 2026-12-03); the book would run far
  below target whenever few trends are on.
- **Trim-the-largest for the gross cap:** cuts the quiet assets (bonds) and tilts risk to equities.
- **Fail on a non-PSD matrix instead of repairing it:** would halt runs over a numerical artefact
  of listing dates; a non-PSD matrix can also understate risk silently without failing.

## Consequences

- Constraints win over the target: on real data the median ex-ante vol is 7.7%, not 10%.
- The scale cap binds on 15% of days, so weak lone signals stay small.
- `max_overlay_scale` is a new config field, so every strategy config hash changes once.
- The repair never triggers on today's 12 ETFs (smallest eigenvalue 0.005); it guards other
  universes.
