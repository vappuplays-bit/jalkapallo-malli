"""Joukkuetilastojen malli (kulmat, laukaukset maalia kohti, laukaukset): painotettu ridge-Poisson-regressio.

Kummallekin joukkueelle ottelussa:
    log mu = c[sarja, puoli] + b1[puoli] log(lambda_oma) + b2[puoli] log(lambda_vast) + hyökkäys[oma] + puolustus[vast]

- lambda = markkinan hinnoittelema maaliodotus (marketstrength.py). Se kantaa suurimman osan signaalista.
- hyökkäys/puolustus = joukkueen tyyli (esim. paljon laitapelin kulmia) markkinan voimasuhteen päälle,
  ridge-kutistettu kohti nollaa. Tunniste on maa + joukkue, joten nousijat ja putoajat kantavat tyylinsä.
- Aikapainot: puoliintumisaika (pv). Sarjatason korjaus lyhyemmällä puoliintumisajalla seuraa tason muutoksia
  (esim. Valioliigan kulmataso on laskenut 10,8:sta alle 10:een).
- Jakauma: NB (koko k puolittain), koti/vieras-riippuvuus Gaussin kopulalla (rho).
"""
from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np
import pandas as pd
import scipy.sparse as sp
from scipy.optimize import minimize

from . import dist
from .config import STATS


