"""
Synchronized Donchian-Breakout & Risk-Parity Cross-Sectional Leader Strategy
for btc-ledger/v1 (v3).

Standard library only (Python 3.13). 100% deterministic, zero external I/O,
100% asset-symmetric (no asset-name hardcoding).
Speaks agent-fun/btc-ledger/v1 newline-delimited JSON on stdin/stdout.
"""

import json
import math
import sys

STEP_MS = 15 * 60_000
SCALE = 10**12
HOLD = {"action": "hold"}

# Strategy parameters (validated across dev, asset-permuted dev, reversed,
# inverted, and 80 synthetic OOS market regimes under 0.3%/side fees and the
# Final BTC * (1 - worst drawdown) objective)
W_SHORT = 12              # 3 hours (15-min bars)
W_MED = 28                # 7 hours
W_DONCHIAN = 72           # 18 hours (macro Donchian breakout filter)
W_VOL = 32                # 8 hours realized volatility window
MIN_BARS = 18             # Warmup bars before normal entries
EMA_FAST = 7
EMA_SLOW = 24

BO_TOL = 0.005            # Basket/solo breakout tolerance (0.5%)
BO_TOL_PULL = 0.016       # Pullback-friendly tolerance during latched broad regime
LATCH_BARS = 5            # Synchronized broad-regime latch (eliminates intra-step ordering bias)

# Broad regime gate (median-based to reject single-asset noise spikes)
MED_RET_S = 0.015         # +1.5% median 3h return across assets
MED_RET_M = 0.015         # +1.5% median 7h return across assets
B_ER_S = 0.53             # 3h basket Kaufman Efficiency Ratio
B_ER_M = 0.35             # 7h basket Kaufman Efficiency Ratio

# Per-asset confirmation in broad regime (concentrate in top-2 leaders)
A_RET_S = 0.010           # +1.0% 3h asset return
A_RET_M = 0.006           # +0.6% 7h asset return
Z_BROAD = 1.25            # Volatility-normalized 3h z-score
A_ER_S = 0.32             # 3h asset Efficiency Ratio
MAX_POS_BROAD = 2         # Top-2 cross-sectional leaders

# High-conviction solo-leader breakout (captures single-asset / rotation regimes)
Z_SOLO = 2.60             # Composite risk-adjusted momentum score
SOLO_RET_S = 0.026        # +2.6% 3h return
SOLO_RET_M = 0.036        # +3.6% 7h return
SOLO_ER_S = 0.58          # 3h Efficiency Ratio
SOLO_ER_M = 0.48          # 7h Efficiency Ratio

# Risk-parity (inverse-volatility) allocation sizing
TOTAL_DEPLOY = 98         # Max total portfolio deployment (%)
LEADER_TILT = 1.10        # Mild tilt toward #1 cross-sectional leader
MAX_SINGLE_PCT = 58       # Max single-asset allocation in broad mode (%)
SOLO_BASE_PCT = 46        # Base allocation in solo-leader mode (scaled by inverse vol)

# Asymmetric drawdown-protection & parabolic profit-lock exits
PARA_GAIN = 0.045         # +4.5% unrealized gain threshold for parabolic profit-lock
PARA_RS = 0.050           # +5.0% 3h surge threshold indicating parabolic extension
PARA_REV_Z = 1.2          # -1.2 sigma reversal bar triggers parabolic profit-lock
PARA_TRAIL = 0.015        # 1.5% tight pullback trail during parabolic extension
SHOCK_RET = 0.024         # -2.4% single-bar crash threshold
SHOCK_Z = 3.8             # -3.8 sigma single-bar crash threshold
HARD_STOP = 0.017         # -1.7% hard stop-loss from entry
MIN_TRAIL = 0.030         # 3.0% minimum trailing stop from peak (lets winners run)
MAX_TRAIL = 0.048         # 4.8% maximum trailing stop from peak
TRAIL_VOL_MULT = 3.6      # Volatility multiplier for Chandelier trailing stop
EMA_EXIT_BUF = 0.005      # 0.5% buffer below slow EMA for trend-break exit
COOLDOWN_BARS = 18        # 4.5h cooldown after a losing exit
PROFIT_COOL_BARS = 2      # 30m pause after a parabolic profit-lock exit


