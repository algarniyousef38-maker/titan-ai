"""GARCH(1,1) volatility model fitted by Gaussian maximum likelihood.

r_t = mu + e_t,  e_t = sigma_t z_t,  sigma_t^2 = omega + alpha e_{t-1}^2 + beta sigma_{t-1}^2
Constraints: omega > 0, alpha >= 0, beta >= 0, alpha + beta < 1 (covariance stationary).
Fit only on in-sample data; forecasts use parameters frozen at fit time.
"""
from __future__ import annotations

from dataclasses import dataclass

import numpy as np
from scipy.optimize import minimize


@dataclass(frozen=True)
class GarchFit:
    mu: float
    omega: float
    alpha: float
    beta: float
    loglik: float
    n: int
    converged: bool
    last_var: float     # conditional variance for the last in-sample period
    last_resid: float

    @property
    def persistence(self) -> float:
        return self.alpha + self.beta

    @property
    def long_run_var(self) -> float:
        return self.omega / (1 - self.persistence)

    def forecast_var(self, horizon: int) -> np.ndarray:
        """Per-period conditional variance forecasts for t+1..t+h."""
        out = np.empty(horizon)
        nxt = self.omega + self.alpha * self.last_resid ** 2 + self.beta * self.last_var
        lr, p = self.long_run_var, self.persistence
        for h in range(horizon):
            out[h] = lr + p ** h * (nxt - lr)
        return out


def _filter(e: np.ndarray, omega: float, alpha: float, beta: float, v0: float) -> np.ndarray:
    v = np.empty(len(e))
    v[0] = v0
    for t in range(1, len(e)):
        v[t] = omega + alpha * e[t - 1] ** 2 + beta * v[t - 1]
    return v


def fit_garch11(returns: np.ndarray) -> GarchFit:
    r = np.asarray(returns, dtype=float)
    r = r[~np.isnan(r)]
    if len(r) < 100:
        raise ValueError("need at least 100 returns to fit GARCH(1,1)")
    scale = r.std()
    x = r / scale  # fit on unit-variance data for numerical stability
    v0 = x.var()

    def nll(theta):
        mu, w, a, b = theta
        if w <= 0 or a < 0 or b < 0 or a + b >= 0.9999:
            return 1e12
        e = x - mu
        v = _filter(e, w, a, b, v0)
        if np.any(v <= 0):
            return 1e12
        return 0.5 * np.sum(np.log(2 * np.pi) + np.log(v) + e ** 2 / v)

    best = None
    for a0, b0 in ((0.05, 0.90), (0.10, 0.80), (0.20, 0.50)):
        res = minimize(nll, x0=[x.mean(), v0 * (1 - a0 - b0), a0, b0], method="Nelder-Mead",
                       options={"maxiter": 4000, "xatol": 1e-8, "fatol": 1e-8})
        if best is None or res.fun < best.fun:
            best = res
    mu, w, a, b = best.x
    e = x - mu
    v = _filter(e, w, a, b, v0)
    s2 = scale ** 2
    return GarchFit(mu * scale, w * s2, a, b, float(-best.fun - len(x) * np.log(scale)), len(x),
                    bool(best.success), float(v[-1] * s2), float(e[-1] * scale))
