from fastapi import FastAPI, HTTPException, Query
from .schemas import ForecastResponse, ETFInfo, MarketSnapshot
from .data.etf_catalog import list_all_etfs
from .data.unified_feed import UnifiedFeed
from .forecast.engine import ForecastEngine
from .forecast.baseline import BaselineModel
from .forecast.validation import HoldoutVault
from .broker_gateway.read_only import ReadOnlyMarketGateway

app=FastAPI(title='TITAN Forecast Lab',version='0.1.0')
feed=UnifiedFeed()
engine=ForecastEngine(BaselineModel(),HoldoutVault())
gateway=ReadOnlyMarketGateway()

@app.get('/health')
def health():
    return {'status':'ok','live_trading':False,'execution':'disabled'}

@app.get('/etfs',response_model=list[ETFInfo])
def etfs(include_us:bool=True):
    return [ETFInfo(**e.__dict__) for e in list_all_etfs(include_us=include_us)]

@app.get('/forecast/{symbol}',response_model=ForecastResponse)
def forecast(symbol:str,asset:str='us_equity',horizon:int=Query(5,ge=1,le=30)):
    try:
        df=feed.get_ohlcv(symbol,asset,limit=200)
        result=engine.predict(df,symbol,horizon)
        return ForecastResponse(**result.__dict__)
    except ValueError as exc:
        raise HTTPException(status_code=422,detail=str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(status_code=503,detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=502,detail='Market data unavailable') from exc

@app.get('/snapshot/{symbol}',response_model=MarketSnapshot)
def snapshot(symbol:str):
    try:
        s=gateway.get_snapshot(symbol)
    except Exception as exc:
        raise HTTPException(status_code=502,detail='Market data unavailable') from exc
    if s is None:
        raise HTTPException(status_code=404,detail='No snapshot available')
    return MarketSnapshot(**s.__dict__)
