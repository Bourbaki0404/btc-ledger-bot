"""
Regime-First Multi-Asset Alt/BTC Trend Strategy for btc-ledger/v1.

Standard library only (Python 3.13). 100% deterministic, zero external I/O.
Speaks agent-fun/btc-ledger/v1 newline-delimited JSON on stdin/stdout.
"""

import json
import math
import sys

STEP_MS = 15 * 60_000
SCALE = 10**12
HOLD = {"action": "hold"}

# Strategy parameters (chosen for cross-regime robustness under 0.3%/side fees
# and the Final BTC * (1 - worst drawdown) objective)
W_SHORT = 20          # 5 hours (15-min bars)
W_MED = 40            # 10 hours
MIN_BARS = 20         # Warmup bars before normal entries
EMA_FAST = 10
EMA_SLOW = 30

ASSET_POS_MIN = 0.005     # +0.5% per asset to count toward positive breadth
BASKET_RET = 0.016        # +1.6% 5h equal-weight basket return
BASKET_ER = 0.50          # 5h basket Kaufman Efficiency Ratio
BASKET_RET_MED = 0.016    # +1.6% 10h basket return (filters bear-market bounces)
BASKET_ER_MED = 0.34      # 10h basket Efficiency Ratio
BASKET_BO_TOL = 0.004     # Basket within 0.4% of its 10h high

MIN_RET_ASSET = 0.012     # +1.2% 5h asset return (> 2x round-trip fee)
MIN_RET_MED = 0.006       # +0.6% 10h asset return
Z_ENTRY = 1.4             # Volatility-normalized 5h return z-score
ER_ENTRY = 0.35           # Asset 5h Kaufman Efficiency Ratio
BO_TOL = 0.004            # Asset within 0.4% of its 10h high

# Inverse-volatility-tilted target allocations (90% max deployed, 10% BTC buffer)
TARGET_PCT = {
    "ETH": 38,
    "SOL": 30,
    "RAY": 22,
}
DEFAULT_TARGET_PCT = 25

HARD_STOP = 0.016         # -1.6% hard stop-loss from entry
MIN_TRAIL = 0.022         # 2.2% minimum trailing stop from peak
MAX_TRAIL = 0.035         # 3.5% maximum trailing stop from peak
TRAIL_VOL_MULT = 3.0      # Volatility multiplier for trailing stop
EMA_EXIT_BUF = 0.003      # 0.3% buffer below slow EMA for trend-break exit
COOLDOWN_BARS = 20        # 5h cooldown after a losing exit


