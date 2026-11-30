"""Ohjauspaneelin tila (tila.json)."""
import json
import sys

import pandas as pd
import pytest


@pytest.fixture
def tmpdata(tmp_path, monkeypatch):
    import fbmodel.config as cfg
    import fbmodel.store as store
    import fbmodel.tila as tila
    monkeypatch.setattr(cfg, "DATA_DIR", tmp_path)
    monkeypatch.setattr(store, "DATA_DIR", tmp_path)
    monkeypatch.setattr(tila, "DATA_DIR", tmp_path)
    monkeypatch.delenv("GITHUB_TOKEN", raising=False)
    return tmp_path


def test_tila_json_written(tmpdata):
    from fbmodel import tila
    start = (pd.Timestamp.now(tz="UTC") + pd.Timedelta(hours=1)).strftime("%Y-%m-%dT%H:%M:%SZ")
    row = {"event_id": 1, "league": "I1", "home_name": "Sassuolo", "away_name": "Napoli", "start": start,
           "market": "player_shots", "side": "away", "selection": "over", "line": 0.5, "participant": "Amir Rrahmani",
           "odds": 1.90, "min_odds": 1.90, "stake_u": 2.0, "rating": 8, "ev": 0.072, "p_final": 0.564,
           "lineup_ok": True, "value": True, "book": "unibet"}
    V = pd.DataFrame([row, {**row, "participant": "X", "value": False, "rating": 5, "ev": 0.03},
                      # pelaajarivi ei kelpaa ehdokkaaksi (vain joukkuevedot), joukkuerivi kelpaa
                      {**row, "market": "corners_total", "selection": "over", "line": 9.5, "participant": None,
                       "value": False, "rating": 5, "ev": 0.02}])
    P = pd.DataFrame([{"league": "I1", "home_name": "Sassuolo", "away_name": "Napoli", "start": start,
                       "corners_mu_h": 4.2, "corners_mu_a": 5.9, "sot_mu_h": float("nan")}])
    ctx = tila.aloita()
    try:
        print("kambi SC0 (football/scotland/premiership) epäonnistui: 404 Client Error")
        tila.vaihe(ctx, "odds", True)
        ctx.update({"value": V, "pred": P})
        tila.tallenna(ctx)
    finally:
        sys.stdout, sys.stderr = sys.__stdout__, sys.__stderr__
    t = json.loads((tmpdata / "tila.json").read_text(encoding="utf-8"))
    assert t["malli"] == "jalkapallo" and t["ajo"]["tulos"] == "varoituksia"
    assert t["vedot"][0]["valinta"] == "Amir Rrahmani: laukaukset yli 0.5"
    assert t["vedot"][0]["huom"] == "kokoonpano vahvistettu"
    assert len(t["ehdokkaat"]) == 1 and t["ottelut"][0]["lisa"] == "kulmat 4.2–5.9"
