"""stocks-race-24h-xstocks: trend-following bot for tokenized US stocks.

Strategy (per asset, independent): confirmed EMA trend-following.
- Fast EMA (12 bars) vs slow EMA (40 bars) on closes.
- Enter long only when the fast EMA sits clearly above the slow EMA
  (gap >= 8 bps), the slow EMA has risen >= 5 bps over the last 25 bars,
  and the crossover is fresh (<= 8 bars old).
- Also allow a tightened dip-buy: price >= 15 bps below the slow EMA while
  the slow trend is still up, the fast EMA is turning up, and the latest
  close is up.
- Exits: a ladder of partial take-profits (60/90/140/190/240/290/330 bps,
  selling 10/15/25/25/34/50/50% of what remains), a final take-profit at
  +350 bps, a trailing stop of 100 bps from the peak, a hard stop-loss of
  80 bps from entry, and a cross-back exit confirmed over 8 bars.
- A 15-bar cooldown after each full exit keeps the bot from churning.
- Sizing: each buy spends at most 50% of available cash and never takes a
  position above 50% of equity; total exposure is capped by cash itself.

Deterministic: no clock, no environment, no randomness, no files. The only
inputs are the bars the harness sends, processed in a fixed symbol order.
Standard library only.
"""

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))
import makefun_bars

# --- strategy parameters (tuned on the kit dev window) -----------------------
FAST_N = 12            # fast EMA length (bars)
SLOW_N = 40            # slow EMA length (bars)
GAP_BPS = 8            # fast must exceed slow by this many bps to enter
SLOPE_N = 25           # slow-EMA rise measured over this many bars
SLOPE_BPS = 5          # slow EMA must have risen at least this many bps
FRESH_BARS = 8         # crossover must be this fresh (bars) to enter
DIP_BPS = 15           # dip-buy: price this far below the slow EMA
COOLDOWN_BARS = 15     # bars to wait after a full exit before re-entering
TP_BPS = 350           # final take-profit, bps above entry
TRAIL_BPS = 100        # trailing stop, bps below the peak since entry
STOP_BPS = 80          # hard stop-loss, bps below entry
XBACK_BARS = 8         # cross-back confirmed over this many bars to exit
# Partial take-profit ladder: (gain in bps, fraction of remaining qty sold).
LADDER = (
    (60, 0.10),
    (90, 0.15),
    (140, 0.25),
    (190, 0.25),
    (240, 0.34),
    (290, 0.50),
    (330, 0.50),
)
SIZE_FRAC_BPS = 5000   # each buy spends at most 50% of available cash
MIN_BUY_UNITS = 20_000_000  # smallest buy: 20 USDC (quote units are micro-USDC)
MAX_SLIPPAGE_BPS = 150      # worst 1-minute move seen on dev was 79 bps


class AssetState:
    """Per-symbol trend state, updated once per batch from closes."""

    __slots__ = ("closes", "fast", "slow", "fast_hist", "slow_hist", "cross_age",
                 "entry", "peak", "lvl", "cool_until")

    def __init__(self):
        self.closes = []       # close prices (raw ints) in bar order
        self.fast = None       # fast EMA (float, raw price units)
        self.slow = None       # slow EMA (float, raw price units)
        self.fast_hist = []    # fast EMA value after each bar
        self.slow_hist = []    # slow EMA value after each bar
        self.cross_age = None  # bars since fast crossed above slow (None: below)
        self.entry = None      # entry price of the open position (raw units)
        self.peak = None       # highest close since entry (raw units)
        self.lvl = 0           # next partial take-profit rung
        self.cool_until = -1   # bar index before which no new entry

    def update(self, close):
        """Fold a new close in; returns True once both EMAs are seeded."""
        self.closes.append(close)
        if self.fast is None:
            self.fast = float(close)
            self.slow = float(close)
        else:
            kf = 2.0 / (FAST_N + 1)
            ks = 2.0 / (SLOW_N + 1)
            prev_fast, prev_slow = self.fast, self.slow
            self.fast = close * kf + self.fast * (1.0 - kf)
            self.slow = close * ks + self.slow * (1.0 - ks)
            if self.fast > self.slow:
                if prev_fast <= prev_slow:
                    self.cross_age = 0
                elif self.cross_age is not None:
                    self.cross_age += 1
            else:
                self.cross_age = None
        self.slow_hist.append(self.slow)
        self.fast_hist.append(self.fast)
        return len(self.closes) >= SLOW_N + 5

    def slow_rising(self):
        """True when the slow EMA rose at least SLOPE_BPS over SLOPE_N bars."""
        n = len(self.slow_hist)
        if n <= SLOPE_N:
            return False
        old = self.slow_hist[n - 1 - SLOPE_N]
        return (self.slow - old) * 10000.0 / old >= SLOPE_BPS

    def gap_bps(self):
        """Fast-minus-slow gap in bps of the slow EMA."""
        return (self.fast - self.slow) * 10000.0 / self.slow


