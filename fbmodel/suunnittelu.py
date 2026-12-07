"""Ajosuunnittelija: kaikkien mallien ajot otteluiden alkuaikojen mukaan.

Malliajastin (Google Apps Script, ops/malliajastin.gs) lukee config/ajastus.json -tiedoston enintään tunnin
välimuistilla ja käynnistää erääntyneet ajot viiden minuutin välein. Tämä moduuli kirjoittaa tiedostoon
kiinteiden aamuajojen (config/ajastus_pohja.json) lisäksi päivätyt kertaluonteiset ajot ('M H PV KK *', UTC):

* Jokaisella mallilla on tarpeita, esimerkiksi NHL: maalivahdit vahvistettu noin tunti ennen alkua ja
  sulkukertoimet juuri ennen alkua. Tarpeella on ikkuna minuutteina ottelun alkuun nähden (cron-aika;
  Malliajastin käynnistää ajon 0–5 min myöhemmin).
* Ajo sijoitetaan ikkunan loppuun (myöhäisin hetki = eniten tietoa). Yksi ajo hoitaa kaikki tarpeet, joiden
  ikkunaan se osuu (ahne peitto: vähin mahdollinen määrä ajoja).
* Uudet ajot vasta vähintään 70 min päähän, koska Malliajastin voi käyttää vanhaa tiedostoa vielä tunnin.
  Sitä lähemmät aiemmin suunnitellut ajot lukitaan ennalleen.
* Jos lähde (NHL:n rajapinta, Kambi) ei vastaa, mallin aiemmin suunnitellut ajot säilyvät ennallaan.
* Päiväbudjetti (Actions-minuutit) rajaa ajojen määrää: ylityksessä pudotetaan ensin vähiten tärkeä tarve.

Vain standardikirjasto: NHL- ja CS2-otteluajat haetaan urllibillä, jalkapallon ottelut antaa kutsuja.
"""
from __future__ import annotations

import base64
import datetime as dt
import json
import os
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parent.parent
POHJA = ROOT / "config" / "ajastus_pohja.json"
AJASTUS = ROOT / "config" / "ajastus.json"
SUUNNITELMA = ROOT / "config" / "ajosuunnitelma.json"
HELSINKI = ZoneInfo("Europe/Helsinki")
UTC = dt.timezone.utc

NHL_SCHEDULE = "https://api-web.nhle.com/v1/schedule/{date}"
KAMBI_CS2 = ("https://eu-offering-api.kambicdn.com/offering/v2018/ubse/listView/esports/cs2/all/all/matches.json"
             "?lang=en_GB&market=SE")
USER_AGENT = "jalkapallo-malli/1.0 ajosuunnittelija (personal research; github.com)"

MALLIEN_NIMET = {"nhl-malli": "NHL", "jalkapallo-malli": "Jalkapallo", "cs2-malli": "CS2"}


# ------------------------------------------------------------------ tietorakenteet

@dataclass(frozen=True)
class Ottelu:
    repo: str
    alku: dt.datetime          # UTC, aikavyöhyketietoinen
    nimi: str


@dataclass
class Tarve:
    repo: str
    nimi: str
    workflow: str
    kelpaa: frozenset          # työnkulut, joiden ajo täyttää tarpeen
    alku: dt.datetime          # uuden ajon aikaisin hetki (ikkunan alku, vähintään suunnitteluraja)
    loppu: dt.datetime         # cron-ajan ikkunan loppu (UTC)
    ottelu: Ottelu
    prioriteetti: int          # 1 = tärkein; budjetin ylittyessä pudotetaan suurin numero ensin
    alku0: dt.datetime | None = None   # alkuperäinen ikkunan alku: jo sovittu ajo ennen suunnittelurajaa kelpaa


@dataclass
class Ajo:
    repo: str
    workflow: str
    aika: dt.datetime          # UTC, minuutin tarkkuudella
    syyt: list = field(default_factory=list)
    lahde: str = "suunniteltu"  # kiintea | lukittu | suunniteltu

    def cron(self) -> str:
        a = self.aika.astimezone(UTC)
        return f"{a.minute} {a.hour} {a.day} {a.month} *"


# ------------------------------------------------------------------ cron (sama tulkinta kuin Malliajastimessa)

_RAJAT = [(0, 59), (0, 23), (1, 31), (1, 12), (0, 7)]


