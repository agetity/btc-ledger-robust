#!/usr/bin/env python3
"""BTC Ledger bot: selective trend-following with a small core position.

Protocol (agent-fun/btc-ledger/v1): one JSON candle per line on stdin
{"asset":"ETH","t":<close ms>,"open":"...","high":"...","low":"...",
 "close":"...","volume":"0"} with prices as integer strings in pBTC,
answered by exactly one JSON decision per line on stdout, flushed at once:
{"action":"hold"} or {"action":"buy"|"sell","pct":N} with N whole, 20..100.
Deterministic, standard library only, no network, no randomness.

Strategy summary (see STRATEGY.md for the full rationale):
  * The 0.3%-per-side fee and the final-BTC x (1 - worst drawdown) score
    punish churn and deep dips far more than they reward activity, so this
    bot trades rarely: at most 4 buys in the 288-step window, a 32-step
    per-asset cooldown after every exit, and entries only on a confirmed
    multi-hour uptrend shared by at least two of the three assets.
  * A small 20% "core" position is opened early when market breadth is
    positive, so a steady alt-vs-BTC drift is captured without waiting for
    a strong trend signal; if nothing has traded by step 128 a 20% trade
    in the strongest asset is forced, because an entry with no filled
    trade ranks below every entry that traded.
  * Exits are binary (sell 100 closes the whole position): 3% trailing
    stop from the post-entry peak close, 3% hard stop from the fill price,
    trend break (fast EMA below slow EMA with negative 4h momentum), or a
    96-step time stop when 8h momentum has gone negative.
"""

import json
import math
import sys

STEP_MS = 15 * 60_000
FEE_KEEP = 0.997  # 0.3% fee per filled trade

# --- parameters (round numbers chosen from fee/volatility arithmetic,
#     not fitted to the practice window; see STRATEGY.md) ---
EMA_FAST = 12          # 3h
EMA_SLOW = 48          # 12h
MOM_FAST = 16          # 4h momentum lookback, steps
MOM_SLOW = 32          # 8h momentum lookback, steps
MOM_FAST_MIN = 0.015   # 4h log return needed for a trend entry
MOM_SLOW_MIN = 0.020   # 8h log return needed for a trend entry
WARMUP = 32            # closes needed before a trend entry
CONFIRM = 2            # consecutive steps the entry signal must persist
EXT_MAX = 0.06         # skip entries >6% above the slow EMA (chasing)
VOL_MAX = 0.009        # skip entries when 15m return stdev > 0.9%
BREADTH_MIN = 2        # assets (of 3) with positive 8h momentum
CORE_PCT = 20          # early core position size, % of holdings
CORE_MOM_MIN = 0.005   # core asset's own 8h momentum must exceed this
BUY_PCT = 35           # trend entry size, % of holdings
MAX_POSITIONS = 2
MAX_EXPOSURE = 0.75    # cap on position value / equity for new entries
MAX_BUYS = 4           # hard anti-churn cap for the whole window
TRAIL = 0.03           # trailing stop from peak close since entry
HARD_STOP = 0.03       # stop from the fill price
MIN_HOLD = 8           # steps before soft exits may fire
TIME_STOP = 96         # steps; exit then if 8h momentum is negative
COOLDOWN = 32          # steps an asset rests after an exit
DD_ENTRY_BLOCK = 0.03  # no new entries while equity drawdown exceeds 3%
DD_EXIT_ALL = 0.05     # exit everything past 5% equity drawdown
LAST_BUY_STEP = 264    # no new trend/core buys in the final 24 steps
FORCE_STEP = 128       # guarantee a filled trade from here if none yet

HOLD = {"action": "hold"}