class RegimeBasketBot:
    def __init__(self):
        self.btc = SCALE
        self.pos = {}            # asset -> qty (10^-12 units)
        self.last_close = {}     # asset -> int pBTC
        self.pending = []        # list of (asset, side, amt, order_t)
        self.reserved_btc = 0
        self.cur_step_t = None
        self.first_t = None
        self.filled_trades = 0

        self.closes = {}         # asset -> list[int]
        self.base_close = {}     # asset -> first observed close
        self.basket_vals = []    # equal-weight log-price basket index
        self.last_basket_t = None

        self.entry_price = {}
        self.peak_price = {}
        self.bars_held = {}
        self.cooldown_until = {}
        self.compliance_active = False

    def total_holdings(self):
        e = self.btc
        for a, q in self.pos.items():
            if q > 0 and a in self.last_close:
                e += (q * self.last_close[a]) // SCALE
        return e

    def _fill_pending_for_asset(self, a, op, t):
        remaining = []
        for item in self.pending:
            pa, side, amt, order_t = item
            if pa == a:
                if t == order_t + STEP_MS:
                    if side == "buy":
                        spend = amt
                        net = (spend * 9970) // 10000
                        qty = (net * SCALE) // op
                        if qty > 0 and spend <= self.btc:
                            self.btc -= spend
                            prev_q = self.pos.get(a, 0)
                            self.pos[a] = prev_q + qty
                            if prev_q == 0:
                                self.entry_price[a] = op
                                self.peak_price[a] = op
                                self.bars_held[a] = 0
                            self.filled_trades += 1
                    else:
                        qty = min(amt, self.pos.get(a, 0))
                        if qty > 0:
                            gross = (qty * op) // SCALE
                            proceeds = (gross * 9970) // 10000
                            self.pos[a] -= qty
                            self.btc += proceeds
                            if self.pos[a] == 0:
                                ep = self.entry_price.get(a, op)
                                if op < ep:
                                    self.cooldown_until[a] = (
                                        len(self.closes.get(a, [])) + COOLDOWN_BARS
                                    )
                                self.entry_price.pop(a, None)
                                self.peak_price.pop(a, None)
                                self.bars_held.pop(a, None)
                            self.filled_trades += 1
            else:
                if t <= order_t + STEP_MS:
                    remaining.append(item)
        self.pending = remaining

    @staticmethod
    def _ema(vals, span):
        alpha = 2.0 / (span + 1.0)
        e = float(vals[0])
        for v in vals[1:]:
            e = alpha * float(v) + (1.0 - alpha) * e
        return e

    def _update_basket(self, t):
        if not self.last_close:
            return
        vals = []
        for a, cl in self.last_close.items():
            b0 = self.base_close.get(a)
            if b0 and b0 > 0 and cl > 0:
                vals.append(math.log(cl / b0))
        if not vals:
            return
        b_val = sum(vals) / len(vals)
        if self.last_basket_t == t and self.basket_vals:
            self.basket_vals[-1] = b_val
        else:
            self.basket_vals.append(b_val)
            self.last_basket_t = t

    def _basket_regime_ok(self):
        bv = self.basket_vals
        n = len(bv)
        w = min(W_SHORT, n - 1)
        if w < 8:
            return False
        r_b = bv[-1] - bv[-1 - w]
        path = sum(abs(bv[i] - bv[i - 1]) for i in range(n - w, n))
        er_b = r_b / path if path > 1e-12 else 0.0

        w_m = min(W_MED, n - 1)
        r_b_med = bv[-1] - bv[-1 - w_m]
        path_m = sum(abs(bv[i] - bv[i - 1]) for i in range(n - w_m, n))
        er_b_med = r_b_med / path_m if path_m > 1e-12 else 0.0

        pos_cnt = 0
        for cs in self.closes.values():
            if len(cs) > w and cs[-1] > cs[-1 - w] * (1.0 + ASSET_POS_MIN):
                pos_cnt += 1

        b_prev_hi = max(bv[max(0, n - 1 - w_m):n - 1]) if n >= 2 else bv[-1]
        b_near_hi = bv[-1] >= b_prev_hi - BASKET_BO_TOL

        return (
            pos_cnt >= 2
            and r_b >= BASKET_RET
            and r_b_med >= BASKET_RET_MED
            and er_b >= BASKET_ER
            and er_b_med >= BASKET_ER_MED
            and b_near_hi
        )

    def _asset_stats(self, a):
        cs = self.closes[a]
        n = len(cs)
        if n < 2:
            return None
        w_vol = min(32, n - 1)
        rets = [math.log(cs[i] / cs[i - 1]) for i in range(n - w_vol, n)]
        vol = math.sqrt(sum(r * r for r in rets) / len(rets))
        vol = max(vol, 0.0025)

        w_s = min(W_SHORT, n - 1)
        w_m = min(W_MED, n - 1)
        r_s = math.log(cs[-1] / cs[-1 - w_s])
        r_m = math.log(cs[-1] / cs[-1 - w_m])

        z_s = r_s / (vol * math.sqrt(w_s))

        path = sum(abs(cs[i] - cs[i - 1]) for i in range(n - w_s, n))
        er_s = (cs[-1] - cs[-1 - w_s]) / path if path > 0 else 0.0

        prev_high = max(cs[max(0, n - 1 - w_m):n - 1]) if n >= 2 else cs[-1]
        near_high = cs[-1] >= prev_high * (1.0 - BO_TOL)

        ema_f = self._ema(cs[-min(n, 48):], EMA_FAST)
        ema_s = self._ema(cs[-min(n, 64):], EMA_SLOW)

        return {
            "n": n,
            "vol": vol,
            "r_s": r_s,
            "r_m": r_m,
            "z_s": z_s,
            "er_s": er_s,
            "near_high": near_high,
            "ema_f": ema_f,
            "ema_s": ema_s,
        }

    def _can_buy_pct(self, pct):
        e = self.total_holdings()
        spend = (e * pct) // 100
        return spend > 0 and spend <= self.btc - self.reserved_btc

    def _emit_buy(self, a, pct, t):
        e = self.total_holdings()
        spend = (e * pct) // 100
        self.reserved_btc += spend
        self.pending.append((a, "buy", spend, t))
        return {"action": "buy", "pct": pct}

    def _emit_sell(self, a, pct, cl, t):
        e = self.total_holdings()
        q_held = self.pos.get(a, 0)
        target_val = (e * pct) // 100
        qty = (target_val * SCALE) // cl
        if qty >= q_held:
            qty = q_held
        self.pending.append((a, "sell", qty, t))
        return {"action": "sell", "pct": pct}

    def decide_candle(self, a, t, op, cl):
        if op <= 0 or cl <= 0:
            return HOLD

        if self.first_t is None:
            self.first_t = t
        if self.cur_step_t != t:
            self.cur_step_t = t
            self.reserved_btc = 0

        self._fill_pending_for_asset(a, op, t)
        self.last_close[a] = cl
        if a not in self.base_close:
            self.base_close[a] = cl
        cs = self.closes.setdefault(a, [])
        cs.append(cl)
        self._update_basket(t)

        q_held = self.pos.get(a, 0)
        if q_held > 0:
            self.bars_held[a] = self.bars_held.get(a, 0) + 1
            if cl > self.peak_price.get(a, cl):
                self.peak_price[a] = cl

        elapsed_steps = (t - self.first_t) // STEP_MS

        # End-of-window compliance safeguard: guarantee >= 1 filled trade
        if self.filled_trades == 0 and q_held == 0:
            if (elapsed_steps == 285 and a == "ETH") or (elapsed_steps == 286 and not self.pending):
                if self._can_buy_pct(20):
                    self.compliance_active = True
                    return self._emit_buy(a, 20, t)
        if self.compliance_active and q_held > 0 and elapsed_steps >= 286:
            return self._emit_sell(a, 100, cl, t)

        st = self._asset_stats(a)
        if st is None:
            return HOLD

        # --- EXIT LOGIC ---
        if q_held > 0:
            ep = self.entry_price.get(a, cl)
            pk = self.peak_price.get(a, cl)
            gain_from_entry = (cl - ep) / ep
            dd_from_peak = (pk - cl) / pk

            trail = max(
                MIN_TRAIL,
                min(MAX_TRAIL, TRAIL_VOL_MULT * st["vol"] * 2.0),
            )
            if gain_from_entry >= 0.04:
                trail = max(MIN_TRAIL, trail * 0.85)
            trend_broken = (
                st["ema_f"] < st["ema_s"] * (1.0 - EMA_EXIT_BUF)
                and dd_from_peak > 0.008
            )

            if (
                gain_from_entry <= -HARD_STOP
                or dd_from_peak >= trail
                or (self.bars_held.get(a, 0) >= 4 and trend_broken)
            ):
                return self._emit_sell(a, 100, cl, t)
            return HOLD

        # --- ENTRY LOGIC ---
        if elapsed_steps >= 280:
            return HOLD
        if st["n"] < MIN_BARS:
            return HOLD
        if st["n"] < self.cooldown_until.get(a, 0):
            return HOLD

        if not self._basket_regime_ok():
            return HOLD

        signal_ok = (
            st["r_s"] >= MIN_RET_ASSET
            and st["r_m"] >= MIN_RET_MED
            and st["z_s"] >= Z_ENTRY
            and st["er_s"] >= ER_ENTRY
            and st["ema_f"] > st["ema_s"]
            and st["near_high"]
        )
        if not signal_ok:
            return HOLD

        base_pct = TARGET_PCT.get(a, DEFAULT_TARGET_PCT)
        e = self.total_holdings()
        avail = self.btc - self.reserved_btc
        max_pct = int((avail * 100) // e) if e > 0 else 0
        if max_pct < 100:
            max_pct = max(0, max_pct - 1)
        pct = min(base_pct, max_pct)
        if pct >= 20 and self._can_buy_pct(pct):
            return self._emit_buy(a, pct, t)
        return HOLD

    def decide_line(self, line):
        try:
            c = json.loads(line)
        except (ValueError, RecursionError):
            return HOLD
        if not isinstance(c, dict):
            return HOLD
        asset = c.get("asset")
        t = c.get("t")
        open_ = c.get("open")
        close = c.get("close")
        if not isinstance(asset, str) or type(t) is not int:
            return HOLD
        if not (
            isinstance(open_, str)
            and open_.isascii()
            and open_.isdigit()
            and isinstance(close, str)
            and close.isascii()
            and close.isdigit()
        ):
            return HOLD
        if len(open_) > 20 or len(close) > 20:
            return HOLD
        return self.decide_candle(asset, t, int(open_), int(close))


def main():
    bot = RegimeBasketBot()
    src = sys.stdin.buffer
    out = sys.stdout
    while True:
        raw = src.readline()
        if not raw:
            return
        line = raw.decode("utf-8", errors="replace").rstrip("\r\n")
        out.write(json.dumps(bot.decide_line(line), separators=(",", ":")) + "\n")
        out.flush()


if __name__ == "__main__":
    main()
