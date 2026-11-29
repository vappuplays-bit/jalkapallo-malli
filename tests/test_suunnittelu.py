"""Ajosuunnittelija (fbmodel/suunnittelu.py): ajot otteluaikojen mukaan, Malliajastimen tiedosto."""
import copy
import datetime as dt
import json
from pathlib import Path

import pytest

from fbmodel import suunnittelu as S

UTC = dt.timezone.utc
ROOT = Path(__file__).resolve().parents[1]
POHJA = json.loads(S.POHJA.read_text(encoding="utf-8"))


def T(s: str) -> dt.datetime:
    return dt.datetime.fromisoformat(s).replace(tzinfo=UTC)


def _pohja(budjetit: bool = True) -> dict:
    p = copy.deepcopy(POHJA)
    p["kiinteat"] = [r for r in p["kiinteat"] if not r.get("asti")]
    if not budjetit:
        for m in p["suunnittelu"]["mallit"].values():
            m.pop("paivabudjetti_min", None)
    return p


def _malli(repo: str, budjetti: bool = False) -> dict:
    return _pohja(budjetit=budjetti)["suunnittelu"]["mallit"][repo]


def _ajat(ajot, wf=None):
    return [a.aika.strftime("%H:%M") for a in sorted(ajot, key=lambda a: a.aika) if wf is None or a.workflow == wf]


def test_cron_kuten_malliajastin():
    assert S.cron_osuu("0 0 * * 7", T("2026-11-29T00:00"))          # sunnuntai myös 7:nä
    assert S.cron_osuu("48 10-19 * * 6,0", T("2026-11-29T17:48"))
    assert S.cron_osuu("51 21 29 11 *", T("2026-11-29T21:51"))
    assert not S.cron_osuu("51 21 29 11 *", T("2026-11-30T21:51"))
    assert S.cron_osuu("37 */2 * * *", T("2026-11-29T18:37")) and not S.cron_osuu("37 */2 * * *", T("2026-11-29T19:37"))
    for huono in ("61 0 * * *", "1 2 3 4", "0 0 32 1 *", "0 0 * 13 *", "x 0 * * *"):
        with pytest.raises(ValueError):
            S.validoi_cron(huono)


def test_pohja_kelpaa():
    for r in POHJA["kiinteat"]:
        for c in r["cron"]:
            S.validoi_cron(c)
    for repo, m in POHJA["suunnittelu"]["mallit"].items():
        for t in m["tarpeet"]:
            a, b = t["ikkuna_min"]
            assert a < b <= -3, t          # ajo ehtii käynnistyä ennen alkua (Malliajastin 0–5 min viiveellä)
            assert t["workflow"] in m["kesto_min"]
    for wf in ("daily.yml", "pregame.yml", "closing.yml", "suunnittelu.yml"):
        assert (ROOT / ".github" / "workflows" / wf).exists(), wf


def test_nhl_sama_alkuaika_yhdella_ajolla():
    nyt = T("2026-12-05T10:00")
    ott = [S.Ottelu("nhl-malli", T("2026-12-06T00:00"), "BOS–DET"), S.Ottelu("nhl-malli", T("2026-12-06T00:00"), "MTL–FLA")]
    uudet, h = S.suunnittele_malli("nhl-malli", ott, _malli("nhl-malli"), [], [], nyt, 70)
    assert h == []
    assert _ajat(uudet, "pregame.yml") == ["20:00", "22:55"]       # aikaiset vedot S−4 h, maalivahdit S−65 min
    assert _ajat(uudet, "closing.yml") == ["23:51"]                # sulku S−9 min
    sulku = [a for a in uudet if a.workflow == "closing.yml"][0]
    assert len(sulku.syyt) == 2 and all("sulkukertoimet" in s for s in sulku.syyt)


def test_peräkkäiset_alkuajat_jakavat_ajon():
    nyt = T("2026-12-05T10:00")
    ott = [S.Ottelu("nhl-malli", T("2026-12-06T00:00"), "A–B"), S.Ottelu("nhl-malli", T("2026-12-06T00:30"), "C–D")]
    uudet, _ = S.suunnittele_malli("nhl-malli", ott, _malli("nhl-malli"), [], [], nyt, 70)
    assert _ajat(uudet, "pregame.yml") == ["20:00", "22:55"]       # 22:55 osuu kummankin maalivahti-ikkunaan
    assert _ajat(uudet, "closing.yml") == ["23:51", "00:21"]


