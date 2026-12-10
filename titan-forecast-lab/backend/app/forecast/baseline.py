import numpy as np

class BaselineModel:
    # Heuristic scores, NOT empirically calibrated probabilities.
    def predict_proba(self, ohlcv, horizon=5):
        if not 1 <= horizon <= 30:
            raise ValueError('horizon out of range')
        close = ohlcv['close'].to_numpy(dtype=float)
        if len(close) < 31 or not np.all(np.isfinite(close)) or np.any(close <= 0):
            raise ValueError('At least 31 finite positive closes required')
        returns = np.diff(np.log(close))
        z = float(np.mean(returns[-horizon:]) / (np.std(returns[-30:]) + 1e-9))
        z = np.clip(z,-20,20)
        up = 1/(1+np.exp(-z))
        down = 1-up
        return np.array([down,0.2,up])/1.2
