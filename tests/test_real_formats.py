"""Oikeat vastaukset (luotain 29.11.2026, karsittu): Kambin Valioliigan ottelu ja ESPN:n ottelusivu."""
from __future__ import annotations

import json
from pathlib import Path

import pandas as pd

from fbmodel import espn, kambi, market

FIX = Path(__file__).parent / "fixtures"


def test_kambi_real_event_markets():
    js = json.loads((FIX / "kambi_epl_real.json").read_text())
    ev = js["events"][0]
    e = {"event_id": ev["id"], "home_name": ev["homeName"], "away_name": ev["awayName"], "start": ev["start"]}
    rows, unknown = kambi.parse_offers(js, e, "E0")
    o = pd.DataFrame(rows)
    got = set(o["market"])
    assert {"x12", "ou_goals", "corners_total", "corners_team", "corners_hcp3", "corners_1x2", "sot_total", "sot_team",
            "shots_total", "shots_team", "player_sot", "player_shots"} <= got
    # joukkuekulmat jakautuvat kotiin ja vieraaseen
    assert set(o.loc[o["market"] == "corners_team", "side"]) == {"home", "away"}
    # vain koko ottelun markkinat
    assert not o["criterion"].str.contains("Half").any()
    # kulmien kaksisuuntainen devig ja SOT-tikapuun sovitus
    pb, mu = market.book_probs(o[o["market"].isin(["corners_total", "sot_total"])], return_mu=True)
    ct = o[o["market"] == "corners_total"].assign(pb=pb)
    s = ct.groupby("line")["pb"].sum()
    assert ((s - 1).abs() < 1e-9).all()
    assert mu[o["market"] == "sot_total"].notna().all()


def test_espn_real_summary():
    js = json.loads((FIX / "espn_summary_real.json").read_text())
    pl, tm = espn.parse_summary(js, "401878752", "eng.1")
    assert len(pl) == 40 and pl["starter"].sum() == 22
    st = pl[pl["starter"]]
    assert st["minutes"].between(1, 90).all()
    subs_played = pl[(~pl["starter"]) & (pl["minutes"] > 0)]
    assert len(subs_played) >= 5 and subs_played["position"].isna().all()
    t = tm.set_index("side")
    assert t.loc["home", "shots"] == pl.loc[pl["side"] == "home", "shots"].sum()
    assert {"corners", "sot", "shots"} <= set(tm.columns)