def test_sulku_ei_tuplaannu_pregamen_kanssa():
    # jalkapallo: kokoonpanoajo S2−42 osuu aiemman ottelun sulkuikkunaan [S1−17, S1−9] -> ei erillistä sulkuajoa
    nyt = T("2026-12-05T06:00")
    ott = [S.Ottelu("jalkapallo-malli", T("2026-12-05T15:00"), "A–B"),
           S.Ottelu("jalkapallo-malli", T("2026-12-05T15:30"), "C–D")]
    uudet, _ = S.suunnittele_malli("jalkapallo-malli", ott, _malli("jalkapallo-malli"), [], [], nyt, 70)
    assert _ajat(uudet, "pregame.yml") == ["14:18", "14:48"]
    assert _ajat(uudet, "closing.yml") == ["15:21"]                # 15:00-ottelun sulku hoituu 14:48-ajolla


def test_valmis_piste_tayttaa_tarpeen():
    nyt = T("2026-12-05T00:00")
    ott = [S.Ottelu("cs2-malli", T("2026-12-05T06:00"), "X–Y")]
    kiinteat = S._kiinteat_pisteet(_pohja()["kiinteat"], "cs2-malli", nyt, nyt + dt.timedelta(hours=40))
    uudet, _ = S.suunnittele_malli("cs2-malli", ott, _malli("cs2-malli"), kiinteat, [], nyt, 70)
    # vetoikkuna [03:30, 05:15] sisältää aamuajon 05:12 -> vain sulku 05:51
    assert _ajat(uudet) == ["05:51"]
    ott = [S.Ottelu("cs2-malli", T("2026-12-05T05:45"), "X–Y")]       # vetoikkuna [03:15, 05:00] ei sisällä 05:12
    uudet, _ = S.suunnittele_malli("cs2-malli", ott, _malli("cs2-malli"), kiinteat, [], nyt, 70)
    assert _ajat(uudet) == ["05:00", "05:36"]


def test_ennen_suunnittelurajaa_sovittu_ajo_kelpaa():
    # kokoonpanoikkuna [18:47, 19:03]; raja 18:58; kiinteä ajo 18:48 on jo sovittu -> ei uutta ajoa 19:03
    nyt = T("2026-11-29T17:48")
    ott = [S.Ottelu("jalkapallo-malli", T("2026-11-29T19:45"), "Como–Juventus")]
    kiinteat = [S.Ajo("jalkapallo-malli", "pregame.yml", T("2026-11-29T18:48"), ["siirtymä"], "kiintea")]
    uudet, _ = S.suunnittele_malli("jalkapallo-malli", ott, _malli("jalkapallo-malli"), kiinteat, [], nyt, 70)
    assert _ajat(uudet) == ["19:36"]                               # vain sulku


def test_budjetti_pudottaa_vahiten_tarkean():
    nyt = T("2026-12-05T00:00")
    ott = [S.Ottelu("nhl-malli", T("2026-12-05T10:00") + dt.timedelta(minutes=30 * i), f"T{i}") for i in range(12)]
    m = _malli("nhl-malli")
    m["paivabudjetti_min"] = 12          # 6 maalivahtiajoa x 2 min mahtuu, sulut (12 x 1 min) ja aikaiset eivät
    uudet, h = S.suunnittele_malli("nhl-malli", ott, m, [], [], nyt, 70)
    assert len(h) == 2 and "aikaiset vedot" in h[0] and "sulkukertoimet" in h[1]
    assert not any("aikaiset vedot" in s for a in uudet for s in a.syyt)
    assert any("maalivahdit" in s for a in uudet for s in a.syyt)   # tärkein tarve säilyy


def _vanha(ajot):
    return {"ajot": [{"repo": r, "workflow": w, "aika": t, "syyt": ["vanha"]} for r, w, t in ajot]}


def test_lukitut_historia_ja_lahteen_virhe():
    nyt = T("2026-12-05T18:00")
    vanha = _vanha([("nhl-malli", "closing.yml", "2026-12-05T18:40Z"),     # alle 70 min: lukittu
                    ("nhl-malli", "pregame.yml", "2026-12-05T22:55Z"),     # tuleva
                    ("nhl-malli", "closing.yml", "2026-12-04T19:51Z"),     # historia (alle 26 h)
                    ("nhl-malli", "closing.yml", "2026-12-03T10:00Z")])    # liian vanha
    ott = {"nhl-malli": [S.Ottelu("nhl-malli", T("2026-12-06T00:00"), "A–B")], "jalkapallo-malli": [], "cs2-malli": []}
    su = S.rakenna(_pohja(), vanha, ott, nyt)
    nhl = [(a["workflow"], a["aika"]) for a in su["ajot"] if a["repo"] == "nhl-malli"]
    assert ("closing.yml", "2026-12-05T18:40Z") in nhl and ("closing.yml", "2026-12-04T19:51Z") in nhl
    assert ("closing.yml", "2026-12-03T10:00Z") not in nhl
    assert ("pregame.yml", "2026-12-05T22:55Z") in nhl and ("closing.yml", "2026-12-05T23:51Z") in nhl
    # NHL:n lähde ei vastaa: tulevat vanhat säilyvät sellaisenaan, uusia ei tule
    su2 = S.rakenna(_pohja(), vanha, {**ott, "nhl-malli": None}, nyt)
    nhl2 = [(a["workflow"], a["aika"], a["syyt"]) for a in su2["ajot"] if a["repo"] == "nhl-malli"]
    assert ("pregame.yml", "2026-12-05T22:55Z", ["vanha"]) in nhl2
    assert not any(a[1] == "2026-12-05T23:51Z" for a in nhl2)
    assert "otteluaikoja ei saatu" in su2["huomiot"]["nhl-malli"][0]


