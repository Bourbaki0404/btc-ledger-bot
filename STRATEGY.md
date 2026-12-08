# Strategy: Synchronized Donchian-Breakout & Risk-Parity Cross-Sectional Leader (v3)

## Core Economic Premise

In `btc-ledger/v1`, the bot starts with 1.0 BTC and trades ETH, SOL, and RAY quoted in BTC on 15-minute candles over a 72-hour (288-step) window with:
- **0.30% fee per side** (0.60% round-trip),
- **Long-only exposure** (BTC is the zero-drawdown numeraire),
- **Scoring metric**: `Final BTC × (1 − worst drawdown)`.

Because 15-minute Alt/BTC candles exhibit ~0.31%–0.46% bar volatility and negative lag-1 autocorrelation, high-frequency scalping is eroded by the 0.60% round-trip fee. Instead, v2 stays in 100% BTC cash during sideways chop and BTC-dominance bear markets, and deploys capital into the top cross-sectional momentum leaders during confirmed multi-hour breakouts—with **100% asset symmetry** (zero asset-name hardcoding).

## Decision Architecture

1. **Exact Integer Ledger & Zero-Reject Order Sizing**
   - Maintains an exact integer replica of BTC balance, per-asset holdings, pending next-open fills, 0.3% fees, and both same-step `reserved_btc` and prior-step unfilled buy spend.
   - Blocks all order emissions on the final step (step 287), eliminating unfillable-order rejections.

2. **Layer 1 — Synchronized Median-Breadth Donchian Regime Gate**
   - Tracks an equal-weighted log-price basket index alongside per-asset close-to-close + Parkinson high-low volatility (`W_VOL = 32`).
   - Requires a **broad altcoin breakout regime** before broad deployment:
     - Basket within 0.5% of its 72-bar (18h) Donchian high (rejects bear-market bounces and range-bound chop).
     - **Median** asset return ≥ +1.5% over 3 hours (`W_SHORT = 12`) AND ≥ +1.5% over 7 hours (`W_MED = 28`), preventing single-asset noise spikes from spoofing broad participation.
     - Basket Kaufman Efficiency Ratio ≥ 0.53 (3h) and ≥ 0.35 (7h).
   - **Synchronized 5-bar Regime Latch**: once broad confirmation triggers on a completed step, the regime state latches for up to 5 bars (while median momentum remains positive), eliminating intra-step `ETH → SOL → RAY` arrival-order lag.

3. **Layer 2 — Cross-Sectional Leader Selection & Risk-Parity Sizing**
   - Ranks all assets by composite volatility-normalized momentum (`0.55 × z_3h + 0.45 × z_7h`).
   - **Broad Mode**: concentrates up to 98% of equity across the **top-2 cross-sectional leaders** using inverse-volatility (risk-parity) weights with a mild 1.10× tilt toward the #1 leader (capped at 58% per asset), allowing a 1.6% pullback tolerance during the latched window.
   - **High-Conviction Solo-Leader Mode**: captures single-asset and rotation regimes when the #1 leader achieves composite score ≥ 2.60, 3h return ≥ +2.6%, 7h return ≥ +3.6%, ER ≥ 0.58 (3h) and ≥ 0.48 (7h), breaks its 18h Donchian high, and median 7h breadth is not crashing (≥ -0.4%), sized inversely to volatility (base 46%, clamped 25%–58%).
   - **Portfolio Drawdown Throttle**: scales down new entries by 30% if current equity is > 1.5% below peak equity.

4. **Layer 3 — Asymmetric Drawdown-Control & Parabolic Profit-Lock Exits**
   - **Parabolic Exhaustion Profit-Lock**: once a position reaches ≥ +4.5% unrealized gain AND its 3h return exceeds +5.0% (vertical parabolic extension), locks in profit immediately on a `-1.2σ` reversal bar or a tight `1.5%` pullback from peak (with a brief 2-bar profit cooldown), slashing peak-to-trough drawdown before sharp post-blowoff mean reversion.
   - **Real-Crash Shock-Exit**: exits 100% on an extreme adverse bar (`ret_1 ≤ -2.4%` AND `z_1 ≤ -3.8σ`).
   - **Hard Stop-Loss**: exits 100% if price drops 1.7% below weighted entry price.
   - **Winner-Holding Chandelier Trail**: `clamp(7.2 × realized_15m_vol, 3.0%, 4.8%)` below peak close since entry, tightening by 18% at +4.5% gain and 32% at +8.0% gain—allowing steady bull-market winners to compound without premature noise stop-outs.
   - **Trend-Break Exit**: after ≥ 4 bars held, exits if 7-bar EMA falls 0.5% below 24-bar EMA with > 0.8% pullback from peak.
   - **Post-Loss Cooldown**: 18 bars (4.5h) after any losing exit on an asset to prevent whipsaw re-entries.

5. **Minimum-Trade Compliance Safeguard**
   - If no regime trade has filled by step 285, executes a minimal 20% buy on step 285/286 and closes on step 286, guaranteeing `trades ≥ 1` at ~0.12% fee cost even in a pure bear market.
