from dataclasses import dataclass

@dataclass(frozen=True)
class ETFMeta:
    symbol: str
    name: str
    exchange: str
    source: str
    verified: bool = False

# Candidate identifiers supplied by project owner; verify against exchange before marking verified.
_CODES = [('9400','Yaqeen 30 ETF'),('9401','FALCOM Saudi Equity ETF'),('9402','SAB Invest MSCI Tadawul 30 Saudi ETF'),('9403','Albilad Saudi Sovereign Sukuk ETF'),('9404','Alinma Government Sukuk ETF'),('9405','Yaqeen Petrochemical ETF'),('9407','Albilad MSCI US Tech ETF'),('9408','Albilad MSCI Saudi Growth ETF'),('9409','Yaqeen S&P ESG MENA ETF'),('9410','Albilad MSCI Saudi Equity ETF'),('9411','Hang Seng Hong Kong ETF'),('9412','Alinma Saudi Government Sukuk ETF Fund Units'),('4700','Al Khabeer Diversified Income Traded Fund')]
SAUDI_ETFS = [ETFMeta(s,n,'SAUDI','user_supplied_unverified',False) for s,n in _CODES]

def fetch_us_etfs_finzdata(client):
    return [ETFMeta(item['symbol'],item.get('name',item['symbol']),'US','finzdata',False) for item in client.list_etfs()]

def fetch_us_etfs_yfinance(limit=None):
    # yfinance does not expose a stable, guaranteed complete ETF directory API.
    return []

def list_all_etfs(finz_client=None, include_us=True, fallback_to_yfinance=True):
    result = list(SAUDI_ETFS)
    if include_us and finz_client is not None:
        result.extend(fetch_us_etfs_finzdata(finz_client))
    return result
