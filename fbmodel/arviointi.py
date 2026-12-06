"""Mallin arviointi: oikeat vedot, varjovedot ja linjaliiketesti.

Sama tiedosto kaikissa malleissa (nhl-malli, jalkapallo-malli, cs2-malli). Tulos tallentuu tila.json-tiedostoon
(arviointi) ja kerran viikossa Telegramiin (viikkoraportti, telegram.py).

Varjovedot ovat lähes-vetoja: malli näkee arvoa, mutta jokin sääntö ei täyty (arvio 4–6). Niitä ei lähetetä eikä
lyödä, mutta niiden sulkukerroin (CLV) ja tulos kirjataan samalla tavalla kuin oikeiden vetojen
(logs/shadow_bets). Näin tieto mallin edusta kertyy moninkertaisesti nopeammin kuin harvoista oikeista vedoista,
eikä oikeiden vetojen sääntöjä tarvitse löysentää.

Linjaliiketesti: kun malli eroaa vedonvälittäjästä, liikkuuko kerroin ennen ottelun alkua mallin suuntaan?
Jos liikkuu, malli tietää jotain, mitä markkina ei vielä ole hinnoitellut.
"""
from __future__ import annotations

import numpy as np
import pandas as pd

VARJO_LOG = "logs/shadow_bets"
VARJO_MIN_ARVIO = 4
ISO_ERO = 0.03          # linjaliiketesti: vain rivit, joissa malli ja kirja eroavat yli 3 pp


def varjoehdokkaat(value: pd.DataFrame | None) -> pd.DataFrame | None:
    """Arvovetotaulukko, jossa value-sarake on korvattu varjoehdolla ja panos on 1 U.

    Varjoveto = ei arvoveto, mutta arvio vähintään 4, kerroin enintään 2,50, osuma yli 50 % ja EV positiivinen.
    Pelaajamarkkinat eivät ole mukana (vain joukkue- ja ottelumarkkinat)."""
    if value is None or not len(value) or "value" not in value.columns:
        return value
    v = value.copy()
    ehto = ~v["value"].astype(bool)
    for col, f in (("rating", lambda s: s >= VARJO_MIN_ARVIO), ("odds", lambda s: (s >= 1.50) & (s <= 2.50)),
                   ("p_final", lambda s: s > 0.5), ("ev", lambda s: s > 0)):
        if col in v.columns:
            ehto &= f(pd.to_numeric(v[col], errors="coerce")).fillna(False).astype(bool)
        elif col == "rating":
            ehto &= False
    if "market" in v.columns:
        ehto &= ~v["market"].astype(str).str.startswith("player_")
    v["value"] = ehto.astype(bool)
    v["stake_u"] = 1.0
    return v


def _aika(s: pd.Series) -> pd.Series:
    t = pd.to_datetime(s, errors="coerce", utc=True)
    return t


def vetotilasto(b: pd.DataFrame | None, versio: str | None = None, alku: pd.Timestamp | None = None) -> dict:
    """Kirjatut, ratkaistut, voitot ja tappiot, tulos, ROI ja CLV (Unibet, Polymarket, Pinnacle)."""
    if b is None or not len(b):
        return {"kirjattu": 0, "ratkaistu": 0}
    b = b.copy()
    if versio is not None and "model_version" in b.columns:
        b = b[b["model_version"].astype(str) == str(versio)]
    if alku is not None and "logged_utc" in b.columns:
        b = b[_aika(b["logged_utc"]) >= alku]
    out: dict = {"kirjattu": int(len(b)), "ratkaistu": 0}
    if not len(b):
        return out
    if "result" in b.columns:
        s = b[b["result"].notna() & (b["result"].astype(str) != "")]
        if len(s):
            panos = float(pd.to_numeric(s["stake_u"], errors="coerce").fillna(0).sum()) if "stake_u" in s else 0.0
            tulos = float(pd.to_numeric(s["profit_u"], errors="coerce").fillna(0).sum()) if "profit_u" in s else 0.0
            out.update({"ratkaistu": int(len(s)), "voitot": int((s["result"] == "win").sum()),
                        "tappiot": int((s["result"] == "loss").sum()), "tulos_u": round(tulos, 2),
                        "panokset_u": round(panos, 2), "roi": round(tulos / panos, 4) if panos else None})
    for col in ("clv", "clv_pm", "clv_pin"):
        if col in b.columns:
            x = pd.to_numeric(b[col], errors="coerce").replace([np.inf, -np.inf], np.nan).dropna()
            if len(x):
                out[f"{col}_ka"] = round(float(x.mean()), 4)
                out[f"{col}_n"] = int(len(x))
                out[f"{col}_pos"] = round(float((x > 0).mean()), 3)
    return out


