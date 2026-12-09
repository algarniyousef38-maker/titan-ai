<!-- Copied verbatim from GitHub Actions run 48360494186, job log. -->

## Connectivity probe (read-only, GitHub hosted runner)

```
OK  saudi_equities  ^TASI.SR         last=2026-12-09 close=10127.6904296875 age=0d 143ms 
OK  saudi_equities  2222.SR          last=2026-12-09 close=26.739999771118164 age=0d 115ms 
OK  saudi_equities  1120.SR          last=2026-12-09 close=60.54999923706055 age=0d 133ms 
OK  us_equities     SPY              last=2026-12-08 close=724.3599853515625 age=1d 132ms 
OK  us_equities     QQQ              last=2026-12-08 close=649.72998046875 age=1d 127ms 
OK  crypto_spot     BTCUSDT          last=2026-12-08 close=47328.08 age=1d 461ms 
OK  crypto_spot     ETHUSDT          last=2026-12-08 close=1429.18 age=1d 443ms 
```

# Market research run 2026-12-09T17:21:04+00:00

Protocol `mkt-v3`, code `36bc8529afdb5e1c`, seed 7, 81 grid points in the Bonferroni family. Research only; PAPER only.

## Data

| Market | Universe | Bars | Range | Dataset hash | Excluded (broken data) | Remaining problems |
|---|---|---|---|---|---|---|
| saudi | 1120.SR, 1150.SR, 1180.SR, 2010.SR, 2280.SR, 4190.SR, 7010.SR | 3044 | 2014-11-12 .. 2026-12-09 | `31ff3e21a0e5a921` | 1211.SR | none |
| us | EFA, GLD, IWM, QQQ, SPY, TLT | 5015 | 2007-01-03 .. 2026-12-08 | `0a7e000e12f214d3` | none | none |
| crypto | BNBUSDT, BTCUSDT, ETHUSDT, SOLUSDT | 2290 | 2020-09-01 .. 2026-12-08 | `c6fe5f8645dff8b3` | none | none |

First-pass data findings:

- saudi: 1211.SR: 1 daily moves > 40% [('2023-06-08', 0.511)] (unadjusted corporate action or bad tick)

## Experiments (holdout = last 25 %, net of costs)