@lru_cache(maxsize=4096)
def _kentan_arvot(kentta: str, lo: int, hi: int) -> frozenset:
    if kentta == "*":
        return frozenset(range(lo, hi + 1))
    out: set[int] = set()
    for osa in kentta.split(","):
        askel = 1
        if "/" in osa:
            osa, s = osa.split("/")
            askel = int(s)
            if askel < 1:
                raise ValueError(f"virheellinen askel: {kentta}")
        if osa == "*":
            a, b = lo, hi
        elif "-" in osa:
            a, b = (int(x) for x in osa.split("-"))
        else:
            a = int(osa)
            b = hi if askel > 1 else a
        if not (lo <= a <= hi and lo <= b <= hi and a <= b):
            raise ValueError(f"arvo välin {lo}–{hi} ulkopuolella: {kentta}")
        out.update(range(a, b + 1, askel))
    return frozenset(out)


def validoi_cron(expr: str) -> None:
    """Heittää ValueErrorin, jos Malliajastin ei osaisi lukea lauseketta (rikkinäinen rivi pysäyttäisi kaikki
    ajot, koska Malliajastin käy koko listan läpi joka kierroksella)."""
    f = str(expr).split()
    if len(f) != 5:
        raise ValueError(f"cron-lausekkeessa pitää olla 5 kenttää: {expr!r}")
    for kentta, (lo, hi) in zip(f, _RAJAT):
        _kentan_arvot(kentta, lo, hi)


def cron_osuu(expr: str, d: dt.datetime) -> bool:
    f = str(expr).split()
    d = d.astimezone(UTC)
    arvot = (d.minute, d.hour, d.day, d.month)
    for kentta, v, (lo, hi) in zip(f[:4], arvot, _RAJAT[:4]):
        if v not in _kentan_arvot(kentta, lo, hi):
            return False
    viikonpaiva = (d.weekday() + 1) % 7          # cron: 0 = sunnuntai (7 myös)
    vp = _kentan_arvot(f[4], 0, 7)
    return viikonpaiva in vp or (viikonpaiva == 0 and 7 in vp)


def cron_ajat(crons: list[str], alku: dt.datetime, loppu: dt.datetime) -> list[dt.datetime]:
    """Kaikki minuutit väliltä [alku, loppu), joihin jokin lausekkeista osuu."""
    m = alku.astimezone(UTC).replace(second=0, microsecond=0)
    if m < alku:
        m += dt.timedelta(minutes=1)
    out = []
    while m < loppu:
        if any(cron_osuu(c, m) for c in crons):
            out.append(m)
        m += dt.timedelta(minutes=1)
    return out


# ------------------------------------------------------------------ suunnittelu

def _minuutiksi(t: dt.datetime) -> dt.datetime:
    return t.astimezone(UTC).replace(second=0, microsecond=0)


def _klo(t: dt.datetime) -> str:
    return t.astimezone(HELSINKI).strftime("%H.%M")


def tarpeet(ottelut: list[Ottelu], saannot: list[dict], nyt: dt.datetime, etukateen_min: int) -> list[Tarve]:
    """Ottelut × mallin tarpeet -> ikkunat. Ikkunat, jotka päättyvät ennen ensimmäistä suunniteltavaa hetkeä,
    jäävät pois (niistä huolehtivat aiemmin suunnitellut, nyt lukitut ajot)."""
    raja = _minuutiksi(nyt) + dt.timedelta(minutes=etukateen_min)
    out = []
    for o in ottelut:
        for s in saannot:
            a, b = s["ikkuna_min"]
            alku = _minuutiksi(o.alku) + dt.timedelta(minutes=a)
            loppu = _minuutiksi(o.alku) + dt.timedelta(minutes=b)
            if loppu < raja:
                continue
            out.append(Tarve(o.repo, s["nimi"], s["workflow"], frozenset([s["workflow"], *s.get("kattaa", [])]),
                             max(alku, raja), loppu, o, int(s.get("prioriteetti", 1)), alku))
    return out


