# Historical results — 2026-12-10

Simulated orders only. BTCUSDT, Binance public REST 1H OHLC, calendar 2024 UTC; 8,784 contiguous hours, zero gaps. Source and SHA256 in data/BTCUSDT-2024-1h.meta.json. Q4 reserved as holdout before downloading/comparing. No parameters were fitted.

Each quarter starts flat with 600 USDT, six fee-inclusive tranches, 12% deployed-cost loss threshold, 1 USDT minimum profit. First 80 hours warm up 4H indicators. Assumed historical tick 0.01, quantity step 0.00001, minimum notional 5 USDT; account-specific historical filters unverified. Cycle budgets do not compound. Base costs are 0.1% fees plus 0.1% adverse slippage per side.

| Period | Cycles | Return | Max MTM drawdown | Fees USDT | All six buys | Committed hours | Buy & hold |
|---|---:|---:|---:|---:|---:|---:|---:|
| Q1 development | 6 | 3.45% | 8.67% | 2.815 | 1 | 629 | 67.90% |
| Q2 development | 7 | 0.80% | 6.13% | 3.700 | 0 | 928 | -12.29% |
| Q3 development | 9 | -2.21% | 15.12% | 4.374 | 1 | 646 | 0.48% |
| Q4 holdout | 6 | 1.29% | 4.82% | 2.816 | 0 | 688 | 47.18% |

Q1 and Q4 were rising, Q2 falling, Q3 roughly sideways, classified retrospectively by buy-and-hold return. Q3 is negative; the bot substantially underperforms buy-and-hold in the rising holdout. Buy-and-hold is fully invested from the first open and valued net of costs at the last close; the bot waits and enters in fractions. Exposure differs, so no risk-adjusted superiority is established.

| Period | Entry / exit | Return at base costs |
|---|---|---:|
| Q1 development | recovery / reentry | 3.45% |
| Q1 development | immediate / reentry | 3.87% |
| Q1 development | recovery / touch | 1.92% |
| Q2 development | recovery / reentry | 0.80% |
| Q2 development | immediate / reentry | 2.68% |
| Q2 development | recovery / touch | 0.76% |
| Q3 development | recovery / reentry | -2.21% |
| Q3 development | immediate / reentry | -1.17% |
| Q3 development | recovery / touch | -2.37% |
| Q4 holdout | recovery / reentry | 1.29% |
| Q4 holdout | immediate / reentry | 3.94% |
| Q4 holdout | recovery / touch | 2.34% |

Immediate entry buys after the completed below-band 4H candle. Touch exit sells after the completed 1H touch candle, at the next open; it has no intrabar knowledge.

| Period | 0.05% fee + 0.05% slippage | 0.1% + 0.1% | 0.3% + 0.3% | Adds-before-loss at base costs |
|---|---:|---:|---:|---:|
| Q1 development | 3.17% | 3.45% | 6.00% | 3.45% |
| Q2 development | 0.96% | 0.80% | -1.33% | 0.80% |
| Q3 development | -1.59% | -2.21% | -3.33% | -6.19% |
| Q4 holdout | 5.20% | 1.29% | 0.09% | 1.29% |

Default path: open-price loss first, pending executable open exit next, then intrabar loss before adds. The alternative allows adds before the low and then checks loss; it is a sensitivity scenario, not operational policy or a guaranteed bound. Q3 shows worse losses after additional buys. OHLC cannot establish true path or liquidity; finer data and actual fills can differ.

| Period | Longest closed cycle hours | Open base | Open net liquidation USDT | Residual mark USDT | Ending equity USDT |
|---|---:|---:|---:|---:|---:|
| Q1 development | 174 | 0 | 0.000 | 0.000 | 620.706 |
| Q2 development | 209 | 0.00781 | 489.269 | 0.000 | 604.803 |
| Q3 development | 408 | 0 | 0.000 | 0.000 | 586.759 |
| Q4 holdout | 115 | 0.00404 | 377.291 | 0.000 | 607.738 |

Full settings, source timestamps, cycle durations, fees, open cost basis, residuals and events are in data/historical-report.json: 48 runs (three variants × four quarters × three costs, plus one alternative path each). Synthetic runs are separate in data/backtest.json. Actual account filters, commissions, latency, partial-fill liquidity and an intrabar touch variant remain unverified.
