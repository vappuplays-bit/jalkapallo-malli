"""Jakaumat ja linjatodennäköisyydet: negatiivinen binomijakauma (NB), Gaussin kopula koti/vieras-riippuvuudelle,
yli/alle-linjat (puolikas, kokonais- ja aasialainen neljännesviiva).

NB: keskiarvo mu, koko k -> varianssi mu + mu^2 / k. Suuri k ~ Poisson.
"""
from __future__ import annotations

import numpy as np
from scipy.stats import nbinom, norm, poisson

KMAX = 60  # laskentaylärajana riittää kulmille, laukauksille ja SOT:lle


def nb_pmf_matrix(mu: np.ndarray, k, kmax: int = KMAX) -> np.ndarray:
    """(n, kmax+1) pmf; k voi olla skalaari tai vektori. k >= 1e6 -> Poisson."""
    mu = np.asarray(mu, float)
    k = np.broadcast_to(np.asarray(k, float), mu.shape)
    x = np.arange(kmax + 1)
    out = np.empty((len(mu), kmax + 1))
    pois = k >= 1e6
    if pois.any():
        out[pois] = poisson.pmf(x[None, :], mu[pois, None])
    if (~pois).any():
        kk, mm = k[~pois], mu[~pois]
        out[~pois] = nbinom.pmf(x[None, :], kk[:, None], (kk / (kk + mm))[:, None])
    out /= out.sum(axis=1, keepdims=True)
    return out


def nb_logpmf(y: np.ndarray, mu: np.ndarray, k) -> np.ndarray:
    y = np.asarray(y, float)
    mu = np.asarray(mu, float)
    k = np.broadcast_to(np.asarray(k, float), mu.shape)
    return nbinom.logpmf(y, k, k / (k + mu))


def fit_nb_size(y: np.ndarray, mu: np.ndarray, w: np.ndarray | None = None) -> float:
    """NB:n koko suurimman uskottavuuden menetelmällä (ruudukko + tarkennus). Palauttaa 1e6, jos Poisson riittää."""
    y = np.asarray(y, float)
    mu = np.asarray(mu, float)
    w = np.ones_like(y) if w is None else np.asarray(w, float)
    grid = np.exp(np.linspace(np.log(1.0), np.log(1000.0), 60))
    ll = [np.sum(w * nb_logpmf(y, mu, k)) for k in grid]
    lp = np.sum(w * poisson.logpmf(y, mu))
    i = int(np.argmax(ll))
    if lp >= ll[i]:
        return 1e6
    lo, hi = grid[max(i - 1, 0)], grid[min(i + 1, len(grid) - 1)]
    fine = np.exp(np.linspace(np.log(lo), np.log(hi), 30))
    llf = [np.sum(w * nb_logpmf(y, mu, k)) for k in fine]
    return float(fine[int(np.argmax(llf))])


def total_moments_nb(mu_h, mu_a, k_h, k_a, rho) -> tuple[np.ndarray, np.ndarray]:
    """Kokonaismäärän NB momenttisovituksella: varianssi = Vh + Va + 2 rho sqrt(Vh Va)."""
    mu_h, mu_a = np.asarray(mu_h, float), np.asarray(mu_a, float)
    vh = mu_h + mu_h ** 2 / k_h
    va = mu_a + mu_a ** 2 / k_a
    mu = mu_h + mu_a
    var = vh + va + 2 * rho * np.sqrt(vh * va)
    over = var - mu
    k = np.where(over > 1e-6, mu ** 2 / np.maximum(over, 1e-6), 1e6)
    return mu, k


def joint_samples(mu_h, mu_a, k_h, k_a, rho: float, n: int = 20000, seed: int = 7) -> tuple[np.ndarray, np.ndarray]:
    """Gaussin kopula: (len(mu), n) koti- ja vierasnäytteet. Käytetään tasoituksiin ja yhdistelmiin."""
    rng = np.random.default_rng(seed)
    mu_h, mu_a = np.atleast_1d(np.asarray(mu_h, float)), np.atleast_1d(np.asarray(mu_a, float))
    z1 = rng.standard_normal((len(mu_h), n))
    z2 = rho * z1 + np.sqrt(1 - rho ** 2) * rng.standard_normal((len(mu_h), n))
    u1, u2 = norm.cdf(z1), norm.cdf(z2)

    def ppf(u, mu, k):
        if k >= 1e6:
            return poisson.ppf(u, mu[:, None])
        return nbinom.ppf(u, k, (k / (k + mu))[:, None])

    return ppf(u1, mu_h, k_h), ppf(u2, mu_a, k_a)


def line_probs(pmf: np.ndarray, line: float) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Puolikas- tai kokonaislinja: (P(yli), P(alle), P(push)). pmf: (n, K)."""
    x = np.arange(pmf.shape[1])
    over = pmf[:, x > line].sum(axis=1)
    under = pmf[:, x < line].sum(axis=1)
    push = pmf[:, x == line].sum(axis=1) if float(line).is_integer() else np.zeros(len(pmf))
    return over, under, push


def ev_ou(pmf: np.ndarray, line: float, odds: np.ndarray, side: str) -> tuple[np.ndarray, np.ndarray]:
    """Odotettu tuotto panosyksikköä kohti ja 'osumatodennäköisyys' (palautus pois laskettuna).

    Aasialainen neljännesviiva (esim. 9.75) jaetaan kahteen puolikkaaseen (9.5 ja 10).
    """
    frac = round(line * 4) % 4
    odds = np.asarray(odds, float)
    if frac in (1, 3):
        lo, hi = line - 0.25, line + 0.25
        e1, p1 = ev_ou(pmf, lo, odds, side)
        e2, p2 = ev_ou(pmf, hi, odds, side)
        return (e1 + e2) / 2, (p1 + p2) / 2
    over, under, push = line_probs(pmf, line)
    win = over if side == "over" else under
    lose = under if side == "over" else over
    ev = win * (odds - 1) - lose
    p_eff = win / np.maximum(win + lose, 1e-12)   # osuma, kun palautukset jätetään pois
    return ev, p_eff
