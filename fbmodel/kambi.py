"""Unibet (Kambi) -kertoimet julkisesta JSON-syötteestä. Ei avainta.

Jalkapallossa Kambi tarjoaa ottelukohtaisesti satoja markkinoita: 1X2, maalit, kulmat (yhteensä, joukkue,
tasoitus), laukaukset ja laukaukset maalia kohti (ottelu, joukkue) sekä pelaajien laukaus- ja SOT-linjat.
Kertoimet ja linjat ovat syötteessä tuhannesosina (1720 -> 1.72, 9500 -> 9.5).

Luokittelu tehdään kriteerin englanninkielisestä nimestä, occurrenceType-kentästä ja tarjoustyypistä.
Tunnistamattomat kriteerit tallennetaan erikseen (logs/kambi_unknown), jotta uudet markkinat huomataan.
"""
from __future__ import annotations

import datetime as dt
import re
import time
import unicodedata

import pandas as pd

from . import http
from .config import LEAGUES

API = "https://eu-offering-api.kambicdn.com/offering/v2018"
OFFERINGS = {"ubse": {"lang": "en_GB", "market": "SE"}}

# Sarjojen polut, jos ryhmäpuusta ei löydy osumaa (Kambin termKey-muoto)
FALLBACK_PATHS = {
    "E0": "football/england/premier_league", "E1": "football/england/the_championship",
    "E2": "football/england/league_one", "E3": "football/england/league_two",
    "SC0": "football/scotland/scottish_premiership", "D1": "football/germany/bundesliga",
    "D2": "football/germany/2__bundesliga", "I1": "football/italy/serie_a", "I2": "football/italy/serie_b",
    "SP1": "football/spain/la_liga", "SP2": "football/spain/la_liga_2", "F1": "football/france/ligue_1",
    "F2": "football/france/ligue_2", "N1": "football/netherlands/eredivisie",
    "B1": "football/belgium/jupiler_pro_league", "P1": "football/portugal/primeira_liga",
    "T1": "football/turkey/super_lig", "G1": "football/greece/super_league",
}

EXCLUDE = re.compile(r"1st half|2nd half|first half|second half|half time|halftime|minute|\d+:\d+|interval|period|"
                     r"race to|first corner|last corner|next corner|odd/even|odd or even|in a row|each half|"
                     r"both halves|both teams|exact|\bwinner\b|& |\+ |combo|specials?|outside the box|inside the box|"
                     r"header|woodwork|penalt|booking|card|foul|offside|throw|goal kick|tackle|pass|save|assist|"
                     r"first goalscorer|anytime|to score|goalscorer|scorecast|wincast", re.I)


def norm(s: str | None) -> str:
    if not s:
        return ""
    s = unicodedata.normalize("NFKD", s).encode("ascii", "ignore").decode()
    s = re.sub(r"[^a-z0-9 ]", " ", s.lower())
    return re.sub(r"\s+", " ", s).strip()


