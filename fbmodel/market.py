"""Kerroinmatematiikka ja arvovetosäännöt: marginaalin poisto, EV, Kelly, alin pelattava kerroin, arvio 1–10.

Samat periaatteet kuin NHL-mallissa (käyttäjän päätökset 29.11.2026):
- arvovedon osumatodennäköisyys (mallin ja kirjan yhdistelmä) yli 50 % ja kerroin enintään 2,50
- jokaiselle vedolle arvio 1–10; 7–10 = arvoveto (lyödään), 1–6 = ei vetoa
- jos malli ja kirja eroavat liikaa, veto menee tarkista-listalle (ero johtuu todennäköisesti tiedosta,
  jota malli ei näe: kokoonpano, loukkaantuminen, motivaatio)
"""
from __future__ import annotations

import json
from functools import lru_cache

import numpy as np
import pandas as pd
from scipy.stats import nbinom, poisson

from . import dist
from .config import ROOT

MAX_ODDS = 2.50
MIN_ODDS = 1.50   # käyttäjän rajaus 6.12. (sama kuin CS2:ssa)
MIN_P = 0.50
RATING_BET_MIN = 7

# EV-kynnys markkinoittain (alin pelattava kerroin = (1 + kynnys) / p)
EV_THRESHOLD = {
    "corners_total": 0.05, "corners_team": 0.05, "corners_hcp": 0.06, "corners_hcp3": 0.06, "corners_1x2": 0.06,
    "sot_total": 0.05, "sot_team": 0.05, "shots_total": 0.05, "shots_team": 0.05,
    "player_sot": 0.07, "player_shots": 0.07,
}
EV_DEFAULT = 0.06
# Mallin paino lopullisessa todennäköisyydessä (loput kirjan marginaalittomasta hinnasta)
MODEL_WEIGHT = {
    "corners_total": 0.5, "corners_team": 0.6, "corners_hcp": 0.5, "corners_hcp3": 0.5, "corners_1x2": 0.5,
    "sot_total": 0.6, "sot_team": 0.6, "shots_total": 0.6, "shots_team": 0.6,
    "player_sot": 0.6, "player_shots": 0.6,
}
# Suurin sallittu ero mallin ja kirjan välillä (todennäköisyysyksikköinä)
MAX_GAP = {
    "corners_total": 0.08, "corners_team": 0.10, "corners_hcp": 0.08, "corners_hcp3": 0.08, "corners_1x2": 0.08,
    "sot_total": 0.10, "sot_team": 0.10, "shots_total": 0.10, "shots_team": 0.10,
    "player_sot": 0.12, "player_shots": 0.12,
}
MAX_GAP_DEFAULT = 0.10
ONE_SIDED_MARGIN = 1.08   # jos vastapuolta ei tarjota, oletetaan 8 %:n marginaali
MAX_SANE_EV = 0.35        # yli 35 %:n EV on lähes aina luokittelu- tai datavirhe -> tarkista-listalle


def ev(p, odds):
    return np.asarray(p) * np.asarray(odds) - 1.0


def kelly(p: float, odds: float, fraction: float = 0.25, cap: float = 0.03) -> float:
    """Osuus kassasta: neljännes-Kelly, katto 3 % (aiempi simulaatio: kiinteä 10 % vei kassan nollaan 31 %:ssa)."""
    b = odds - 1.0
    if b <= 0:
        return 0.0
    f = (p * odds - 1.0) / b
    return float(np.clip(f * fraction, 0.0, cap))


def _txt(s: pd.Series) -> pd.Series:
    """Merkkijonoksi niin, että puuttuva arvo on tyhjä (pandas 3 säilyttää NaN:n astype(str):ssä)."""
    return s.astype(object).where(s.notna(), "").astype(str)


def offer_key(df: pd.DataFrame) -> pd.Series:
    """Saman hinnoittelun ryhmä: tarjous (bet_offer_id); pelaajamarkkinoissa lisäksi pelaaja ja linja.

    Tasoituksessa kotijoukkueen linja on -1.5 ja vierasjoukkueen +1.5 samassa tarjouksessa, joten linjaa tai
    osallistujaa ei saa käyttää ryhmittelyyn muissa kuin pelaajamarkkinoissa."""
    player = df["market"].astype(str).str.startswith("player_") if "market" in df.columns else False
    extra = _txt(df["participant"]) + "|" + _txt(df["line"])
    return _txt(df["bet_offer_id"]) + np.where(player, "|" + extra, "")


MAX_LADDER_MARGIN = 0.12   # yksipuolisen tikapuun marginaali rajataan välille 0–12 %