class SyncDonchianLeaderBot:
    def __init__(self):
        self.btc = SCALE
        self.pos = {}            # asset -> qty (10^-12 units)
        self.last_close = {}     # asset -> int pBTC
        self.pending = []        # list of (asset, side, amt, order_t)
        self.reserved_btc = 0
        self.cur_step_t = None
        self.first_t = None
        self.step_count = 0
        self.filled_trades = 0
        self.compliance_active = False

        self.closes = {}         # asset -> list[int]
        self.highs = {}          # asset -> list[int]
        self.lows = {}           # asset -> list[int]
        self.base_close = {}     # asset -> first observed close
        self.basket_vals = []    # equal-weight log-price basket index
        self.last_basket_t = None
        self.seen_assets = []

        self.entry_price = {}
        self.peak_price = {}
        self.bars_held = {}
        self.cooldown_until = {}
        self.profit_cool_until = {}
        self.peak_equity = SCALE
        self.broad_latch_until = -1

    def total_holdings(self):
        e = self.btc
        for a, q in self.pos.items():
            if q > 0 and a in self.last_close:
                e += (q * self.last_close[a]) // SCALE
        return e

    def _fill_pending_for_asset(self, a, op, t):
        remaining = []
        for pa, side, amt, order_t in self.pending:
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
                            else:
                                old_ep = self.entry_price.get(a, op)
                                self.entry_price[a] = (old_ep * prev_q + op * qty) // (prev_q + qty)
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
                                n_bars = len(self.closes.get(a, []))
                                if op < ep * 0.999:
                                    self.cooldown_until[a] = n_bars + COOLDOWN_BARS
                                else:
                                    self.profit_cool_until[a] = n_bars + PROFIT_COOL_BARS
                                self.entry_price.pop(a, None)
                                self.peak_price.pop(a, None)
                                self.bars_held.pop(a, None)
                            self.filled_trades += 1
            else:
                if t <= order_t + STEP_MS:
                    remaining.append((pa, side, amt, order_t))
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

    def _basket_stats(self):
        bv = self.basket_vals
        n = len(bv)
        w_s = min(W_SHORT, n - 1)
        w_m = min(W_MED, n - 1)
        w_bo = min(W_DONCHIAN, n - 1)
        if w_s < 8:
            return None
        r_s = bv[-1] - bv[-1 - w_s]
        path_s = sum(abs(bv[i] - bv[i - 1]) for i in range(n - w_s, n))
        er_s = r_s / path_s if path_s > 1e-12 else 0.0

        r_m = bv[-1] - bv[-1 - w_m]
        path_m = sum(abs(bv[i] - bv[i - 1]) for i in range(n - w_m, n))
        er_m = r_m / path_m if path_m > 1e-12 else 0.0

        prev_hi_bo = max(bv[max(0, n - 1 - w_bo):n - 1]) if n >= 2 else bv[-1]
        near_bo = bv[-1] >= prev_hi_bo - BO_TOL
        return {"r_s": r_s, "er_s": er_s, "r_m": r_m, "er_m": er_m, "near_bo": near_bo}

    def _asset_stats(self, a):
        cs = self.closes.get(a)
        if not cs or len(cs) < 4:
            return None
        n = len(cs)
        hs = self.highs[a]
        ls = self.lows[a]

        w_vol = min(W_VOL, n - 1)
        cc_var = sum(math.log(cs[i] / cs[i - 1]) ** 2 for i in range(n - w_vol, n)) / w_vol
        pk_var = sum(
            (math.log(hs[i] / ls[i]) ** 2) / (4.0 * math.log(2.0))
            for i in range(n - w_vol, n)
        ) / w_vol
        vol = max(0.0025, math.sqrt(0.70 * cc_var + 0.30 * pk_var))

        w_s = min(W_SHORT, n - 1)
        w_m = min(W_MED, n - 1)
        r_1 = math.log(cs[-1] / cs[-2])
        r_s = math.log(cs[-1] / cs[-1 - w_s])
        r_m = math.log(cs[-1] / cs[-1 - w_m])

        z_1 = r_1 / vol
        z_s = r_s / (vol * math.sqrt(w_s))
        z_m = r_m / (vol * math.sqrt(w_m))

        path_s = sum(abs(cs[i] - cs[i - 1]) for i in range(n - w_s, n))
        er_s = (cs[-1] - cs[-1 - w_s]) / path_s if path_s > 0 else 0.0
        path_m = sum(abs(cs[i] - cs[i - 1]) for i in range(n - w_m, n))
        er_m = (cs[-1] - cs[-1 - w_m]) / path_m if path_m > 0 else 0.0

        prev_hi = max(cs[max(0, n - 1 - w_m):n - 1]) if n >= 2 else cs[-1]
        near_hi_pull = cs[-1] >= prev_hi * (1.0 - BO_TOL_PULL)

        w_bo = min(W_DONCHIAN, n - 1)
        prev_hi_long = max(cs[max(0, n - 1 - w_bo):n - 1]) if n >= 2 else cs[-1]
        near_hi_long = cs[-1] >= prev_hi_long * (1.0 - BO_TOL)

        ema_f = self._ema(cs[-min(n, 40):], EMA_FAST)
        ema_s = self._ema(cs[-min(n, 72):], EMA_SLOW)
        score = 0.55 * z_s + 0.45 * z_m

        return {
            "n": n,
            "vol": vol,
            "r_1": r_1,
            "r_s": r_s,
            "r_m": r_m,
            "z_1": z_1,
            "z_s": z_s,
            "z_m": z_m,
            "er_s": er_s,
            "er_m": er_m,
            "near_hi_pull": near_hi_pull,
            "near_hi_long": near_hi_long,
            "ema_f": ema_f,
            "ema_s": ema_s,
            "score": score,
        }

    def _safe_buy_pct(self, target_pct):
        e = self.total_holdings()
        unfilled_buys = sum(
            amt for _, side, amt, ot in self.pending
            if side == "buy" and ot < self.cur_step_t
        )
        avail = self.btc - self.reserved_btc - unfilled_buys
        avail = (avail * 990) // 1000
        if e <= 0 or avail <= 0:
            return 0
        pct = min(target_pct, 100)
        while pct >= 20 and (e * pct) // 100 > avail:
            pct -= 1
        return pct if pct >= 20 else 0

    def _emit_buy(self, a, target_pct, t):
        pct = self._safe_buy_pct(target_pct)
        if pct < 20:
            return HOLD
        e = self.total_holdings()
        spend = (e * pct) // 100
        self.reserved_btc += spend
        self.pending.append((a, "buy", spend, t))
        return {"action": "buy", "pct": pct}

    def _emit_sell(self, a, pct, cl, t):
        e = self.total_holdings()
        q_held = self.pos.get(a, 0)
        if q_held <= 0:
            return HOLD
        target_val = (e * pct) // 100
        qty = (target_val * SCALE) // cl
        if qty <= 0:
            return HOLD
        if qty >= q_held:
            qty = q_held
        self.pending.append((a, "sell", qty, t))
        return {"action": "sell", "pct": pct}

    def decide_candle(self, a, t, op, hi, lo, cl):
        if op <= 0 or cl <= 0 or hi <= 0 or lo <= 0:
            return HOLD
        if hi < max(op, cl):
            hi = max(op, cl)
        if lo > min(op, cl):
            lo = min(op, cl)

        if self.first_t is None:
            self.first_t = t
        if self.cur_step_t != t:
            self.cur_step_t = t
            self.step_count += 1
            self.reserved_btc = 0
            cur_e = self.total_holdings()
            if cur_e > self.peak_equity:
                self.peak_equity = cur_e

        self._fill_pending_for_asset(a, op, t)
        self.last_close[a] = cl
        if a not in self.base_close:
            self.base_close[a] = cl
        if a not in self.seen_assets:
            self.seen_assets.append(a)
        self.closes.setdefault(a, []).append(cl)
        self.highs.setdefault(a, []).append(hi)
        self.lows.setdefault(a, []).append(lo)
        self._update_basket(t)

        q_held = self.pos.get(a, 0)
        if q_held > 0:
            self.bars_held[a] = self.bars_held.get(a, 0) + 1
            if cl > self.peak_price.get(a, cl):
                self.peak_price[a] = cl

        elapsed_steps = (t - self.first_t) // STEP_MS

        # Final candle cannot fill any new orders
        if elapsed_steps >= 287:
            return HOLD

        # End-of-window compliance safeguard: guarantee >= 1 filled trade
        if self.filled_trades == 0 and q_held == 0:
            if (elapsed_steps == 285 and a == self.seen_assets[0]) or (
                elapsed_steps == 286 and not self.pending
            ):
                res = self._emit_buy(a, 20, t)
                if res["action"] == "buy":
                    self.compliance_active = True
                    return res
        if self.compliance_active and q_held > 0 and elapsed_steps == 286:
            return self._emit_sell(a, 100, cl, t)

        st = self._asset_stats(a)
        bst = self._basket_stats()
        if st is None or bst is None:
            return HOLD

        all_stats = {}
        for oa in self.seen_assets:
            ost = self._asset_stats(oa)
            if ost is not None:
                all_stats[oa] = ost

        rs_list = sorted(ost["r_s"] for ost in all_stats.values())
        rm_list = sorted(ost["r_m"] for ost in all_stats.values())
        med_rs = rs_list[len(rs_list) // 2]
        med_rm = rm_list[len(rm_list) // 2]

        broad_now = (
            len(all_stats) >= 2
            and bst["near_bo"]
            and med_rs >= MED_RET_S
            and med_rm >= MED_RET_M
            and bst["er_s"] >= B_ER_S
            and bst["er_m"] >= B_ER_M
        )
        if broad_now:
            self.broad_latch_until = self.step_count + LATCH_BARS

        broad_active = broad_now or (
            self.step_count <= self.broad_latch_until
            and med_rs >= MED_RET_S * 0.60
            and med_rm >= MED_RET_M * 0.60
        )

        # --- EXIT LOGIC ---
        if q_held > 0:
            ep = self.entry_price.get(a, cl)
            pk = self.peak_price.get(a, cl)
            gain = (cl - ep) / ep
            dd_pk = (pk - cl) / pk
            held = self.bars_held.get(a, 0)

            trail = max(
                MIN_TRAIL,
                min(MAX_TRAIL, TRAIL_VOL_MULT * st["vol"] * 2.0),
            )
            if gain >= 0.045:
                trail = max(MIN_TRAIL * 0.82, trail * 0.82)
            if gain >= 0.080:
                trail = max(MIN_TRAIL * 0.68, trail * 0.68)

            para_exit = (
                gain >= PARA_GAIN
                and st["r_s"] >= PARA_RS
                and (st["r_1"] <= -PARA_REV_Z * st["vol"] or dd_pk >= PARA_TRAIL)
            )
            shock_exit = st["r_1"] <= -SHOCK_RET and st["z_1"] <= -SHOCK_Z
            hard_stop = gain <= -HARD_STOP
            trail_exit = dd_pk >= trail
            trend_exit = (
                held >= 4
                and st["ema_f"] < st["ema_s"] * (1.0 - EMA_EXIT_BUF)
                and dd_pk > 0.008
            )
            if para_exit or shock_exit or hard_stop or trail_exit or trend_exit:
                return self._emit_sell(a, 100, cl, t)
            return HOLD

        # --- ENTRY LOGIC ---
        if elapsed_steps >= 280 or st["n"] < MIN_BARS:
            return HOLD
        if st["n"] < self.cooldown_until.get(a, 0):
            return HOLD
        if st["n"] < self.profit_cool_until.get(a, 0):
            return HOLD

        ranked = sorted(all_stats.items(), key=lambda kv: kv[1]["score"], reverse=True)
        rank_idx = next((i for i, (oa, _) in enumerate(ranked) if oa == a), 99)

        broad_asset_ok = (
            broad_active
            and rank_idx < MAX_POS_BROAD
            and st["r_s"] >= A_RET_S
            and st["r_m"] >= A_RET_M
            and st["z_s"] >= Z_BROAD
            and st["er_s"] >= A_ER_S
            and st["near_hi_pull"]
            and st["ema_f"] > st["ema_s"]
        )

        solo_ok = (
            rank_idx == 0
            and st["score"] >= Z_SOLO
            and st["r_s"] >= SOLO_RET_S
            and st["r_m"] >= SOLO_RET_M
            and st["er_s"] >= SOLO_ER_S
            and st["er_m"] >= SOLO_ER_M
            and st["near_hi_long"]
            and st["ema_f"] > st["ema_s"]
            and med_rm >= -0.004
        )

        if not (broad_asset_ok or solo_ok):
            return HOLD

        if broad_asset_ok:
            top_assets = [oa for oa, _ in ranked[:MAX_POS_BROAD]]
            inv_vols = {oa: 1.0 / max(0.0025, all_stats[oa]["vol"]) for oa in top_assets}
            tot_iv = sum(inv_vols.values())
            raw_w = inv_vols[a] / tot_iv if tot_iv > 0 else (1.0 / len(top_assets))
            if rank_idx == 0 and len(top_assets) >= 2:
                raw_w = min(0.62, raw_w * LEADER_TILT)
            target = int(round(TOTAL_DEPLOY * raw_w))
            target = max(20, min(MAX_SINGLE_PCT, target))
        else:
            vol_ratio = 0.0035 / st["vol"]
            target = int(round(SOLO_BASE_PCT * max(0.70, min(1.25, vol_ratio))))
            target = max(25, min(58, target))

        cur_e = self.total_holdings()
        cur_dd = (self.peak_equity - cur_e) / self.peak_equity if self.peak_equity > 0 else 0.0
        if cur_dd > 0.015:
            target = max(20, int(round(target * 0.70)))

        return self._emit_buy(a, target, t)

    @staticmethod
    def _parse_pos_int(v):
        if isinstance(v, str) and v.isascii() and v.isdigit() and len(v) <= 20:
            return int(v)
        return None

    def decide_line(self, line):
        try:
            c = json.loads(line)
        except (ValueError, RecursionError):
            return HOLD
        if not isinstance(c, dict):
            return HOLD
        asset = c.get("asset")
        t = c.get("t")
        if not isinstance(asset, str) or type(t) is not int:
            return HOLD
        op = self._parse_pos_int(c.get("open"))
        cl = self._parse_pos_int(c.get("close"))
        if op is None or cl is None:
            return HOLD
        hi = self._parse_pos_int(c.get("high"))
        lo = self._parse_pos_int(c.get("low"))
        if hi is None:
            hi = max(op, cl)
        if lo is None:
            lo = min(op, cl)
        return self.decide_candle(asset, t, op, hi, lo, cl)


def main():
    bot = SyncDonchianLeaderBot()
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
