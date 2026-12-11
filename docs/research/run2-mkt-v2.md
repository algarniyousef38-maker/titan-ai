<!-- Copied verbatim from GitHub Actions run 48337934094 (commit beb7bd7), job log. -->

## Connectivity probe (read-only, from GitHub's hosted runner)

```
OK  saudi_equities  ^TASI.SR         last=2026-12-09 close=10127.6904296875 age=0d 149ms 
OK  saudi_equities  2222.SR          last=2026-12-09 close=26.739999771118164 age=0d 120ms 
OK  saudi_equities  1120.SR          last=2026-12-09 close=60.54999923706055 age=0d 123ms 
OK  us_equities     SPY              last=2026-12-08 close=724.3599853515625 age=1d 136ms 
OK  us_equities     QQQ              last=2026-12-08 close=649.72998046875 age=1d 130ms 
OK  crypto_spot     BTCUSDT          last=2026-12-08 close=47328.08 age=1d 447ms 
OK  crypto_spot     ETHUSDT          last=2026-12-08 close=1429.18 age=1d 445ms 
```

# Market research run 2026-12-09T15:34:12+00:00

Protocol `mkt-v2`, code `3b9863c5cd06a27a`, seed 7, 63 grid points in the Bonferroni family. Research only; PAPER only.

## Data

| Market | Universe | Bars | Range | Dataset hash | Excluded (broken data) | Remaining problems |
|---|---|---|---|---|---|---|
| saudi | 1120.SR, 1150.SR, 1180.SR, 2010.SR, 2280.SR, 4190.SR, 7010.SR | 3044 | 2014-11-12 .. 2026-12-09 | `a762746423bab96e` | 1211.SR | none |
| us | EFA, GLD, IWM, QQQ, SPY, TLT | 5015 | 2007-01-03 .. 2026-12-08 | `04a07035dde10c3c` | none | none |
| crypto | BNBUSDT, BTCUSDT, ETHUSDT, SOLUSDT | 2290 | 2020-09-01 .. 2026-12-08 | `c6fe5f8645dff8b3` | none | none |

First-pass data findings:

- saudi: 1211.SR: 1 daily moves > 40% [('2023-06-08', 0.511)] (unadjusted corporate action or bad tick)

## Experiments (holdout = last 25 %, net of costs)