@lru_cache(maxsize=1)
def _calibration() -> dict:
    """Mallin kalibrointi (NB-koko k ja koti/vieras-korrelaatio). Sama lähde kuin ennusteissa."""
    p = ROOT / "config" / "calibration.json"
    if not p.exists():
        return {}
    return json.loads(p.read_text(encoding="utf-8"))


def _stat_of(market_name: str) -> str | None:
    for s in ("corners", "sot", "shots"):
        if market_name.startswith(s + "_"):
            return s
    return None


def ladder_k(market_name: str, side: str | None = None, mu: float | None = None) -> float:
    """Yksipuolisen tikapuun NB-koko samasta jakaumasta kuin mallin ennuste.

    Ennen tämä oli markkinoittain kiinteä (esim. pelaajille 6, vaikka mallin k on 8,06), jolloin tikapuun
    hajonta ja mallin hajonta erosivat ja ``p_model - p_book`` -ero syntyi osittain väärästä hajonnasta.
    Nyt:
    - pelaajat: calibration.players.k_nb_sot / k_nb_shots
    - joukkueen linjat: calibration.<stat>.k_home / k_away
    - yhteensä-linjat: NB-kokonaisjakauman k hetkellä mu (dist.total_moments_nb), olettaen tasainen jako
    """
    c = _calibration()
    if market_name.startswith("player_"):
        p = c.get("players", {})
        key = "k_nb_sot" if market_name == "player_sot" else "k_nb_shots"
        return float(p.get(key, 8.0))
    stat = _stat_of(market_name)
    if stat is None:
        return 20.0
    s = c.get(stat, {})
    kh = float(s.get("k_home", 15.0))
    ka = float(s.get("k_away", 12.0))
    rho = float(s.get("rho", -0.2))
    if market_name.endswith("_team"):
        return kh if side == "home" else ka
    if mu is None or not np.isfinite(mu) or mu <= 0:
        return 4.0 * kh * ka / max(kh + ka, 1e-9)
    _, kt = dist.total_moments_nb(np.array([mu / 2.0]), np.array([mu / 2.0]), kh, ka, rho)
    return float(max(kt[0], 1.0))


def _surv(lines: np.ndarray, mu: float, k: float) -> np.ndarray:
    if k >= 1e6:
        return poisson.sf(np.floor(lines), mu)
    return nbinom.sf(np.floor(lines), k, k / (k + mu))


def _surv_grid(lines: np.ndarray, mus: np.ndarray, k: float) -> np.ndarray:
    """(linjat x mu-verkko) -matriisi P(X > linja)."""
    x = np.floor(np.asarray(lines, float))[:, None]
    mus = np.asarray(mus, float)[None, :]
    if k >= 1e6:
        return poisson.sf(x, mus)
    return nbinom.sf(x, k, k / (k + mus))


LADDER_K_GRID = np.exp(np.linspace(np.log(2.0), np.log(200.0), 32))


def fit_ladder(lines, odds, k: float | None = None, market_name: str = "",
               side: str | None = None, fit_k: bool = False) -> tuple[float, float, float]:
    """Yksipuolinen tikapuu (vain yli-kertoimet usealla linjalla) -> (mu, marginaali m, NB-koko k).

    Malli: 1/kerroin = (1 + m) * P(X > linja), X ~ NB(mu, k). Kiinteällä mu:lla paras log(1+m) on residuaalien
    keskiarvo, joten haku on yksiulotteinen.

    - k annettu: käytetään sitä (testit, 2 linjan perheet).
    - fit_k=True: k sovitetaan kirjan omista linjoista (3+ linjaa). Tämä on tärkeää: kiinteä k (esim. pelaajille 8)
      sai marginaalin näyttämään liian pieneltä ja loi keinotekoisia eroja malliin.
    - muuten: k tulee mallin kalibraatiosta (ladder_k).
    """
    lines = np.asarray(lines, float)
    y = np.log(1.0 / np.asarray(odds, float))
    grid = np.exp(np.linspace(np.log(0.05), np.log(80.0), 400))
    best = (np.inf, np.nan, np.nan, np.nan)

    if fit_k and k is None:
        for kk in LADDER_K_GRID:
            # Erittäin pieni mu tuottaa nollan; log(max(...)) pitää laskennan äärellisenä ja virhe kasvaa suureksi.
            sv = np.maximum(_surv_grid(lines, grid, float(kk)), 1e-300)
            r = y[:, None] - np.log(sv)
            lm = np.clip(r.mean(axis=0), 0.0, np.log(1.0 + MAX_LADDER_MARGIN))
            err = ((r - lm) ** 2).sum(axis=0)
            i = int(np.argmin(err))
            if err[i] < best[0]:
                best = (float(err[i]), float(grid[i]), float(np.exp(lm[i]) - 1), float(kk))
        return best[1], best[2], best[3]

    if k is not None:
        ks = np.full(len(grid), float(k))
    elif market_name:
        ks = np.array([ladder_k(market_name, side, mu) for mu in grid])
    else:
        ks = np.full(len(grid), 20.0)
    for i, mu in enumerate(grid):
        kk = float(ks[i])
        sv = _surv(lines, mu, kk)
        if np.any(sv <= 1e-9):
            continue
        r = y - np.log(sv)
        lm = float(np.clip(r.mean(), 0.0, np.log(1.0 + MAX_LADDER_MARGIN)))
        err = float(np.sum((r - lm) ** 2))
        if err < best[0]:
            best = (err, mu, np.exp(lm) - 1, kk)
    return float(best[1]), float(best[2]), float(best[3])