RYHMAT = {
    "ml": "voittaja", "reg_1x2": "voittaja", "1x2": "voittaja", "match_winner": "voittaja", "puckline": "tasoitus",
    "total": "maalit", "total_reg": "maalit", "team_total": "joukkueen maalit", "p1_total": "1. erä",
    "btts": "molemmat maalintekijät",
}


def _ryhma(m: str) -> str:
    m = str(m)
    if m in RYHMAT:
        return RYHMAT[m]
    for avain, nimi in (("corner", "kulmat"), ("sot", "vedot maalia kohti"), ("shot", "laukaukset"),
                        ("goal", "maalit"), ("card", "kortit"), ("map", "kartat"), ("round", "kierrokset")):
        if avain in m:
            return nimi
    return m


def linjaliike(lm: pd.DataFrame | None, alku: pd.Timestamp | None = None, raja: float = ISO_ERO) -> dict:
    """Ensimmäinen havainto per vaihtoehto: kun |malli − kirja| > raja, kuinka paljon sulkuhinta liikkui mallin
    suuntaan (prosenttiyksikköä, positiivinen = mallin suuntaan) ja kuinka suuri osa liikkeistä meni sinne."""
    if lm is None or not len(lm) or not {"edge", "move"} <= set(lm.columns):
        return {}
    d = lm.copy()
    if "snap_utc" in d.columns:
        d["_t"] = _aika(d["snap_utc"])
        if alku is not None:
            d = d[d["_t"] >= alku]
        d = d.sort_values("_t")
    if "outcome_id" in d.columns:
        d = d.groupby("outcome_id", sort=False).head(1)
    d = d.assign(edge=pd.to_numeric(d["edge"], errors="coerce"), move=pd.to_numeric(d["move"], errors="coerce"))
    d = d.dropna(subset=["edge", "move"])
    if not len(d):
        return {}

    def tilasto(x: pd.DataFrame) -> dict:
        iso = x[x["edge"].abs() > raja]
        liike = iso["move"] * np.sign(iso["edge"])
        nz = liike[liike != 0]
        kulma = None
        if len(x) >= 30 and float(x["edge"].std()) > 0:
            kulma = round(float(np.polyfit(x["edge"], x["move"], 1)[0]), 3)
        return {"n": int(len(x)), "n_iso": int(len(iso)),
                "kohti_pp": round(float(liike.mean()) * 100, 2) if len(iso) else None,
                "osuus": round(float((nz > 0).mean()), 3) if len(nz) else None, "kulma": kulma}

    out = {"kaikki": tilasto(d)}
    if "market" in d.columns:
        ryhmat = d["market"].map(_ryhma)
        for nimi, n in ryhmat.value_counts().head(6).items():
            if n >= 20:
                out[nimi] = tilasto(d[ryhmat == nimi])
    return out


