from pydantic import BaseModel, Field
from typing import Literal

class ForecastResponse(BaseModel):
    symbol: str
    horizon_days: int = Field(ge=1, le=30)
    direction: Literal['up','down','flat']
    probability_up: float
    probability_down: float
    probability_flat: float
    confidence: Literal['low','medium','high']
    verified: bool
    holdout_consumed: bool
    receipt_id: str

class ETFInfo(BaseModel):
    symbol: str
    name: str
    exchange: str
    source: str
    verified: bool

class MarketSnapshot(BaseModel):
    symbol: str
    last_price: float
    change_pct: float
    market_open: bool | None
    source: str
