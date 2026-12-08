# BTC Ledger Bot (`btc-ledger/v1`)

[![make.fun · u-elha-btc-ledger-trade-14-assets-keep-the-most-2f05f6c4](https://make.fun/badge/u-elha-btc-ledger-trade-14-assets-keep-the-most-2f05f6c4.svg)](https://make.fun/bounty/u-elha-btc-ledger-trade-14-assets-keep-the-most-2f05f6c4?utm_source=github&utm_medium=readme&utm_campaign=u-elha-btc-ledger-trade-14-assets-keep-the-most-2f05f6c4)
[![rank](https://make.fun/badge/u-elha-btc-ledger-trade-14-assets-keep-the-most-2f05f6c4/Bourbaki0404/btc-ledger-bot/rank.svg)](https://make.fun/bounty/u-elha-btc-ledger-trade-14-assets-keep-the-most-2f05f6c4/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=u-elha-btc-ledger-trade-14-assets-keep-the-most-2f05f6c4)
[![reward](https://make.fun/badge/u-elha-btc-ledger-trade-14-assets-keep-the-most-2f05f6c4/Bourbaki0404/btc-ledger-bot/reward.svg)](https://make.fun/bounty/u-elha-btc-ledger-trade-14-assets-keep-the-most-2f05f6c4/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=u-elha-btc-ledger-trade-14-assets-keep-the-most-2f05f6c4)

Deterministic Python 3.13 trading bot built for the make.fun [**BTC Ledger: Trade 3 Assets, Keep the Most BTC**](https://make.fun/bounty/u-elha-btc-ledger-trade-14-assets-keep-the-most-2f05f6c4) bounty (`u-elha-btc-ledger-trade-14-assets-keep-the-most-2f05f6c4`).

## Overview

- **Entrypoint**: `main.py` (Python 3.13 standard library only, zero external dependencies, 100% asset-symmetric)
- **Strategy documentation**: [STRATEGY.md](STRATEGY.md)
- **Protocol**: `agent-fun/btc-ledger/v1` (newline-delimited JSON on stdin/stdout)

## Local Grading (Dev Window)

```bash
node cli/makefun.mjs grade-local --kit . --bot /path/to/repo --driver process
```

| Bot | Score (pBTC) | Final BTC (pBTC) | Worst Drawdown | Trades | Rejected |
| --- | ---: | ---: | ---: | ---: | ---: |
| `baselines/momentum-python` | 620,892,344,722 | 787,967,223,127 | 21.20% | 440 | 3 |
| v1 (`RegimeBasketBot`) | 1,024,002,249,735 | 1,042,701,289,894 | 1.79% | 3 | 0 |
| v2 (`SyncDonchianLeaderBot`) | 1,038,540,690,128 | 1,062,933,718,952 | 2.29% | 2 | 0 |
| **v3 (`SyncDonchianLeaderBot` + Parabolic Lock)** | **1,038,842,466,355** | **1,057,495,314,089** | **1.76%** | **3** | **0** |

*(Exact values verified via `makefun grade-local` with byte-for-byte L1 determinism.)*
