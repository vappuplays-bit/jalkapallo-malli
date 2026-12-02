"""Pinnacle-ankkurin otteluparien yhdistämisen testit."""
from __future__ import annotations

import importlib.util
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parent.parent


def _mod():
    spec = importlib.util.spec_from_file_location("oddsapi_bets", ROOT / "scripts" / "oddsapi_bets.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _ev(home, away, start):
    return SimpleNamespace(home_name=home, away_name=away, start=start)


def test_fixture_for_rejects_same_night_other_match():
    ob = _mod()
    fixtures = [
        {"fixtureId": "a", "participant1Name": "Manchester City", "participant2Name": "Leeds United",
         "startTime": "2026-12-02T19:30:00.000Z", "statusName": "Pre-Game", "hasOdds": True},
        {"fixtureId": "b", "participant1Name": "Newcastle United", "participant2Name": "Manchester United",
         "startTime": "2026-12-02T20:15:00.000Z", "statusName": "Pre-Game", "hasOdds": True},
    ]
    ev = _ev("Newcastle United", "Manchester United", "2026-12-02T20:15:00Z")
    assert ob._fixture_for(ev, fixtures)["fixtureId"] == "b"


def test_fixture_for_requires_close_kickoff():
    ob = _mod()
    fixtures = [
        {"fixtureId": "x", "participant1Name": "Newcastle United", "participant2Name": "Manchester United",
         "startTime": "2026-12-03T18:00:00.000Z", "statusName": "Pre-Game", "hasOdds": True},
    ]
    ev = _ev("Newcastle United", "Manchester United", "2026-12-02T20:15:00Z")
    assert ob._fixture_for(ev, fixtures) is None


def test_message_near_miss_is_shown_without_bet():
    ob = _mod()
    row = {"home": "Kilmarnock", "away": "Hibernian", "pick": "Kulmat yli 11.5",
           "odds": 2.45, "p": 0.415, "ev": 0.017}
    msg = ob._message([], [row])
    assert "ei vetoja" in msg
    assert "Parhaat erot" in msg
    assert "2.45" in msg


def test_fixture_for_skips_non_pregame():
    ob = _mod()
    fixtures = [
        {"fixtureId": "y", "participant1Name": "Newcastle United", "participant2Name": "Manchester United",
         "startTime": "2026-12-02T20:15:00.000Z", "statusName": "Live", "hasOdds": True},
    ]
    ev = _ev("Newcastle United", "Manchester United", "2026-12-02T20:15:00Z")
    assert ob._fixture_for(ev, fixtures) is None
