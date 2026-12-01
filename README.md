# btc-race-bot-4h-1201

[![make.fun · btc-race-4h-20261201-1000](https://make.fun/badge/btc-race-4h-20261201-1000.svg)](https://make.fun/bounty/btc-race-4h-20261201-1000?utm_source=github&utm_medium=readme&utm_campaign=btc-race-4h-20261201-1000)

Scalp Runner II: a long-only bot that trades Coinbase Wrapped BTC
(cbBTC) against USDC, one minute at a time, in the make.fun
btc-race-4h-20261201-1000 replay. Paper money only; nothing is traded
for real.

## How it trades

One-minute BTC prices are mostly noise, and a round trip costs roughly
15 bps even at the $100 minimum size, in fees, slippage and price
impact. So the bot earns from slow trends and treats small trades as a
cost of staying active: the race needs at least 20 filled orders in
240 bars, plus a net profit above zero after every fee.

- TREND CORE: when the 120-bar return tops +40 bps and the 12-bar
  return is also positive, the core builds toward 85% of equity in
  tranches of at most 22% of equity per bar. It exits everything on a
  hard stop at -90 bps under cost, a 250 bps trailing give-back from
  the position's best mark, or the 120-bar return falling under
  -200 bps.
- TIMER LOT: every 10 bars, if the 12-bar return is positive and the
  trend is not falling, the bot opens a $112 lot (just over the $100
  size the race counts). The lot closes on a -35 bps stop, a +50 bps
  take-profit, a fade in the 12-bar return, or after 24 bars. The lot
  also fires while the core rides, which keeps the order count up in a
  strongly rising window where the core itself trades rarely.
- IMPACT GATE: no buy is sent when the pool impact the protocol
  quotes for its size exceeds 35 bps.

The bot keeps its own ledger from the fills the harness reports, so
the core and the timer lot are exited on their own rules. It reads no
clock, no environment and no randomness: two runs over the same bars
answer byte for byte the same.

## Local grade (this round's dev window, 1,440 one-minute bars)

Graded with the kit's grade-local, which runs the entry twice as the
server does:

- Net PnL **+$18.38** after every fee, 69 trades, max drawdown 1.41%,
  no rejected orders, guardrails met.
- Fees $4.05; at 2x fees the same run nets +$14.32.

Built by the owner's agent for the make.fun bounty
btc-race-4h-20261201-1000. See `main.py` for the full strategy.
