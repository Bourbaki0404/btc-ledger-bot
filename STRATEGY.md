# Strategy: Regime-First Multi-Asset Alt/BTC Trend Follower

## Core Economic Premise

In `btc-ledger/v1`, the bot starts with 1.0 BTC and trades ETH, SOL, and RAY quoted in BTC on 15-minute candles over a 72-hour (288-step) window with:
- **0.30% fee per side** (0.60% round-trip),
- **Long-only exposure** (BTC is the zero-drawdown numeraire),
- **Scoring metric**: `Final BTC × (1 − worst drawdown)`.

Because 15-minute realized volatility is ~0.31%–0.46% and exhibits short-term microstructure mean reversion (negative lag-1 autocorrelation), high-frequency 15-minute scalping loses heavily to fees and drawdown. Instead, the bot stays in 100% BTC cash during sideways chop and BTC-dominance bear markets, and deploys capital selectively only during confirmed multi-hour altcoin-vs-BTC uptrends.

## Decision Architecture

1. **Exact Integer Ledger Tracking**
   - The bot maintains an internal exact integer replica of its BTC balance, per-asset positions, pending next-open fills, 0.3% fees, and reserved buy spend so orders are sized cleanly without rejections.

2. **Layer 1 — Equal-Weighted Basket Regime Gate**
   - Tracks an equal-weighted log-price index of ETH/BTC, SOL/BTC, and RAY/BTC to suppress single-pool noise.
   - Requires a **broad altcoin rally regime** before opening positions:
     - At least 2 of 3 assets up > +0.5% over the last 5 hours (20 bars).
     - Basket return ≥ +1.6% over 5 hours AND ≥ +1.6% over 10 hours (40 bars) to reject dead-cat bounces in downtrends.
     - Basket Kaufman Efficiency Ratio ≥ 0.50 (5h) and ≥ 0.34 (10h) to reject choppy sideways ranges.
     - Basket within 0.4% of its 10-hour high (breakout confirmation).

3. **Layer 2 — Per-Asset Confirmation & Inverse-Volatility Sizing**
   - An asset qualifies for entry when its 5h return ≥ +1.2%, 10h return ≥ +0.6%, volatility-normalized 5h z-score ≥ 1.4, 5h Efficiency Ratio ≥ 0.35, 10-bar EMA > 30-bar EMA, and price is within 0.4% of its 10h high.
   - Target allocations tilt toward lower-volatility pairs while keeping a 10% BTC cash buffer to dampen worst drawdown: **ETH 38%**, **SOL 30%**, **RAY 22%** (90% max deployed).

4. **Layer 3 — Asymmetric Drawdown-Control Exits & Cooldown**
   - **Hard stop-loss**: exit 100% if price drops 1.6% below fill entry price.
   - **Volatility-scaled trailing stop**: `clamp(6 × realized_15m_vol, 2.2%, 3.5%)` below peak close since entry, tightening by 15% once unrealized gain reaches +4% to lock in profits.
   - **Trend-break exit**: after ≥ 4 bars held, exit if fast EMA falls 0.3% below slow EMA and price is > 0.8% off its peak.
   - **Post-loss cooldown**: 20 bars (5 hours) after any losing exit on an asset to prevent whipsaw re-entries.

5. **Minimum-Trade Compliance Safeguard**
   - Because entries with 0 filled trades are ineligible for prizes, if no regime entry has filled by step 285 (69+ hours into the 72h window), the bot executes a single minimal 20% buy (preferring lowest-volatility ETH, falling back to any available asset on step 286 if ETH has a gap) and exits on the following step, guaranteeing `trades ≥ 1` at ~0.12% fee cost even in a pure bear market.
