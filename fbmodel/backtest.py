"""Walk-forward-testi joukkuetilastomalleille: jokainen ottelu ennustetaan vain sitä edeltävällä datalla.

Mittarit (raportointijaksolla, jakaumaparametrit k ja rho estimoitu viritysjakson ennusteista):
- logscore: NB-jakauman keskimääräinen log-uskottavuus (koti, vieras, yhteensä); suurempi on parempi
- brier: yli-todennäköisyyden Brier tavallisimmilla linjoilla; pienempi on parempi
- vertailukohdat: sarjan keskitaso, pelkkä markkina, 10 viime ottelun keskiarvo
"""
from __future__ import annotations

import numpy as np
import pandas as pd

from . import dist
from .config import STATS
from .teamstats import StatModel

LINES = {
    "corners": {"total": [8.5, 9.5, 10.5, 11.5], "team": [3.5, 4.5, 5.5, 6.5]},
    "sot": {"total": [7.5, 8.5, 9.5], "team": [2.5, 3.5, 4.5, 5.5]},
    "shots": {"total": [22.5, 24.5, 26.5], "team": [9.5, 11.5, 13.5]},
}


def walk_forward(m: pd.DataFrame, stat: str, params: dict, start: str, end: str | None = None,
                 step_days: int = 7) -> pd.DataFrame:
    hc, ac = STATS[stat]
    d = m[m["lam_h"].notna()].sort_values("date")
    t = pd.Timestamp(start)
    end = pd.Timestamp(end) if end else d["date"].max() + pd.Timedelta(days=1)
    out = []
    theta = None
    model = StatModel(stat, **params)
    while t < end:
        nxt = t + pd.Timedelta(days=step_days)
        test = d[(d["date"] >= t) & (d["date"] < nxt) & d[hc].notna() & d[ac].notna()]
        if len(test):
            model.fit(d, asof=t, theta0=theta)
            theta = model.theta_ if len(model.theta_) == (len(theta) if theta is not None else -1) else model.theta_
            mh, ma = model.predict_mu(test)
            out.append(pd.DataFrame({"match_id": test["match_id"].values, "mu_h": mh, "mu_a": ma}))
        t = nxt
    return pd.concat(out, ignore_index=True) if out else pd.DataFrame(columns=["match_id", "mu_h", "mu_a"])


def naive_last10(m: pd.DataFrame, stat: str, n: int = 10) -> pd.DataFrame:
    """Vedonlyöjien yleinen tapa: joukkueen omat ja vastustajan sallimat viime n ottelussa (kaikki kentät)."""
    hc, ac = STATS[stat]
    d = m[m[hc].notna() & m[ac].notna()].sort_values("date")
    long = pd.concat([
        pd.DataFrame({"match_id": d["match_id"], "date": d["date"], "team": d["home_key"], "for": d[hc], "ag": d[ac]}),
        pd.DataFrame({"match_id": d["match_id"], "date": d["date"], "team": d["away_key"], "for": d[ac], "ag": d[hc]}),
    ]).sort_values(["team", "date"])
    g = long.groupby("team")
    long["for_n"] = g["for"].transform(lambda x: x.shift(1).rolling(n, min_periods=3).mean())
    long["ag_n"] = g["ag"].transform(lambda x: x.shift(1).rolling(n, min_periods=3).mean())
    h = long.set_index(["match_id", "team"])
    fh = h.loc[list(zip(d["match_id"], d["home_key"]))]
    fa = h.loc[list(zip(d["match_id"], d["away_key"]))]
    return pd.DataFrame({"match_id": d["match_id"].values,
                         "mu_h": (fh["for_n"].values + fa["ag_n"].values) / 2,
                         "mu_a": (fa["for_n"].values + fh["ag_n"].values) / 2})


