"""Ohjauspaneelin tila: data/tila.json jokaisen ajon lopussa.

Kontrollointisivu lukee tiedoston data-haarasta. Siinä on ajon tulos ja vaiheet, lokin varoitusrivit, päivän
ottelut ja arvovedot, paperivetojen seuranta (nykyinen malliversio) ja repon viimeisimmät GitHub-ajot.
Virhe tässä moduulissa ei koskaan kaada varsinaista ajoa.
"""
from __future__ import annotations

import datetime as dt
import json
import math
import os
import re
import sys
import time
import traceback

import numpy as np
import pandas as pd

from . import report, store
from .config import DATA_DIR, LEAGUES, MODEL_VERSION

SKEEMA = 1
MALLI, NIMI = "jalkapallo", "Jalkapallo"
TIEDOSTO = "tila.json"
# Lokirivit, jotka nostetaan paneeliin (kaikki muu tuloste jää vain GitHubin lokiin)
_VAROITUS = re.compile(r"epäonnistu|VIRHE|estetty|^\s*[\w.]*(Error|Exception)\b", re.I)


class Kirjuri:
    """Kopioi tulosteen sellaisenaan ja poimii varoitus- ja virherivit talteen (enintään 40 erilaista)."""

    def __init__(self, stream, yhteiset: dict):
        self._s = stream
        self._buf = ""
        self._y = yhteiset

    def write(self, s):
        self._s.write(s)
        self._buf += s
        while "\n" in self._buf:
            line, self._buf = self._buf.split("\n", 1)
            line = line.strip()
            if line and _VAROITUS.search(line):
                rivit = self._y["rivit"]
                if line[:300] not in rivit:
                    if len(rivit) < 40:
                        rivit.append(line[:300])
                    else:
                        self._y["lisaa"] += 1
        return len(s)

    def flush(self):
        self._s.flush()

    def __getattr__(self, name):
        return getattr(self._s, name)


def aloita() -> dict:
    """Kytkee lokin poiminnan päälle. Palauttaa kontekstin, johon ajo kirjaa vaiheensa."""
    y = {"rivit": [], "lisaa": 0}
    ctx = {"alku": time.time(), "alku_utc": dt.datetime.now(dt.timezone.utc), "loki": y, "vaiheet": [],
           "liput": [], "luvut": {}, "res": None}
    try:
        sys.stdout = Kirjuri(sys.stdout, y)
        sys.stderr = Kirjuri(sys.stderr, y)
    except Exception:  # noqa: BLE001
        pass
    return ctx


def vaihe(ctx: dict, nimi: str, ok: bool, viesti: str | None = None) -> None:
    ctx.setdefault("vaiheet", []).append({"nimi": nimi, "tila": "ok" if ok else "virhe",
                                         "viesti": (viesti or "")[:300] or None})


# ---------------------------------------------------------------- apurit

def _puhdas(x):
    """JSON-kelpoinen arvo: NaN/inf -> None, numpy -> python, ajat ISO-muotoon (UTC)."""
    if x is None or isinstance(x, (bool, str)):
        return x
    if isinstance(x, (np.bool_,)):
        return bool(x)
    if isinstance(x, (int, np.integer)):
        return int(x)
    if isinstance(x, (float, np.floating)):
        x = float(x)
        return None if math.isnan(x) or math.isinf(x) else round(x, 6)
    if isinstance(x, (pd.Timestamp, dt.datetime, np.datetime64)):
        return aika(x)
    if isinstance(x, dict):
        return {str(k): _puhdas(v) for k, v in x.items()}
    if isinstance(x, (list, tuple, set)):
        return [_puhdas(v) for v in x]
    try:
        if pd.isna(x):
            return None
    except (TypeError, ValueError):
        pass
    return str(x)