def arvioi(vedot: pd.DataFrame | None, varjo: pd.DataFrame | None, versio: str, lm: pd.DataFrame | None = None,
           nyt: pd.Timestamp | None = None, lisa: dict | None = None) -> dict:
    """Koko arviointi tila.json-tiedostoon: vedot ja varjovedot (7 pv ja koko versio), linjaliike (7 pv ja
    kaikki), mallikohtaiset lisät (esim. NHL:n ennustetarkkuus)."""
    nyt = nyt or pd.Timestamp.now(tz="UTC")
    viikko = nyt - pd.Timedelta(days=7)
    out = {
        "paivitetty": nyt.strftime("%Y-%m-%dT%H:%M:%SZ"), "versio": versio,
        "vedot": {"7pv": vetotilasto(vedot, versio, viikko), "kaikki": vetotilasto(vedot, versio)},
        "varjovedot": {"7pv": vetotilasto(varjo, None, viikko), "kaikki": vetotilasto(varjo)},
        "linjaliike": {"7pv": linjaliike(lm, viikko), "kaikki": linjaliike(lm)},
    }
    if lisa:
        out.update(lisa)
    out["tulkinta"] = tulkinta(out)
    return out


def tulkinta(a: dict) -> str:
    """Yhden lauseen rehellinen tulkinta: otoskoko ensin, sitten CLV ja linjaliike."""
    osat = []
    for nimi, d in (("Varjovedot", a.get("varjovedot", {}).get("kaikki", {})),
                    ("Vedot", a.get("vedot", {}).get("kaikki", {}))):
        for col, kirja in (("clv_pin", "Pinnacle"), ("clv_pm", "Polymarket"), ("clv", "Unibet")):
            n = d.get(f"{col}_n") or 0
            if not n:
                continue
            ka = d.get(f"{col}_ka") or 0.0
            if n < 30:
                osat.append(f"{nimi}: CLV {ka * 100:+.1f} % ({kirja}) vasta {n} vedosta – liian pieni otos")
            elif ka > 0.01:
                osat.append(f"{nimi}: CLV {ka * 100:+.1f} % ({kirja}, n={n}) – lupaava merkki edusta")
            elif ka < -0.01:
                osat.append(f"{nimi}: CLV {ka * 100:+.1f} % ({kirja}, n={n}) – malli häviää sulkulinjalle")
            else:
                osat.append(f"{nimi}: CLV {ka * 100:+.1f} % ({kirja}, n={n}) – ei selvää etua kumpaankaan suuntaan")
            break
    ll = a.get("linjaliike", {}).get("kaikki", {}).get("kaikki") or {}
    if ll.get("n_iso"):
        k = ll.get("kohti_pp")
        suunta = "mallin suuntaan" if (k or 0) > 0 else "mallia vastaan"
        osat.append(f"linjat liikkuvat keskimäärin {abs(k or 0):.2f} pp {suunta} (n={ll['n_iso']})")
    return "; ".join(osat) if osat else "Ei vielä dataa arviointiin."


def linjaliike_snapeista(snaps: pd.DataFrame | None, closes: pd.DataFrame | None) -> pd.DataFrame | None:
    """Linjaliiketestin rivit mallin tallennetuista todennäköisyyksistä (logs/model_snaps) ja sulkukertoimista
    (logs/odds/close_*), yhdistettynä vaihtoehdon tunnisteella (outcome_id):
    edge = mallin lopullinen todennäköisyys − kirjan marginaaliton todennäköisyys ajohetkellä,
    move = kirjan marginaaliton sulkutodennäköisyys − kirja ajohetkellä."""
    if snaps is None or closes is None or not len(snaps) or not len(closes):
        return None
    if not {"outcome_id", "bet_offer_id", "odds"} <= set(closes.columns):
        return None
    c = closes.copy()
    if "snap_utc" in c.columns:
        c = c.sort_values("snap_utc")
    c = c.groupby("outcome_id").tail(1)
    c["imp"] = 1.0 / pd.to_numeric(c["odds"], errors="coerce")
    c["p_close"] = c["imp"] / c.groupby("bet_offer_id")["imp"].transform("sum")
    s = snaps.dropna(subset=["p_final", "p_book"]).copy()
    s = s.merge(c[["outcome_id", "p_close"]], on="outcome_id", how="inner")
    if not len(s):
        return None
    s["edge"] = pd.to_numeric(s["p_final"], errors="coerce") - pd.to_numeric(s["p_book"], errors="coerce")
    s["move"] = s["p_close"] - pd.to_numeric(s["p_book"], errors="coerce")
    return s
