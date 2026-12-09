"""GARCH(1,1) volatility model by Gaussian maximum likelihood (stdlib port of draft PR #4).

r_t = mu + e_t,  e_t = sigma_t z_t,  sigma_t^2 = omega + alpha e_{t-1}^2 + beta sigma_{t-1}^2
Constraints: omega > 0, alpha >= 0, beta >= 0, alpha + beta < 1. Fit only on in-sample data;
forecasts use parameters frozen at fit time. Optimizer: Nelder-Mead (pure Python), several starts.
"""
from __future__ import annotations

import math
from dataclasses import dataclass


@dataclass(frozen=True)
class GarchFit:
    mu: float
    omega: float
    alpha: float
    beta: float
    loglik: float
    n: int
    converged: bool
    last_var: float
    last_resid: float

    @property
    def persistence(self) -> float:
        return self.alpha + self.beta

    @property
    def long_run_var(self) -> float:
        return self.omega / (1 - self.persistence)

    def forecast_var(self, horizon: int) -> list[float]:
        """Per-period conditional variance forecasts for t+1..t+h."""
        nxt = self.omega + self.alpha * self.last_resid ** 2 + self.beta * self.last_var
        lr, p = self.long_run_var, self.persistence
        return [lr + p ** h * (nxt - lr) for h in range(horizon)]


def _filter(e, omega, alpha, beta, v0):
    v = [v0]
    for t in range(1, len(e)):
        v.append(omega + alpha * e[t - 1] ** 2 + beta * v[-1])
    return v


def _nelder_mead(f, x0, step=0.05, maxiter=4000, tol=1e-9):
    n = len(x0)
    pts = [list(x0)] + [[x0[j] + (step if j == i else 0.0) for j in range(n)] for i in range(n)]
    vals = [f(p) for p in pts]
    it = 0
    for it in range(maxiter):
        order = sorted(range(n + 1), key=vals.__getitem__)
        pts, vals = [pts[i] for i in order], [vals[i] for i in order]
        if abs(vals[-1] - vals[0]) < tol * (1 + abs(vals[0])):
            return pts[0], vals[0], True
        c = [sum(p[j] for p in pts[:-1]) / n for j in range(n)]
        xr = [c[j] + (c[j] - pts[-1][j]) for j in range(n)]
        fr = f(xr)
        if fr < vals[0]:
            xe = [c[j] + 2 * (c[j] - pts[-1][j]) for j in range(n)]
            fe = f(xe)
            pts[-1], vals[-1] = (xe, fe) if fe < fr else (xr, fr)
        elif fr < vals[-2]:
            pts[-1], vals[-1] = xr, fr
        else:
            xc = [c[j] + 0.5 * (pts[-1][j] - c[j]) for j in range(n)]
            fc = f(xc)
            if fc < vals[-1]:
                pts[-1], vals[-1] = xc, fc
            else:
                for i in range(1, n + 1):
                    pts[i] = [pts[0][j] + 0.5 * (pts[i][j] - pts[0][j]) for j in range(n)]
                    vals[i] = f(pts[i])
    i = min(range(n + 1), key=vals.__getitem__)
    return pts[i], vals[i], False


def fit_garch11(returns) -> GarchFit:
    r = [float(x) for x in returns if x == x]
    if len(r) < 100:
        raise ValueError("need at least 100 returns to fit GARCH(1,1)")
    m0 = sum(r) / len(r)
    scale = math.sqrt(sum((x - m0) ** 2 for x in r) / len(r)) or 1.0
    x = [v / scale for v in r]                      # unit variance for numerical stability
    xm = sum(x) / len(x)
    v0 = sum((v - xm) ** 2 for v in x) / len(x)
    log2pi = math.log(2 * math.pi)

    def nll(th):
        mu, w, a, b = th
        if w <= 0 or a < 0 or b < 0 or a + b >= 0.9999:
            return 1e12
        e = [v - mu for v in x]
        vs = _filter(e, w, a, b, v0)
        if min(vs) <= 0:
            return 1e12
        return 0.5 * sum(log2pi + math.log(vv) + ee * ee / vv for ee, vv in zip(e, vs))

    best = None
    for a0, b0 in ((0.05, 0.90), (0.10, 0.80), (0.20, 0.50)):
        res = _nelder_mead(nll, [xm, v0 * (1 - a0 - b0), a0, b0])
        if best is None or res[1] < best[1]:
            best = res
    (mu, w, a, b), fval, ok = best
    e = [v - mu for v in x]
    vs = _filter(e, w, a, b, v0)
    s2 = scale ** 2
    return GarchFit(mu * scale, w * s2, a, b, -fval - len(x) * math.log(scale), len(x), ok, vs[-1] * s2, e[-1] * scale)
