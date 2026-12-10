# TITAN AI — GitHub-tested strategy research shortlist (2026-12-10)

**Research only. No trading of any kind (including paper trading), no order submission, broker execution connection, or automated deployment.** Historical backtesting is permitted solely for scientific evaluation.

## Evidence standards

- `Author-reported` means a GitHub README claims results; **not independently reproduced by TITAN AI**.
- A project implementing a backtester does not prove a profitable strategy.
- Favor published data ranges, fees, slippage, walk-forward, untouched out-of-sample windows, open data and code, risk metrics, and benchmarks.
- Never call a project 'best' on stars, win rate, or self-reported returns alone. Record survivorship bias, look-ahead, curve fitting, license, and reproducibility.
- No files or code from third-party repositories have been copied into TITAN AI; this is a source-review catalog only.

## Candidate GitHub projects

| Market | Project | Original GitHub | What was reported or implemented | Research assessment | License note |
|---|---|---|---|---|---|
| Options | Optopsy | https://github.com/goldspanlabs/optopsy | 38 options strategy types; historical backtest and cost models | Strong research infrastructure; results depend on user data | AGPL-3.0 per repository; review before code reuse |
| Options | OSBT SPX backtester | https://github.com/dremg/osbt-public | 8 strategy families; SPX 2017-2024+ test support | Claims functionality, not independently verified edge | Check license |
| Options | OptionsStrategyBacktester | https://github.com/ryanneefeng/OptionsStrategyBacktester | 12 options strategies, 25 US equities, 2021-2026 | Uses volatility proxy instead of historical contract IV; do not treat as real-options fill evidence | MIT per repository |
| Options | Options research engine | https://github.com/Cryptot86/options-research-engine | Public architecture; claims private testing on ~9000 signals | Private tests and proprietary findings not reproducible from public repo | Check license |
| Options | Sophie option research | https://github.com/haotianwudev/sophie-option-research | SPX research workflow and options chain data integration | Audit data provenance and licenses | Check license |
| Options | OptionsBacktester Greeks | https://github.com/khayreali/OptionsBacktester | Delta hedge, IV surface and Greek P&L attribution | May use synthetic data; not a verified return claim | Check license |
| Gold | TradingGold | https://github.com/NizarMenai/TradingGold | XAUUSD 15m with 1h/4h filter; OOS lockbox and walk-forward | Author-reported; audit source data and folds | Check license |
| Gold | XAUUSD MacroTrend v8 | https://github.com/aarontan14/xauusd-backtest | 2010-2026 claimed 1x Sharpe 1.27, max DD -6.9%, CAGR 7.14% | Author-reported; no independent replication; benchmark assumptions matter | Check license |
| Gold | Futures Market Strategy | https://github.com/AzenTashis/Futures-Market-Strategy | Gold futures SMA20/50: author reports 7.8% p.a., Sharpe .62 vs hold 13.0%/.81; 2016-2026 | Important negative benchmark: trend model did NOT beat buy-and-hold | Check license |
| Gold | Gold Trader V5-V8 | https://github.com/doaneruby970-hub/gold-trader | Grid, trend and breakout variants on XAUUSD | CSV dependency, hard-coded parameters; no independent validation | Check license |
| Gold | ATR zone research | https://github.com/AmirhosseinLN/atr-zone-research | Walk-forward and Monte Carlo; project documents look-ahead bug fix | Good bias-control case study; audit corrected results | Check license |
| Gold | Quant Trading System | https://github.com/vrd07/Quant_Trading | Author-reported Kalman +4.62%, momentum +4.68%, breakout +1.23% on specified XAUUSD sample | Results not independently verified; project includes live execution so DO NOT import execution layer | Check license |
| Gold | Gold sweep backtester | https://github.com/baturdenada/gold-sweep-backtester | 12 strategy registry; sweep/ORB/RSI etc. | Research methodology and data quality require audit | Check license |
| Gold | TradingXAUUSD tick research | https://github.com/tcolja/TradingXAUUSD | Tick bid/ask cost-aware research and 12-family baseline | Contains export to cBots; research logic only, no deployment | Check license |
| US equities | Futures Market Strategy ES | https://github.com/AzenTashis/Futures-Market-Strategy | ES SMA20/50: 7.4% p.a., Sharpe .67 vs hold 13.6%/.80, author-reported | Negative benchmark; do not claim superior performance | Check license |
| US equities | OptionsStrategyBacktester equities basket | https://github.com/ryanneefeng/OptionsStrategyBacktester | 25 S&P500 stocks over 5 years; compare options structures | Historical option chain not used; proxy assumptions material | MIT per repository |
| US equities | Event-driven backtesting engine | https://github.com/ganeshrkarki/backtesting-engine | SMA50/200 with next-open fills, costs and unit tests | Good reproducibility template; no validated edge | Check license |
| Saudi equities | Saudi Trading Strategy V2 | https://github.com/oalotaik/saudi-trading-strategy-v2 | TASI fundamentals, relative strength, D1/D2/DB55 setups; optional backtest | No independent performance evidence established | Check license |
| Saudi equities | Tadawul Data Lake | https://github.com/alanezi-lang/tadawul-data-lake | Saudi daily-data collection, sector lead-lag, seasonality research ideas | Data infrastructure, NOT validated trading strategy | Check license |

## Suggested research priority (not investment ranking)

1. Options: Optopsy for reproducible research, then OSBT for SPX-specific comparison; check data availability and AGPL implications.
2. Gold: TradingGold and ATR-zone for validation protocols; compare with Futures-Market-Strategy's explicitly weaker-than-hold benchmark.
3. US equities: test factor/momentum ideas on real adjusted data and use realistic next-open/cost assumptions; OptionsStrategyBacktester is a methodology example only because IV is proxied.
4. Saudi: use Saudi Trading Strategy V2 for hypothesis generation and Tadawul Data Lake for data research, then verify exchange calendars, corporate actions, survivorship and data rights.
5. Interactive Brokers / IBKR (likely the broker user meant): **do not connect the broker or import execution code**. Research publicly available IBKR-compatible methodology only. Broker support is not evidence of profitable performance.

## Gemini research tasks

For each candidate, inspect exact commit, license, tests, historical data provenance, metrics, benchmark and reproducibility; store citation and evidence grade. Select 3-5 hypotheses per market for independent out-of-sample historical testing, report negative findings, and make the UI display unverified/replicated/rejected status. Never create an order-entry or paper-trading workflow. No live trading or brokerage connections.