def _ahne(tarpeet_: list[Tarve], pisteet: list[Ajo], jarjestys: list[str], vali_min: int = 4) -> list[Ajo]:
    """Ahne peitto: käsitellään raskaimmat työnkulut ensin; jokaiselle peittämättömälle ikkunalle ajo ikkunan
    loppuun. Jos samaan repoon on jo ajo alle vali_min päässä (eri työnkulku), siirretään uutta aikaisemmaksi,
    jottei kolmea ajoa kerry jonoon (GitHubin concurrency-ryhmä perui jonossa odottavan)."""
    ajot = list(pisteet)
    for wf in jarjestys + sorted({t.workflow for t in tarpeet_} - set(jarjestys)):
        ryhma = sorted((t for t in tarpeet_ if t.workflow == wf), key=lambda t: (t.loppu, t.alku))
        for t in ryhma:
            osumat = [p for p in ajot if p.workflow in t.kelpaa and (t.alku0 or t.alku) <= p.aika <= t.loppu]
            syy = f"{t.nimi}: {t.ottelu.nimi} (alku {_klo(t.ottelu.alku)})"
            if osumat:
                max(osumat, key=lambda p: p.aika).syyt.append(syy)
                continue
            aika = t.loppu
            for _ in range(6):
                lahella = [p for p in ajot if abs((p.aika - aika).total_seconds()) < vali_min * 60]
                if not lahella:
                    break
                uusi = min(p.aika for p in lahella) - dt.timedelta(minutes=vali_min)
                if uusi < t.alku:
                    break
                aika = uusi
            ajot.append(Ajo(t.repo, wf, aika, [syy]))
    return ajot


def kustannus(ajot: list[Ajo], kesto_min: dict) -> float:
    return float(sum(kesto_min.get(a.workflow, 1) for a in ajot))


def suunnittele_malli(repo: str, ottelut: list[Ottelu], malli: dict, kiinteat: list[Ajo], lukitut: list[Ajo],
                      nyt: dt.datetime, etukateen_min: int, budjettiin: list[Ajo] | None = None
                      ) -> tuple[list[Ajo], list[str]]:
    """Yhden mallin uudet ajot. Palauttaa (uudet ajot, huomautukset).

    kiinteat ja lukitut ovat valmiita pisteitä (ne voivat täyttää tarpeita), mutta niitä ei palauteta.
    budjettiin: jo tehdyt ajot (kuluvan päivän aiemmat kiinteät ja suunnitellut), jotka lasketaan päiväbudjettiin.
    Budjetin ylittyessä pudotetaan sen päivän otteluilta vähiten tärkeä tarve (suurin prioriteettinumero)."""
    saannot = malli["tarpeet"]
    jarjestys = malli.get("jarjestys", [])
    kesto = malli.get("kesto_min", {})
    budjetti = malli.get("paivabudjetti_min")
    huom: list[str] = []
    kaikki = tarpeet(ottelut, saannot, nyt, etukateen_min)
    valmiit = [*kiinteat, *lukitut]

    def paiva(t: dt.datetime) -> dt.date:
        return t.astimezone(HELSINKI).date()

    mahdottomat: set = set()
    while True:
        ajot = _ahne(kaikki, [Ajo(p.repo, p.workflow, p.aika, list(p.syyt), p.lahde) for p in valmiit], jarjestys)
        uudet = [a for a in ajot if a.lahde == "suunniteltu"]
        if not budjetti:
            return uudet, huom
        paivat: dict[dt.date, list[Ajo]] = {}
        for a in [*ajot, *(budjettiin or [])]:
            paivat.setdefault(paiva(a.aika), []).append(a)
        yli = sorted(d for d, aa in paivat.items() if d not in mahdottomat
                     and kustannus(aa, kesto) > budjetti and any(x.lahde == "suunniteltu" for x in aa))
        if not yli:
            return uudet, huom
        d = yli[0]
        ehdokkaat = [t for t in kaikki if paiva(t.ottelu.alku) == d]
        prio = {t.prioriteetti for t in ehdokkaat}
        if len(prio) <= 1:
            huom.append(f"{d:%d.%m.}: arvio {kustannus(paivat[d], kesto):.0f} min ylittää päiväbudjetin "
                        f"{budjetti} min, mutta jäljellä ovat vain tärkeimmät tarpeet")
            mahdottomat.add(d)
            continue
        pahin = max(prio)
        nimet = sorted({t.nimi for t in ehdokkaat if t.prioriteetti == pahin})
        kaikki = [t for t in kaikki if not (t.prioriteetti == pahin and paiva(t.ottelu.alku) == d)]
        huom.append(f"{d:%d.%m.}: päiväbudjetti {budjetti} min – pois jätetty: {', '.join(nimet)}")


# ------------------------------------------------------------------ otteluiden lähteet

def _hae_json(url: str, timeout: float = 20.0) -> dict:
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8"))