SYMBOLS = []        # fixed order from hello
STATE = {}          # symbol -> AssetState


def _reconcile(state):
    """Sync tracked positions with the harness account; use fill prices
    as entry prices for positions that just opened."""
    held = set(state.positions)
    for sym in list(STATE):
        if sym not in held:
            st = STATE[sym]
            st.entry = None
            st.peak = None
            st.lvl = 0


def _note_fills(state, batch):
    for fill in batch.get("fills", []):
        if fill.get("status") != "filled" or fill.get("side") != "buy":
            continue
        sym = fill["symbol"]
        st = STATE.get(sym)
        if st is None:
            continue
        price = int(fill["price"])
        if st.entry is None:
            st.entry = float(price)
            st.peak = float(price)
            st.lvl = 0
        else:
            # scale-in would blend the entry; we never scale in, so this
            # only guards against a stale record.
            st.entry = float(price)
            st.peak = max(st.peak, float(price))


def on_batch(state, batch):
    if state.warming_up:
        return []
    _note_fills(state, batch)
    _reconcile(state)
    orders = []
    cash_left = state.cash  # buys in one reply may not exceed cash on hand
    idx = state.seq
    for bar in batch["bars"]:
        sym = bar["symbol"]
        if sym not in STATE:
            continue
        st = STATE[sym]
        st.update(int(bar["c"]))
    for sym in SYMBOLS:
        st = STATE[sym]
        if st.fast is None or len(st.closes) < SLOW_N + 5:
            continue
        close = st.closes[-1]
        holding = state.positions.get(sym)
        if holding is not None:
            if st.entry is None:
                # Position exists but no fill price was seen (e.g. a replay
                # quirk): anchor on the latest close rather than guessing.
                st.entry = float(close)
                st.peak = float(close)
                st.lvl = 0
            st.peak = max(st.peak, float(close))
            qty = holding.qty
            entry = st.entry
            gain_bps = (close - entry) * 10000.0 / entry
            sell_qty = 0
            full_exit = False
            if st.lvl < len(LADDER) and gain_bps >= LADDER[st.lvl][0]:
                sell_qty = int(qty * LADDER[st.lvl][1])
                st.lvl += 1
            elif gain_bps >= TP_BPS:
                sell_qty = qty
                full_exit = True
            elif (st.peak - close) * 10000.0 / st.peak >= TRAIL_BPS:
                sell_qty = qty
                full_exit = True
            elif (entry - close) * 10000.0 / entry >= STOP_BPS:
                sell_qty = qty
                full_exit = True
            elif st.fast < st.slow:
                # Cross-back confirmed over XBACK_BARS consecutive bars
                # with the fast EMA below the slow EMA.
                n = len(st.closes)
                cnt = 0
                j = n - 1
                while j >= 0 and st.fast_hist[j] < st.slow_hist[j]:
                    cnt += 1
                    j -= 1
                if cnt >= XBACK_BARS:
                    sell_qty = qty
                    full_exit = True
            if sell_qty > 0:
                if sell_qty >= qty:
                    sell_qty = qty
                    full_exit = True
                # A partial sell must still be worth >= $1 unless it
                # empties the position.
                if sell_qty < qty and state.value(sym, sell_qty) < 1_000_000:
                    continue
                orders.append({"side": "sell", "symbol": sym, "qty": sell_qty,
                               "max_slippage_bps": MAX_SLIPPAGE_BPS})
                if full_exit:
                    st.cool_until = idx + COOLDOWN_BARS
            continue
        # Flat: look for an entry.
        if idx < st.cool_until:
            continue
        if not st.slow_rising():
            continue
        gap = st.gap_bps()
        fresh = st.cross_age is not None and st.cross_age <= FRESH_BARS
        enter = False
        if gap >= GAP_BPS and fresh:
            enter = True
        else:
            # Tightened dip-buy: clearly below the slow EMA, trend still
            # up, fast EMA turning up, latest close up.
            dip = (st.slow - close) * 10000.0 / st.slow
            n = len(st.closes)
            fast_up = (n >= 3 and st.fast_hist[-1] > st.fast_hist[-2]
                       and st.fast_hist[-2] > st.fast_hist[-3])
            if (dip >= DIP_BPS and fast_up
                    and close > st.closes[-2]):
                enter = True
        if not enter:
            continue
        room = state.weight_room(sym)
        budget = min(cash_left * SIZE_FRAC_BPS // 10000, room)
        if budget < MIN_BUY_UNITS:
            continue
        orders.append({"side": "buy", "symbol": sym,
                       "notional_quote_units": budget,
                       "max_slippage_bps": MAX_SLIPPAGE_BPS})
        cash_left -= budget
    return orders


def on_hello(state):
    global SYMBOLS
    SYMBOLS = [s["symbol"] for s in state.hello["symbols"]]
    for sym in SYMBOLS:
        STATE[sym] = AssetState()


makefun_bars.run(on_batch, on_hello=on_hello)
