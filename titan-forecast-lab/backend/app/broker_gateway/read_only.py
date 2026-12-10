from dataclasses import dataclass

@dataclass
class MarketSnapshot:
    symbol: str
    last_price: float
    change_pct: float
    market_open: bool | None
    source: str

class ReadOnlyMarketGateway:
    def get_snapshot(self,symbol):
        import yfinance as yf
        h=yf.Ticker(symbol).history(period='5d',interval='1d')
        if len(h)<2:
            return None
        prev=float(h['Close'].iloc[-2]); last=float(h['Close'].iloc[-1])
        return MarketSnapshot(symbol,last,(last/prev-1)*100 if prev else 0.0,None,'yfinance_delayed')
