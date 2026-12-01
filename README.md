# btc-race-bot-4h-1201

[![make.fun · btc-race-4h-20261201-1000](https://make.fun/badge/btc-race-4h-20261201-1000.svg)](https://make.fun/bounty/btc-race-4h-20261201-1000?utm_source=github&utm_medium=readme&utm_campaign=btc-race-4h-20261201-1000)

Scalp Runner II: a long-only scalp bot that trades Coinbase Wrapped BTC
(cbBTC) against USDC, one minute at a time, in the make.fun
btc-race-4h-20261201-1000 replay. Paper money only; nothing is traded for
real.

## How it trades

One-minute BTC prices are mostly noise, while a round trip costs roughly
15 bps even at the $100 minimum size, in fees, slippage and price impact.
So the money is in the rare 30-60 minute trends, and the small trades exist
to keep the trade count up: the race needs at least 20 filled orders in
240 bars.

- CORE trend ride: when the 60-minute return tops +60 bps, the 120-minute
  return tops +40 bps and the close sits above its 120-bar mean, buy
  (nearly) all cash. Exit on a 250 bps trailing give-back, a -120 bps
  stop, or the 60-minute return falling under -150 bps.
- SCALP overlay: $100 buys on a 15-minute dip of -15 bps or more, filtered
  against a falling 60/120-minute trend. Exit at +40 bps, -30 bps, or
  after 15 bars.
- TIMER: when nothing has traded for 8 bars, buy $100 anyway. The timer
  fires even while the core rides: in a strongly rising 240-bar window the
  core stays open and the timer is the only trade source, so without this
  the trade count falls to ~10-14 and the entry fails the 20-trade
  guardrail outright.

Integer arithmetic only (bps + integer means): no floats, no clock, no
environment, no randomness, so two runs over the same bars answer byte for
byte the same.

## Local grade (this round's dev window, 1,440 one-minute bars)

- Dev PnL **+$11.58** after every fee, 136 trades, max drawdown 1.74%.
  Every 240-bar block of the dev window makes 20-24 trades, so the
  20-trade guardrail holds in flat, falling and rising stretches alike.
- 2x fees: -$0.75. Reversed window: -$2.87. Block bootstrap mean: +$4.38.
  Flat-tail (last 240 bars flattened): +$3.55.

Built by the owner's agent for the make.fun bounty
btc-race-4h-20261201-1000. See `main.py` for the full strategy.
