"""ESPN:n julkinen (dokumentoimaton) JSON-rajapinta: otteluohjelma, kokoonpanot ja pelaajien ottelutilastot
(laukaukset, laukaukset maalia kohti, minuutit) kaikkiin kohdesarjoihin. Ei avainta.

  scoreboard: site.api.espn.com/apis/site/v2/sports/soccer/<sarja>/scoreboard?dates=YYYYMMDD[-YYYYMMDD]
  summary:    site.api.espn.com/apis/site/v2/sports/soccer/<sarja>/summary?event=<id>

Pelaajamalli tarvitsee jokaisesta ottelusta jokaisen pelaajan minuutit, laukaukset ja SOT:n sekä
aloituskokoonpanon. Tulevan ottelun kokoonpano ilmestyy summaryyn noin tuntia ennen alkua.
"""
from __future__ import annotations

import datetime as dt
import re

import numpy as np
import pandas as pd

from . import http

API = "https://site.api.espn.com/apis/site/v2/sports/soccer"

PLAYER_STATS = {"totalShots": "shots", "shotsOnTarget": "sot", "totalGoals": "goals", "goalAssists": "assists",
                "foulsCommitted": "fouls", "foulsSuffered": "fouled", "offsides": "offsides", "saves": "saves",
                "yellowCards": "yc", "redCards": "rc", "appearances": "app", "subIns": "sub_ins"}
TEAM_STATS = {"totalShots": "shots", "shotsOnTarget": "sot", "wonCorners": "corners", "foulsCommitted": "fouls",
              "possessionPct": "possession", "offsides": "offsides", "saves": "saves", "yellowCards": "yc",
              "redCards": "rc"}


def scoreboard(slug: str, day: dt.date | None = None, month: tuple[int, int] | None = None) -> list[dict]:
    """Otteluohjelma yhdeltä päivältä (dates=YYYYMMDD) tai kuukaudelta (dates=YYYYMM).

    ESPN:n jalkapallorajapinta ei hyväksy päivävälejä (YYYYMMDD-YYYYMMDD -> 400)."""
    if month is not None:
        dates = f"{month[0]:04d}{month[1]:02d}"
    else:
        dates = f"{(day or dt.date.today()):%Y%m%d}"
    js = http.get_json(f"{API}/{slug}/scoreboard", params={"dates": dates, "limit": 500})
    out = []
    for e in js.get("events", []):
        comp = (e.get("competitions") or [{}])[0]
        teams = {c.get("homeAway"): c for c in comp.get("competitors", [])}
        h, a = teams.get("home", {}), teams.get("away", {})
        st = e.get("status", {}).get("type", {})
        out.append({"espn_id": str(e.get("id")), "slug": slug, "start": e.get("date"), "state": st.get("state"),
                    "completed": st.get("completed"),
                    "home_name": (h.get("team") or {}).get("displayName"), "away_name": (a.get("team") or {}).get("displayName"),
                    "home_id": (h.get("team") or {}).get("id"), "away_id": (a.get("team") or {}).get("id"),
                    "home_score": h.get("score"), "away_score": a.get("score")})
    return out


def months_between(start: dt.date, end: dt.date) -> list[tuple[int, int]]:
    out, y, m = [], start.year, start.month
    while (y, m) <= (end.year, end.month):
        out.append((y, m))
        y, m = (y + 1, 1) if m == 12 else (y, m + 1)
    return out


def _clock_minute(ev) -> float | None:
    if not isinstance(ev, dict):
        return None
    disp = ((ev.get("clock") or {}).get("displayValue")) or ""
    nums = [int(x) for x in re.findall(r"\d{1,3}", disp)]
    return float(sum(nums)) if nums else None


def _sub_minutes(p: dict) -> tuple[bool, float | None, float | None]:
    """(aloitti, sisään-minuutti, ulos-minuutti)."""
    starter = bool(p.get("starter"))
    sin, sout = p.get("subbedIn"), p.get("subbedOut")
    did_in = sin if isinstance(sin, bool) else bool((sin or {}).get("didSub"))
    did_out = sout if isinstance(sout, bool) else bool((sout or {}).get("didSub"))
    m_in = m_out = None
    if isinstance(sin, dict):
        m_in = _clock_minute(sin)
    if isinstance(sout, dict):
        m_out = _clock_minute(sout)
    if (did_in or did_out) and (m_in is None and m_out is None):
        subs = [e for e in p.get("plays", []) or [] if e.get("substitution")]
        if did_in and subs:
            m_in = _clock_minute(subs[0])
        if did_out and subs:
            m_out = _clock_minute(subs[-1])
    if not did_in:
        m_in = 0.0 if starter else None
    if not did_out:
        m_out = None
    return starter, m_in, m_out


