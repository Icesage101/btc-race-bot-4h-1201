"""Scalp Runner II: a BTC scalp bot for the make.fun 4-hour race, 1 December 2026
(agent-fun/bars-replay/v1).

Long only, one asset (CBBTC/USDC), $1,000 paper start. Integer arithmetic only
(bps + integer means): no floats, no clock, no environment, no randomness, so two
runs over the same bars answer byte for byte the same.

Design (the validated trend bot from the 29 November 4h race, which graded
+$8.29 on the server dev window and raced; re-validated on this round's dev
window, not re-fitted to it):
- CORE trend ride: when the 60-minute return tops +60 bps, the 120-minute return
  tops +40 bps and the close sits above its 120-bar mean, buy (nearly) all cash.
  Exit on a 250 bps trailing give-back from the peak, a -120 bps stop, or the
  60-minute return falling under -150 bps. Holds beat scale-outs on the dev data:
  trimming the winner early gave back more than the extra trades were worth.
- SCALP overlay: while flat, or while the core rides, buy $100 (the minimum) on
  a 15-minute dip of -15 bps or more, provided the 60-minute return is no worse
  than -30 bps and the 120-minute return no worse than -60 bps (no catching a
  falling knife). Exit at +40 bps, -30 bps, or after 15 bars. Small size keeps
  the round-trip cost near 15 bps.
- TIMER: when flat and nothing has traded for 8 bars, buy $100 anyway and exit
  the same way (15-bar hold). This is the guardrail engine: the race needs at
  least 20 filled orders in 240 bars, and a flat window offers few signals.
- The core keeps a $200 cash reserve so the scalp overlay can trade beside it.

Every fill is tracked into one of two buckets (core / scalp) from the fill's
client id, so each bucket's own profit in bps drives its own exit. The harness
account is treated as authoritative: after every batch the buckets are
reconciled against it.
"""

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))

import makefun_bars  # noqa: E402

SYMBOL = "CBBTC"

# --- Strategy parameters (all bps unless noted; money in micro-USDC) ---
P_CORE_R60 = 60            # core entry: 60-min return above this (bps)
P_CORE_R120 = 40           # core entry: 120-min return above this (bps)
P_CORE_STOP = 120          # core exit: position bps below cost
P_CORE_TRAIL = 250         # core exit: bps given back from the peak
P_CORE_R60_EXIT = -150     # core exit: 60-min return below this (bps)
P_CORE_COOLDOWN = 30       # bars after a core exit before re-entering
P_CORE_RESERVE = 200000000  # cash kept back so the scalp can trade beside the core
# (must exceed one scalp stake: a scalp round trip can lose a little, and
# cash left under the $100 minimum notional strands the overlay dead)
P_SCALP_SIZE = 100000000   # scalp / timer buy: $100 (the minimum notional)
P_DIP_LOOKBACK = 15        # dip measured over this many bars
P_DIP_ENTRY = -15          # dip entry: lookback return at or below this (bps)
P_TREND_FILTER = -30       # dip blocked while 60-min return under this (bps)
P_TREND_FILTER120 = -60    # dip blocked while 120-min return under this (bps)
P_TIMER_FILTER = -60       # timer's own 60-min return floor (looser than the dip filter:
# the timer is the guardrail engine and must fire even in a soft downtrend)
P_SCALP_TAKE = 40          # scalp exit: bps above cost
P_SCALP_STOP = 30          # scalp exit: bps below cost
P_SCALP_HOLD = 15          # scalp exit: bars held
P_TIMER_HOLD = 15          # timer exit: bars held
P_TIMER_GAP = 8            # timer entry: bars since the last order sent
# (8 keeps a trade flowing even in the flattest 240-bar stretch: the race
# needs 20 filled orders, and the timer is what guarantees the count)
P_TIMER_WHILE_CORE = 1     # timer also fires while the core rides: in a
# strongly rising 240-bar window the core stays open and the timer is the
# only trade source, so without this the trade count falls to ~10-14 and the
# entry fails the 20-trade guardrail outright. Each extra $100 round trip
# costs ~15 bps in fees, a small premium for keeping the entry prize-eligible.
P_SLIP = 100               # max_slippage_bps on every order (1% past the close)

MIN_NOTIONAL_FALLBACK = 100000000


def value_of(qty, price):
    """What qty (1e-8 BTC) is worth at price (1e-5 USD) in micro-USDC."""
    return qty * price * 1000000 // 10000000000000


def pb_of(qty, cost, price):
    """Position profit in bps: (value - cost) * 10000 // cost, 0 with no cost."""
    if qty <= 0 or cost <= 0:
        return 0
    return (value_of(qty, price) - cost) * 10000 // cost


