# Run 1 (protocol mkt-v1): GitHub Actions run 48312749061, commit 5cc8d80

Copied verbatim from the job log (artifact download is blocked from the dev container). Kept as a record. v2 changed only the data-quality rules and added one hypothesis.

```
OK  saudi_equities  ^TASI.SR         last=2026-12-09 close=10127.6904296875 age=0d 137ms 
OK  saudi_equities  2222.SR          last=2026-12-09 close=26.739999771118164 age=0d 130ms 
OK  saudi_equities  1120.SR          last=2026-12-09 close=60.54999923706055 age=0d 124ms 
OK  us_equities     SPY              last=2026-12-08 close=724.3599853515625 age=1d 225ms 
OK  us_equities     QQQ              last=2026-12-08 close=649.72998046875 age=1d 97ms 
OK  crypto_spot     BTCUSDT          last=2026-12-08 close=47328.08 age=1d 633ms 
OK  crypto_spot     ETHUSDT          last=2026-12-08 close=1429.18 age=1d 705ms 
# Market research run 2026-12-09T13:29:07+00:00

Protocol `mkt-v1`, code `66fa4816d06170dd`, seed 7, 54 grid points in the Bonferroni family. Research only; PAPER only.

## Data

| Market | Bars | Range | Dataset hash | Problems |
|---|---|---|---|---|
| saudi | 3044 | 2014-11-12 .. 2026-12-09 | `d677352899eac6a2` | 11 gaps > 7 days; 1211.SR: 1 daily moves > 50% (bad tick/split?) |
| us | 5015 | 2007-01-03 .. 2026-12-08 | `1dc5f7f777a3c147` | none |
| crypto | 2290 | 2020-09-01 .. 2026-12-08 | `c6fe5f8645dff8b3` | BNBUSDT: 1 daily moves > 50% (bad tick/split?) |

## Experiments (holdout = last 25 %, net of costs)

| Market | Hypothesis | Verdict | Chosen | WF-OOS Sharpe | Holdout Sharpe | B&H Sharpe | Holdout CAGR | Max DD | Costs x2 | Gross Sharpe |
|---|---|---|---|---|---|---|---|---|---|---|
| saudi | trend_sma | invalid_data | - | - | - | - | - | - | - | - |
| saudi | tsmom | invalid_data | - | - | - | - | - | - | - | - |
| saudi | xs_momentum | invalid_data | - | - | - | - | - | - | - | - |
| saudi | vol_managed | invalid_data | - | - | - | - | - | - | - | - |
| saudi | st_reversal | invalid_data | - | - | - | - | - | - | - | - |
| saudi | rsi2_mr | invalid_data | - | - | - | - | - | - | - | - |
| us | trend_sma | **not_supported** | `{"fast": 20, "slow": 100}` | 0.63 | 0.54 | 0.59 | 4.5% | 14.9% | 0.38 | 0.70 |
| us | tsmom | **not_supported** | `{"look": 126}` | 0.45 | 0.20 | 0.59 | 1.4% | 18.2% | -0.29 | 0.68 |
| us | xs_momentum | **not_supported** | `{"look": 63, "hold": 21, "top": 2}` | 0.71 | 0.30 | 0.59 | 3.5% | 27.9% | 0.19 | 0.40 |
| us | vol_managed | **not_supported** | `{"target": 0.15, "win": 60}` | -0.07 | -2.13 | 0.59 | -25.8% | 77.4% | -4.40 | 0.53 |
| us | st_reversal | **not_supported** | `{"k": 10, "drop": 0.08, "hold": 5}` | 0.02 | 0.08 | 0.59 | 0.2% | 6.9% | -0.30 | 0.46 |
| us | rsi2_mr | **not_supported** | `{"thr": 5}` | -2.32 | -2.19 | 0.59 | -11.0% | 44.9% | -4.82 | 1.01 |
| crypto | trend_sma | invalid_data | - | - | - | - | - | - | - | - |
| crypto | tsmom | invalid_data | - | - | - | - | - | - | - | - |
| crypto | xs_momentum | invalid_data | - | - | - | - | - | - | - | - |
| crypto | vol_managed | invalid_data | - | - | - | - | - | - | - | - |
| crypto | st_reversal | invalid_data | - | - | - | - | - | - | - | - |
| crypto | rsi2_mr | invalid_data | - | - | - | - | - | - | - | - |

## US options, 100 SAR long-call budget (model-based, not real quotes)

| Underlying | Months | Affordable | Median OTM | Win rate | Spent $ | Payoff $ | Return on premium |
|---|---|---|---|---|---|---|---|
| SPY | 237 | 230 | 8% | 2% | 4809.77 | 701.75 | -85% |
| QQQ | 237 | 231 | 9% | 6% | 5085.91 | 1802.95 | -65% |
| IWM | 237 | 228 | 11% | 3% | 5133.48 | 1940.45 | -62% |
```
