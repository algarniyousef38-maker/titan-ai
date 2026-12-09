# TITAN — gap map and prioritized backlog (2026-12-09)

Single source of truth for open work. Ordered by severity, then dependency. Status: ✅ done, 🔧 in progress,
⏳ blocked (reason), ⬜ open. Evidence = commit/PR/issue link.

## Gap map by area

| Area | Have | Gap | Blocked by |
|---|---|---|---|
| Crypto (Binance) | public data, paper sim, testnet adapter, research lab, e2e failure tests | testnet keys not set; no intraday research; no order-book/liquidity metrics | testnet keys (owner, free) |
| US equities / ETFs / indices | Alpha Vantage adapter (daily), EDGAR facts, BS option pricer | no data without a key; no market calendar; no IBKR paper session; no options chains | free Alpha Vantage key (owner); IBKR Gateway login (owner) |
| US options | Black-Scholes price vs 100 SAR cap | greeks, IV, multi-leg payoff research; no chain data | options data source (paid or IBKR) |
| Saudi (TASI, Nomu, ETFs, REITs) | adapter stubs; old PR #2 (Sahmk-based analysis, unmerged) | no licensed data source wired; no calendar (Sun–Thu, 10:00–15:00 AST) | data licence: Argaam Market Data API or Saudi Exchange vendors are commercial (owner cost decision) |
| Macro / news / NLP | department stubs | FRED (free key), news source | FRED key (owner, free); news source choice |
| Research engine | catalog (4 crypto hypotheses), folds + holdout ledger, batch manifests, paired bootstrap, stress, data validation | unified scorecard (Sortino, vol, fold stability, parameter sensitivity, regime split); mean-reversion and vol-targeting hypotheses; pre-registered acceptance criteria per stage | — |
| Strategy lifecycle | registry, versions, rollback, vetoes | Discover→…→Monitor pipeline record with commit/version per experiment; paper-stage acceptance criteria documented | — |
| Ops | runbook, load test, token rotation, CI (ubuntu+windows) | scheduler/wakeups for the autonomous cycle (this session cannot schedule); dependency vulnerability scan | session scheduling (platform) |
| Old draft PRs #1–#4, #6, #7 | superseded or partially reimplemented | triage: close superseded, cherry-pick useful (PR #4 GARCH/regimes/options, PR #2 Saudi models) | — |

## Prioritized backlog

1. ✅ Research integrity (PR #12 review, #11): batch manifests, atomic reservation, global embargo, resume — `01aaf38`
2. ✅ Dataset validation before holdout access — `77cc911`
3. ✅ Unified strategy scorecard + pre-registered acceptance criteria (research → paper) — see commit below
4. ✅ New crypto hypotheses: short-horizon mean reversion, volatility targeting (published basis, tested under the ledger)
5. ✅ Market calendar module (US NYSE/NASDAQ, Saudi Tadawul, crypto 24/7): sessions, holidays, settlement, currency
6. ✅ Triage old PRs (comments on #1–#4, #6, #7); ✅ PR #4 options (greeks, American binomial, IV, long-option EV) ported to stdlib; ✅ GARCH(1,1) ported to stdlib; regimes not ported (pandas/statsmodels; lab has a causal vol-regime proxy)
7. ⏳ US research path (Alpha Vantage key)
8. ⏳ Saudi data (licence decision)
9. ⏳ Deploy latest build on owner PC (device session parked)
10. ✅ Dependency audit (pip-audit) job in CI
