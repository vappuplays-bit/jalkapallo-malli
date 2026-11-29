"""Markkinan voimasuhde: kertoimista joukkueiden odotetut maalit (lambda_koti, lambda_vieras).

Aiempi kulmamalli osoitti, että joukkuekulmien ennustettavuus tulee lähes kokonaan ottelun voimasuhteesta.
Siksi kaikkien tilastomallien tärkein syöte on markkinan hinnoittelema maaliodotus. Ratkaisu:
1X2 ja yli/alle 2,5 marginaalista puhdistettuina -> Dixon–Coles-korjattu Poisson, jonka (lambda_k, lambda_v)
sovitetaan pienimmän neliösumman mielessä koko otosvektorille kerralla (vaimennettu Gauss–Newton).
"""
from __future__ import annotations

import numpy as np
from scipy.optimize import brentq
from scipy.stats import poisson

MAXG = 11
RHO_DC = -0.08     # Dixon–Coles-korjaus (lisää tasapelejä 0-0 ja 1-1 hieman)
DEFAULT_TOTAL = 2.7


def devig_power(odds: np.ndarray) -> np.ndarray:
    """Power-menetelmä riveittäin: p_i = (1/o_i)^k, summa 1. odds: (n, m). NaN-rivit palautuvat NaN:ina."""
    odds = np.asarray(odds, dtype=float)
    inv = 1.0 / odds
    out = np.full_like(inv, np.nan)
    for i in range(len(inv)):
        r = inv[i]
        if not np.all(np.isfinite(r)) or np.any(r <= 0):
            continue
        s = r.sum()
        if abs(s - 1.0) < 1e-9:
            out[i] = r
            continue
        try:
            k = brentq(lambda k: np.sum(r ** k) - 1.0, 0.2, 5.0)
            out[i] = r ** k
        except ValueError:
            out[i] = r / s
    return out


def devig_mult(odds: np.ndarray) -> np.ndarray:
    inv = 1.0 / np.asarray(odds, dtype=float)
    return inv / inv.sum(axis=1, keepdims=True)


def score_probs(lh: np.ndarray, la: np.ndarray, rho: float = RHO_DC) -> np.ndarray:
    """Tulosmatriisi (n, MAXG, MAXG) Dixon–Coles-korjauksella."""
    g = np.arange(MAXG)
    ph = poisson.pmf(g[None, :], lh[:, None])
    pa = poisson.pmf(g[None, :], la[:, None])
    m = ph[:, :, None] * pa[:, None, :]
    m[:, 0, 0] *= np.clip(1 - lh * la * rho, 0, None)
    m[:, 0, 1] *= 1 + lh * rho
    m[:, 1, 0] *= 1 + la * rho
    m[:, 1, 1] *= 1 - rho
    m /= m.sum(axis=(1, 2), keepdims=True)
    return m


_I, _J = np.meshgrid(np.arange(MAXG), np.arange(MAXG), indexing="ij")
_HOME = (_I > _J).astype(float)
_DRAW = (_I == _J).astype(float)
_AWAY = (_I < _J).astype(float)
_OVER25 = ((_I + _J) >= 3).astype(float)


def market_probs(lh, la, rho: float = RHO_DC) -> np.ndarray:
    m = score_probs(np.asarray(lh, float), np.asarray(la, float), rho)
    return np.stack([(m * _HOME).sum((1, 2)), (m * _DRAW).sum((1, 2)), (m * _AWAY).sum((1, 2)),
                     (m * _OVER25).sum((1, 2))], axis=1)


def _residuals(theta: np.ndarray, target: np.ndarray, has_ou: np.ndarray, prior_total: np.ndarray) -> np.ndarray:
    lh, la = np.exp(theta[:, 0]), np.exp(theta[:, 1])
    p = market_probs(lh, la)
    r1 = (p[:, 0] - p[:, 2]) - (target[:, 0] - target[:, 2])
    r2 = np.where(has_ou, p[:, 3] - target[:, 3], 0.0)
    r3 = 0.5 * (p[:, 1] - target[:, 1])
    # Ilman yli/alle-kerrointa kokonaismaaleille heikko priori sarjan keskitasoon
    r4 = np.where(has_ou, 0.0, 0.15 * (np.log(lh + la) - np.log(prior_total)))
    return np.stack([r1, r2, r3, r4], axis=1)


