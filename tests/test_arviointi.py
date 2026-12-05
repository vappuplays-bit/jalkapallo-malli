"""Arviointi (varjovedot, vetotilasto, linjaliike) ja viikkoraportti Telegramiin."""
import datetime as dt
import json

import pandas as pd

from fbmodel import arviointi as A
from fbmodel import telegram as T

UTC = dt.timezone.utc


def test_varjoehdokkaat():
    v = pd.DataFrame([
        {"value": True, "rating": 8, "odds": 1.9, "p_final": 0.56, "ev": 0.05, "market": "total", "stake_u": 1.5},
        {"value": False, "rating": 5, "odds": 1.9, "p_final": 0.55, "ev": 0.03, "market": "total", "stake_u": 0},
        {"value": False, "rating": 3, "odds": 1.9, "p_final": 0.55, "ev": 0.03, "market": "total", "stake_u": 0},
        {"value": False, "rating": 6, "odds": 2.8, "p_final": 0.40, "ev": 0.05, "market": "ml", "stake_u": 0},
        {"value": False, "rating": 6, "odds": 1.8, "p_final": 0.60, "ev": 0.02, "market": "player_sot", "stake_u": 0},
    ])
    s = A.varjoehdokkaat(v)
    assert s["value"].tolist() == [False, True, False, False, False]
    assert (s["stake_u"] == 1.0).all() and v["value"].tolist()[0] is True   # alkuperäinen ei muutu


def test_vetotilasto_ja_tulkinta():
    nyt = pd.Timestamp("2026-12-07T08:00:00Z")
    b = pd.DataFrame({
        "model_version": ["1.3"] * 4 + ["1.2"],
        "logged_utc": pd.to_datetime(["2026-12-06", "2026-12-05", "2026-11-20", "2026-12-06", "2026-12-06"]),
        "result": ["win", "loss", "win", None, "win"],
        "profit_u": [0.9, -1.0, 1.1, None, 5.0], "stake_u": [1.0, 1.0, 1.0, 1.0, 1.0],
        "clv": [0.02, -0.01, 0.03, 0.01, 0.5]})
    k = A.vetotilasto(b, "1.3")
    assert k["kirjattu"] == 4 and k["ratkaistu"] == 3 and k["voitot"] == 2 and k["tulos_u"] == 1.0
    assert k["clv_n"] == 4 and abs(k["clv_ka"] - 0.0125) < 1e-9
    w = A.vetotilasto(b, "1.3", nyt - pd.Timedelta(days=7))
    assert w["kirjattu"] == 3 and w["ratkaistu"] == 2
    a = A.arvioi(b, None, "1.3", None, nyt=nyt)
    assert "liian pieni otos" in a["tulkinta"]


def test_linjaliike():
    lm = pd.DataFrame({"outcome_id": range(40), "market": ["total"] * 40,
                       "snap_utc": pd.date_range("2026-12-01", periods=40, freq="h"),
                       "edge": [0.05] * 20 + [-0.05] * 20, "move": [0.01] * 20 + [-0.02] * 20})
    r = A.linjaliike(lm)
    assert r["kaikki"]["n_iso"] == 40 and r["kaikki"]["kohti_pp"] == 1.5 and r["kaikki"]["osuus"] == 1.0
    assert r["maalit"]["n"] == 40


class Vale:
    def __init__(self):
        self.kutsut = []

    def __call__(self, method, params):
        self.kutsut.append((method, dict(params)))
        if method == "getUpdates":
            return {"ok": True, "result": [{"update_id": 1, "message": {"chat": {"id": 7, "type": "private"}}}]}
        return {"ok": True, "result": {}}

    def viestit(self):
        return [p["text"] for m, p in self.kutsut if m == "sendMessage"]


def test_viikkoraportti_ja_katsausrivi(tmp_path, monkeypatch):
    monkeypatch.setenv("GITHUB_RUN_ID", "5")
    nyt = dt.datetime(2026, 12, 8, 8, 0, tzinfo=UTC)          # tiistai: ensimmäinen raportti silti heti
    arv = {"versio": "1.3", "vedot": {"7pv": {"kirjattu": 0}, "kaikki": {"kirjattu": 0}},
           "varjovedot": {"7pv": {"kirjattu": 12, "ratkaistu": 8, "voitot": 5, "tappiot": 3, "tulos_u": 1.4,
                                  "roi": 0.175, "clv_ka": 0.009, "clv_n": 10, "clv_pos": 0.6},
                          "kaikki": {"kirjattu": 12}},
           "linjaliike": {"7pv": {"kaikki": {"n": 100, "n_iso": 40, "kohti_pp": 0.21, "osuus": 0.55},
                                  "maalit": {"n": 50, "n_iso": 20, "kohti_pp": -0.1, "osuus": 0.45}}},
           "tarkkuus": {"voittaja": {"n": 48, "malli": 0.6182, "yhdistelma": 0.6195, "kirja": 0.623, "sulku": 0.6256}},
           "tulkinta": "Varjovedot: CLV +0.9 % (Unibet) vasta 10 vedosta – liian pieni otos"}
    tila = {"nimi": "NHL", "versio": "1.3", "ajo": {"tyonkulku": "daily", "run_id": 5}, "vaiheet": [],
            "paperivedot": {}, "arviointi": arv}
    (tmp_path / "tila.json").write_text(json.dumps(tila), encoding="utf-8")
    vale = Vale()
    tg = T.Telegram(tmp_path, "NHL", token="X", chat="7", kutsu=vale, loki=lambda *_: None)
    T.ilmoita(tmp_path, "NHL", "🏒", paivan_katsaus=True, nyt=nyt, tg=tg)
    v = vale.viestit()
    katsaus = [x for x in v if "päivän katsaus" in x][0]
    assert "Varjovedot 7 pv" in katsaus and "5–3" in katsaus
    raportti = [x for x in v if "viikkoraportti" in x]
    assert len(raportti) == 1
    r = raportti[0]
    assert "vko 50" in r and "+0.21 pp" in r and "−0.10 pp" in r and "malli 0.618" in r and "sulku 0.626" in r
    # sama viikko: ei toista raporttia; seuraava maanantai: uusi
    vale2 = Vale()
    T.ilmoita(tmp_path, "NHL", "🏒", paivan_katsaus=True, nyt=nyt + dt.timedelta(days=1),
              tg=T.Telegram(tmp_path, "NHL", token="X", chat="7", kutsu=vale2, loki=lambda *_: None))
    assert not [x for x in vale2.viestit() if "viikkoraportti" in x]
    vale3 = Vale()
    T.ilmoita(tmp_path, "NHL", "🏒", paivan_katsaus=True, nyt=dt.datetime(2026, 12, 14, 8, 0, tzinfo=UTC),
              tg=T.Telegram(tmp_path, "NHL", token="X", chat="7", kutsu=vale3, loki=lambda *_: None))
    assert [x for x in vale3.viestit() if "viikkoraportti vko 51" in x]