def _aika(s: str) -> dt.datetime:
    t = dt.datetime.fromisoformat(str(s).replace("Z", "+00:00"))
    return t if t.tzinfo else t.replace(tzinfo=UTC)


def nhl_ottelut(nyt: dt.datetime, horisontti_h: float, hae=_hae_json) -> list[Ottelu]:
    """NHL:n julkinen otteluohjelma (gameWeek kattaa 7 päivää). Mukana alkamattomat ottelut."""
    paiva = (nyt.astimezone(ZoneInfo("America/New_York")) - dt.timedelta(hours=6)).date().isoformat()
    js = hae(NHL_SCHEDULE.format(date=paiva))
    raja = nyt + dt.timedelta(hours=horisontti_h)
    out = []
    for viikko in js.get("gameWeek", []):
        for g in viikko.get("games", []):
            if g.get("gameState") not in ("FUT", "PRE"):
                continue
            alku = _aika(g["startTimeUTC"])
            if nyt < alku <= raja:
                koti = (g.get("homeTeam") or {}).get("abbrev", "?")
                vieras = (g.get("awayTeam") or {}).get("abbrev", "?")
                out.append(Ottelu("nhl-malli", alku, f"{koti}–{vieras}"))
    return out


def cs2_ottelut(nyt: dt.datetime, horisontti_h: float, hae=_hae_json) -> list[Ottelu]:
    """Unibetin (Kambi) CS2-ottelut: samat, joihin CS2-malli hakee kertoimet."""
    js = hae(KAMBI_CS2)
    raja = nyt + dt.timedelta(hours=horisontti_h)
    out = []
    for e in js.get("events", []):
        ev = e.get("event", {})
        if ev.get("state") not in (None, "NOT_STARTED") or not ev.get("start"):
            continue
        alku = _aika(ev["start"])
        if nyt < alku <= raja:
            out.append(Ottelu("cs2-malli", alku, f"{ev.get('homeName')}–{ev.get('awayName')}"))
    return out


# ------------------------------------------------------------------ tiedosto

def _ajo_rivista(r: dict) -> Ajo | None:
    try:
        aika = _aika(r["aika"])
    except (KeyError, ValueError):
        return None
    return Ajo(r["repo"], r["workflow"], _minuutiksi(aika), list(r.get("syyt", [])), "lukittu")


def _rivi(a: Ajo) -> dict:
    return {"repo": a.repo, "workflow": a.workflow, "aika": a.aika.astimezone(UTC).strftime("%Y-%m-%dT%H:%MZ"),
            "klo": _klo(a.aika), "syyt": a.syyt[:12] + ([f"+{len(a.syyt) - 12} muuta"] if len(a.syyt) > 12 else [])}


def _kiinteat_voimassa(pohja: dict, nyt: dt.datetime) -> list[dict]:
    out = []
    for r in pohja.get("kiinteat", []):
        asti = r.get("asti")
        if asti and _aika(asti) <= nyt:
            continue
        out.append(r)
    return out


def _kiinteat_pisteet(rivit: list[dict], repo: str, alku: dt.datetime, loppu: dt.datetime) -> list[Ajo]:
    out = []
    for r in rivit:
        if r["repo"] != repo:
            continue
        loppu_r = min(loppu, _aika(r["asti"])) if r.get("asti") else loppu
        for t in cron_ajat(r["cron"], alku, loppu_r):
            out.append(Ajo(repo, r["workflow"], t, [r.get("syy", "kiinteä ajo")], "kiintea"))
    return out


SUUNNITTELIJA_REPO = "jalkapallo-malli"   # jokainen tämän repon ajo päivittää suunnitelman


EI_SUUNNITTELUA = {"oddsapi_bets.yml"}


def _paivitysajot(s: dict, pisteet: list[Ajo], nyt: dt.datetime, raja: dt.datetime) -> list[Ajo]:
    """Varmistaa, että suunnitelma päivittyy vähintään paivitys_vali_h tunnin välein (uudet ottelut, muuttuneet
    alkuajat): jos jalkapallomallilla ei ole ajoa tarpeeksi usein, lisätään kevyt suunnitteluajo."""
    vali = dt.timedelta(hours=float(s.get("paivitys_vali_h", 6)))
    wf = s.get("paivitys_workflow", "suunnittelu.yml")
    loppu = nyt + dt.timedelta(hours=24)
    ajat = sorted(p.aika for p in pisteet if nyt <= p.aika <= loppu)
    out: list[Ajo] = []
    nyk = nyt
    for t in [*ajat, loppu]:
        while t - nyk > vali:
            uusi = max(_minuutiksi(nyk + vali), raja)
            if uusi >= t:
                break
            out.append(Ajo(SUUNNITTELIJA_REPO, wf, uusi,
                           [f"ajosuunnitelman päivitys (jalkapallomallilla ei muuta ajoa {vali.total_seconds() / 3600:g} tuntiin)"]))
            nyk = uusi
        nyk = max(nyk, t)
    return out


