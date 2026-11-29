"""Putken testi oikealla historiadatalla (Valioliiga 2023–) ja Kambin rakenteen mukaisella synteettisellä
ottelulla: jäsennys -> voimasuhde -> joukkuemallit -> hinnoittelu -> säännöt -> vetokortti."""
from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import pandas as pd

from fbmodel import kambi, predict, report

FIX = Path(__file__).parent / "fixtures"


def _odds():
    js = json.loads((FIX / "kambi_event_synth.json").read_text())
    start = (pd.Timestamp.now(tz="UTC") + pd.Timedelta(hours=5)).strftime("%Y-%m-%dT%H:%M:%SZ")
    ev = {"event_id": 1, "home_name": "Manchester United", "away_name": "Chelsea", "start": start}
    rows, unknown = kambi.parse_offers(js, ev, "E0")
    return pd.DataFrame(rows), unknown


def test_parse_offers():
    o, unknown = _odds()
    got = set(o["market"])
    assert {"x12", "ou_goals", "corners_total", "corners_team", "corners_hcp", "sot_total", "sot_team",
            "shots_total", "player_sot"} <= got
    assert not (o["criterion"] == "Total Corners - 1st Half").any()
    assert any(u["label"] == "Total Cards" for u in unknown)
    side = o[o["market"] == "corners_team"].groupby("criterion")["side"].first().to_dict()
    assert side == {"Total Corners by Manchester United": "home", "Total Corners by Chelsea": "away"}


def test_full_team_pipeline():
    hist = pd.read_parquet(FIX / "hist_e0.parquet")
    odds, _ = _odds()
    models = predict.fit_stat_models(hist, pd.Timestamp("2026-11-29"))
    ev = predict.events_from_odds(odds, hist)
    assert ev.loc[0, "home_key"] == "ENG|Man United" and ev.loc[0, "away_key"] == "ENG|Chelsea"
    ev = predict.attach_lambdas(ev, hist)
    assert 1.2 < ev.loc[0, "lam_h"] < 2.3 and ev.loc[0, "lam_h"] > ev.loc[0, "lam_a"]
    pred = predict.team_predictions(ev, models)
    for s in ("corners", "sot", "shots"):
        assert np.isfinite(pred.loc[0, f"{s}_mu_h"]) and pred.loc[0, f"{s}_mu_h"] > 0
    val = predict.price_team_markets(odds, pred, models)
    assert len(val) >= 14
    assert val["p_model"].between(0.01, 0.99).all()
    # yli + alle samalla linjalla = 1 (ei palautuksia puolikkailla linjoilla)
    t = val[(val["market"] == "corners_total") & (val["line"] == 9.5)].set_index("selection")["p_model"]
    assert abs(t["over"] + t["under"] - 1) < 1e-9
    # korkeampi linja -> pienempi yli-todennäköisyys
    t2 = val[(val["market"] == "corners_total") & (val["line"] == 11.5)].set_index("selection")["p_model"]
    assert t2["over"] < t["over"]
    hc = val[val["market"] == "corners_hcp"].set_index("selection")
    assert abs(hc.loc["1", "p_model"] + hc.loc["2", "p_model"] - 1) < 0.02
    # kirjan hinta devigataan tasoituksen molempien puolten yli (eri linjat ja osallistujat samassa tarjouksessa)
    assert abs(hc.loc["1", "p_book"] + hc.loc["2", "p_book"] - 1) < 1e-9
    md = report.build(val, pred, {"testi": 1})
    assert "Manchester United – Chelsea" in md
    card = report.bet_card(val.iloc[0].to_dict())
    assert "Kerroin" in card and "alin pelattava" in card