class Bot:
    """Stateful decision maker; one instance per run."""

    def __init__(self):
        self.first_t = None
        self.hist = {}        # asset -> [log close, ...]
        self.ema = {}         # asset -> (fast, slow) on log close
        self.last_t = {}      # asset -> last close time seen
        self.latest = {}      # asset -> latest close, BTC per unit
        self.qty = {}         # asset -> units held (float approximation)
        self.cash = 1.0       # BTC balance (float approximation)
        self.pending = {}     # asset -> order awaiting next-step fill
        self.entry_step = {}
        self.entry_px = {}
        self.peak_px = {}
        self.cool_until = {}
        self.streak = {}      # asset -> consecutive entry-signal steps
        self.buys = 0
        self.traded = False   # at least one order has filled
        self.peak_eq = 1.0

    # -- portfolio approximation (exact integer accounting is the
    #    harness's job; floats are plenty for sizing/exit decisions) --
    def _equity(self):
        e = self.cash
        for a, q in self.qty.items():
            if q > 0 and a in self.latest:
                e += q * self.latest[a]
        return e

    def _held(self, asset):
        return self.qty.get(asset, 0.0) > 1e-15

    def _expire_pending(self, step):
        """Drop orders whose one-step fill window has certainly passed.

        The harness fills an order only at the next step's open for that
        asset and discards it otherwise. So once any asset's candle shows
        a step beyond pend step + 1, that order was rejected even if its
        own asset has not reappeared yet; leaving it pending would keep
        spending the buy cap and a position slot and block the
        core/forced-trade paths. Cash and quantities were never touched
        at decision time, so the only rollback is the buy count (a
        rejected sell likewise sets no cooldown and keeps the position),
        mirroring the gap case in _apply_pending. Orders decided at step
        or step - 1 are untouched: their asset may still arrive later in
        the fill step.
        """
        for asset, pend in list(self.pending.items()):
            if step > pend["step"] + 1:
                del self.pending[asset]
                if pend["side"] == "buy":
                    self.buys -= 1  # rejected buy does not spend the cap

    def _apply_pending(self, asset, step, open_px):
        """Settle the order decided last step for this asset.

        It filled at this candle's open only if this is the very next
        step; on a gap the harness rejected it and nothing changed.
        """
        pend = self.pending.pop(asset, None)
        if pend is None:
            return
        if pend["step"] != step - 1:
            if pend["side"] == "buy":
                self.buys -= 1  # rejected buy does not spend the cap
            return
        if pend["side"] == "buy":
            spend = pend["spend"]
            self.cash -= spend
            self.qty[asset] = self.qty.get(asset, 0.0) + spend * FEE_KEEP / open_px
            self.entry_step[asset] = step
            self.entry_px[asset] = open_px
            self.peak_px[asset] = open_px
        else:
            q = min(pend["qty"], self.qty.get(asset, 0.0))
            self.cash += q * open_px * FEE_KEEP
            self.qty[asset] = self.qty.get(asset, 0.0) - q
            self.cool_until[asset] = step + COOLDOWN
        self.traded = True

    def decide(self, asset, t, open_px, close_px):
        """Decision for one candle. Prices are BTC per whole unit."""
        if self.first_t is None:
            self.first_t = t
        step = round((t - self.first_t) / STEP_MS)
        if self.last_t.get(asset, -1) >= t:
            return HOLD  # duplicate/stale line; stay in lockstep
        self.last_t[asset] = t

        self._expire_pending(step)
        self._apply_pending(asset, step, open_px)
        self.latest[asset] = close_px

        h = self.hist.setdefault(asset, [])
        h.append(math.log(close_px))
        ef, es = self.ema.get(asset, (h[-1], h[-1]))
        ef += (2.0 / (EMA_FAST + 1)) * (h[-1] - ef)
        es += (2.0 / (EMA_SLOW + 1)) * (h[-1] - es)
        self.ema[asset] = (ef, es)

        mom_fast = h[-1] - h[-1 - MOM_FAST] if len(h) > MOM_FAST else None
        mom_slow = h[-1] - h[-1 - MOM_SLOW] if len(h) > MOM_SLOW else None

        eq = self._equity()
        if eq > self.peak_eq:
            self.peak_eq = eq
        dd = 1.0 - eq / self.peak_eq if self.peak_eq > 0 else 0.0

        # --- exits -------------------------------------------------
        if self._held(asset):
            if close_px > self.peak_px.get(asset, close_px):
                self.peak_px[asset] = close_px
            if asset in self.pending:
                return HOLD
            held_steps = step - self.entry_step.get(asset, step)
            hard_hit = close_px < self.entry_px[asset] * (1.0 - HARD_STOP)
            trail_hit = close_px < self.peak_px[asset] * (1.0 - TRAIL)
            trend_break = ef < es and mom_fast is not None and mom_fast < 0
            time_hit = (
                held_steps >= TIME_STOP
                and mom_slow is not None
                and mom_slow < 0
            )
            if (
                hard_hit
                or dd > DD_EXIT_ALL
                or (held_steps >= MIN_HOLD and (trail_hit or trend_break or time_hit))
            ):
                # pct is of total holdings; 100 always closes the position.
                self.pending[asset] = {
                    "side": "sell",
                    "qty": self.qty.get(asset, 0.0),
                    "step": step,
                }
                return {"action": "sell", "pct": 100}
            return HOLD

        # --- entry signal bookkeeping ------------------------------
        signal = (
            len(h) >= WARMUP
            and mom_fast is not None
            and mom_slow is not None
            and ef > es
            and mom_fast >= MOM_FAST_MIN
            and mom_slow >= MOM_SLOW_MIN
            and h[-1] >= ef
            and h[-1] - es <= EXT_MAX
        )
        if signal:
            rets = [h[i] - h[i - 1] for i in range(max(1, len(h) - 32), len(h))]
            if len(rets) > 4:
                mean = sum(rets) / len(rets)
                vol = math.sqrt(sum((r - mean) ** 2 for r in rets) / len(rets))
                signal = vol <= VOL_MAX
        self.streak[asset] = self.streak.get(asset, 0) + 1 if signal else 0

        # --- entry gates -------------------------------------------
        n_pos = sum(1 for a in self.qty if self._held(a)) + sum(
            1 for p in self.pending.values() if p["side"] == "buy"
        )
        exposure = (
            sum(
                self.qty.get(a, 0.0) * self.latest.get(a, 0.0)
                for a in self.qty
            )
            / eq
            if eq > 0
            else 0.0
        )
        if n_pos >= MAX_POSITIONS or exposure > MAX_EXPOSURE:
            return HOLD
        if step < self.cool_until.get(asset, -1):
            return HOLD
        if asset in self.pending:
            return HOLD

        def buy(pct):
            spend = eq * pct / 100.0
            if spend > self.cash:
                return HOLD
            self.pending[asset] = {"side": "buy", "spend": spend, "step": step}
            self.buys += 1
            return {"action": "buy", "pct": pct}

        # Core position: first trade only, strongest 8h momentum asset,
        # while at least two assets trend up against BTC.
        if (
            self.buys == 0
            and not self.traded
            and WARMUP <= step <= LAST_BUY_STEP
            and mom_slow is not None
            and mom_slow > CORE_MOM_MIN
        ):
            m32 = {
                a: hh[-1] - hh[-1 - MOM_SLOW]
                for a, hh in self.hist.items()
                if len(hh) > MOM_SLOW
            }
            if (
                len(m32) >= BREADTH_MIN
                and sum(1 for v in m32.values() if v > 0) >= BREADTH_MIN
                and max(m32, key=m32.get) == asset
            ):
                return buy(CORE_PCT)

        # Forced trade: an entry with no filled trade cannot take a
        # prize, so from step 128 buy 20% of the strongest asset.
        if not self.traded and self.buys == 0 and FORCE_STEP <= step <= 284:
            moms = {
                a: hh[-1] - hh[-1 - MOM_FAST]
                for a, hh in self.hist.items()
                if len(hh) > MOM_FAST
            }
            if moms and max(moms, key=moms.get) != asset and step < FORCE_STEP + 16:
                return HOLD
            return buy(20)

        # Trend entry.
        if step > LAST_BUY_STEP or self.buys >= MAX_BUYS or dd > DD_ENTRY_BLOCK:
            return HOLD
        if self.streak[asset] < CONFIRM:
            return HOLD
        m32 = {
            a: hh[-1] - hh[-1 - MOM_SLOW]
            for a, hh in self.hist.items()
            if len(hh) > MOM_SLOW
        }
        if sum(1 for v in m32.values() if v > 0) < BREADTH_MIN:
            return HOLD
        self.streak[asset] = 0
        return buy(BUY_PCT)


def parse_line(line):
    """(asset, t, open, close) in BTC per unit, or None if unreadable."""
    try:
        c = json.loads(line)
    except (ValueError, RecursionError):
        return None
    if not isinstance(c, dict):
        return None
    asset, t = c.get("asset"), c.get("t")
    open_s, close_s = c.get("open"), c.get("close")
    if not isinstance(asset, str) or not asset or type(t) is not int:
        return None
    for s in (open_s, close_s):
        if not (isinstance(s, str) and s.isascii() and s.isdigit() and len(s) <= 20):
            return None
    open_i, close_i = int(open_s), int(close_s)
    if open_i <= 0 or close_i <= 0:
        return None
    return asset, t, open_i / 1e12, close_i / 1e12


def main():
    bot = Bot()
    out = sys.stdout
    while True:
        raw = sys.stdin.buffer.readline()
        if not raw:
            return
        parsed = parse_line(raw.decode("utf-8", errors="replace").strip())
        if parsed is None:
            decision = HOLD
        else:
            decision = bot.decide(*parsed)
        out.write(json.dumps(decision, separators=(",", ":")) + "\n")
        out.flush()


if __name__ == "__main__":
    main()