def book_probs(df: pd.DataFrame, return_mu: bool = False):
    """Kirjan marginaaliton todennäköisyys.

    - Kaksi- tai kolmisuuntainen tarjous: marginaali poistetaan tarjouksen sisällä.
    - Yksipuolinen tikapuu (Kambi tarjoaa SOT-, laukaus- ja pelaajalinjoista vain yli-puolen): sovitetaan
      NB-jakauma ja marginaali kaikkiin saman perheen linjoihin.
    - Yksittäinen yksipuolinen linja (esim. pelaajan SOT yli 0,5): marginaalina saman ajon tikapuiden mediaani.
    """
    key = offer_key(df)
    inv = 1.0 / df["odds"]
    s = inv.groupby(key).transform("sum")
    n = inv.groupby(key).transform("size")
    out = pd.Series(np.where(n >= 2, inv / s, np.nan), index=df.index)
    book_mu = pd.Series(np.nan, index=df.index)
    one = (n == 1) & df["selection"].isin(["over", "yes"])
    margins: dict[str, list[float]] = {}
    if one.any():
        fam = (_txt(df["event_id"]) + "|" + _txt(df["market"]) + "|" + _txt(df["side"]) + "|"
               + _txt(df["participant"]))
        x = df[one].assign(fam=fam[one])

        def prefix(mkt: str) -> str:
            return "player" if mkt.startswith("player_") else mkt

        # 1. kierros: 3+ linjan perheet. Sovitetaan sekä mu, marginaali että hajonta (k) kirjan omista linjoista.
        fits: dict[str, tuple[float, float, float]] = {}
        k_by_prefix: dict[str, list[float]] = {}
        for f, g in x.groupby("fam"):
            g = g.drop_duplicates("line")
            if g["line"].nunique() < 3:
                continue
            mkt = str(g["market"].iloc[0])
            side = g["side"].iloc[0] if "side" in g.columns else None
            mu, m, kk = fit_ladder(g["line"].values, g["odds"].values, market_name=mkt, side=side, fit_k=True)
            if not np.isfinite(mu):
                continue
            fits[f] = (mu, m, kk)
            k_by_prefix.setdefault(prefix(mkt), []).append(kk)

        k_pool = {p: float(np.median(v)) for p, v in k_by_prefix.items()}

        # 2. kierros: 2 linjan perheet. k pooled-arvosta (2 pisteestä ei voi sovittaa kolmea parametria).
        for f, g in x.groupby("fam"):
            if f in fits:
                continue
            g = g.drop_duplicates("line")
            if g["line"].nunique() != 2:
                continue
            mkt = str(g["market"].iloc[0])
            side = g["side"].iloc[0] if "side" in g.columns else None
            kk = k_pool.get(prefix(mkt), ladder_k(mkt, side))
            mu, m, _ = fit_ladder(g["line"].values, g["odds"].values, k=kk)
            if np.isfinite(mu):
                fits[f] = (mu, m, kk)

        for f, (mu, m, kk) in fits.items():
            idx = x.index[x["fam"] == f]
            out.loc[idx] = _surv(df.loc[idx, "line"].values.astype(float), mu, kk)
            book_mu.loc[idx] = mu
            margins.setdefault(prefix(str(df.at[idx[0], "market"])), []).append(m)

        # 3. Yksittäinen linja: marginaali saman markkinan tikapuiden mediaanista.
        rest = one & out.isna()
        for i in df.index[rest]:
            mkt = str(df.at[i, "market"])
            pool = margins.get(prefix(mkt)) or sum(margins.values(), [])
            m = float(np.median(pool)) if pool else ONE_SIDED_MARGIN - 1
            out.at[i] = min(inv.at[i] / (1 + m), 0.99)

    out = out.fillna(inv / ONE_SIDED_MARGIN)
    # Kirja ei voi antaa negatiivista marginaalia: p_fair ≤ 1/kerroin. Estää 2–3 linjan sovituksen ylilyönnit.
    out = np.minimum(out, inv)
    return (out, book_mu) if return_mu else out