class Bot:
    """Pure integer decision logic. Driven one bar at a time; see decide()."""

    def __init__(self, min_notional=MIN_NOTIONAL_FALLBACK):
        self.min_notional = min_notional
        self.closes = []
        self.seq = -1
        self.cash = 1000000000
        self.core_qty = 0
        self.core_cost = 0
        self.scalp_qty = 0
        self.scalp_cost = 0
        self.scalp_kind = None       # "scalp" or "timer" while a scalp is open
        self.scalp_fill_bar = -1     # seq of the bar whose open filled the scalp buy
        self.core_peak = 0           # best core profit in bps since the core opened
        self.core_open = False
        self.last_core_exit = -1000000
        self.last_act = -1000000
        self.pending = {}            # client_id -> (side, tag, notional_or_qty)
        self.counters = {"bc": 0, "bs": 0, "sa": 0, "ss": 0}

    # -- history -----------------------------------------------------------
    def note_bar(self, close, seq):
        self.closes.append(close)
        self.seq = seq

    def ret_bps(self, n):
        if len(self.closes) <= n:
            return 0
        old = self.closes[-1 - n]
        return (self.closes[-1] - old) * 10000 // old

    def mean120(self):
        if len(self.closes) < 120:
            return 0
        return sum(self.closes[-120:]) // 120

    # -- fills and account -------------------------------------------------
    def _new_id(self, prefix):
        self.counters[prefix] += 1
        return prefix + str(self.counters[prefix])

    def _reduce(self, bucket, qty):
        """Take qty out of a bucket ("core" or "scalp"), cutting its cost pro rata."""
        if bucket == "core":
            have = self.core_qty
            if have <= 0:
                return
            take = qty if qty < have else have
            self.core_cost -= self.core_cost * take // have
            self.core_qty -= take
            if self.core_qty <= 0:
                self.core_qty = 0
                self.core_cost = 0
        else:
            have = self.scalp_qty
            if have <= 0:
                return
            take = qty if qty < have else have
            self.scalp_cost -= self.scalp_cost * take // have
            self.scalp_qty -= take
            if self.scalp_qty <= 0:
                self.scalp_qty = 0
                self.scalp_cost = 0
                self.scalp_kind = None

    def apply_fill(self, fill):
        """Fold one reported fill into the buckets. Rejected fills change nothing."""
        cid = fill.get("client_id", "")
        if cid.startswith("_"):
            return
        info = self.pending.pop(cid, None)
        if info is None:
            return
        if fill.get("status") != "filled":
            return
        side, tag = info[0], info[1]
        qty = int(fill.get("qty", "0"))
        if qty <= 0:
            return
        if side == "buy":
            cost = int(fill.get("notional_quote_units", "0") or 0)
            if cost <= 0:
                cost = info[2]
            if tag == "core":
                was_open = self.core_qty > 0
                self.core_qty += qty
                self.core_cost += cost
                if not was_open:
                    self.core_peak = 0
                    self.core_open = True
            else:
                self.scalp_qty += qty
                self.scalp_cost += cost
                self.scalp_fill_bar = int(fill.get("fill_bar", self.seq))
        else:
            if tag == "all":
                left = qty
                take = left if left < self.scalp_qty else self.scalp_qty
                self._reduce("scalp", take)
                left -= take
                if left > 0:
                    self._reduce("core", left)
                if self.core_qty <= 0:
                    self.core_open = False
            elif tag == "scalp":
                self._reduce("scalp", qty)
            else:
                self._reduce("core", qty)

    def apply_account(self, cash, total_qty, total_cost):
        """Cash is authoritative. Bucket costs stay fill-derived: the harness
        cuts total cost pro rata on a partial sell, which would blur the two
        buckets' own cost bases, so only a quantity mismatch rescales them."""
        self.cash = cash
        if total_qty <= 0:
            self.core_qty = 0
            self.core_cost = 0
            self.scalp_qty = 0
            self.scalp_cost = 0
            self.scalp_kind = None
            self.core_open = False
            return
        mine = self.core_qty + self.scalp_qty
        if mine != total_qty and mine > 0:
            self.core_qty = self.core_qty * total_qty // mine
            self.core_cost = self.core_cost * total_qty // mine
            self.scalp_qty = total_qty - self.core_qty
            self.scalp_cost = self.scalp_cost * total_qty // mine
            if self.core_qty <= 0:
                self.core_open = False
            if self.scalp_qty <= 0:
                self.scalp_kind = None

    # -- decisions ---------------------------------------------------------
    def _buy(self, prefix, tag, notional):
        cid = self._new_id(prefix)
        self.pending[cid] = ("buy", tag, notional)
        self.last_act = self.seq
        return {"side": "buy", "client_id": cid, "symbol": SYMBOL,
                "notional_quote_units": notional, "max_slippage_bps": P_SLIP}

    def _sell(self, prefix, tag, qty):
        cid = self._new_id(prefix)
        self.pending[cid] = ("sell", tag, qty)
        self.last_act = self.seq
        return {"side": "sell", "client_id": cid, "symbol": SYMBOL,
                "qty": qty, "max_slippage_bps": P_SLIP}

    def core_signal(self):
        if len(self.closes) < 121:
            return False
        if self.seq - self.last_core_exit < P_CORE_COOLDOWN:
            return False
        if self.ret_bps(60) <= P_CORE_R60:
            return False
        if self.ret_bps(120) <= P_CORE_R120:
            return False
        if self.closes[-1] <= self.mean120():
            return False
        return True

    def decide(self):
        """One reply's orders for the bar just closed. At most one action a bar."""
        if not self.closes:
            return []
        close = self.closes[-1]
        r60 = self.ret_bps(60)
        total_qty = self.core_qty + self.scalp_qty
        # 1. Core exit: trailing give-back, hard stop, or trend reversal. Sells all.
        if self.core_qty > 0:
            cpb = pb_of(self.core_qty, self.core_cost, close)
            if cpb > self.core_peak:
                self.core_peak = cpb
            if (r60 < P_CORE_R60_EXIT or cpb <= -P_CORE_STOP
                    or self.core_peak - cpb >= P_CORE_TRAIL):
                self.last_core_exit = self.seq
                self.core_open = False
                return [self._sell("sa", "all", total_qty)]
        # 2. Scalp exit on its own bucket's profit, stop, or hold limit.
        if self.scalp_qty > 0:
            spb = pb_of(self.scalp_qty, self.scalp_cost, close)
            held = self.seq - self.scalp_fill_bar
            hold = P_SCALP_HOLD if self.scalp_kind == "scalp" else P_TIMER_HOLD
            if spb >= P_SCALP_TAKE or spb <= -P_SCALP_STOP or held >= hold:
                return [self._sell("ss", "scalp", self.scalp_qty)]
        # 3. Core entry (upgrades a scalp position: buys the remaining cash).
        if self.core_qty <= 0 and self.core_signal():
            reserve = P_CORE_RESERVE if self.cash >= 300000000 else 0
            notional = self.cash - reserve
            if notional >= self.min_notional:
                return [self._buy("bc", "core", notional)]
        # 4. Scalp entry on a dip, or timer entry when flat and quiet.
        if self.scalp_qty <= 0 and len(self.closes) > P_DIP_LOOKBACK:
            r120 = self.ret_bps(120)
            if (self.cash >= P_SCALP_SIZE and r60 >= P_TREND_FILTER
                    and r120 >= P_TREND_FILTER120
                    and self.ret_bps(P_DIP_LOOKBACK) <= P_DIP_ENTRY):
                order = self._buy("bs", "scalp", P_SCALP_SIZE)
                self.scalp_kind = "scalp"
                return [order]
            if ((self.core_qty <= 0 or P_TIMER_WHILE_CORE)
                    and self.cash >= P_SCALP_SIZE
                    and self.seq - self.last_act >= P_TIMER_GAP
                    and r60 >= P_TIMER_FILTER):
                order = self._buy("bs", "scalp", P_SCALP_SIZE)
                self.scalp_kind = "timer"
                return [order]
        return []


BOT = Bot()


def on_hello(state):
    """Read the min notional (and symbol) the hello carries; fall back if absent."""
    global SYMBOL
    symbols = state.hello.get("symbols") or []
    if symbols:
        SYMBOL = symbols[0]["symbol"]
    fees = state.hello.get("fees") or {}
    raw = fees.get("min_notional_quote_units")
    if raw is not None:
        BOT.min_notional = int(raw)


def on_batch(state, batch):
    """One batch in, one reply out. Fills first, then the account, then decide."""
    if state.warming_up:
        return []
    for fill in batch.get("fills", []):
        BOT.apply_fill(fill)
    holding = state.positions.get(SYMBOL)
    total_qty = holding.qty if holding is not None else 0
    total_cost = holding.cost if holding is not None else 0
    BOT.apply_account(state.cash, total_qty, total_cost)
    fresh = [b for b in batch.get("bars", []) if b.get("symbol") == SYMBOL]
    if not fresh:
        return []
    BOT.note_bar(int(fresh[0]["c"]), state.seq)
    return BOT.decide()


if __name__ == "__main__":
    makefun_bars.run(on_batch, on_hello=on_hello)