def classify(label: str, occurrence: str | None, lifetime: str | None, bo_type: str | None,
             out_types: set[str]) -> str | None:
    """Palauttaa markkinan avaimen tai None. Vain koko ottelun (90 min + lisäaika) markkinat."""
    lab = (label or "").lower()
    bot = (bo_type or "").lower()
    occ = (occurrence or "").upper()
    if lifetime and lifetime not in ("FULL_TIME", "FULL_TIME_EXCLUDING_OVERTIME"):
        return None
    is_player = "player" in bot or "player" in lab
    # aikavälit (esim. 'Interval - 0:00-14:59'), puoliajat ja erikoislaukaukset eivät ole koko ottelun markkinoita
    if re.search(r"interval|\d+:\d+|minute|1st half|2nd half|first half|second half|half time|halftime", lab):
        return None
    if re.search(r"head(ed|er)|outside the box|inside the box|woodwork|free kick|penalt", lab):
        return None
    if "corner" in lab or occ == "CORNERS":
        if re.search(r"1st half|2nd half|first half|second half|minute|\d+:\d+|race|first corner|last corner|"
                     r"next corner|odd|even|in a row|each half|both", lab):
            return None
        if "handicap" in lab:
            # Kambin 'Corners 3-Way Handicap': 1/X/2, sama kotijoukkueen tasoitus kaikilla vaihtoehdoilla
            return "corners_hcp3" if "OT_CROSS" in out_types else "corners_hcp"
        if "most corners" in lab or ({"OT_ONE", "OT_TWO"} <= out_types and "over" not in lab):
            return "corners_1x2"
        if {"OT_OVER", "OT_UNDER"} & out_types:
            if re.search(r"\bby\b", lab) or " - " in lab and "total corners" not in lab.split(" - ")[0]:
                return "corners_team"
            return "corners_total"
        return None
    if "shots on target" in lab or occ in ("SHOTS_ON_TARGET", "SHOT_ON_TARGET"):
        if re.search(r"1st half|2nd half|first half|second half|minute|outside|inside|header", lab):
            return None
        if is_player:
            return "player_sot"
        if not ({"OT_OVER", "OT_UNDER"} & out_types):
            return None
        return "sot_team" if re.search(r"\bby\b", lab) else "sot_total"
    if re.search(r"\bshots\b", lab) or occ in ("SHOTS", "SHOT"):
        if re.search(r"1st half|2nd half|first half|second half|minute|outside|inside|header|woodwork|off target", lab):
            return None
        if is_player:
            return "player_shots"
        if not ({"OT_OVER", "OT_UNDER"} & out_types):
            return None
        return "shots_team" if re.search(r"\bby\b", lab) else "shots_total"
    if EXCLUDE.search(lab):
        return None
    if occ in ("GOALS", "") and {"OT_ONE", "OT_CROSS", "OT_TWO"} <= out_types and (
            lab.startswith("full time") or lab.startswith("match odds") or lab == "1x2"):
        return "x12"
    if "asian" in lab and "handicap" in lab:
        return "ah_goals"
    if ("total goals" in lab and not re.search(r"\bby\b", lab)) or lab.startswith("asian total"):
        if {"OT_OVER", "OT_UNDER"} <= out_types:
            return "ou_goals"
    return None


_BAD_STORED = re.compile(r"interval|\d+:\d+|minute|1st half|2nd half|first half|second half|half time|halftime|"
                         r"head(ed|er)|outside the box|inside the box|woodwork|free kick|penalt", re.I)


def drop_invalid(odds: pd.DataFrame) -> pd.DataFrame:
    """Tallennetuista kertoimista pois rivit, joita nykyinen luokittelu ei hyväksy (vanhat tilannekuvat)."""
    if odds is None or odds.empty or "criterion" not in odds.columns:
        return odds
    return odds[~odds["criterion"].astype(str).str.contains(_BAD_STORED)].copy()


def team_side(label: str, participant: str | None, home: str, away: str) -> str | None:
    """Joukkuemarkkinan puoli kriteerin nimestä (esim. 'Total Corners by Arsenal')."""
    txt = norm(label) + " " + norm(participant)
    h, a = norm(home), norm(away)
    hit_h = h and h in txt
    hit_a = a and a in txt
    if hit_h and not hit_a:
        return "home"
    if hit_a and not hit_h:
        return "away"
    # osittainen osuma pisimmällä sanalla
    def best(name):
        toks = [t for t in name.split() if len(t) >= 4]
        return max((len(t) for t in toks if t in txt), default=0)
    bh, ba = best(h), best(a)
    if bh > ba:
        return "home"
    if ba > bh:
        return "away"
    return None


SEL = {"OT_OVER": "over", "OT_UNDER": "under", "OT_ONE": "1", "OT_CROSS": "X", "OT_TWO": "2",
       "OT_YES": "yes", "OT_NO": "no"}


def group_tree(off: str = "ubse") -> dict:
    return http.get_json(f"{API}/{off}/group.json", params=OFFERINGS.get(off, {"lang": "en_GB"}))


