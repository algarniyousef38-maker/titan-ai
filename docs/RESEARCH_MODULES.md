# Research modules — options, volatility, regimes (Phase 5, slice 2)

The options and GARCH code from this work was already ported to stdlib on
`main` (commits b50cda3, 24dd433). This file documents both; the regime and
cointegration code is stdlib too, matching that direction.

All functions are pure and deterministic. Tests use textbook reference values
or seeded synthetic series generated inside the tests; no market data is
bundled or implied.

## `titan/research/options.py`
| Function | What | Checked against |
|---|---|---|
| `bsm_price`, `bsm_greeks` | Black-Scholes-Merton with dividend yield; delta, gamma, theta/day, vega per vol pt, rho per rate pt | Published S=K=100 values; Hull's S=49/K=50 example; put-call parity; finite differences |
| `binomial_american` | CRR tree for American exercise (US equity options are American) | Converges to BSM for calls; American put ≈ 6.09 reference |
| `implied_vol` | Bracketed root-finding; **returns None** outside no-arbitrage bounds | Round-trip |
| `iv_rank`, `iv_percentile` | Over a supplied IV history | Hand values |
| `assess_long_option` | Max loss incl. round-trip fees, breakeven, probability of profit and expected value under a stated lognormal (drift, vol), spread % | EV identity at fair price |

Fee defaults (0.65 USD/contract, 1 USD minimum) are placeholders to be checked
against IBKR's current schedule. With the 100 SAR bucket (≈26.67 USD), one
contract can carry at most ≈0.25 USD/share premium after round-trip fees.

## `titan/research/volatility.py`
`fit_garch11`: Gaussian MLE, stationarity enforced (α+β<1), multi-start
Nelder-Mead, fitted on standardised data; `forecast_var(h)` mean-reverts to the
long-run variance. Recovers α, β on a 4,000-point simulated series.

## `titan/research/regimes.py`
- `rule_regime(h, l, c)`: causal labels (`trend_up`, `trend_down`, `range`, `high_vol`)
  from EMA slope in ATR units and ATR/close relative to its trailing median.
- `engle_granger(y, x)`: OLS hedge ratio, ADF statistic on the residual spread,
  pass/fail against MacKinnon (2010) 1/5/10% critical values, spread half-life.
  In-sample evidence only; re-test out of sample.
- Markov-switching volatility regimes were dropped: they need statsmodels.

## Not yet
Volatility surface/skew/term structure from live chains (needs IBKR data),
Markov-switching regimes, Monte Carlo, factor models/PCA, fundamentals/DCF.
