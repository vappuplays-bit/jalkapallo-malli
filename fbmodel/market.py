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
    "corners_total": 0.05, "corners_team": 0.05, "corners_hcp": 0.06, "corners_1x2": 0.06,
    "sot_total": 0.05, "sot_team": 0.05, "shots_total": 0.05, "shots_team": 0.05,
    "player_sot": 0.07, "player_shots": 0.07,
}
EV_DEFAULT = 0.06
# Mallin paino lopullisessa todennäköisyydessä (loput kirjan marginaalittomasta hinnasta)
MODEL_WEIGHT = {
    "corners_total": 0.5, "corners_team": 0.6, "corners_hcp": 0.5, "corners_1x2": 0.5,
    "sot_total": 0.6, "sot_team": 0.6, "shots_total": 0.6, "shots_team": 0.6,
    "player_sot": 0.6, "player_shots": 0.6,
}
# Suurin sallittu ero mallin ja kirjan välillä (todennäköisyysyksikköinä)
MAX_GAP = {
    "corners_total": 0.08, "corners_team": 0.10, "corners_hcp": 0.08, "corners_1x2": 0.08,
    "sot_total": 0.10, "sot_team": 0.10, "shots_total": 0.10, "shots_team": 0.10,
    "player_sot": 0.12, "player_shots": 0.12,
}
MAX_GAP_DEFAULT = 0.10
ONE_SIDED_MARGIN = 1.08   # jos vastapuolta ei tarjota, oletetaan 8 %:n marginaali


def ev(p, odds):
    return np.asarray(p) * np.asarray(odds) - 1.0


def kelly(p: float, odds: float, fraction: float = 0.25, cap: float = 0.03) -> float:
    """Osuus kassasta: neljännes-Kelly, katto 3 % (aiempi simulaatio: kiinteä 10 % vei kassan nollaan 31 %:ssa)."""
    b = odds - 1.0
    if b <= 0:
        return 0.0
    f = (p * odds - 1.0) / b
    return float(np.clip(f * fraction, 0.0, cap))


def offer_key(df: pd.DataFrame) -> pd.Series:
    """Saman hinnoittelun ryhmä: tarjous (bet_offer_id); pelaajamarkkinoissa lisäksi pelaaja ja linja.

    Tasoituksessa kotijoukkueen linja on -1.5 ja vierasjoukkueen +1.5 samassa tarjouksessa, joten linjaa tai
    osallistujaa ei saa käyttää ryhmittelyyn muissa kuin pelaajamarkkinoissa."""
    player = df["market"].astype(str).str.startswith("player_") if "market" in df.columns else False
    extra = df["participant"].astype(str) + "|" + df["line"].astype(str)
    return df["bet_offer_id"].astype(str) + np.where(player, "|" + extra, "")


def book_probs(df: pd.DataFrame) -> pd.Series:
    """Kirjan marginaaliton todennäköisyys saman tarjouksen sisällä (yksipuolisessa oletusmarginaali)."""
    key = offer_key(df)
    inv = 1.0 / df["odds"]
    s = inv.groupby(key).transform("sum")
    n = inv.groupby(key).transform("size")
    return pd.Series(np.where(n >= 2, inv / s, inv / ONE_SIDED_MARGIN), index=df.index)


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
    d["min_odds"] = (1 + thr) / d["p_final"]
    d["gap"] = d["p_model"] - d["p_book"]
    cap = d["market"].map(MAX_GAP).fillna(MAX_GAP_DEFAULT)
    if "lineup_ok" not in d.columns:
        d["lineup_ok"] = False
    player = d["market"].astype(str).str.startswith("player_")
    # Pelaajavetoja ei lyödä ennen kuin kokoonpano on vahvistettu (minuutit ovat suurin epävarmuus)
    d["value"] = ((d["ev"] >= thr) & (d["odds"] <= MAX_ODDS) & (d["p_final"] > MIN_P) & (d["gap"].abs() <= cap)
                  & (~player | d["lineup_ok"]))
    d["check"] = (d["gap"].abs() > cap) & (d["ev_model"] > 0) & (d["odds"] <= MAX_ODDS)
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
