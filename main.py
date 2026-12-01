"""Scalp Runner II: a long-only cbBTC bot for the 4-hour bars-replay race.

Design, in one paragraph: a hysteresis trend core does the earning. It
opens only when the 120-bar return is clearly positive and the 12-bar
return agrees, builds toward a fixed share of equity in tranches, and
gets out on a momentum flip, a hard stop under cost, a trailing stop
from the position's best mark. Around
the core, a small timer lot turns over on a fixed 10-bar cadence so
the entry keeps trading through flat stretches; a timer lot is only
opened into short-term strength and is closed on a small stop, a
small take-profit, a momentum fade or a maximum age. The timer lot is
sized at the minimum the race counts as a real trade and is never
allowed to grow into a second position. Every buy is gated on the
pool impact the shim quotes, so size never pays more than a set
number of basis points of impact. The bot is a pure function of the
bars it has seen: no clock, no environment, no randomness, so the
two grading runs agree byte for byte.
"""

import os
import sys

sys.path.insert(
    0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor")
)
import makefun_bars

# --- strategy constants -------------------------------------------------
LOOK_FAST = 12          # bars in the short momentum window
LOOK_MID = 120           # bars in the trend window that gates the core
ENTER_MID = 0.0040      # trend-window return needed to open the core
EXIT_MID = -0.0200      # trend-window return that closes the core
CORE_TARGET = 0.85      # share of equity the core builds toward
TRANCHE = 0.22          # most one core buy may add, as a share of equity
HARD_STOP = 0.991       # sell the core under this value/cost ratio
TRAIL_STOP = 0.025      # sell the core this far under its best ratio
IMPACT_CAP_BPS = 35     # skip a buy whose quoted impact exceeds this
SLIPPAGE_BPS = 250      # max_slippage_bps sent with every order
TIMER_GAP = 10          # bars between timer-lot entries
TIMER_LOT_USDC = 112    # timer lot size in USDC (race counts >= 100)
TIMER_MAX_AGE = 24      # bars a filled timer lot may sit before selling
TIMER_STOP = 0.9965     # sell the timer lot under entry price times this
TIMER_TAKE = 1.005      # sell the timer lot over entry price times this
TIMER_FLOOR = -0.004    # no timer entry while the trend return is below this
TIMER_FAST_IN = 0.001   # 12-bar return needed for a timer entry
TIMER_FAST_OUT = -0.0005  # 12-bar return that ends a timer lot early
MIN_BUY_USDC = 105      # never send a buy under this many USDC


class Book:
    """The bot's own ledger, rebuilt from the fills the harness reports.

    The harness account is the truth for how much is held in total; this
    ledger only splits that total into the core lot and the timer lot,
    which is all the strategy needs to exit each lot on its own rule.
    """

    def __init__(self):
        self.closes = []
        self.tradable = 0
        self.core_qty = 0
        self.timer_qty = 0
        self.timer_age = 0
        self.timer_entry_price = 0
        self.peak_ratio = 0.0
        self.core_bars = 0
        self.core_pending = False
        self.timer_pending = False
        self.serial = 0

    def next_id(self, tag):
        self.serial += 1
        return "%s-%d" % (tag, self.serial)

    def absorb_fills(self, batch):
        for fill in batch.get("fills", []):
            if fill.get("status") != "filled":
                continue
            cid = fill.get("client_id") or ""
            qty = int(fill.get("qty", "0"))
            if cid.startswith("core"):
                if fill.get("side") == "buy":
                    self.core_qty += qty
                else:
                    self.core_qty = max(0, self.core_qty - qty)
                    self.core_pending = False
            elif cid.startswith("tmr"):
                if fill.get("side") == "buy":
                    self.timer_qty += qty
                    self.timer_age = 0
                    self.timer_entry_price = int(fill.get("price", "0"))
                else:
                    self.timer_qty = max(0, self.timer_qty - qty)
                    self.timer_pending = False
                    if self.timer_qty == 0:
                        self.timer_entry_price = 0


BOOK = Book()
SYMBOL = [None]
QUOTE_SCALE = [6]


def on_hello(state):
    SYMBOL[0] = next(iter(state.symbols))
    QUOTE_SCALE[0] = int(state.hello["capital"]["quote_scale"])


def usdc(amount):
    """A whole-USDC figure as raw quote units."""
    return amount * 10 ** QUOTE_SCALE[0]


def ret(closes, look):
    if len(closes) <= look:
        return 0.0
    return closes[-1] / closes[-1 - look] - 1.0


