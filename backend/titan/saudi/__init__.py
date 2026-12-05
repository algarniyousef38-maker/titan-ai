"""Saudi market (Tadawul main market / TASI, and Nomu) analysis module.

Research only. Nothing here places orders: Saudi execution stays disabled
(no verified authorized broker API; see titan.adapters.saudi).

Every function that answers "as of" a moment uses only facts that were
public at that moment (filed_at / announced_at / published_at <= asof), so
results can feed backtests without look-ahead.

Submodules:
- models            company, financial period, dividend, corporate action, disclosure
- fundamentals      point-in-time TTM, ratios, growth, Piotroski F-score
- dividends         ex-date derivation, trailing DPS, yield, payout, track record
- corporate_actions bonus shares, splits, capital reduction, rights issues (TERP), price adjustment
- sectors           cap-weighted sector indices, breadth, relative strength, valuation medians
- disclosures       Arabic/English disclosure classification and amount extraction
- sahmk             SAHMK reference-data fetchers (companies, financials, dividends, sectors)
- report            one-call company report combining the above
"""
