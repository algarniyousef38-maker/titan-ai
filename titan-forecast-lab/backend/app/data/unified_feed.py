import pandas as pd

SUPPORTED = {'saudi_equity','us_equity','option','future','crypto','etf','gold'}

class UnifiedFeed:
    def __init__(self, sahmk_client=None, lse_client=None):
        self.sahmk = sahmk_client
        self.lse = lse_client

    def get_ohlcv(self, symbol, asset, timeframe='1d', limit=500):
        if asset not in SUPPORTED:
            raise ValueError('Unsupported asset class')
        if not 30 <= limit <= 5000:
            raise ValueError('limit must be between 30 and 5000')
        if timeframe != '1d':
            raise ValueError('Only 1d timeframe is supported')
        if asset == 'saudi_equity':
            if self.sahmk is None:
                raise RuntimeError('Saudi data provider not configured')
            df = pd.DataFrame(self.sahmk.history(symbol,timeframe=timeframe,limit=limit))
        elif self.lse is not None:
            df = pd.DataFrame(self.lse.candles(symbol,timeframe,limit=limit))
        elif asset in {'us_equity','etf','gold'}:
            import yfinance as yf
            df = yf.Ticker(symbol).history(period='max',interval='1d').tail(limit).reset_index()
        else:
            raise RuntimeError('No verified historical provider configured for this asset class')
        df.columns = [str(c).lower() for c in df.columns]
        if 'close' not in df.columns:
            raise ValueError('Provider response missing close')
        df['close'] = pd.to_numeric(df['close'],errors='coerce')
        df = df.dropna(subset=['close'])
        if (df['close'] <= 0).any():
            raise ValueError('Invalid nonpositive prices')
        return df.tail(limit).reset_index(drop=True)