def on_batch(state, batch):
    book = BOOK
    sym = SYMBOL[0]
    book.absorb_fills(batch)
    bar = state.latest.get(sym)
    if bar is None:
        return []
    book.closes.append(int(bar["c"]))
    if state.warming_up:
        return []
    book.tradable += 1

    held = state.positions.get(sym)
    total_qty = held.qty if held else 0
    if total_qty == 0:
        book.core_qty = 0
        book.timer_qty = 0
        book.timer_entry_price = 0
        book.peak_ratio = 0.0
        book.core_bars = 0
    book.core_qty = min(book.core_qty, total_qty)
    book.timer_qty = min(book.timer_qty, total_qty - book.core_qty)
    if book.timer_qty > 0:
        book.timer_age += 1
    if book.core_qty > 0:
        book.core_bars += 1

    cost = held.cost if held else 0
    value = state.value(sym, total_qty) if total_qty else 0
    ratio = (value / cost) if cost > 0 and total_qty > 0 else 0.0
    if book.core_qty > 0 and ratio > book.peak_ratio:
        book.peak_ratio = ratio

    r_fast = ret(book.closes, LOOK_FAST)
    r_mid = ret(book.closes, LOOK_MID)
    orders = []

    # --- exits first -----------------------------------------------------
    core_exit = False
    if book.core_qty > 0 and not book.core_pending:
        if ratio and ratio < HARD_STOP:
            core_exit = True
        elif book.peak_ratio and book.peak_ratio - ratio > TRAIL_STOP:
            core_exit = True
        elif r_mid < EXIT_MID:
            core_exit = True
    if core_exit:
        orders.append(
            {
                "side": "sell",
                "client_id": book.next_id("core"),
                "symbol": sym,
                "qty": book.core_qty,
                "max_slippage_bps": SLIPPAGE_BPS,
            }
        )
        book.core_pending = True
        book.peak_ratio = 0.0
        book.core_bars = 0

    timer_exit = False
    if book.timer_qty > 0 and not book.timer_pending:
        close_now = book.closes[-1]
        entry = book.timer_entry_price
        if entry and close_now <= entry * TIMER_STOP:
            timer_exit = True
        elif entry and close_now >= entry * TIMER_TAKE:
            timer_exit = True
        elif book.timer_age >= 3 and r_fast < TIMER_FAST_OUT:
            timer_exit = True
        elif book.timer_age >= TIMER_MAX_AGE:
            timer_exit = True
    if timer_exit and len(orders) < 2:
        orders.append(
            {
                "side": "sell",
                "client_id": book.next_id("tmr"),
                "symbol": sym,
                "qty": book.timer_qty,
                "max_slippage_bps": SLIPPAGE_BPS,
            }
        )
        book.timer_pending = True

    if orders:
        return orders

    # --- core entry and build ---------------------------------------------
    if r_mid > ENTER_MID and r_fast > 0.0 and not book.core_pending:
        core_value = state.value(sym, book.core_qty) if book.core_qty else 0
        want = int(CORE_TARGET * state.equity) - core_value
        step = int(TRANCHE * state.equity)
        amount = min(want, step, int(state.cash * 0.95), state.weight_room(sym))
        impact = state.impact_bps(sym, amount) if amount > 0 else None
        if amount >= usdc(MIN_BUY_USDC) and impact is not None and impact <= IMPACT_CAP_BPS:
            orders.append(
                {
                    "side": "buy",
                    "client_id": book.next_id("core"),
                    "symbol": sym,
                    "notional_quote_units": amount,
                    "max_slippage_bps": SLIPPAGE_BPS,
                }
            )
            return orders

    # --- timer lot ----------------------------------------------------------
    if (
        book.tradable % TIMER_GAP == 0
        and book.timer_qty == 0
        and not book.timer_pending
        and r_mid > TIMER_FLOOR
        and r_fast > TIMER_FAST_IN
    ):
        amount = usdc(TIMER_LOT_USDC)
        impact = state.impact_bps(sym, amount)
        if (
            amount <= int(state.cash * 0.95)
            and amount <= state.weight_room(sym)
            and impact is not None
            and impact <= IMPACT_CAP_BPS
        ):
            orders.append(
                {
                    "side": "buy",
                    "client_id": book.next_id("tmr"),
                    "symbol": sym,
                    "notional_quote_units": amount,
                    "max_slippage_bps": SLIPPAGE_BPS,
                }
            )
    return orders


makefun_bars.run(on_batch, on_hello=on_hello)