def rakenna(pohja: dict, vanha: dict | None, ottelut: dict[str, list[Ottelu] | None], nyt: dt.datetime) -> dict:
    """Uusi ajosuunnitelma (config/ajosuunnitelma.json): suunnitellut ajot syineen, historia ja huomiot.

    vanha: edellinen ajosuunnitelma (tai None). ottelut: repo -> ottelut tai None (lähde ei vastannut: mallin
    aiemmin suunnitellut ajot säilyvät ennallaan)."""
    s = pohja["suunnittelu"]
    etukateen = int(s.get("etukateen_min", 70))
    horisontti = float(s.get("horisontti_h", 36))
    historia = float(s.get("historia_h", 26))
    nyt = nyt.astimezone(UTC)
    raja = _minuutiksi(nyt) + dt.timedelta(minutes=etukateen)
    loppu = nyt + dt.timedelta(hours=horisontti + 8)
    vanhat = [r for r in (vanha or {}).get("ajot", []) if r.get("repo") and r.get("aika")]
    kiinteat = _kiinteat_voimassa(pohja, nyt)
    paivan_alku = dt.datetime.combine(nyt.astimezone(HELSINKI).date(), dt.time(0), HELSINKI).astimezone(UTC)
    rivit: list[dict] = []
    huomiot: dict[str, list[str]] = {}
    for repo, malli in s["mallit"].items():
        omat_vanhat = [a for a in (_ajo_rivista(r) for r in vanhat if r.get("repo") == repo) if a]
        historia_ajot = [a for a in omat_vanhat if nyt - dt.timedelta(hours=historia) <= a.aika < nyt]
        lukitut = [a for a in omat_vanhat if nyt <= a.aika < raja]
        tulevat_vanhat = [a for a in omat_vanhat if a.aika >= raja]
        ott = ottelut.get(repo)
        if ott is None:
            uudet = tulevat_vanhat
            huomiot.setdefault(repo, []).append("otteluaikoja ei saatu – aiemmin suunnitellut ajot säilytetty")
        else:
            # päiväbudjettiin lasketaan myös kuluvan päivän jo tehdyt ajot
            tehdyt = [*_kiinteat_pisteet(kiinteat, repo, paivan_alku, nyt),
                      *[a for a in historia_ajot if a.aika >= paivan_alku]]
            uudet, h = suunnittele_malli(repo, ott, malli, _kiinteat_pisteet(kiinteat, repo, nyt, loppu),
                                         lukitut, nyt, etukateen, budjettiin=tehdyt)
            if h:
                huomiot.setdefault(repo, []).extend(h)
        if repo == SUUNNITTELIJA_REPO:
            # Vain ajot, jotka päivittävät suunnitelman (esim. Pinnacle-skanneri ei päivitä)
            pist = [p for p in [*_kiinteat_pisteet(kiinteat, repo, nyt, loppu), *lukitut, *uudet]
                    if p.workflow not in EI_SUUNNITTELUA]
            uudet = [*uudet, *_paivitysajot(s, pist, nyt, raja)]
        for a in sorted([*historia_ajot, *lukitut, *uudet], key=lambda a: a.aika):
            rivit.append(_rivi(a))
    out = {
        "_ohje": ("Ajosuunnittelijan (fbmodel/suunnittelu.py) yksityiskohtainen suunnitelma: jokaisen suunnitellun ajon "
                  "aika ja syyt sekä edellisen vuorokauden ajot. Malliajastin lukee tiiviin version config/ajastus.json."),
        "paivitetty": nyt.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "huomiot": huomiot,
        "kiinteat": [{k: v for k, v in r.items()} for r in kiinteat],
        "ajot": rivit,
    }
    out["arvio_min_vrk"] = arvio_minuutit(pohja, out, nyt)
    return out


MAX_AJASTUS_TAVUA = 8000   # Malliajastin tallentaa tiedoston varmuuskopioksi Script Propertyyn (arvon raja 9 kt)