# Saman ajon listaukset (ajosuunnittelija käyttää samoja otteluita ilman uusia hakuja)
_POLUT: dict[str, tuple[float, dict]] = {}
_LISTAUS: dict[str, tuple[float, list[dict]]] = {}
_VIRHEET: dict[str, float] = {}     # polku -> milloin listaus viimeksi epäonnistui tässä ajossa


def league_paths(off: str = "ubse") -> dict[str, str]:
    """Etsii ryhmäpuusta config/leagues.json-tiedoston maa/sarja-parit; muuten FALLBACK_PATHS."""
    if off in _POLUT and time.time() - _POLUT[off][0] < 1800:
        return dict(_POLUT[off][1])
    paths = league_paths_haku(off)
    _POLUT[off] = (time.time(), dict(paths))
    return paths


def league_paths_haku(off: str = "ubse") -> dict[str, str]:
    paths = dict(FALLBACK_PATHS)
    try:
        js = group_tree(off)
    except Exception as e:  # noqa: BLE001
        print(f"kambi group.json epäonnistui: {e}")
        return paths
    root = js.get("group", js)
    football = None
    for g in root.get("groups", []) or []:
        if g.get("termKey") == "football":
            football = g
            break
    if not football:
        return paths
    for code, info in LEAGUES.items():
        want = info.get("kambi")
        if not want:
            continue
        c_name, l_name = norm(want[0]), norm(want[1])
        for c in football.get("groups", []) or []:
            if norm(c.get("englishName") or c.get("name")) != c_name:
                continue
            for lg in c.get("groups", []) or []:
                if norm(lg.get("englishName") or lg.get("name")) == l_name:
                    paths[code] = f"football/{c['termKey']}/{lg['termKey']}"
    return paths


def events(path: str, off: str = "ubse") -> list[dict]:
    try:
        js = http.get_json(f"{API}/{off}/listView/{path}/all/matches.json", params=OFFERINGS.get(off))
    except Exception:
        _VIRHEET[f"{off}:{path}"] = time.time()
        raise
    out = []
    for e in js.get("events", []):
        ev = e.get("event", {})
        out.append({"event_id": ev.get("id"), "home_name": ev.get("homeName"), "away_name": ev.get("awayName"),
                    "start": ev.get("start"), "state": ev.get("state"), "group": ev.get("group")})
    _LISTAUS[f"{off}:{path}"] = (time.time(), out)
    return out


def tulevat_ottelut(hours_ahead: float = 40.0, off: str = "ubse", max_ika_s: float = 1800.0) -> list[dict]:
    """Kaikkien kohdesarjojen alkamattomat ottelut (ajosuunnittelijalle). Käyttää saman ajon listausta, jos se
    on tuore; muuten hakee listaukset (ei vetotarjouksia). Jos yksikään sarja ei vastaa, nostaa virheen, jotta
    suunnittelija säilyttää aiemmat ajot eikä tulkitse tilannetta otteluttomaksi päiväksi."""
    paths = league_paths(off)
    now = pd.Timestamp.now(tz="UTC")
    out, ok, virheet = [], 0, []
    for lg in LEAGUES:
        path = paths.get(lg)
        if not path:
            continue
        avain = f"{off}:{path}"
        hit = _LISTAUS.get(avain)
        if not (hit and time.time() - hit[0] < max_ika_s) and time.time() - _VIRHEET.get(avain, 0) < max_ika_s:
            virheet.append(f"{lg}: epäonnistui jo tässä ajossa")   # ei uutta (hidasta) yritystä samassa ajossa
            continue
        try:
            evs = hit[1] if hit and time.time() - hit[0] < max_ika_s else events(path, off)
            ok += 1
        except Exception as e:  # noqa: BLE001
            virheet.append(f"{lg}: {e}")
            continue
        for ev in evs:
            if ev.get("state") not in (None, "NOT_STARTED") or not ev.get("start"):
                continue
            start = pd.Timestamp(ev["start"])
            start = start.tz_localize("UTC") if start.tzinfo is None else start
            if now < start <= now + pd.Timedelta(hours=hours_ahead):
                out.append({**ev, "league": lg})
    if not ok:
        raise RuntimeError("Kambi: yksikään sarja ei vastannut (" + "; ".join(virheet[:3]) + ")")
    return out