| Market | Hypothesis | Verdict | Chosen | WF-OOS Sharpe | Holdout Sharpe | B&H Sharpe | Holdout CAGR | Max DD | Costs x2 | Gross Sharpe | Failed checks |
|---|---|---|---|---|---|---|---|---|---|---|---|
| saudi | trend_sma | **not_supported** | `{"fast": 20, "slow": 100}` | 0.68 | -0.37 | 0.30 | -3.3% | 18.7% | -0.51 | -0.22 | holdout_sharpe_pos, beats_buy_hold_sharpe, mean_ci_above_0, excess_ci_above_0, t_above_bonferroni, survives_costs_x2 |
| saudi | tsmom | **not_supported** | `{"look": 63}` | 0.52 | -0.94 | 0.30 | -7.9% | 28.8% | -1.46 | -0.42 | holdout_sharpe_pos, beats_buy_hold_sharpe, mean_ci_above_0, excess_ci_above_0, t_above_bonferroni, survives_costs_x2 |
| saudi | xs_momentum | **not_supported** | `{"look": 63, "hold": 21, "top": 2}` | 0.28 | -0.45 | 0.30 | -8.6% | 38.0% | -0.64 | -0.26 | holdout_sharpe_pos, beats_buy_hold_sharpe, mean_ci_above_0, excess_ci_above_0, t_above_bonferroni, survives_costs_x2 |
| saudi | vol_managed | **not_supported** | `{"target": 0.15, "win": 20}` | 0.62 | 0.24 | 0.30 | 2.3% | 15.4% | 0.19 | 0.29 | beats_buy_hold_sharpe, mean_ci_above_0, excess_ci_above_0, t_above_bonferroni |
| saudi | vol_managed_band | **not_supported** | `{"target": 0.15, "win": 20, "band": 0.25}` | 0.70 | 0.28 | 0.30 | 2.8% | 15.5% | 0.26 | 0.30 | beats_buy_hold_sharpe, mean_ci_above_0, excess_ci_above_0, t_above_bonferroni |
| saudi | trend_monthly | **not_supported** | `{"slow": 150, "every": 10}` | 0.59 | -0.22 | 0.30 | -2.2% | 14.4% | -0.36 | -0.08 | holdout_sharpe_pos, beats_buy_hold_sharpe, mean_ci_above_0, excess_ci_above_0, t_above_bonferroni, survives_costs_x2 |
| saudi | dual_momentum | **not_supported** | `{"look": 189, "hold": 21}` | 0.49 | 0.73 | 0.30 | 15.7% | 16.0% | 0.63 | 0.83 | mean_ci_above_0, excess_ci_above_0, t_above_bonferroni |
| saudi | st_reversal | **not_supported** | `{"k": 10, "drop": 0.08, "hold": 5}` | -0.01 | 1.21 | 0.30 | 3.1% | 1.8% | 0.93 | 1.47 | excess_ci_above_0, t_above_bonferroni, walk_forward_oos_pos |
| saudi | rsi2_mr | **not_supported** | `{"thr": 5}` | -1.59 | -0.94 | 0.30 | -5.2% | 18.2% | -2.47 | 0.66 | holdout_sharpe_pos, beats_buy_hold_sharpe, mean_ci_above_0, excess_ci_above_0, t_above_bonferroni, walk_forward_oos_pos, survives_costs_x2 |
| us | trend_sma | **not_supported** | `{"fast": 20, "slow": 100}` | 0.63 | 0.54 | 0.59 | 4.5% | 14.9% | 0.38 | 0.70 | beats_buy_hold_sharpe, mean_ci_above_0, excess_ci_above_0, t_above_bonferroni |
| us | tsmom | **not_supported** | `{"look": 126}` | 0.45 | 0.20 | 0.59 | 1.4% | 18.2% | -0.29 | 0.68 | beats_buy_hold_sharpe, mean_ci_above_0, excess_ci_above_0, t_above_bonferroni, survives_costs_x2 |
| us | xs_momentum | **not_supported** | `{"look": 63, "hold": 21, "top": 2}` | 0.71 | 0.30 | 0.59 | 3.5% | 27.9% | 0.19 | 0.40 | beats_buy_hold_sharpe, mean_ci_above_0, excess_ci_above_0, t_above_bonferroni |
| us | vol_managed | **not_supported** | `{"target": 0.15, "win": 60}` | -0.07 | -2.13 | 0.59 | -25.8% | 77.4% | -4.40 | 0.53 | holdout_sharpe_pos, beats_buy_hold_sharpe, mean_ci_above_0, excess_ci_above_0, t_above_bonferroni, walk_forward_oos_pos, survives_costs_x2 |
| us | vol_managed_band | **not_supported** | `{"target": 0.15, "win": 20, "band": 0.25}` | 0.98 | 0.42 | 0.59 | 4.8% | 25.9% | 0.33 | 0.51 | beats_buy_hold_sharpe, mean_ci_above_0, excess_ci_above_0, t_above_bonferroni |
| us | trend_monthly | **not_supported** | `{"slow": 150, "every": 10}` | 0.76 | 0.63 | 0.59 | 5.3% | 14.3% | 0.47 | 0.79 | mean_ci_above_0, excess_ci_above_0, t_above_bonferroni |
| us | dual_momentum | **not_supported** | `{"look": 126, "hold": 21}` | 0.44 | 0.55 | 0.59 | 9.4% | 24.1% | 0.51 | 0.60 | beats_buy_hold_sharpe, mean_ci_above_0, excess_ci_above_0, t_above_bonferroni |
| us | st_reversal | **not_supported** | `{"k": 10, "drop": 0.08, "hold": 5}` | 0.02 | 0.08 | 0.59 | 0.2% | 6.9% | -0.30 | 0.46 | beats_buy_hold_sharpe, mean_ci_above_0, excess_ci_above_0, t_above_bonferroni, survives_costs_x2 |
| us | rsi2_mr | **not_supported** | `{"thr": 5}` | -2.32 | -2.19 | 0.59 | -11.0% | 44.9% | -4.82 | 1.01 | holdout_sharpe_pos, beats_buy_hold_sharpe, mean_ci_above_0, excess_ci_above_0, t_above_bonferroni, walk_forward_oos_pos, survives_costs_x2 |
| crypto | trend_sma | **not_supported** | `{"fast": 10, "slow": 50}` | 0.67 | 0.26 | -0.57 | 3.2% | 35.3% | 0.21 | 0.30 | mean_ci_above_0, excess_ci_above_0, t_above_bonferroni |
| crypto | tsmom | **not_supported** | `{"look": 63}` | 0.51 | 0.24 | -0.57 | 2.6% | 38.5% | 0.15 | 0.33 | mean_ci_above_0, excess_ci_above_0, t_above_bonferroni |
| crypto | xs_momentum | **not_supported** | `{"look": 30, "hold": 7, "top": 1}` | 0.28 | -0.10 | -0.57 | -17.0% | 59.7% | -0.19 | -0.02 | holdout_sharpe_pos, mean_ci_above_0, excess_ci_above_0, t_above_bonferroni, survives_costs_x2 |
| crypto | vol_managed | **not_supported** | `{"target": 0.6, "win": 20}` | 0.36 | -0.59 | -0.57 | -34.8% | 68.7% | -0.59 | -0.58 | holdout_sharpe_pos, beats_buy_hold_sharpe, mean_ci_above_0, excess_ci_above_0, t_above_bonferroni, survives_costs_x2 |
| crypto | vol_managed_band | **not_supported** | `{"target": 0.6, "win": 20, "band": 0.25}` | 0.41 | -0.50 | -0.57 | -32.2% | 67.1% | -0.51 | -0.50 | holdout_sharpe_pos, mean_ci_above_0, excess_ci_above_0, t_above_bonferroni, survives_costs_x2 |
| crypto | trend_monthly | **not_supported** | `{"slow": 50, "every": 7}` | 0.54 | 0.47 | -0.57 | 10.6% | 35.5% | 0.42 | 0.52 | mean_ci_above_0, excess_ci_above_0, t_above_bonferroni |
| crypto | dual_momentum | **not_supported** | `{"look": 120, "hold": 7}` | 0.41 | -0.18 | -0.57 | -16.3% | 59.0% | -0.22 | -0.14 | holdout_sharpe_pos, mean_ci_above_0, excess_ci_above_0, t_above_bonferroni, survives_costs_x2 |
| crypto | st_reversal | **not_supported** | `{"k": 3, "drop": 0.12, "hold": 5}` | -0.78 | -0.38 | -0.57 | -7.7% | 26.6% | -0.44 | -0.31 | holdout_sharpe_pos, mean_ci_above_0, excess_ci_above_0, t_above_bonferroni, walk_forward_oos_pos, survives_costs_x2 |
| crypto | rsi2_mr | **not_supported** | `{"thr": 5}` | -0.12 | -0.44 | -0.57 | -9.2% | 25.3% | -0.68 | -0.19 | holdout_sharpe_pos, mean_ci_above_0, excess_ci_above_0, t_above_bonferroni, walk_forward_oos_pos, survives_costs_x2 |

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