def ajastus_tiedosto(pohja: dict, suunnitelma: dict, nyt: dt.datetime) -> dict:
    """Malliajastimen lukema tiivis tiedosto: kiinteät ajot + suunnitellut ajot cron-listoina työnkuluittain.

    Mukana vain 30 min sitten tai myöhemmin erääntyvät ajot (Malliajastin käy viiden minuutin välin läpi ja
    paikkaa enintään 20 min katkon). Koko pidetään alle 8 kt:n, koska Malliajastin tallentaa tiedoston
    varmuuskopion Script Propertyyn, jonka arvon raja on 9 kt; isompi tiedosto jäisi käyttämättä."""
    nyt = nyt.astimezone(UTC)
    alku = nyt - dt.timedelta(minutes=30)

    def koosta(loppu: dt.datetime | None) -> dict:
        rivit = [{"repo": r["repo"], "workflow": r["workflow"], "cron": list(r["cron"]),
                  **({"asti": r["asti"]} if r.get("asti") else {})} for r in suunnitelma.get("kiinteat", [])]
        ryhmat: dict[tuple, list[str]] = {}
        for a in suunnitelma.get("ajot", []):
            t = _aika(a["aika"])
            if t >= alku and (loppu is None or t <= loppu):
                c = Ajo(a["repo"], a["workflow"], t).cron()
                lista = ryhmat.setdefault((a["repo"], a["workflow"]), [])
                if c not in lista:
                    lista.append(c)
        for (repo, wf), crons in sorted(ryhmat.items()):
            rivit.append({"repo": repo, "workflow": wf, "cron": crons, "suunniteltu": True})
        for r in rivit:
            for c in r["cron"]:
                validoi_cron(c)
        return {"_ohje": "GENEROITU – älä muokkaa käsin. Muokkaa config/ajastus_pohja.json; ajojen syyt: "
                         "config/ajosuunnitelma.json. Malliajastin (ops/malliajastin.gs) lukee tämän. Ajat UTC.",
                "omistaja": pohja.get("omistaja", "vappuplays-bit"), "aikavyohyke": "UTC",
                "paivitetty": nyt.strftime("%Y-%m-%dT%H:%M:%SZ"), "ajot": rivit}

    d = koosta(None)
    if len(muotoile(d).encode("utf-8")) > MAX_AJASTUS_TAVUA:
        d = koosta(nyt + dt.timedelta(hours=20))
        d["huom"] = "katkaistu 20 tuntiin (kokoraja)"
    if len(muotoile(d).encode("utf-8")) > MAX_AJASTUS_TAVUA:
        raise RuntimeError("ajastus.json ylittäisi Malliajastimen kokorajan (8 kt) – suunnitelmaa ei tallennettu")
    return d


def arvio_minuutit(pohja: dict, suunnitelma: dict, nyt: dt.datetime) -> dict:
    """Arvio Actions-minuuteista seuraavan 24 tunnin ajoille (kiinteät + suunnitellut) mallikohtaisesti."""
    loppu = nyt + dt.timedelta(hours=24)
    mallit = pohja["suunnittelu"]["mallit"]
    out: dict[str, float] = {}

    def lisaa(repo, wf, n):
        kesto = mallit.get(repo, {}).get("kesto_min", {}).get(wf, 1)
        out[repo] = out.get(repo, 0) + n * kesto

    for r in suunnitelma.get("kiinteat", []):
        lop = min(loppu, _aika(r["asti"])) if r.get("asti") else loppu
        lisaa(r["repo"], r["workflow"], len(cron_ajat(r["cron"], nyt, lop)) if lop > nyt else 0)
    for a in suunnitelma.get("ajot", []):
        if nyt <= _aika(a["aika"]) < loppu:
            lisaa(a["repo"], a["workflow"], 1)
    return {k: round(v) for k, v in sorted(out.items())}


def _vertailtava(d: dict | None, pois: tuple) -> dict | None:
    return None if d is None else {k: v for k, v in d.items() if k not in pois}


def muuttui(vanha_aj: dict | None, uusi_aj: dict, vanha_su: dict | None, uusi_su: dict) -> bool:
    return (_vertailtava(vanha_aj, ("paivitetty",)) != _vertailtava(uusi_aj, ("paivitetty",))
            or _vertailtava(vanha_su, ("paivitetty", "arvio_min_vrk")) != _vertailtava(uusi_su, ("paivitetty", "arvio_min_vrk")))


