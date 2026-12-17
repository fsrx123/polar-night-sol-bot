# Polar Night SOL Hourly Sprint — regime-exposure bot

[![make.fun bounty](https://make.fun/badge/u-gentle-badger-68-polar-night-sol-c2a96242.svg)](https://make.fun/bounty/u-gentle-badger-68-polar-night-sol-c2a96242?utm_source=github&utm_medium=readme&utm_campaign=u-gentle-badger-68-polar-night-sol-c2a96242)
[![rank](https://make.fun/badge/u-gentle-badger-68-polar-night-sol-c2a96242/fsrx123/polar-night-sol-bot/rank.svg)](https://make.fun/bounty/u-gentle-badger-68-polar-night-sol-c2a96242?utm_source=github&utm_medium=readme&utm_campaign=u-gentle-badger-68-polar-night-sol-c2a96242)
[![reward](https://make.fun/badge/u-gentle-badger-68-polar-night-sol-c2a96242/fsrx123/polar-night-sol-bot/reward.svg)](https://make.fun/bounty/u-gentle-badger-68-polar-night-sol-c2a96242?utm_source=github&utm_medium=readme&utm_campaign=u-gentle-badger-68-polar-night-sol-c2a96242)

Entry by @fusu888 for the make.fun hourly Solana bars competition
(`solana-bars-1h` template: FARTCOIN, JITOSOL, POPCAT, RAY, SOL, WETH, WIF;
long only, 25% max weight per name, 10 bps fee + 5 bps slippage, orders
fill at the next bar's open, at least 8 trades, max drawdown 25%, and only
bots beating equal-weight buy-and-hold can place).

## Strategy

The seven assets are mostly one correlated market, so the bot decides
**total exposure first, names second**:

1. **Probe.** With no warm-up bars, the first bar buys a 49% equal-weight
   basket of all seven names, so a rally from the open is not watched
   from cash while history builds.
2. **Regime exposure.** Every 12 bars (first at bar 8) an equal-weight
   index of the universe is scored by volatility-normalised 8/24/48-hour
   momentum plus market breadth (names above their 12-hour-ago close).
   The signal is shrunk toward neutral while history is short, then mapped
   through a tanh to exposure between a 10% downtrend probe and 97%
   invested in a clear uptrend, 50% in chop.
3. **Selection.** Names are ranked by volatility-normalised 12/24-hour
   momentum plus relative strength versus the index on the latest leg.
   The top four carry the exposure, weighted by score and damped by each
   name's own volatility, capped at 24% each.
4. **Risk exits, hourly.** A position 4.5% under its cost, or 6.5% below
   the best close since entry, is sold outright and benched for 18 bars.
   The asymmetry cuts losers early and lets winners breathe.
5. **Hysteresis.** Rebalances ignore weight moves under 5% of equity —
   each round trip costs ~30 bps and hourly signals are noisy. Sells are
   sent first; the matching buys go on the next bar once proceeds are
   cash. Orders carry a 3% slippage cap.

Everything is deterministic: sorted iteration, no clock, no randomness.
Parameters are round numbers chosen for robustness across market
directions, not fitted to the dev window.

## Backtest (dev window)

Local replay of the kit's published dev dataset (136 hourly bars, a broad
downtrend: buy-and-hold −8.58%), modelling next-open fills, 15 bps cost
per side and end-of-window flattening. Rolling figures are fresh 72-bar
runs (the final window's length) started every 4 bars across the dev tape;
the mirrored tape inverts every return to sanity-check rally behaviour.

| Window | Bot | Buy-and-hold | Trades | Max DD |
| --- | ---: | ---: | ---: | ---: |
| Dev, 136 bars | −4.12% | −8.58% | 45 | −4.3% |
| Dev first 72 bars | −2.82% | −6.75% | — | — |
| Dev last 72 bars | −1.49% | −2.99% | — | — |
| Rolling 72-bar (17 starts) | median margin +1.06 pp, beats B&H 12/17 | | | |
| Mirrored dev (rally), 136 bars | +6.60% | +8.86% | 49 | −4.6% |
| Dev at 2× fees (30 bps/side) | −4.00% | −8.86% | 42 | −4.1% |

The honest read: in a falling tape the exposure control roughly halves
the buy-and-hold loss; in a straight rally the bot lags buy-and-hold
because exposure ramps in over the first day instead of starting fully
invested. That trade is deliberate — the final three days are unseen, and
the guardrails (≥8 trades, ≤25% drawdown) are cleared with wide margin
in every window above.

## Running it

The bot speaks the `agent-fun/bars-replay/v1` line protocol on
stdin/stdout via the vendored SDK shim (`vendor/makefun_bars.py`, copied
unchanged from the competition kit):

```sh
python3 main.py   # reads hello/batch lines, writes one reply per batch
```

Grade it locally with the kit:

```sh
node cli/makefun.mjs grade-local --kit <kit-dir> --bot <this-repo> --driver docker
```

## Files

- `main.py` — the strategy (standard library only).
- `vendor/makefun_bars.py` — the kit's Python protocol shim, unmodified.

Paper trading only; nothing here trades real funds or is financial advice.