def apply_rules(df: pd.DataFrame) -> pd.DataFrame:
    """df: market, odds, p_model, p_book (+ lineup_ok). Lisää p_final, ev, min_odds, gap, value, check, rating."""
    if df.empty:
        return df
    d = df.copy()
    w = d["market"].map(MODEL_WEIGHT).fillna(0.5)
    d["p_final"] = w * d["p_model"] + (1 - w) * d["p_book"]
    d["ev"] = d["p_final"] * d["odds"] - 1
    d["ev_model"] = d["p_model"] * d["odds"] - 1
    thr = d["market"].map(EV_THRESHOLD).fillna(EV_DEFAULT)
    # Pyöristys ylöspäin sentin tarkkuuteen: näytetty alin kerroin täyttää kynnyksen aina (1.562 → 1.57, ei 1.56).
    d["min_odds"] = np.maximum(MIN_ODDS, np.ceil((1 + thr) / d["p_final"] * 100 - 1e-9) / 100)
    d["gap"] = d["p_model"] - d["p_book"]
    cap = d["market"].map(MAX_GAP).fillna(MAX_GAP_DEFAULT)
    if "lineup_ok" not in d.columns:
        d["lineup_ok"] = False
    player = d["market"].astype(str).str.startswith("player_")
    # Pelaajavetoja ei lyödä ennen kuin kokoonpano on vahvistettu (minuutit ovat suurin epävarmuus)
    # epäuskottavat rivit (luokitteluvirhe, jakauman häntä) eivät koskaan ole arvovetoja
    sane = d["p_model"].between(0.03, 0.97) & (d["ev"] <= MAX_SANE_EV)
    d["value"] = ((d["ev"] >= thr) & (d["odds"] <= MAX_ODDS) & (d["odds"] >= MIN_ODDS) & (d["p_final"] > MIN_P) & (d["gap"].abs() <= cap)
                  & (~player | d["lineup_ok"]) & sane)
    d["check"] = (((d["gap"].abs() > cap) & (d["ev_model"] > 0)) | ~sane) & (d["odds"] <= MAX_ODDS) & (d["ev_model"] > 0)
    d["rating"] = [rating(e, m, g, bool(v), bool(lo)) for e, m, g, v, lo in
                   zip(d["ev"], d["market"], d["gap"], d["value"], d["lineup_ok"])]
    d["kelly"] = [kelly(p, o) if v else 0.0 for p, o, v in zip(d["p_final"], d["odds"], d["value"])]
    # Panos yksiköissä (1 U = 1 % kassasta), neljäsosan tarkkuudella
    d["stake_u"] = [round(100 * k * 4) / 4 for k in d["kelly"]]
    return d


def rating(ev_: float, market_name: str, gap: float, value: bool, lineup_ok: bool) -> int:
    """Arvio 1–10.

    7–10: arvoveto. 7 = juuri täyttää säännöt; +1 jokaista 2 %:n lisä-EV:tä kohti; +1 jos kokoonpanot on
          vahvistettu ja malli on lähellä kirjaa (ero alle puolet sallitusta).
    1–6:  ei vetoa; sitä korkeampi, mitä lähempänä EV on kynnystä. Alennus, jos ero kirjaan ylittää sallitun
          (x0,6) tai kokoonpanot eivät ole vahvistettuja (x0,85).
    """
    thr = EV_THRESHOLD.get(market_name, EV_DEFAULT)
    cap = MAX_GAP.get(market_name, MAX_GAP_DEFAULT)
    if value:
        extra = max(0.0, (ev_ - thr) / 0.02) + (1.0 if lineup_ok and abs(gap) <= cap / 2 else 0.0)
        return int(min(10, RATING_BET_MIN + np.floor(extra)))
    c = min(max(ev_ / thr, 0.0), 1.0) if thr > 0 else 0.0
    if abs(gap) > cap:
        c *= 0.6
    if not lineup_ok:
        c *= 0.85
    return int(max(1, min(RATING_BET_MIN - 1, 1 + round(5 * c))))