def muotoile(sisalto: dict) -> str:
    """Luettava JSON: yksi ajo per rivi."""
    head = {k: v for k, v in sisalto.items() if k != "ajot"}
    rivit = ",\n".join("    " + json.dumps(r, ensure_ascii=False) for r in sisalto.get("ajot", []))
    alku = json.dumps(head, ensure_ascii=False, indent=2)[:-2]
    return alku + ',\n  "ajot": [\n' + rivit + ("\n" if rivit else "") + "  ]\n}\n"


# ------------------------------------------------------------------ GitHub (yksi commit, kaksi tiedostoa)

def _gh(method: str, path: str, body: dict | None = None) -> tuple[int, dict]:
    token = os.environ.get("GITHUB_TOKEN")
    req = urllib.request.Request(f"https://api.github.com{path}", method=method,
                                 data=json.dumps(body).encode() if body is not None else None,
                                 headers={"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json",
                                          "X-GitHub-Api-Version": "2022-11-28", "User-Agent": USER_AGENT})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return r.status, json.loads(r.read().decode() or "{}")
    except urllib.error.HTTPError as e:
        try:
            return e.code, json.loads(e.read().decode() or "{}")
        except ValueError:
            return e.code, {}


def lue_github(repo: str, polku: str) -> dict | None:
    st, js = _gh("GET", f"/repos/{repo}/contents/{polku}?ref=main")
    if st == 404:
        return None
    if st != 200:
        raise RuntimeError(f"{polku}: haku epäonnistui (HTTP {st})")
    try:
        return json.loads(base64.b64decode(js["content"]).decode("utf-8"))
    except ValueError:
        return None


class Kilpailutilanne(RuntimeError):
    """main-haara muuttui välissä."""


def commit_github(repo: str, tiedostot: dict[str, str], viesti: str) -> str:
    """Kirjoittaa tiedostot main-haaraan yhtenä committina (Git Data -rajapinta, ei pakotettua päivitystä)."""
    st, ref = _gh("GET", f"/repos/{repo}/git/ref/heads/main")
    if st != 200:
        raise RuntimeError(f"main-haaran luku epäonnistui (HTTP {st})")
    pohja_sha = ref["object"]["sha"]
    st, c = _gh("GET", f"/repos/{repo}/git/commits/{pohja_sha}")
    if st != 200:
        raise RuntimeError(f"commitin luku epäonnistui (HTTP {st})")
    st, t = _gh("POST", f"/repos/{repo}/git/trees", {
        "base_tree": c["tree"]["sha"],
        "tree": [{"path": p, "mode": "100644", "type": "blob", "content": txt} for p, txt in tiedostot.items()]})
    if st != 201:
        raise RuntimeError(f"puun luonti epäonnistui (HTTP {st} {str(t)[:150]})")
    kuka = {"name": "ajosuunnittelija", "email": "ajosuunnittelija@users.noreply.github.com"}
    st, nc = _gh("POST", f"/repos/{repo}/git/commits", {"message": viesti, "tree": t["sha"], "parents": [pohja_sha],
                                                        "author": kuka, "committer": kuka})
    if st != 201:
        raise RuntimeError(f"commitin luonti epäonnistui (HTTP {st} {str(nc)[:150]})")
    st, js = _gh("PATCH", f"/repos/{repo}/git/refs/heads/main", {"sha": nc["sha"], "force": False})
    if st == 422:
        raise Kilpailutilanne(str(js)[:150])
    if st != 200:
        raise RuntimeError(f"main-haaran päivitys epäonnistui (HTTP {st} {str(js)[:150]})")
    return nc["sha"]


# ------------------------------------------------------------------ pääfunktio