def aika(x) -> str | None:
    """Mikä tahansa aika -> 'YYYY-MM-DDTHH:MM:SSZ' (naiivi aika tulkitaan UTC:ksi)."""
    try:
        t = pd.Timestamp(x)
    except (TypeError, ValueError):
        return None
    if pd.isna(t):
        return None
    t = t.tz_localize("UTC") if t.tzinfo is None else t.tz_convert("UTC")
    return t.strftime("%Y-%m-%dT%H:%M:%SZ")


def _num(x, nd=4):
    try:
        v = float(x)
    except (TypeError, ValueError):
        return None
    return None if math.isnan(v) or math.isinf(v) else round(v, nd)


def _int(x):
    v = _num(x, 0)
    return None if v is None else int(v)


def _txt(x):
    return None if x is None or (isinstance(x, float) and x != x) or str(x) in ("nan", "None", "") else str(x)


def edellinen() -> dict:
    try:
        return json.loads((DATA_DIR / TIEDOSTO).read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return {}


def historia(n: int = 40) -> tuple[list, str | None]:
    """Repon viimeisimmät GitHub-ajot (vaatii työnkululle oikeuden actions: read)."""
    repo, token = os.environ.get("GITHUB_REPOSITORY"), os.environ.get("GITHUB_TOKEN")
    if not repo or not token:
        return [], "ei GitHub-ympäristöä"
    try:
        import requests
        r = requests.get(f"https://api.github.com/repos/{repo}/actions/runs", params={"per_page": n}, timeout=20,
                         headers={"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json",
                                  "X-GitHub-Api-Version": "2022-11-28"})
        if r.status_code != 200:
            return [], f"HTTP {r.status_code}"
        out = []
        for w in r.json().get("workflow_runs", []):
            out.append({"id": w.get("id"), "nimi": w.get("name"), "tapahtuma": w.get("event"),
                        "tila": w.get("status"), "tulos": w.get("conclusion"), "luotu": w.get("created_at"),
                        "alku": w.get("run_started_at"), "paivitetty": w.get("updated_at"), "url": w.get("html_url")})
        return out, None
    except Exception as e:  # noqa: BLE001
        return [], str(e)[:200]


def _ajo(ctx: dict, kesto_s: float) -> dict:
    srv = os.environ.get("GITHUB_SERVER_URL", "https://github.com")
    repo, rid = os.environ.get("GITHUB_REPOSITORY"), os.environ.get("GITHUB_RUN_ID")
    virhe = any(v["tila"] == "virhe" for v in ctx["vaiheet"])
    return {"tyonkulku": os.environ.get("GITHUB_WORKFLOW") or "paikallinen",
            "tapahtuma": os.environ.get("GITHUB_EVENT_NAME"), "run_id": _int(rid),
            "url": f"{srv}/{repo}/actions/runs/{rid}" if repo and rid else None, "liput": ctx["liput"],
            "alku": aika(ctx["alku_utc"]), "kesto_s": round(kesto_s, 1),
            "tulos": "virhe" if virhe else ("varoituksia" if ctx["loki"]["rivit"] else "ok")}


def _tulevat(rivit: list, nyt: pd.Timestamp) -> list:
    out = []
    for r in rivit or []:
        try:
            if pd.Timestamp(r.get("alku")) > nyt:
                out.append(r)
        except (TypeError, ValueError):
            continue
    return out


# ---------------------------------------------------------------- jalkapallokohtaiset

def _sarja(code) -> str | None:
    c = _txt(code)
    return LEAGUES.get(c, {}).get("nimi", c) if c else None


def kortti(r: dict) -> dict:
    player = str(r.get("market", "")).startswith("player_")
    lo = r.get("lineup_ok")
    huom = None
    if player and lo is not None and lo == lo:
        huom = "kokoonpano vahvistettu" if bool(lo) else "kokoonpano vahvistamatta"
    try:
        valinta = report.pick_text(r)
    except Exception:  # noqa: BLE001
        valinta = f"{r.get('selection')} {r.get('line')}"
    return {"ottelu": f"{r.get('home_name')}–{r.get('away_name')}", "sarja": _sarja(r.get("league")),
            "alku": aika(r.get("start")), "markkina": report.MARKET_FI.get(r.get("market"), r.get("market")),
            "valinta": valinta, "kerroin": _num(r.get("odds"), 2), "alin": _num(r.get("min_odds"), 2),
            "panos_u": _num(r.get("stake_u"), 2), "arvio": _int(r.get("rating")), "ev": _num(r.get("ev")),
            "p": _num(r.get("p_final")), "p_malli": _num(r.get("p_model")), "p_kirja": _num(r.get("p_book")), "kirja": _txt(r.get("book")) or "unibet", "huom": huom}


HYLATYT_MAX = 10


def syyt(r: dict) -> list[str]:
    """Miksi kohde ei kelpaa vedoksi (samat säännöt kuin market.value_table)."""
    from . import market
    m = str(r.get("market"))
    thr = market.EV_THRESHOLD.get(m, market.EV_DEFAULT)
    cap = market.MAX_GAP.get(m, market.MAX_GAP_DEFAULT)
    out = []
    try:
        ev, odds, p = float(r["ev"]), float(r["odds"]), float(r["p_final"])
        pm, pb = float(r["p_model"]), float(r["p_book"])
    except (KeyError, TypeError, ValueError):
        return ["arvio jäi alle 7"]
    gap = pm - pb
    if ev < thr:
        mo = _num(r.get("min_odds"), 2)
        out.append(f"EV {100 * ev:+.1f} % on alle kynnyksen {100 * thr:.0f} %"
                   + (f" (kelpaisi kertoimella {mo:.2f} tai yli)" if mo and mo < 50 else ""))
    if odds > market.MAX_ODDS:
        out.append(f"kerroin {odds:.2f} on yli rajan {market.MAX_ODDS:.2f}")
    if p <= market.MIN_P:
        out.append(f"osuma {100 * p:.0f} %, pitää olla yli {100 * market.MIN_P:.0f} %")
    if abs(gap) > cap:
        out.append(f"malli {100 * pm:.0f} % vs kirja {100 * pb:.0f} %: ero {100 * gap:+.0f} pp, sallittu ±{100 * cap:.0f} pp"
                   " (näin iso ero kertoo yleensä mallilta puuttuvasta tiedosta)")
    if not (0.03 <= pm <= 0.97) or ev > market.MAX_SANE_EV:
        out.append("epäuskottava luku (todennäköisyys äärilaidalla tai EV yli 35 %): todennäköinen datavirhe")
    return out or ["arvio jäi alle 7"]


def hylatyt(V: pd.DataFrame) -> list[dict]:
    """Kohteet, joista malli pitää (mallin oma EV > 0), mutta jotka eivät ole vetoja. Ei pelaajamarkkinoita."""
    if V is None or not len(V) or "value" not in V.columns:
        return []
    evm = pd.to_numeric(V["ev_model"] if "ev_model" in V.columns else V["ev"], errors="coerce")
    h = V[(~V["value"].astype(bool)) & (evm > 0) & ~V["market"].astype(str).str.startswith("player_")].copy()
    # Käyttäjän rajaus 6.12.: vain kertoimet 1,50–2,50 ja osuma yli 50 % (muuten veto olisi ok, mutta esim. EV
    # ei riitä tai ero kirjaan on liian iso).
    h = h[pd.to_numeric(h["odds"], errors="coerce").between(1.50, 2.50)
          & (pd.to_numeric(h["p_final"], errors="coerce") > 0.5)
          & (pd.to_numeric(h["ev"], errors="coerce") > 0)]
    if not len(h):
        return []
    sort = [c for c in ("rating", "ev") if c in h.columns]
    h = h.sort_values(sort, ascending=False)
    kl = [c for c in ("event_id", "market") if c in h.columns]
    if kl:
        h = h.drop_duplicates(kl)
    out = []
    for r in h.head(HYLATYT_MAX).to_dict("records"):
        k = kortti(r)
        k["syyt"] = syyt(r)
        out.append(k)
    return out


def _paperivedot() -> dict:
    from . import bets
    B = store.read(bets.LOG)
    s = bets.summary()
    yht = {"kirjattu": s.get("n_logged", 0), "ratkaistu": s.get("n_settled", 0), "voitot": s.get("wins"),
           "tulos_u": s.get("profit_u"), "panokset_u": s.get("staked_u"), "roi": s.get("roi"),
           "clv_ka": s.get("mean_clv"), "clv_n": s.get("n_clv"), "clv_pos": s.get("clv_positive_share")}
    out = {"versio": MODEL_VERSION, "yhteenveto": yht, "avoimet": [], "ratkaistut": []}
    if B is None or B.empty or "model_version" not in B.columns:
        return out
    b = B[B["model_version"].astype(str) == MODEL_VERSION].copy()
    if "result" not in b.columns:
        b["result"] = None
    b["_alku"] = pd.to_datetime(b["start"], utc=True, errors="coerce")
    rows = []
    for r in b.sort_values("_alku").to_dict("records"):
        k = kortti(r)
        k.update({"kirjattu": aika(r.get("logged_utc")), "sulku": _num(r.get("close_odds"), 2),
                  "clv": _num(r.get("clv")), "tulos": _txt(r.get("result")), "tulos_u": _num(r.get("profit_u"), 2)})
        rows.append(k)
    out["avoimet"] = [k for k in rows if not k["tulos"]][:30]
    out["ratkaistut"] = [k for k in rows if k["tulos"]][-25:][::-1]
    return out


def _data() -> list:
    out = []
    try:
        f = DATA_DIR / "hist" / "matches.parquet"
        m = pd.read_parquet(f, columns=["date"]) if f.exists() else None
        if m is not None and len(m):
            out.append({"nimi": "football-data.co.uk: viimeisin ottelu", "viimeisin": aika(m["date"].max()),
                        "ika_varoitus_h": 24 * 6})
    except Exception:  # noqa: BLE001
        pass
    try:
        e = store.read("hist/espn_events")
        if e is not None and len(e) and "start" in e.columns:
            if "completed" in e.columns:
                e = e[e["completed"].fillna(False).astype(bool)]
            t = pd.to_datetime(e["start"], utc=True, errors="coerce")
            t = t[t <= pd.Timestamp.now(tz="UTC")]
            if len(t):
                out.append({"nimi": "ESPN: viimeisin pelaajadata", "viimeisin": aika(t.max()), "ika_varoitus_h": 72})
    except Exception:  # noqa: BLE001
        pass
    return out


def tallenna(ctx: dict) -> None:
    """Kirjoittaa data/tila.json. Kutsutaan ajon lopussa (myös virheen jälkeen)."""
    try:
        nyt = pd.Timestamp.now(tz="UTC")
        ed = edellinen()
        V, P = ctx.get("value"), ctx.get("pred")
        tila = {"skeema": SKEEMA, "malli": MALLI, "nimi": NIMI, "versio": MODEL_VERSION, "paivitetty": aika(nyt),
                "ajo": _ajo(ctx, time.time() - ctx["alku"]), "vaiheet": ctx["vaiheet"],
                "varoitukset": ctx["loki"]["rivit"], "varoituksia_lisaa": ctx["loki"]["lisaa"], "luvut": ctx["luvut"]}
        if isinstance(V, pd.DataFrame) and isinstance(P, pd.DataFrame):
            ott = []
            if len(P):
                P = P.assign(_t=pd.to_datetime(P["start"], utc=True, errors="coerce")).sort_values("_t")
                for g in P.to_dict("records"):
                    ott.append({"ottelu": f"{g.get('home_name')}–{g.get('away_name')}", "alku": aika(g.get("start")),
                                "sarja": _sarja(g.get("league")),
                                "lisa": " · ".join(x for x in (
                                    f"kulmat {g['corners_mu_h']:.1f}–{g['corners_mu_a']:.1f}"
                                    if _num(g.get("corners_mu_h")) is not None else None,
                                    f"SOT {g['sot_mu_h']:.1f}–{g['sot_mu_a']:.1f}"
                                    if _num(g.get("sot_mu_h")) is not None else None) if x) or None})
            vv = V[V["value"]] if len(V) and "value" in V.columns else V.iloc[0:0]
            vedot = [kortti(r) for r in vv.sort_values(["rating", "ev"], ascending=False).to_dict("records")]
            ehd = V.iloc[0:0]
            if len(V) and "value" in V.columns:
                ehd = V[(~V["value"]) & (V["odds"] <= 2.50) & (V["p_final"] > 0.5) & (V["ev"] > 0)
                        & ~V["market"].astype(str).str.startswith("player_")]     # vain joukkuevedot
                ehd = ehd.sort_values(["rating", "ev"], ascending=False).head(6)
            tila.update({"ennuste_aika": aika(nyt), "ottelut": _tulevat(ott, nyt)[:40],
                         "vedot": _tulevat(vedot, nyt),
                         "ehdokkaat": _tulevat([kortti(r) for r in ehd.to_dict("records")], nyt),
                         "hylatyt": _tulevat(hylatyt(V), nyt)})
        else:
            tila.update({"ennuste_aika": ed.get("ennuste_aika"), "ottelut": _tulevat(ed.get("ottelut"), nyt),
                         "vedot": _tulevat(ed.get("vedot"), nyt), "ehdokkaat": _tulevat(ed.get("ehdokkaat"), nyt),
                         "hylatyt": _tulevat(ed.get("hylatyt"), nyt)})
        try:
            tila["paperivedot"] = _paperivedot()
        except Exception as e:  # noqa: BLE001
            tila["paperivedot"] = {"virhe": str(e)[:200]}
        # Arviointi (vedot, varjovedot, linjaliike, tarkkuus): tämä ajo tai edellinen (arviointi.py)
        tila["arviointi"] = ctx.get("arviointi") or (ed.get("arviointi") if isinstance(ed, dict) else None)
        tila["data"] = _data()
        try:
            # Kaikkien mallien yhteinen aikataulu (Malliajastin lukee saman tiedoston): paneeli laskee siitä
            # odotetut ajot ja seuraavan ajon jokaiselle mallille.
            from .config import ROOT
            tila["ajastus"] = json.loads((ROOT / "config" / "ajastus.json").read_text(encoding="utf-8"))
        except Exception as e:  # noqa: BLE001
            tila["ajastus"] = {"virhe": str(e)[:200]}
        # Ajosuunnittelijan yhteenveto tältä ajolta (fbmodel/suunnittelu.py): seuraavan vuorokauden ajot malleittain
        tila["suunnitelma"] = ctx.get("suunnitelma") or (ed.get("suunnitelma") if isinstance(ed, dict) else None)
        repo = os.environ.get("GITHUB_REPOSITORY", "vappuplays-bit/jalkapallo-malli")
        tila["raportti_url"] = f"https://github.com/{repo}/blob/data/reports/viimeisin.md"
        tila["ajohistoria"], tila["ajohistoria_virhe"] = historia()
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        (DATA_DIR / TIEDOSTO).write_text(json.dumps(_puhdas(tila), ensure_ascii=False, indent=1, allow_nan=False),
                                         encoding="utf-8")
        print(f"tila.json kirjoitettu ({len(tila.get('vedot') or [])} vetoa, {len(tila['varoitukset'])} varoitusta)",
              flush=True)
    except Exception:  # noqa: BLE001
        print("tila.json epäonnistui (ajo itse jatkuu):", flush=True)
        traceback.print_exc()