@dataclass
class StatModel:
    stat: str
    half_life: float = 365.0
    ridge: float = 200.0
    league_hl: float = 150.0       # sarjatason korjauksen puoliintumisaika
    league_prior: float = 30.0     # sarjatason korjauksen kutistus (otteluina)
    use_market: bool = True
    use_teams: bool = True
    k_home: float = 15.0
    k_away: float = 12.0
    rho: float = -0.2
    # sovituksen tulokset
    leagues_: list = field(default_factory=list)
    teams_: list = field(default_factory=list)
    theta_: np.ndarray | None = None
    lg_corr_: dict = field(default_factory=dict)
    asof_: pd.Timestamp | None = None

    @property
    def cols(self):
        return STATS[self.stat]

    # ---- rakenne ----
    def _design(self, df: pd.DataFrame, fit: bool):
        n = len(df)
        if fit:
            self.leagues_ = sorted(df["league"].unique())
            teams = pd.unique(pd.concat([df["home_key"], df["away_key"]]))
            self.teams_ = sorted(teams)
        L, T = len(self.leagues_), len(self.teams_)
        lidx = {l: i for i, l in enumerate(self.leagues_)}
        tidx = {t: i for i, t in enumerate(self.teams_)}
        li = df["league"].map(lidx).to_numpy()
        hi = df["home_key"].map(tidx).to_numpy()
        ai = df["away_key"].map(tidx).to_numpy()
        known_l = ~pd.isna(li)
        li = np.where(known_l, li, 0).astype(int)
        lh = np.log(np.clip(df["lam_h"].to_numpy(float), 0.05, 6))
        la = np.log(np.clip(df["lam_a"].to_numpy(float), 0.05, 6))
        # parametrit: [c (L x 2) | b (4) | hyökkäys (T) | puolustus (T)]
        P = 2 * L + 4 + 2 * T
        rows, cols, vals = [], [], []

        def add(r, c, v):
            rows.append(r)
            cols.append(c)
            vals.append(v)

        r_h = np.arange(n)
        r_a = np.arange(n) + n
        add(r_h, 2 * li, np.ones(n))
        add(r_a, 2 * li + 1, np.ones(n))
        if self.use_market:
            add(r_h, np.full(n, 2 * L + 0), lh)
            add(r_h, np.full(n, 2 * L + 1), la)
            add(r_a, np.full(n, 2 * L + 2), la)
            add(r_a, np.full(n, 2 * L + 3), lh)
        if self.use_teams:
            base = 2 * L + 4
            for r, own, opp in ((r_h, hi, ai), (r_a, ai, hi)):
                ok = ~pd.isna(own)
                add(r[ok], base + own[ok].astype(int), np.ones(ok.sum()))
                ok = ~pd.isna(opp)
                add(r[ok], base + T + opp[ok].astype(int), np.ones(ok.sum()))
        X = sp.csr_matrix((np.concatenate(vals), (np.concatenate(rows), np.concatenate(cols))), shape=(2 * n, P))
        return X, P, L, T

    # ---- sovitus ----
    def fit(self, df: pd.DataFrame, asof: pd.Timestamp | None = None, theta0: np.ndarray | None = None):
        hc, ac = self.cols
        d = df[df[hc].notna() & df[ac].notna() & df["lam_h"].notna()].copy()
        asof = pd.Timestamp(asof) if asof is not None else d["date"].max() + pd.Timedelta(days=1)
        d = d[d["date"] < asof]
        self.asof_ = asof
        age = (asof - d["date"]).dt.days.to_numpy(float)
        w1 = 0.5 ** (age / self.half_life)
        keep = w1 > 1e-3
        d, w1 = d[keep], w1[keep]
        X, P, L, T = self._design(d, fit=True)
        y = np.concatenate([d[hc].to_numpy(float), d[ac].to_numpy(float)])
        w = np.concatenate([w1, w1])
        pen = np.full(P, 1e-4 * w.sum() / max(P, 1))
        if self.use_teams:
            pen[2 * L + 4:] = self.ridge
        theta = np.zeros(P) if theta0 is None or len(theta0) != P else theta0.copy()
        if theta0 is None or len(theta0) != P:
            m = np.log(max(y.mean(), 0.1))
            theta[: 2 * L] = m
            if self.use_market:
                theta[2 * L: 2 * L + 4] = [0.5, -0.3, 0.5, -0.3]

        def f(th):
            eta = X @ th
            mu = np.exp(np.clip(eta, -10, 6))
            nll = np.sum(w * (mu - y * eta)) + 0.5 * np.sum(pen * th ** 2)
            g = X.T @ (w * (mu - y)) + pen * th
            return nll, g

        res = minimize(f, theta, jac=True, method="L-BFGS-B", options={"maxiter": 500, "gtol": 1e-6})
        self.theta_ = res.x
        # sarjatason korjaus: lyhyen aikavälin havaittu / ennustettu, kutistettuna
        mu = np.exp(X @ self.theta_)
        w2 = 0.5 ** (np.concatenate([age[keep], age[keep]]) / self.league_hl)
        lg = np.concatenate([d["league"].to_numpy(), d["league"].to_numpy()])
        side = np.concatenate([np.zeros(len(d), int), np.ones(len(d), int)])
        self.lg_corr_ = {}
        frame = pd.DataFrame({"lg": lg, "side": side, "wy": w2 * y, "wm": w2 * mu, "w": w2})
        for (l, s), g in frame.groupby(["lg", "side"]):
            mean_mu = g["wm"].sum() / max(g["w"].sum(), 1e-9)
            k = self.league_prior * mean_mu
            self.lg_corr_[(l, s)] = (g["wy"].sum() + k) / (g["wm"].sum() + k)
        return self

    # ---- ennuste ----
    def predict_mu(self, df: pd.DataFrame) -> tuple[np.ndarray, np.ndarray]:
        X, P, L, T = self._design(df, fit=False)
        known = df["league"].isin(self.leagues_).to_numpy()
        eta = X @ self.theta_
        n = len(df)
        mu_h, mu_a = np.exp(eta[:n]), np.exp(eta[n:])
        ch = np.array([self.lg_corr_.get((l, 0), 1.0) for l in df["league"]])
        ca = np.array([self.lg_corr_.get((l, 1), 1.0) for l in df["league"]])
        mu_h, mu_a = mu_h * ch, mu_a * ca
        mu_h[~known] = np.nan
        mu_a[~known] = np.nan
        return mu_h, mu_a

    def team_table(self) -> pd.DataFrame:
        L, T = len(self.leagues_), len(self.teams_)
        base = 2 * L + 4
        return pd.DataFrame({"team": self.teams_, "att": np.exp(self.theta_[base:base + T]),
                             "dfn": np.exp(self.theta_[base + T:base + 2 * T])})

    def betas(self) -> dict:
        L = len(self.leagues_)
        b = self.theta_[2 * L: 2 * L + 4]
        return {"home_own": b[0], "home_opp": b[1], "away_own": b[2], "away_opp": b[3]}

    # ---- jakaumat ----
    def pmfs(self, mu_h, mu_a):
        ph = dist.nb_pmf_matrix(mu_h, self.k_home)
        pa = dist.nb_pmf_matrix(mu_a, self.k_away)
        mt, kt = dist.total_moments_nb(mu_h, mu_a, self.k_home, self.k_away, self.rho)
        pt = dist.nb_pmf_matrix(mt, kt, kmax=2 * dist.KMAX)
        return ph, pa, pt