def implied_lambdas(p1x2: np.ndarray, p_over25: np.ndarray | None = None, prior_total=None,
                    iters: int = 25) -> tuple[np.ndarray, np.ndarray]:
    """p1x2: (n,3) marginaaliton 1X2; p_over25: (n,) marginaaliton yli 2,5 (NaN = puuttuu)."""
    p1x2 = np.asarray(p1x2, float)
    n = len(p1x2)
    pov = np.full(n, np.nan) if p_over25 is None else np.asarray(p_over25, float)
    has_ou = np.isfinite(pov)
    prior = np.full(n, DEFAULT_TOTAL) if prior_total is None else np.broadcast_to(np.asarray(prior_total, float), n)
    ok = np.all(np.isfinite(p1x2), axis=1)
    target = np.column_stack([np.nan_to_num(p1x2, nan=1 / 3), np.nan_to_num(pov, nan=0.5)])
    # Alkuarvaus: kokonaismäärä yli-todennäköisyydestä, ero voittotodennäköisyyksien erosta
    tot0 = np.where(has_ou, 1.2 + 3.2 * np.nan_to_num(pov, nan=0.5), prior)
    sup0 = 2.2 * (target[:, 0] - target[:, 2])
    lh0 = np.clip((tot0 + sup0) / 2, 0.15, 5.0)
    la0 = np.clip((tot0 - sup0) / 2, 0.15, 5.0)
    theta = np.column_stack([np.log(lh0), np.log(la0)])
    eps = 1e-4
    lam = np.full(n, 1e-3)
    for _ in range(iters):
        r = _residuals(theta, target, has_ou, prior)
        J = np.empty((n, r.shape[1], 2))
        for k in range(2):
            t2 = theta.copy()
            t2[:, k] += eps
            J[:, :, k] = (_residuals(t2, target, has_ou, prior) - r) / eps
        JtJ = np.einsum("nij,nik->njk", J, J) + lam[:, None, None] * np.eye(2)[None]
        Jtr = np.einsum("nij,ni->nj", J, r)
        step = -np.linalg.solve(JtJ, Jtr[:, :, None])[:, :, 0]
        step = np.clip(step, -0.5, 0.5)
        new = theta + step
        r_new = _residuals(new, target, has_ou, prior)
        better = (r_new ** 2).sum(1) < (r ** 2).sum(1)
        theta = np.where(better[:, None], new, theta)
        lam = np.where(better, lam * 0.3, lam * 10)
        theta = np.clip(theta, np.log(0.05), np.log(6.0))
    lh, la = np.exp(theta[:, 0]), np.exp(theta[:, 1])
    lh[~ok] = np.nan
    la[~ok] = np.nan
    return lh, la


def lambdas_from_odds(h, d, a, over=None, under=None, prior_total=None) -> tuple[np.ndarray, np.ndarray]:
    """Kertoimista suoraan. Kaikki argumentit vektoreita (NaN sallittu)."""
    x12 = np.column_stack([h, d, a]).astype(float)
    p1x2 = devig_power(x12)
    if over is not None and under is not None:
        ou = np.column_stack([over, under]).astype(float)
        valid = np.all(ou > 1.0, axis=1)
        pov = np.full(len(ou), np.nan)
        if valid.any():
            pov[valid] = devig_mult(ou[valid])[:, 0]
    else:
        pov = None
    return implied_lambdas(p1x2, pov, prior_total)


def add_match_lambdas(df, prefix: str = "c"):
    """Lisää sarakkeet lam_h, lam_a (ja supremacy, total). Sarjan kokonaismaalipriori edellisestä datasta."""
    import pandas as pd
    out = df.copy()
    prior = out.groupby("league")[["fthg", "ftag"]].transform("mean").sum(axis=1).fillna(DEFAULT_TOTAL).to_numpy()
    lh, la = lambdas_from_odds(out[f"{prefix}_h"], out[f"{prefix}_d"], out[f"{prefix}_a"],
                               out[f"{prefix}_o25"], out[f"{prefix}_u25"], prior)
    out["lam_h"], out["lam_a"] = lh, la
    out["sup"] = out["lam_h"] - out["lam_a"]
    out["tot"] = out["lam_h"] + out["lam_a"]
    return out
