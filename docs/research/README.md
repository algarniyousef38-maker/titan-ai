# Market connectivity and strategy research

Research only. PAPER only. No orders, no keys, no paid data.

## How to reproduce

```
cd backend
python -m titan.market.probe --json probe.json          # read-only connectivity (adds IBKR paper port check on the PC)
python -m titan.research.markets --out research-out     # all markets, all hypotheses
```

CI runs the same thing on every change to the research code (`.github/workflows/market-research.yml`)
and prints the full report into the job log and summary.

## Data sources (free, no key)

| Market | Source | Status (2026-12-09) | Limits |
|---|---|---|---|
| Saudi (Tadawul) | Yahoo Finance chart v8 (`^TASI.SR`, `1120.SR`, ...) | Connected: last bar 2026-12-09 | Unofficial, delayed, personal-use terms. Research only. Maaden (1211.SR) has an unadjusted +51 % jump on 2023-06-08 and is excluded. A licensed feed (e.g. SAHMK) is needed for live use. |
| US | Yahoo Finance chart v8 (adjusted closes) | Connected: last bar 2026-12-08 | Same terms. Stooq now bot-checks. |
| Crypto | Binance public klines (official) | Connected: last bar 2026-12-08 | `api.binance.com` refuses US IPs; the official mirror `data-api.binance.vision` works and is tried first. |
| IBKR paper | Local TWS / IB Gateway on 7497 / 4002 | Not verified | Needs the owner to log into IB Gateway (paper) on the PC. The probe then checks the socket. |
| US options chains | none | Not available | No free real chain. The options study below uses simulated prices. |

"Connected" means a real request returned a recent closed bar during the run (see the probe lines in `run2-mkt-v2.md`).
It was checked from GitHub's hosted runner, not yet from the owner's PC.

## Protocol (`mkt-v2`, fixed in `backend/titan/research/markets.py` before the runs)

- Daily adjusted closes, aligned on common dates, never filled. The position for day *i* uses closes up to *i-1*.
- 5-fold walk-forward on the development period. The parameters for each fold are chosen on earlier folds only.
  The holdout is the last 25 % and is evaluated once.
- Costs depend on account size. The sleeve is the full 5,000 SAR planning capital, the most favourable case.
  - Saudi: 0.155 % commission + 15 % VAT, plus 10 bps slippage per side.
  - US (IBKR Fixed): USD 1 minimum per order, plus 3 bps.
  - Crypto (Binance): 0.10 % taker, plus 5 bps.
- A result counts as `supported` only if all of these hold: holdout Sharpe > 0 and above buy-and-hold;
  the bootstrap CI of the mean and of the excess over buy-and-hold are both above 0;
  t is at or above the Bonferroni level over all 63 grid points; walk-forward OOS Sharpe > 0;
  and the result still holds at 2x costs.

## Results so far (run 2: 21 experiments, 63 grid points)

**0 of 21 supported.** No strategy is approved for the paper stage. Every result is kept, including failures.

| | Saudi | US | Crypto |
|---|---|---|---|
| Buy-and-hold holdout Sharpe | 0.30 | 0.59 | -0.57 |
| Best holdout Sharpe (net) | st_reversal 1.21 (WF-OOS -0.01, too few trades: not robust) | trend_sma 0.54 | trend_sma 0.26 |

What the runs showed:

1. **Trend and momentum held up in walk-forward** (WF-OOS Sharpe 0.45 to 0.71 in every market) but did not beat buy-and-hold on the
   holdout in Saudi or US. In crypto they did better than buy-and-hold (0.26 vs -0.57), because they stepped aside in a falling market.
   The CI is still too wide to call it supported.
2. **The USD 1 minimum ticket decides what works at 5,000 SAR.** In the US, vol_managed (gross Sharpe 0.53) and RSI(2)
   (gross 1.01) both turn strongly negative after costs, because they make daily adjustments of a few dollars.
   A 25 % no-trade band (vol_managed_band) brings the US result back to 0.42. A strategy for this account must trade rarely.
3. **Saudi short-horizon strategies** have a high holdout Sharpe for reversal but a negative walk-forward result.
   That inconsistency is the reason it is not supported.
4. **Options with a 100 SAR budget (simulated)**: 30-day calls that fit the budget are 8 to 11 % out of the money.
   They won in 2 to 6 % of months and lost 62 to 85 % of the premium over 2007-2026 (SPY, QQQ, IWM).
   Under the current cap, buying options is closer to a lottery ticket than a strategy.

## Known biases and limitations (see the review on PR #35)

- **Coverage:** each universe is a small, hand-picked set (7 to 8 Saudi large caps, 6 US ETFs, 4 crypto majors).
  It is a sample, not the whole Saudi or US market, and no result here generalises to all securities.
- **Data cleaning is point-in-time with respect to the holdout:** a series is excluded only for a fault found
  *before* the holdout. That pass is declared in the report as `cleaning_pass`. A fault inside the holdout quarantines the
  market, so the holdout never decides the universe. The pass still sees the whole development period, so early
  development folds are not fully point-in-time. A per-date investable universe is future work.
- **Walk-forward** uses 4 out-of-sample folds, each chosen on earlier folds only. The holdout is the same final period for
  every protocol revision (v1 → v3), so it is no longer untouched for later revisions. A separate date-frozen test
  set is the forward paper record (`mkt_forward`), which starts after the candidates were fixed.
- **Still-forming bars** are dropped using our own exchange calendar: the bar is kept only once the session, including the closing
  auction, ended at least 30 minutes earlier. Provider metadata is never trusted for this.

- Universes are today's large caps and ETFs, so there is survivorship bias. This favours buy-and-hold and momentum.
- Yahoo data is unofficial and corporate actions are not always adjusted (see Maaden). A licensed feed is needed before any live use.
- One run per protocol version. Each new hypothesis adds to the Bonferroni family.
