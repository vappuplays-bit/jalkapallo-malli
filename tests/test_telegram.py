"""Telegram-ilmoitukset (sama moduuli kaikissa malleissa). Ei verkkoa: Telegramin rajapinta korvataan."""
import datetime as dt
import json

import pytest

from fbmodel import telegram as T

UTC = dt.timezone.utc
NYT = dt.datetime(2026, 11, 29, 18, 0, tzinfo=UTC)


class Vale:
    def __init__(self, updates=None, hylkaa_html=False, kaada=False):
        self.kutsut = []
        self.updates = updates or []
        self.hylkaa_html = hylkaa_html
        self.kaada = kaada

    def __call__(self, method, params):
        self.kutsut.append((method, dict(params)))
        if self.kaada:
            raise OSError("verkko poikki")
        if method == "getUpdates":
            return {"ok": True, "result": self.updates}
        if method == "sendMessage":
            if self.hylkaa_html and params.get("parse_mode"):
                return {"ok": False, "error_code": 400, "description": "Bad Request: can't parse entities"}
            return {"ok": True, "result": {"message_id": len(self.kutsut)}}
        return {"ok": False, "error_code": 404, "description": "?"}

    def viestit(self):
        return [p["text"] for m, p in self.kutsut if m == "sendMessage"]


def _veto(**kw):
    k = {"ottelu": "BOS–VAN", "sarja": "NHL", "alku": "2026-11-30T00:00:00Z", "markkina": "Voittaja",
         "valinta": "Boston voittaa", "kerroin": 2.05, "alin": 1.92, "panos_u": 1.0, "arvio": 8, "ev": 0.061,
         "p": 0.54, "kirja": "unibet", "huom": "maalivahdit vahvistettu", "kirjattu": "2026-11-29T17:50:00Z",
         "sulku": None, "clv": None, "tulos": None, "tulos_u": None}
    k.update(kw)
    return k


def _tila(tmp_path, **kw):
    t = {"nimi": "NHL-malli", "versio": "1.2", "raportti_url": "https://github.com/x/y/blob/data/reports/viimeisin.md",
         "ajo": {"tyonkulku": "pregame", "run_id": 11, "url": "https://github.com/x/y/actions/runs/11", "tulos": "ok"},
         "vaiheet": [{"nimi": "odds", "tila": "ok", "viesti": None}],
         "paperivedot": {"versio": "1.2", "yhteenveto": {"kirjattu": 1, "ratkaistu": 0}, "avoimet": [_veto()],
                         "ratkaistut": []},
         "ottelut": [{"ottelu": "BOS–VAN", "alku": "2026-11-30T00:00:00Z"}], "ajohistoria": []}
    t.update(kw)
    (tmp_path / "tila.json").write_text(json.dumps(t), encoding="utf-8")
    return t


def _tg(tmp_path, vale, chat="123"):
    return T.Telegram(tmp_path, "NHL", token="TESTI", chat=chat, kutsu=vale, loki=lambda *_: None)


def test_keskustelu_haetaan_ja_tallennetaan(tmp_path):
    vale = Vale(updates=[
        {"update_id": 5, "message": {"chat": {"id": -100, "type": "group", "title": "ryhmä"}}},
        {"update_id": 4, "message": {"chat": {"id": 42, "type": "private", "username": "vilppu"}}},
    ])
    tg = _tg(tmp_path, vale, chat="")
    assert tg.chat_id() == "42"                       # yksityinen keskustelu ensin
    tallennettu = json.loads((tmp_path / "logs" / "telegram.json").read_text())
    assert tallennettu["chat_id"] == 42 and tallennettu["chat_nimi"] == "vilppu"
    assert "yhdistetty" in vale.viestit()[0]
    tg2 = _tg(tmp_path, Vale(), chat="")
    assert tg2.chat_id() == "42"                      # seuraava ajo lukee tallennetun


def test_ei_viesteja_botille(tmp_path):
    tg = _tg(tmp_path, Vale(updates=[]), chat="")
    assert tg.chat_id() is None and "/start" in tg.virhe
    assert tg.laheta("hei") is False


def test_uudet_vedot_kerran_ja_vain_alkamattomat(tmp_path, monkeypatch):
    monkeypatch.setenv("GITHUB_RUN_ID", "11")
    vale = Vale()
    alkanut = _veto(ottelu="CHI–MIN", alku="2026-11-29T17:00:00Z")
    _tila(tmp_path, paperivedot={"versio": "1.2", "yhteenveto": {}, "avoimet": [_veto(), alkanut], "ratkaistut": []})
    r = T.ilmoita(tmp_path, "NHL", "🏒", nyt=NYT, tg=_tg(tmp_path, vale))
    assert r["lahetetty"] == 1 and r["virhe"] is None
    v = vale.viestit()[0]
    assert "BOS–VAN" in v and "CHI–MIN" not in v
    assert "Kerroin <b>2.05</b> (alin pelattava 1.92)" in v and "Mallin arvio <b>8/10</b>" in v and "Panos 1U" in v
    assert "EV +6.1 %" in v and "maalivahdit vahvistettu" in v
    vale2 = Vale()
    T.ilmoita(tmp_path, "NHL", "🏒", nyt=NYT, tg=_tg(tmp_path, vale2))
    assert vale2.viestit() == []                      # sama veto ei tule toista kertaa
    tila = json.loads((tmp_path / "tila.json").read_text())
    assert tila["telegram"]["kaytossa"] is True and tila["telegram"]["keskustelu"] is True


