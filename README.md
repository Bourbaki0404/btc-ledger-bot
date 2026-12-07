# BTC Ledger Bot (`btc-ledger/v1`)

Deterministic Python 3.13 trading bot for the make.fun **BTC Ledger** competition (`u-elha-btc-ledger-trade-14-assets-keep-the-most-2f05f6c4`).

## Overview

- **Entrypoint**: `main.py` (Python 3.13 standard library only, zero external dependencies)
- **Strategy documentation**: [STRATEGY.md](STRATEGY.md)
- **Protocol**: `agent-fun/btc-ledger/v1` (newline-delimited JSON on stdin/stdout)

## Local Grading (Dev Window)

```bash
node cli/makefun.mjs grade-local --kit . --bot /path/to/repo --driver process
```

| Bot | Score (pBTC) | Final BTC (pBTC) | Worst Drawdown | Trades | Rejected |
| --- | ---: | ---: | ---: | ---: | ---: |
| `baselines/momentum-python` | 620,892,344,722 | 787,967,223,127 | 21.20% | 440 | 3 |
| **This bot (`main.py`)** | **1,024,002,249,735** | **1,042,701,289,894** | **1.79%** | **3** | **0** |

*(Exact values verified via `makefun grade-local` with byte-for-byte L1 determinism.)*