def test_suunnitteluajo_kun_jalkapallossa_tauko():
    nyt = T("2026-12-24T08:00")
    su = S.rakenna(_pohja(), None, {"jalkapallo-malli": [], "nhl-malli": [], "cs2-malli": []}, nyt)
    fb = [a for a in su["ajot"] if a["repo"] == "jalkapallo-malli"]
    assert fb and all(a["workflow"] == "suunnittelu.yml" for a in fb)
    ajat = [S._aika(a["aika"]) for a in fb]
    assert ajat[0] == T("2026-12-24T14:00") and all(b - a <= dt.timedelta(hours=6) for a, b in zip(ajat, ajat[1:]))


def test_siirtyma_paattyy():
    p = copy.deepcopy(POHJA)
    nyt_ennen, nyt_jalkeen = T("2026-11-29T18:00"), T("2026-11-29T21:30")
    ott = {"jalkapallo-malli": [], "nhl-malli": [], "cs2-malli": []}
    assert any(r.get("asti") for r in S.rakenna(p, None, ott, nyt_ennen)["kiinteat"])
    assert not any(r.get("asti") for r in S.rakenna(p, None, ott, nyt_jalkeen)["kiinteat"])


def _iso_paiva(nyt):
    ott = {"jalkapallo-malli": [], "nhl-malli": [], "cs2-malli": []}
    for i in range(16):      # 16 jalkapallon aloitusaikaa, 12 NHL-ottelua, 20 CS2-ottelua
        ott["jalkapallo-malli"].append(S.Ottelu("jalkapallo-malli", nyt + dt.timedelta(hours=3, minutes=35 * i), f"F{i}"))
    for i in range(12):
        ott["nhl-malli"].append(S.Ottelu("nhl-malli", nyt + dt.timedelta(hours=8, minutes=30 * i), f"N{i}"))
    for i in range(20):
        ott["cs2-malli"].append(S.Ottelu("cs2-malli", nyt + dt.timedelta(hours=2, minutes=50 * i), f"C{i}"))
    return ott


def test_ajastus_tiedosto_tiivis_ja_kelvollinen():
    nyt = T("2026-12-05T06:00")
    su = S.rakenna(_pohja(), None, _iso_paiva(nyt), nyt)
    aj = S.ajastus_tiedosto(_pohja(), su, nyt)
    teksti = S.muotoile(aj)
    assert len(teksti.encode()) < S.MAX_AJASTUS_TAVUA
    assert json.loads(teksti) == aj
    for r in aj["ajot"]:
        assert set(r) <= {"repo", "workflow", "cron", "asti", "suunniteltu"}
        for c in r["cron"]:
            S.validoi_cron(c)
    avaimet = [(r["repo"], r["workflow"]) for r in aj["ajot"] if r.get("suunniteltu")]
    assert len(avaimet) == len(set(avaimet))                       # yksi rivi per työnkulku
    n_cron = sum(len(r["cron"]) for r in aj["ajot"] if r.get("suunniteltu"))
    assert n_cron == len({(a["repo"], a["workflow"], a["aika"]) for a in su["ajot"]})
    # Malliajastimen tulkinta: jokainen suunniteltu ajo erääntyy täsmälleen omalla minuutillaan
    for a in su["ajot"][:20]:
        t = S._aika(a["aika"])
        rivi = next(r for r in aj["ajot"] if r.get("suunniteltu") and (r["repo"], r["workflow"]) == (a["repo"], a["workflow"]))
        assert any(S.cron_osuu(c, t) for c in rivi["cron"])
        assert not any(S.cron_osuu(c, t + dt.timedelta(minutes=1)) for c in rivi["cron"]
                       if c == S.Ajo(a["repo"], a["workflow"], t).cron())