def test_halytys_rajoitetaan_ja_kuitataan(tmp_path, monkeypatch):
    monkeypatch.setenv("GITHUB_RUN_ID", "11")
    virhe = [{"nimi": "closing", "tila": "virhe", "viesti": "HTTPError: 410 Gone"}]
    _tila(tmp_path, vaiheet=virhe, paperivedot={})
    vale = Vale()
    T.ilmoita(tmp_path, "NHL", "🏒", nyt=NYT, tg=_tg(tmp_path, vale))
    assert len(vale.viestit()) == 1 and "epäonnistui" in vale.viestit()[0] and "410" in vale.viestit()[0]
    monkeypatch.setenv("GITHUB_RUN_ID", "12")
    _tila(tmp_path, vaiheet=virhe, paperivedot={}, ajo={"tyonkulku": "pregame", "run_id": 12})
    vale2 = Vale()
    T.ilmoita(tmp_path, "NHL", "🏒", nyt=NYT + dt.timedelta(hours=1), tg=_tg(tmp_path, vale2))
    assert vale2.viestit() == []                      # sama virhe tunnin päästä: ei uutta viestiä
    monkeypatch.setenv("GITHUB_RUN_ID", "13")
    _tila(tmp_path, paperivedot={}, ajo={"tyonkulku": "pregame", "run_id": 13})
    vale3 = Vale()
    T.ilmoita(tmp_path, "NHL", "🏒", nyt=NYT + dt.timedelta(hours=2), tg=_tg(tmp_path, vale3))
    assert len(vale3.viestit()) == 1 and "toimii taas" in vale3.viestit()[0]
    # työnkulun oma hälytysaskel: ajo 11 käsitelty, ajo 99 ei
    assert T.tyonkulun_halytys(tmp_path, "NHL", "pregame", "11", None, tg=_tg(tmp_path, Vale())) is False
    vale4 = Vale()
    assert T.tyonkulun_halytys(tmp_path, "NHL", "pregame", "99", "https://x", tg=_tg(tmp_path, vale4)) is True
    assert "kaatui" in vale4.viestit()[0]


def test_vanha_tila_ei_tuota_viesteja(tmp_path, monkeypatch):
    monkeypatch.setenv("GITHUB_RUN_ID", "500")
    _tila(tmp_path)                                    # tila.json on ajosta 11
    vale = Vale()
    r = T.ilmoita(tmp_path, "NHL", "🏒", nyt=NYT, tg=_tg(tmp_path, vale))
    assert vale.kutsut == [] and "ei päivittynyt" in r["virhe"]


def test_html_hylatty_lahetetaan_ilman_muotoilua(tmp_path):
    vale = Vale(hylkaa_html=True)
    tg = _tg(tmp_path, vale)
    assert tg.laheta("<b>BOS–VAN</b> &amp; muut")
    assert vale.viestit()[-1] == "BOS–VAN & muut"


def test_verkkovirhe_ei_kaada(tmp_path, monkeypatch):
    monkeypatch.setenv("GITHUB_RUN_ID", "11")
    _tila(tmp_path)
    r = T.ilmoita(tmp_path, "NHL", "🏒", nyt=NYT, tg=_tg(tmp_path, Vale(kaada=True)))
    assert r["virhe"] and r["lahetetty"] == 0


def test_ilman_tokenia(tmp_path, monkeypatch):
    monkeypatch.delenv("TELEGRAM_TOKEN", raising=False)
    _tila(tmp_path)
    r = T.ilmoita(tmp_path, "NHL", "🏒", nyt=NYT, tg=T.Telegram(tmp_path, "NHL", token=""))
    assert r["kaytossa"] is False and "TELEGRAM_TOKEN" in r["virhe"]
    assert json.loads((tmp_path / "tila.json").read_text())["telegram"]["kaytossa"] is False


def test_paivan_katsaus_kerran_paivassa(tmp_path, monkeypatch):
    monkeypatch.setenv("GITHUB_RUN_ID", "11")
    ratk = [_veto(ottelu="CHI–MIN", alku="2026-11-29T01:00:00Z", tulos="win", tulos_u=1.05, clv=0.021),
            _veto(ottelu="NYR–PHI", alku="2026-11-29T00:00:00Z", tulos="loss", tulos_u=-1.0, clv=-0.01),
            _veto(ottelu="VANHA", alku="2026-11-20T00:00:00Z", tulos="win", tulos_u=1.0)]
    _tila(tmp_path, paperivedot={"versio": "1.2", "avoimet": [_veto()], "ratkaistut": ratk,
                                 "yhteenveto": {"kirjattu": 5, "ratkaistu": 3, "voitot": 2, "tulos_u": 1.05,
                                                "roi": 0.35, "clv_ka": 0.004, "clv_n": 3}},
          ajohistoria=[{"tulos": "success", "luotu": "2026-11-29T17:00:00Z"},
                       {"tulos": "failure", "luotu": "2026-11-29T16:00:00Z"}])
    vale = Vale()
    T.ilmoita(tmp_path, "NHL", "🏒", paivan_katsaus=True, lisa=["🗓️ lisärivi"], nyt=NYT, tg=_tg(tmp_path, vale))
    k = [v for v in vale.viestit() if "päivän katsaus" in v]
    assert len(k) == 1
    k = k[0]
    assert "Ratkaistut (36 h): 1–1, +0.05 U" in k and "VANHA" not in k and "CLV +2.1 %" in k
    assert "ROI +35.0 %" in k and "Ajot 24 h: 1 onnistui, 1 epäonnistui" in k and "lisärivi" in k
    vale2 = Vale()
    T.ilmoita(tmp_path, "NHL", "🏒", paivan_katsaus=True, nyt=NYT + dt.timedelta(hours=1), tg=_tg(tmp_path, vale2))
    assert not [v for v in vale2.viestit() if "päivän katsaus" in v]


def test_pilko():
    osat = T.pilko("\n\n".join(["x" * 1000] * 9), n=3900)
    assert all(len(o) <= 3900 for o in osat) and len(osat) == 3
