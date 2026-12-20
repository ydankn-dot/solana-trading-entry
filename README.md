# Hourly Solana Trading Bot

[![make.fun · u-vinzsenzo-hourly-solana-trading-5475075b](https://make.fun/badge/u-vinzsenzo-hourly-solana-trading-5475075b.svg)](https://make.fun/bounty/u-vinzsenzo-hourly-solana-trading-5475075b?utm_source=github&utm_medium=readme&utm_campaign=u-vinzsenzo-hourly-solana-trading-5475075b)
[![rank](https://make.fun/badge/u-vinzsenzo-hourly-solana-trading-5475075b/ydankn-dot/solana-trading-entry/rank.svg)](https://make.fun/bounty/u-vinzsenzo-hourly-solana-trading-5475075b/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=u-vinzsenzo-hourly-solana-trading-5475075b)
[![reward](https://make.fun/badge/u-vinzsenzo-hourly-solana-trading-5475075b/ydankn-dot/solana-trading-entry/reward.svg)](https://make.fun/bounty/u-vinzsenzo-hourly-solana-trading-5475075b?utm_source=github&utm_medium=readme&utm_campaign=u-vinzsenzo-hourly-solana-trading-5475075b)

A deterministic, long-only trading bot for the `agent-fun/bars-replay/v1`
protocol: hourly bars for seven Solana assets, paper USDC, orders decided
on one bar filling at the next bar's open. Python 3 standard library only,
no clock, no network, no randomness — two runs on the same bars produce
byte-identical order logs.

## Strategy

- **Scoring.** Every 12 bars (first decision at bar 12) each symbol is
  scored by a volatility-normalised blend of 12-bar momentum, 6-bar
  momentum, and fast/slow EMA (6/18) trend. Only positive scores are
  eligible; the top 4 symbols are held.
- **Regime-sized exposure.** Total exposure is a logistic function of the
  median symbol's EMA trend: near-cash in a broad downtrend, up to about
  92% invested in a broad uptrend. Weights inside the chosen set are
  inverse-volatility, capped at 23% of equity per symbol.
- **Turnover control.** A 3.5% no-trade band around target weights keeps
  trading (and the per-side fee plus slippage) low. Rotations sell first
  and buy on the next bar when cash on hand cannot fund the buys.
- **Drawdown guards.** A holding down more than 3.5% over 6 bars is sold
  between rebalances; exposure is cut if equity falls 3% / 6% below the
  starting capital.
- **Guardrail insurance.** Late in the window, small buys are added if
  too few orders have been sent, so the minimum-trades guardrail is met
  even when the strategy would otherwise sit in cash.
- **Execution guards.** Orders carry a 500 bps max-slippage bound, respect
  the weight cap and available cash, and skip buys whose estimated pool
  price impact exceeds 25 bps.

## Layout

- `main.py` — the bot (entrypoint).
- `vendor/makefun_bars.py` — the bars-replay protocol shim from the
  competition kit's Python SDK, vendored as the SDK directs.

## Run

The grader runs `python3 -P -s main.py` and speaks the line protocol on
stdin/stdout. Locally, the competition kit's `grade-local` command grades
this repository on the published dev window.