def test_ajastus_jattaa_vanhat_pois():
    nyt = T("2026-12-05T18:00")
    vanha = _vanha([("cs2-malli", "cycle.yml", "2026-12-05T17:45Z"), ("cs2-malli", "cycle.yml", "2026-12-05T17:00Z")])
    su = S.rakenna(_pohja(), vanha, {"jalkapallo-malli": [], "nhl-malli": [], "cs2-malli": []}, nyt)
    aj = S.ajastus_tiedosto(_pohja(), su, nyt)
    crons = [c for r in aj["ajot"] if r["repo"] == "cs2-malli" and r.get("suunniteltu") for c in r["cron"]]
    assert crons == ["45 17 5 12 *"]                               # 17:00 jäi pois (yli 30 min sitten)


def test_lahteet():
    nhl = {"gameWeek": [{"games": [
        {"gameState": "FUT", "startTimeUTC": "2026-12-06T00:00:00Z", "homeTeam": {"abbrev": "BOS"}, "awayTeam": {"abbrev": "DET"}},
        {"gameState": "OFF", "startTimeUTC": "2026-12-05T00:00:00Z", "homeTeam": {"abbrev": "X"}, "awayTeam": {"abbrev": "Y"}},
        {"gameState": "FUT", "startTimeUTC": "2026-12-09T00:00:00Z", "homeTeam": {"abbrev": "Z"}, "awayTeam": {"abbrev": "W"}}]}]}
    cs2 = {"events": [{"event": {"state": "NOT_STARTED", "start": "2026-12-05T20:00:00Z", "homeName": "A", "awayName": "B"}},
                      {"event": {"state": "STARTED", "start": "2026-12-05T17:00:00Z", "homeName": "C", "awayName": "D"}}]}
    nyt = T("2026-12-05T18:00")
    assert [o.nimi for o in S.nhl_ottelut(nyt, 36, hae=lambda url: nhl)] == ["BOS–DET"]
    assert [o.nimi for o in S.cs2_ottelut(nyt, 36, hae=lambda url: cs2)] == ["A–B"]


def test_paivita_paikallisesti(tmp_path, monkeypatch):
    monkeypatch.setattr(S, "AJASTUS", tmp_path / "ajastus.json")
    monkeypatch.setattr(S, "SUUNNITELMA", tmp_path / "ajosuunnitelma.json")
    monkeypatch.delenv("GITHUB_REPOSITORY", raising=False)
    nyt = T("2026-12-05T06:00")
    hae = lambda url: {"gameWeek": [], "events": []}  # noqa: E731
    fb = _iso_paiva(nyt)["jalkapallo-malli"]
    y = S.paivita(fb, nyt=nyt, kirjoita=True, loki=lambda *_: None, hae=hae)
    assert y["muuttui"] and (tmp_path / "ajastus.json").exists() and y["tulevat"]["jalkapallo-malli"] > 5
    y2 = S.paivita(fb, nyt=nyt + dt.timedelta(minutes=5), kirjoita=True, loki=lambda *_: None, hae=hae)
    assert not y2["muuttui"]                                       # sama tilanne: ei uutta committia


def test_paivita_github_yksi_commit_ja_uusinta(monkeypatch, tmp_path):
    monkeypatch.setattr(S, "AJASTUS", tmp_path / "ajastus.json")
    monkeypatch.setattr(S, "SUUNNITELMA", tmp_path / "ajosuunnitelma.json")
    monkeypatch.setenv("GITHUB_REPOSITORY", "o/jalkapallo-malli")
    monkeypatch.setenv("GITHUB_TOKEN", "x")
    kutsut, tilat = [], {"patch": 0}

    def gh(method, path, body=None):
        kutsut.append((method, path))
        if method == "GET" and "/contents/" in path:
            return 404, {}
        if path.endswith("/git/ref/heads/main"):
            return 200, {"object": {"sha": "c1"}}
        if "/git/commits/" in path:
            return 200, {"tree": {"sha": "t1"}}
        if path.endswith("/git/trees"):
            assert {x["path"] for x in body["tree"]} == {"config/ajastus.json", "config/ajosuunnitelma.json"}
            return 201, {"sha": "t2"}
        if path.endswith("/git/commits"):
            return 201, {"sha": "c2"}
        if method == "PATCH":
            tilat["patch"] += 1
            return (422, {"message": "not fast forward"}) if tilat["patch"] == 1 else (200, {})
        return 500, {}

    monkeypatch.setattr(S, "_gh", gh)
    nyt = T("2026-12-05T06:00")
    y = S.paivita(_iso_paiva(nyt)["jalkapallo-malli"], nyt=nyt, kirjoita=True, loki=lambda *_: None,
                  hae=lambda url: {"gameWeek": [], "events": []})
    assert y["muuttui"] and tilat["patch"] == 2                     # ensimmäinen kilpailutilanne -> uusi yritys
    assert sum(1 for m, p in kutsut if p.endswith("/git/commits")) == 2