def paivita(jalkapallo: list[Ottelu] | None, nyt: dt.datetime | None = None, kirjoita: bool = True,
            loki=print, hae=_hae_json) -> dict:
    """Hakee NHL:n ja CS2:n otteluajat, suunnittelee kaikkien mallien ajot ja kirjoittaa config/ajastus.json
    (Malliajastin) ja config/ajosuunnitelma.json (syyt, historia). GitHub Actionsissa (kirjoita=True) tiedostot
    menevät main-haaraan yhtenä committina rajapinnan kautta, muuten vain paikallisesti. Palauttaa yhteenvedon."""
    nyt = (nyt or dt.datetime.now(UTC)).astimezone(UTC)
    pohja = json.loads(POHJA.read_text(encoding="utf-8"))
    horisontti = float(pohja["suunnittelu"].get("horisontti_h", 36))
    repo = os.environ.get("GITHUB_REPOSITORY")
    gh = bool(kirjoita and repo and os.environ.get("GITHUB_TOKEN"))

    def lue():
        if gh:
            return lue_github(repo, "config/ajastus.json"), lue_github(repo, "config/ajosuunnitelma.json")
        lue_paik = lambda p: json.loads(p.read_text(encoding="utf-8")) if p.exists() else None  # noqa: E731
        return lue_paik(AJASTUS), lue_paik(SUUNNITELMA)

    ottelut: dict[str, list[Ottelu] | None] = {"jalkapallo-malli": jalkapallo}
    for r, fn in (("nhl-malli", nhl_ottelut), ("cs2-malli", cs2_ottelut)):
        try:
            ottelut[r] = fn(nyt, horisontti, hae)
        except Exception as e:  # noqa: BLE001
            loki(f"suunnittelu: {r} otteluajat epäonnistui: {type(e).__name__}: {e}")
            ottelut[r] = None
    for yritys in range(3):
        vanha_aj, vanha_su = lue()
        su = rakenna(pohja, vanha_su, ottelut, nyt)
        aj = ajastus_tiedosto(pohja, su, nyt)
        m = muuttui(vanha_aj, aj, vanha_su, su)
        if not (m and gh):
            break
        yht = yhteenveto(su, nyt)
        viesti = (f"Ajosuunnitelma {nyt:%d.%m. %H.%M} UTC: seuraavat 24 h "
                  + ", ".join(f"{MALLIEN_NIMET.get(k, k)} {v}" for k, v in yht["tulevat"].items()))
        try:
            commit_github(repo, {"config/ajastus.json": muotoile(aj), "config/ajosuunnitelma.json": muotoile(su)},
                          viesti)
            break
        except Kilpailutilanne:
            if yritys == 2:
                raise
            loki("suunnittelu: main-haara muuttui välissä – luetaan uudelleen")
    if m and kirjoita:
        AJASTUS.write_text(muotoile(aj), encoding="utf-8")
        SUUNNITELMA.write_text(muotoile(su), encoding="utf-8")
    yht = yhteenveto(su, nyt)
    yht.update({"muuttui": m, "ottelut": {k: (None if v is None else len(v)) for k, v in ottelut.items()},
                "ajastus_tavua": len(muotoile(aj).encode("utf-8")), "paivitetty": su["paivitetty"]})
    loki(f"suunnittelu: {'päivitetty' if m else 'ei muutoksia'}; ottelut {yht['ottelut']}; "
         f"seuraavat 24 h {yht['tulevat']}; arvio {su['arvio_min_vrk']} min/vrk; ajastus.json {yht['ajastus_tavua']} t"
         + (f"; huomiot {su['huomiot']}" if su["huomiot"] else ""))
    return yht


def yhteenveto(suunnitelma: dict, nyt: dt.datetime, tunnit: float = 24) -> dict:
    """Seuraavan vuorokauden ajot malleittain (Telegram ja tila.json)."""
    loppu = nyt + dt.timedelta(hours=tunnit)
    lista: dict[str, list[dict]] = {}
    for r in suunnitelma.get("kiinteat", []):
        lop = min(loppu, _aika(r["asti"])) if r.get("asti") else loppu
        for t in (cron_ajat(r["cron"], nyt, lop) if lop > nyt else []):
            lista.setdefault(r["repo"], []).append({"aika": t.strftime("%Y-%m-%dT%H:%MZ"), "klo": _klo(t),
                                                    "workflow": r["workflow"], "syyt": [r.get("syy", "kiinteä ajo")]})
    for a in suunnitelma.get("ajot", []):
        t = _aika(a["aika"])
        if nyt <= t < loppu:
            lista.setdefault(a["repo"], []).append({"aika": a["aika"], "klo": a.get("klo") or _klo(t),
                                                    "workflow": a["workflow"], "syyt": a.get("syyt", [])})
    for v in lista.values():
        v.sort(key=lambda x: x["aika"])
    return {"tulevat": {k: len(v) for k, v in sorted(lista.items())}, "lista": lista,
            "huomiot": suunnitelma.get("huomiot", {}), "arvio_min_vrk": suunnitelma.get("arvio_min_vrk", {})}