def _position(p: dict) -> str | None:
    pos = (p.get("position") or {}).get("abbreviation") or (p.get("position") or {}).get("name")
    # vaihtopenkin pelaajan pelipaikka on 'SUB' -> ei tietoa pelipaikasta
    return None if not pos or str(pos).upper() in ("SUB", "SUBSTITUTE") else pos


def parse_summary(js: dict, espn_id: str, slug: str) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Palauttaa (pelaajat, joukkueet). Pelaajarivi: aloitti, minuutit, laukaukset, SOT ym."""
    players, teams = [], []
    header = (js.get("header") or {}).get("competitions", [{}])[0]
    comp = {c.get("homeAway"): c for c in header.get("competitors", [])}
    status = ((header.get("status") or {}).get("type") or {})
    completed = bool(status.get("completed"))
    for i, r in enumerate(js.get("rosters", []) or []):
        side = r.get("homeAway") or ("home" if i == 0 else "away")
        team = (r.get("team") or {}).get("displayName")
        for p in r.get("roster", []) or []:
            starter, m_in, m_out = _sub_minutes(p)
            row = {"espn_id": espn_id, "slug": slug, "side": side, "team": team,
                   "player": (p.get("athlete") or {}).get("displayName"),
                   "player_id": str((p.get("athlete") or {}).get("id")),
                   "position": _position(p),
                   "formation_place": p.get("formationPlace"), "starter": starter, "min_in": m_in, "min_out": m_out,
                   "completed": completed}
            for s in p.get("stats", []) or []:
                k = PLAYER_STATS.get(s.get("name"))
                if k:
                    row[k] = s.get("value")
            players.append(row)
    box = (js.get("boxscore") or {}).get("teams", []) or []
    for i, t in enumerate(box):
        side = t.get("homeAway") or ("home" if i == 0 else "away")
        row = {"espn_id": espn_id, "slug": slug, "side": side, "team": (t.get("team") or {}).get("displayName")}
        for s in t.get("statistics", []) or []:
            k = TEAM_STATS.get(s.get("name"))
            if k:
                try:
                    row[k] = float(s.get("displayValue"))
                except (TypeError, ValueError):
                    row[k] = None
        teams.append(row)
    pl = pd.DataFrame(players)
    if len(pl):
        # minuutit: aloittajat 0 -> ulos tai 90 (+ lisäaikaa ei lasketa), vaihdosta tulleet sisään -> ulos tai 90
        end = 90.0
        played = pl["starter"] | pl["min_in"].notna()
        mi = pl["min_in"].fillna(0.0).astype(float)
        mo = pl["min_out"].astype(float).fillna(end).clip(upper=end)
        pl["minutes"] = (mo - mi.clip(upper=end)).clip(lower=0).where(played, 0.0)
        for c in ("shots", "sot", "goals"):
            if c not in pl.columns:
                pl[c] = None
    for side in ("home", "away"):
        c = comp.get(side, {})
        if c:
            for t in teams:
                if t["side"] == side:
                    t["score"] = c.get("score")
    return pl, pd.DataFrame(teams)


def summary(slug: str, espn_id: str) -> tuple[pd.DataFrame, pd.DataFrame]:
    js = http.get_json(f"{API}/{slug}/summary", params={"event": espn_id})
    return parse_summary(js, espn_id, slug)


# ---------------------------------------------------------------- historia pelaajamallille

def update_history(slugs: dict[str, str], start: dt.date, end: dt.date, players: pd.DataFrame | None,
                   teams: pd.DataFrame | None, events: pd.DataFrame | None, time_budget_s: float = 2400.0,
                   chunk_days: int = 14) -> tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame, bool]:
    """Hakee pelattujen otteluiden pelaaja- ja joukkuetilastot. slugs: sarjakoodi -> ESPN-tunnus.

    Jatkaa siitä, mihin edellinen ajo jäi (jo haetut ottelut ohitetaan). Palauttaa (pelaajat, joukkueet,
    ottelut, valmis) – valmis=False, jos aikabudjetti loppui kesken.
    """
    import time
    t0 = time.monotonic()
    have = set(events["espn_id"]) if events is not None and len(events) else set()
    new_ev, new_pl, new_tm = [], [], []
    done = True
    for lg, slug in slugs.items():
        for ym in months_between(start, end):
            try:
                sb = scoreboard(slug, month=ym)
            except Exception as e:  # noqa: BLE001
                print(f"espn scoreboard {slug} {ym} epäonnistui: {e}")
                sb = []
            for e in sb:
                if not e.get("completed") or e["espn_id"] in have:
                    continue
                d0 = pd.Timestamp(e["start"]).date() if e.get("start") else None
                if d0 is None or d0 < start or d0 > end:
                    continue
                if time.monotonic() - t0 > time_budget_s:
                    done = False
                    break
                try:
                    pl, tm = summary(slug, e["espn_id"])
                except Exception as ex:  # noqa: BLE001
                    print(f"espn summary {e['espn_id']} epäonnistui: {ex}")
                    continue
                e2 = dict(e)
                e2["league"] = lg
                new_ev.append(e2)
                if len(pl):
                    pl["league"] = lg
                    pl["start"] = e["start"]
                    new_pl.append(pl)
                if len(tm):
                    tm["league"] = lg
                    tm["start"] = e["start"]
                    new_tm.append(tm)
                have.add(e["espn_id"])
            if not done:
                break
        if not done:
            break

    def merge(old, new, key):
        if not new:
            return old if old is not None else pd.DataFrame()
        n = pd.concat(new, ignore_index=True)
        if old is not None and len(old):
            n = pd.concat([old, n], ignore_index=True)
        return n.drop_duplicates(key, keep="last").reset_index(drop=True)

    players = merge(players, new_pl, ["espn_id", "player_id", "side"])
    teams = merge(teams, new_tm, ["espn_id", "side"])
    events = merge(events, [pd.DataFrame(new_ev)] if new_ev else [], ["espn_id"])
    print(f"espn: {len(new_ev)} uutta ottelua, yhteensä {len(events)}")
    return players, teams, events, done


def player_matches(players: pd.DataFrame, teams: pd.DataFrame) -> pd.DataFrame:
    """Pelaajamallin syöte: yksi rivi per pelaaja per ottelu, mukana joukkueen laukaukset."""
    if players is None or players.empty or teams is None or teams.empty:
        return pd.DataFrame()
    p = players.copy()
    t = teams[["espn_id", "side", "shots"]].rename(columns={"shots": "team_shots"})
    p = p.merge(t, on=["espn_id", "side"], how="left")
    p["date"] = pd.to_datetime(p["start"], utc=True).dt.tz_localize(None)
    p["player_key"] = "espn|" + p["player_id"].astype(str)
    p["team_key"] = "espn|" + p["slug"].astype(str) + "|" + p["team"].astype(str)
    p["match_key"] = p["espn_id"].astype(str)
    for c in ("shots", "sot", "minutes"):
        p[c] = pd.to_numeric(p[c], errors="coerce")
    p["starter"] = p["starter"].astype(bool)
    return p


def map_to_fd(events: pd.DataFrame, matches: pd.DataFrame, old: pd.DataFrame | None = None) -> pd.DataFrame:
    """ESPN-ottelu -> football-datan match_id (sarja, päivä ±1, joukkueparin nimet). Vanhat osumat säilyvät."""
    from . import names
    done = set(old["espn_id"]) if old is not None and len(old) else set()
    todo = events[~events["espn_id"].astype(str).isin(done)] if events is not None else pd.DataFrame()
    rows = []
    if len(todo):
        m = matches.copy()
        m["day"] = pd.to_datetime(m["date"]).dt.normalize()
        by = {k: g for k, g in m.groupby("league")}
        for r in todo.itertuples(index=False):
            g = by.get(r.league)
            if g is None:
                continue
            t = pd.Timestamp(r.start)
            day = (t.tz_convert(None) if t.tzinfo else t).normalize()
            cand = g[(g["day"] - day).abs() <= pd.Timedelta(days=1)]
            if cand.empty:
                continue
            pair = names.match_pair(r.home_name, r.away_name, list(zip(cand["home"], cand["away"])))
            if pair:
                hit = cand[(cand["home"] == pair[0]) & (cand["away"] == pair[1])]
                rows.append({"espn_id": str(r.espn_id), "match_id": hit["match_id"].iloc[0], "league": r.league})
    new = pd.DataFrame(rows)
    if old is not None and len(old):
        new = pd.concat([old, new], ignore_index=True) if len(new) else old
    return new.drop_duplicates("espn_id", keep="last") if len(new) else new


def shots_scale(teams: pd.DataFrame, mapping: pd.DataFrame, matches: pd.DataFrame, k: float = 500.0) -> dict:
    """ESPN:n joukkuelaukaukset / football-datan laukaukset sarjoittain (kutistettuna kohti yhtä).

    Pelaajan osuus lasketaan ESPN:n laukauksista, joukkueen odotus football-datan asteikolla."""
    if teams is None or teams.empty or mapping is None or mapping.empty:
        return {}
    t = teams.copy()
    t["espn_id"] = t["espn_id"].astype(str)
    mp = mapping[["espn_id", "match_id"]].copy()
    mp["espn_id"] = mp["espn_id"].astype(str)
    t = t.merge(mp, on="espn_id")
    t = t.merge(matches[["match_id", "hs", "as_"]], on="match_id")
    t["fd"] = np.where(t["side"] == "home", t["hs"], t["as_"])
    t = t[t["shots"].notna() & t["fd"].notna()]
    out = {}
    for lg, g in t.groupby("league"):
        out[lg] = float((g["shots"].sum() + k) / (g["fd"].sum() + k))
    return out