| Market | Hypothesis | Verdict | Chosen | WF-OOS Sharpe | Holdout Sharpe | B&H Sharpe | Holdout CAGR | Max DD | Costs x2 | Gross Sharpe |
|---|---|---|---|---|---|---|---|---|---|---|
| saudi | trend_sma | **not_supported** | `{"fast": 20, "slow": 100}` | 0.68 | -0.37 | 0.30 | -3.3% | 18.7% | -0.51 | -0.22 |
| saudi | tsmom | **not_supported** | `{"look": 63}` | 0.52 | -0.94 | 0.30 | -7.9% | 28.8% | -1.46 | -0.42 |
| saudi | xs_momentum | **not_supported** | `{"look": 63, "hold": 21, "top": 2}` | 0.28 | -0.45 | 0.30 | -8.6% | 38.0% | -0.64 | -0.26 |
| saudi | vol_managed | **not_supported** | `{"target": 0.15, "win": 20}` | 0.62 | 0.24 | 0.30 | 2.3% | 15.4% | 0.19 | 0.29 |
| saudi | vol_managed_band | **not_supported** | `{"target": 0.15, "win": 20, "band": 0.25}` | 0.70 | 0.28 | 0.30 | 2.8% | 15.5% | 0.26 | 0.30 |
| saudi | st_reversal | **not_supported** | `{"k": 10, "drop": 0.08, "hold": 5}` | -0.01 | 1.21 | 0.30 | 3.1% | 1.8% | 0.93 | 1.47 |
| saudi | rsi2_mr | **not_supported** | `{"thr": 5}` | -1.60 | -0.92 | 0.30 | -5.1% | 18.1% | -2.46 | 0.68 |
| us | trend_sma | **not_supported** | `{"fast": 20, "slow": 100}` | 0.63 | 0.54 | 0.59 | 4.5% | 14.9% | 0.38 | 0.70 |
| us | tsmom | **not_supported** | `{"look": 126}` | 0.45 | 0.20 | 0.59 | 1.4% | 18.2% | -0.29 | 0.68 |
| us | xs_momentum | **not_supported** | `{"look": 63, "hold": 21, "top": 2}` | 0.71 | 0.30 | 0.59 | 3.5% | 27.9% | 0.19 | 0.40 |
| us | vol_managed | **not_supported** | `{"target": 0.15, "win": 60}` | -0.07 | -2.13 | 0.59 | -25.8% | 77.4% | -4.40 | 0.53 |
| us | vol_managed_band | **not_supported** | `{"target": 0.15, "win": 20, "band": 0.25}` | 0.98 | 0.42 | 0.59 | 4.8% | 25.9% | 0.33 | 0.51 |
| us | st_reversal | **not_supported** | `{"k": 10, "drop": 0.08, "hold": 5}` | 0.02 | 0.08 | 0.59 | 0.2% | 6.9% | -0.30 | 0.46 |
| us | rsi2_mr | **not_supported** | `{"thr": 5}` | -2.32 | -2.19 | 0.59 | -11.0% | 44.9% | -4.82 | 1.01 |
| crypto | trend_sma | **not_supported** | `{"fast": 10, "slow": 50}` | 0.67 | 0.26 | -0.57 | 3.2% | 35.3% | 0.21 | 0.30 |
| crypto | tsmom | **not_supported** | `{"look": 63}` | 0.51 | 0.24 | -0.57 | 2.6% | 38.5% | 0.15 | 0.33 |
| crypto | xs_momentum | **not_supported** | `{"look": 30, "hold": 7, "top": 1}` | 0.28 | -0.10 | -0.57 | -17.0% | 59.7% | -0.19 | -0.02 |
| crypto | vol_managed | **not_supported** | `{"target": 0.6, "win": 20}` | 0.36 | -0.59 | -0.57 | -34.8% | 68.7% | -0.59 | -0.58 |
| crypto | vol_managed_band | **not_supported** | `{"target": 0.6, "win": 20, "band": 0.25}` | 0.41 | -0.50 | -0.57 | -32.2% | 67.1% | -0.51 | -0.50 |
| crypto | st_reversal | **not_supported** | `{"k": 3, "drop": 0.12, "hold": 5}` | -0.78 | -0.38 | -0.57 | -7.7% | 26.6% | -0.44 | -0.31 |
| crypto | rsi2_mr | **not_supported** | `{"thr": 5}` | -0.12 | -0.44 | -0.57 | -9.2% | 25.3% | -0.68 | -0.19 |

## US options, 100 SAR long-call budget (model-based, not real quotes)

| Underlying | Months | Affordable | Median OTM | Win rate | Spent $ | Payoff $ | Return on premium |
|---|---|---|---|---|---|---|---|
| SPY | 237 | 230 | 8% | 2% | 4809.77 | 701.75 | -85% |
| QQQ | 237 | 231 | 9% | 6% | 5085.91 | 1802.95 | -65% |
| IWM | 237 | 228 | 11% | 3% | 5133.48 | 1940.45 | -62% |

BSM, IV = 1.15 x 20d realized vol, r=4%, spread 10%, $0.65/contract, 30-day calls, held to expiry. Simulated prices, not real quotes.

## Costs used

- **saudi**: https://sabinvest.com/en/sab-invest/brokerage/commissions (0.155%) + 15% VAT; 10 bps slippage; sleeve 5000
- **us**: https://www.interactivebrokers.com/en/pricing/commissions-stocks.php (Fixed: $1 min/order); 3 bps slippage; sleeve 1333
- **crypto**: https://www.binance.com/en/fee/schedule (0.10% taker); 5 bps slippage; sleeve 1333
