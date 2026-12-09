# Go-live readiness (`golive-v1`)

Live trading stays **OFF**. No code path can turn it on. This file lists what must be true before the owner is even
asked. The dashboard (Research → "Forward paper tracking and go-live readiness") and `GET /api/research/markets`
(`readiness`) compute these checks from stored data. Nothing on that page is filled in by hand.

## Gates per strategy configuration (all must pass)

| Gate | Meaning | Who |
|---|---|---|
| `backtest_supported` | Verdict `supported` under the pre-registered protocol: walk-forward OOS > 0, holdout beats buy-and-hold, bootstrap CIs > 0, Bonferroni t, survives 2x costs | system |
| `forward_days` | ≥ 60 calendar days of forward paper decisions on data that was unseen when the decision was made | system (daily `research.markets`) |
| `forward_snapshots` | ≥ 40 stored daily decisions | system |
| `forward_positive` | Forward paper return > 0 after the same capital-aware costs | system |
| `licensed_data_feed` | The decision data comes from a licensed or official feed. Yahoo is unofficial, so Saudi and US need e.g. SAHMK or IBKR market data | owner (subscription or cost approval) |
| `broker_paper_connected` | The paper account at the real broker is connected and reconciled (IBKR paper, or Binance Spot testnet) | owner logs in; system verifies |
| `owner_approval` | Explicit approval per market, given on the owner's PC | owner only |

## State on 2026-12-09

- 0 configurations pass `backtest_supported`. The best candidates are below. Each passed walk-forward, the holdout
  comparison against buy-and-hold and 2x costs, but **not** statistical significance. They are tracked forward on
  paper from now on. See `docs/research/run3-mkt-v3.md`.

| Candidate | WF-OOS Sharpe | Holdout Sharpe | B&H holdout Sharpe | Failed checks |
|---|---|---|---|---|
| Saudi `dual_momentum` {look 189, hold 21} | 0.49 | 0.73 | 0.30 | mean CI, excess CI, Bonferroni t |
| US `trend_monthly` {slow 150, every 10} | 0.76 | 0.63 | 0.59 | mean CI, excess CI, Bonferroni t |
| Crypto `trend_monthly` {slow 50, every 7} | 0.54 | 0.47 | -0.57 | mean CI, excess CI, Bonferroni t |

- The earliest date the forward gates can pass is about 60 days after the deployed app stores its first daily
  decision, and only if the app runs every day.

## Steps only the owner can take (in order, when the gates are close)

1. **IBKR paper**: install IB Gateway on the PC, log into the *paper* account, and enable API socket port 4002
   (read-only API off only when paper orders are wanted). Then run `python -m titan.market.probe`. The IBKR row must show `OK`.
2. **Market data**: approve the cost of a licensed feed (IBKR market-data subscriptions for Tadawul and/or US, or
   SAHMK for Saudi). No paid service is enabled without this approval.
3. **Saudi execution**: IBKR lists Tadawul (third-party fees 0.02 % + 0.00525 % + 0.03 % of value). Saudi trading
   permission must be requested on the IBKR account. Local brokers have no verified retail API.
4. **Live account**: fund and configure it yourself. Keys must never have withdrawal permission. Caps stay at
   5,000 SAR total, options ≤ 100 SAR (long, limit only), 1x leverage.
5. **Approval**: give approval per market on the PC, after reading the readiness table. Claude cannot do this step and
   will not do it.
