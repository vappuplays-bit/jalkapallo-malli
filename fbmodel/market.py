"""Kerroinmatematiikka ja arvovetosäännöt: marginaalin poisto, EV, Kelly, alin pelattava kerroin, arvio 1–10.

Samat periaatteet kuin NHL-mallissa (käyttäjän päätökset 29.11.2026):
- arvovedon osumatodennäköisyys (mallin ja kirjan yhdistelmä) yli 50 % ja kerroin enintään 2,50
- jokaiselle vedolle arvio 1–10; 7–10 = arvoveto (lyödään), 1–6 = ei vetoa
- jos malli ja kirja eroavat liikaa, veto menee tarkista-listalle (ero johtuu todennäköisesti tiedosta,
  jota malli ei näe: kokoonpano, loukkaantuminen, motivaatio)
"""
from __future__ import annotations

import numpy as np
import pandas as pd

MAX_ODDS = 2.50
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


# Yksipuolisten (vain yli) linjojen tikapuusovituksen NB-koko markkinoittain
LADDER_K = {"corners_total": 30.0, "corners_team": 13.0, "sot_total": 40.0, "sot_team": 40.0,
            "shots_total": 25.0, "shots_team": 25.0, "player_sot": 6.0, "player_shots": 6.0}


MAX_LADDER_MARGIN = 0.12   # yksipuolisen tikapuun marginaali rajataan välille 0–12 %


def _surv(lines: np.ndarray, mu: float, k: float) -> np.ndarray:
    from scipy.stats import nbinom
    return nbinom.sf(np.floor(lines), k, k / (k + mu))


def fit_ladder(lines, odds, k: float) -> tuple[float, float]:
    """Yksipuolinen tikapuu (vain yli-kertoimet usealla linjalla) -> kirjan odotusarvo mu ja marginaali m.

    Malli: 1/kerroin = (1 + m) * P(X > linja), X ~ NB(mu, k). Kiinteällä mu:lla paras log(1+m) on residuaalien
    keskiarvo, joten haku on yksiulotteinen."""
    lines = np.asarray(lines, float)
    y = np.log(1.0 / np.asarray(odds, float))
    best = (np.inf, np.nan, np.nan)
    grid = np.exp(np.linspace(np.log(0.05), np.log(80.0), 400))
    for mu in grid:
        sv = _surv(lines, mu, k)
        if np.any(sv <= 1e-9):
            continue
        r = y - np.log(sv)
        lm = float(np.clip(r.mean(), 0.0, np.log(1.0 + MAX_LADDER_MARGIN)))
        err = float(np.sum((r - lm) ** 2))
        if err < best[0]:
            best = (err, mu, np.exp(lm) - 1)
    return float(best[1]), float(best[2])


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
        for f, g in x.groupby("fam"):
            g = g.drop_duplicates("line")
            if g["line"].nunique() < 2:
                continue
            mkt = str(g["market"].iloc[0])
            mu, m = fit_ladder(g["line"].values, g["odds"].values, LADDER_K.get(mkt, 20.0))
            if not np.isfinite(mu):
                continue
            idx = x.index[x["fam"] == f]
            out.loc[idx] = _surv(df.loc[idx, "line"].values.astype(float), mu, LADDER_K.get(mkt, 20.0))
            book_mu.loc[idx] = mu
            margins.setdefault(mkt.split("_")[0] if mkt.startswith("player_") else mkt, []).append(m)
        rest = one & out.isna()
        for i in df.index[rest]:
            mkt = str(df.at[i, "market"])
            pool = margins.get("player" if mkt.startswith("player_") else mkt) or sum(margins.values(), [])
            m = float(np.median(pool)) if pool else ONE_SIDED_MARGIN - 1
            out.at[i] = min(inv.at[i] / (1 + m), 0.99)
    out = out.fillna(inv / ONE_SIDED_MARGIN)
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
    d["min_odds"] = np.ceil((1 + thr) / d["p_final"] * 100 - 1e-9) / 100
    d["gap"] = d["p_model"] - d["p_book"]
    cap = d["market"].map(MAX_GAP).fillna(MAX_GAP_DEFAULT)
    if "lineup_ok" not in d.columns:
        d["lineup_ok"] = False
    player = d["market"].astype(str).str.startswith("player_")
    # Pelaajavetoja ei lyödä ennen kuin kokoonpano on vahvistettu (minuutit ovat suurin epävarmuus)
    # epäuskottavat rivit (luokitteluvirhe, jakauman häntä) eivät koskaan ole arvovetoja
    sane = d["p_model"].between(0.03, 0.97) & (d["ev"] <= MAX_SANE_EV)
    d["value"] = ((d["ev"] >= thr) & (d["odds"] <= MAX_ODDS) & (d["p_final"] > MIN_P) & (d["gap"].abs() <= cap)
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
