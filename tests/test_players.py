"""ESPN-jäsennys (soccerdata-kirjaston kuvaaman rakenteen mukaan) ja pelaajavetojen hinnoittelu."""
from __future__ import annotations

import numpy as np
import pandas as pd

from fbmodel import espn, predict
from fbmodel.players import PlayerModel


def _summary(completed: bool = True, lineups: bool = True):
    def player(pid, name, pos, starter, shots=0, sot=0, sub_in=None, sub_out=None):
        p = {"athlete": {"id": pid, "displayName": name}, "position": {"abbreviation": pos}, "starter": starter,
             "subbedIn": {"didSub": sub_in is not None, "clock": {"displayValue": f"{sub_in}'"}} if sub_in else False,
             "subbedOut": {"didSub": sub_out is not None, "clock": {"displayValue": f"{sub_out}'"}} if sub_out else False}
        if completed:
            p["stats"] = [{"name": "totalShots", "value": shots}, {"name": "shotsOnTarget", "value": sot}]
        return p
    home = [player(1, "Bruno Fernandes", "AM", True, 4, 2, sub_out=80),
            player(2, "Rasmus Hojlund", "F", True, 3, 1), player(3, "Harry Maguire", "CD-L", True, 1, 0)]
    home += [player(100 + i, f"Pelaaja {i}", "M", True, 1, 0) for i in range(8)]
    home += [player(20, "Joshua Zirkzee", "F", False, 1, 1, sub_in=80)]
    away = [player(30 + i, f"Vieras {i}", "M", True, 1, 0) for i in range(11)]
    js = {"header": {"competitions": [{"status": {"type": {"completed": completed}},
                                       "competitors": [{"homeAway": "home", "score": "2"},
                                                       {"homeAway": "away", "score": "1"}]}]},
          "rosters": [{"homeAway": "home", "team": {"displayName": "Manchester United"}, "roster": home if lineups else []},
                      {"homeAway": "away", "team": {"displayName": "Chelsea"}, "roster": away if lineups else []}],
          "boxscore": {"teams": [{"homeAway": "home", "team": {"displayName": "Manchester United"},
                                  "statistics": [{"name": "totalShots", "displayValue": "16"},
                                                 {"name": "shotsOnTarget", "displayValue": "6"},
                                                 {"name": "wonCorners", "displayValue": "7"}]},
                                 {"homeAway": "away", "team": {"displayName": "Chelsea"},
                                  "statistics": [{"name": "totalShots", "displayValue": "11"}]}]}}
    return js


def test_parse_summary_minutes_and_stats():
    pl, tm = espn.parse_summary(_summary(), "123", "eng.1")
    b = pl.set_index("player").loc["Bruno Fernandes"]
    assert bool(b["starter"]) and b["minutes"] == 80 and b["shots"] == 4 and b["sot"] == 2
    z = pl.set_index("player").loc["Joshua Zirkzee"]
    assert not bool(z["starter"]) and z["minutes"] == 10
    h = tm.set_index("side").loc["home"]
    assert h["shots"] == 16 and h["corners"] == 7


def test_price_player_markets_with_confirmed_lineup():
    # historia: kolme ottelua samasta joukkueesta
    frames = []
    for k in range(6):
        pl, tm = espn.parse_summary(_summary(), str(1000 + k), "eng.1")
        pl["start"] = (pd.Timestamp("2026-10-01", tz="UTC") + pd.Timedelta(days=7 * k)).isoformat()
        tm["start"] = pl["start"].iloc[0]
        pl["league"] = tm["league"] = "E0"
        frames.append((pl, tm))
    pm = espn.player_matches(pd.concat([f[0] for f in frames]), pd.concat([f[1] for f in frames]))
    model = PlayerModel().fit(pm, pd.Timestamp("2026-12-01"))
    lineup, _ = espn.parse_summary(_summary(completed=False), "999", "eng.1")
    start = (pd.Timestamp.now(tz="UTC") + pd.Timedelta(hours=1)).isoformat()
    odds = pd.DataFrame([
        {"event_id": 1, "league": "E0", "home_name": "Manchester United", "away_name": "Chelsea", "start": start,
         "market": "player_sot", "side": None, "criterion": "Player's shots on target", "selection": sel,
         "participant": "Fernandes, Bruno", "participant_id": 5, "line": 0.5, "odds": o, "bet_offer_id": 77,
         "outcome_id": oid, "book": "unibet", "snap_utc": pd.Timestamp.now()}
        for sel, o, oid in (("over", 1.6, 1), ("under", 2.2, 2))])
    pred = pd.DataFrame([{"event_id": 1, "league": "E0", "home_name": "Manchester United", "away_name": "Chelsea",
                          "start": start, "home_key": "ENG|Man United", "away_key": "ENG|Chelsea", "lam_h": 1.7,
                          "lam_a": 1.1, "strength_src": "kambi", "shots_mu_h": 15.0, "shots_mu_a": 10.0}])
    v = predict.price_player_markets(odds, pred, model, pm, {"999": lineup}, {1: "999"})
    assert len(v) == 2
    assert v["lineup_ok"].all()
    o = v.set_index("selection")["p_model"]
    assert abs(o["over"] + o["under"] - 1) < 1e-9 and 0.3 < o["over"] < 0.95
