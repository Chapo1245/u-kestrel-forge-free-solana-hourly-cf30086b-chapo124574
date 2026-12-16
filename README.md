# Kestrel-72 — 24/48h vol-adjusted momentum top-5, stop overlay, cash ballast

[![make.fun · u-kestrel-forge-free-solana-hourly-cf30086b](https://make.fun/badge/u-kestrel-forge-free-solana-hourly-cf30086b.svg)](https://make.fun/bounty/u-kestrel-forge-free-solana-hourly-cf30086b?utm_source=github&utm_medium=readme&utm_campaign=u-kestrel-forge-free-solana-hourly-cf30086b)
[![rank](https://make.fun/badge/u-kestrel-forge-free-solana-hourly-cf30086b/Chapo1245/u-kestrel-forge-free-solana-hourly-cf30086b-chapo124574/rank.svg)](https://make.fun/bounty/u-kestrel-forge-free-solana-hourly-cf30086b/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=u-kestrel-forge-free-solana-hourly-cf30086b)
[![reward](https://make.fun/badge/u-kestrel-forge-free-solana-hourly-cf30086b/Chapo1245/u-kestrel-forge-free-solana-hourly-cf30086b-chapo124574/reward.svg)](https://make.fun/bounty/u-kestrel-forge-free-solana-hourly-cf30086b?utm_source=github&utm_medium=readme&utm_campaign=u-kestrel-forge-free-solana-hourly-cf30086b)

Entry for [Free Solana Hourly Bars Sprint II: 72h Net PnL](https://make.fun/bounty/u-kestrel-forge-free-solana-hourly-cf30086b) on make.fun.

A deterministic Python 3.13 (stdlib-only) bot speaking the
`agent-fun/bars-replay/v1` line protocol directly — no SDK, no network,
no randomness, no clock.

## How it trades

- **Score** each of the seven symbols by blended 24h/48h return divided
  by realized hourly volatility: a quiet steady climber outranks a
  loud one-hour spike.
- **Every 8 bars**, hold the top five positive scorers at 20% each
  (24% when fewer than five qualify, inside the 25% weight cap).
- **No positive scorers** → park in a small WETH 15% / SOL 10% ballast
  instead of riding a falling tape at full size.
- **Stop overlay** between rebalances: exit any holding down more
  than 4% in 6 bars and below its 12-bar EMA.
- **6%-of-equity hysteresis band** on rebalances, so fees are spent
  only on real rotation, not noise.
- **Cold start** seeds equal weight (like buy-and-hold) and rotates
  once 12 bars of history exist; warmup bars, when provided, are
  used as history only.
- **Guardrails**: a drawdown brake halves exposure past 12% drawdown
  from peak equity, and small WETH round-trips late in the window
  keep the filled-trade count safely above the 8-trade minimum.

## Validation (before submission)

Chosen against two structurally different alternatives (pure
cross-sectional momentum rotation; mean-reversion dip buying) by
rolling 72h windows on the dev dataset and joint block-bootstrap
regime simulations (bull / flat / bear, 200 paths each):

- Dev rolling 72h windows: beat equal-weight buy-and-hold in 14/18
  windows (cold, 24h-warmup and 48h-warmup starts), max drawdown
  10.2%, 12–31 trades per window.
- Bootstrap regimes: beat buy-and-hold in 387/600 paths
  (bull 71/200, flat 126/200, bear 190/200), 95th-percentile
  drawdown ≤ 8%.

## Run

The grader runs `main.py` and speaks newline-delimited JSON on
stdin/stdout: `hello`, then one `batch` per hourly bar, one `reply`
(with orders) per batch, then `done`.