def fit_dispersion(pred: pd.DataFrame, m: pd.DataFrame, stat: str) -> dict:
    hc, ac = STATS[stat]
    x = pred.merge(m[["match_id", hc, ac]], on="match_id").dropna()
    kh = dist.fit_nb_size(x[hc].values, x["mu_h"].values)
    ka = dist.fit_nb_size(x[ac].values, x["mu_a"].values)
    vh = x["mu_h"] + x["mu_h"] ** 2 / kh
    va = x["mu_a"] + x["mu_a"] ** 2 / ka
    r = np.corrcoef((x[hc] - x["mu_h"]) / np.sqrt(vh), (x[ac] - x["mu_a"]) / np.sqrt(va))[0, 1]
    return {"k_home": round(float(kh), 2), "k_away": round(float(ka), 2), "rho": round(float(r) * 1.05, 3)}


def evaluate(pred: pd.DataFrame, m: pd.DataFrame, stat: str, disp: dict) -> dict:
    hc, ac = STATS[stat]
    x = pred.merge(m[["match_id", "league", "date", hc, ac]], on="match_id").dropna()
    if x.empty:
        return {}
    kh, ka, rho = disp["k_home"], disp["k_away"], disp["rho"]
    yh, ya = x[hc].values, x[ac].values
    out = {"n": len(x),
           "ls_home": float(np.mean(dist.nb_logpmf(yh, x["mu_h"].values, kh))),
           "ls_away": float(np.mean(dist.nb_logpmf(ya, x["mu_a"].values, ka)))}
    mt, kt = dist.total_moments_nb(x["mu_h"].values, x["mu_a"].values, kh, ka, rho)
    out["ls_total"] = float(np.mean(dist.nb_logpmf(yh + ya, mt, kt)))
    pt = dist.nb_pmf_matrix(mt, kt, kmax=2 * dist.KMAX)
    ph = dist.nb_pmf_matrix(x["mu_h"].values, kh)
    pa = dist.nb_pmf_matrix(x["mu_a"].values, ka)
    for L in LINES[stat]["total"]:
        o, _, _ = dist.line_probs(pt, L)
        out[f"brier_t{L}"] = float(np.mean((o - (yh + ya > L)) ** 2))
    for L in LINES[stat]["team"]:
        o1, _, _ = dist.line_probs(ph, L)
        o2, _, _ = dist.line_probs(pa, L)
        out[f"brier_h{L}"] = float(np.mean((o1 - (yh > L)) ** 2))
        out[f"brier_a{L}"] = float(np.mean((o2 - (ya > L)) ** 2))
    out["corr_h"] = float(np.corrcoef(x["mu_h"], yh)[0, 1])
    out["corr_a"] = float(np.corrcoef(x["mu_a"], ya)[0, 1])
    out["corr_t"] = float(np.corrcoef(x["mu_h"] + x["mu_a"], yh + ya)[0, 1])
    out["bias_t"] = float(np.mean(x["mu_h"] + x["mu_a"] - yh - ya))
    return out


def calibration_table(pred: pd.DataFrame, m: pd.DataFrame, stat: str, disp: dict, line: float,
                      which: str = "total", bins: int = 8) -> pd.DataFrame:
    hc, ac = STATS[stat]
    x = pred.merge(m[["match_id", hc, ac]], on="match_id").dropna()
    if which == "total":
        mt, kt = dist.total_moments_nb(x["mu_h"].values, x["mu_a"].values, disp["k_home"], disp["k_away"], disp["rho"])
        p, _, _ = dist.line_probs(dist.nb_pmf_matrix(mt, kt, kmax=2 * dist.KMAX), line)
        y = (x[hc] + x[ac] > line).values
    else:
        col, mu, k = (hc, "mu_h", disp["k_home"]) if which == "home" else (ac, "mu_a", disp["k_away"])
        p, _, _ = dist.line_probs(dist.nb_pmf_matrix(x[mu].values, k), line)
        y = (x[col] > line).values
    q = pd.qcut(p, bins, duplicates="drop")
    t = pd.DataFrame({"p": p, "y": y}).groupby(q, observed=True).agg(n=("y", "size"), p_malli=("p", "mean"),
                                                                       toteuma=("y", "mean"))
    return t.round(3)