def parse_offers(js: dict, ev: dict, league: str, book: str = "unibet") -> tuple[list[dict], list[dict]]:
    ts = dt.datetime.now(dt.timezone.utc).replace(tzinfo=None)
    rows, unknown = [], []
    for bo in js.get("betOffers", []):
        crit = bo.get("criterion") or {}
        label = crit.get("englishLabel") or crit.get("label") or ""
        bo_type = (bo.get("betOfferType") or {}).get("englishName")
        outs = [o for o in bo.get("outcomes", []) if o.get("status") in (None, "OPEN") and o.get("odds")]
        types = {o.get("type") for o in outs}
        market = classify(label, crit.get("occurrenceType"), crit.get("lifetime"), bo_type, types)
        if market is None:
            unknown.append({"label": label, "occurrence": crit.get("occurrenceType"), "lifetime": crit.get("lifetime"),
                            "type": bo_type})
            continue
        side = None
        if market in ("corners_team", "sot_team", "shots_team"):
            side = team_side(label, None, ev["home_name"], ev["away_name"])
            if side is None:
                continue
        for o in outs:
            sel = SEL.get(o.get("type"))
            if sel is None:
                continue
            rows.append({
                "snap_utc": ts, "book": book, "event_id": ev["event_id"], "league": league,
                "home_name": ev["home_name"], "away_name": ev["away_name"], "start": ev["start"],
                "market": market, "side": side, "criterion": label, "selection": sel,
                "participant": o.get("participant"), "participant_id": o.get("participantId"),
                "line": (o.get("line") / 1000.0) if o.get("line") is not None else None,
                "odds": o["odds"] / 1000.0, "bet_offer_id": bo.get("id"), "outcome_id": o.get("id"),
                "main_line": "MAIN_LINE" in (bo.get("tags") or []),
            })
    return rows, unknown


def event_offers(ev: dict, league: str, off: str = "ubse") -> tuple[list[dict], list[dict]]:
    params = {**OFFERINGS.get(off, {}), "includeParticipants": "true"}
    js = http.get_json(f"{API}/{off}/betoffer/event/{ev['event_id']}.json", params=params)
    return parse_offers(js, ev, league, book="unibet" if off.startswith("ub") else off)


def snapshot(hours_ahead: float = 72.0, leagues: list[str] | None = None, off: str = "ubse"
             ) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Kaikkien kohdesarjojen alkamattomat ottelut seuraavan hours_ahead tunnin ajalta."""
    paths = league_paths(off)
    leagues = leagues or list(LEAGUES)
    now = pd.Timestamp.now(tz="UTC")
    rows, unknown = [], []
    for lg in leagues:
        path = paths.get(lg)
        if not path:
            continue
        try:
            evs = events(path, off)
        except Exception as e:  # noqa: BLE001
            print(f"kambi {lg} ({path}) epäonnistui: {e}")
            continue
        for ev in evs:
            if ev.get("state") not in (None, "NOT_STARTED"):
                continue
            start = pd.Timestamp(ev["start"])
            if start.tzinfo is None:
                start = start.tz_localize("UTC")
            if start > now + pd.Timedelta(hours=hours_ahead) or start < now:
                continue
            try:
                r, u = event_offers(ev, lg, off)
                rows.extend(r)
                for x in u:
                    x["league"] = lg
                unknown.extend(u)
            except Exception as e:  # noqa: BLE001
                print(f"kambi event {ev.get('event_id')} epäonnistui: {e}")
    unk = pd.DataFrame(unknown)
    if len(unk):
        unk = unk.value_counts().reset_index(name="n")
    return pd.DataFrame(rows), unk
