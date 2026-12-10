from dataclasses import dataclass
import uuid
import numpy as np

@dataclass
class ForecastResult:
    symbol: str
    horizon_days: int
    direction: str
    probability_up: float
    probability_down: float
    probability_flat: float
    confidence: str
    verified: bool
    holdout_consumed: bool
    receipt_id: str

class ForecastEngine:
    def __init__(self, model, holdout_vault=None):
        self.model=model
        self.holdout_vault=holdout_vault

    def predict(self, ohlcv, symbol, horizon=5):
        p=np.asarray(self.model.predict_proba(ohlcv,horizon),dtype=float)
        if p.shape != (3,) or not np.all(np.isfinite(p)) or np.any(p<0) or not np.isclose(p.sum(),1):
            raise ValueError('Invalid model output')
        m=float(max(p))
        return ForecastResult(symbol,horizon,['down','flat','up'][int(np.argmax(p))],float(p[2]),float(p[0]),float(p[1]),'high' if m>0.7 else 'medium' if m>0.55 else 'low',False,bool(self.holdout_vault.consumed) if self.holdout_vault else False,f'fc-{symbol}-{horizon}-{uuid.uuid4().hex[:8]}')
