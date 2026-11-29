"""Luotain: hakee näytteet jokaisesta datalähteestä GitHubin palvelimella ja tallentaa ne probe-haaraan,
jotta jäsentimet voidaan kirjoittaa oikeiden tiedostomuotojen pohjalta. Ei vaadi avaimia.

FotMobia ei luodata: sen ohjeistus pyytää tekoälyagentteja välttämään /api/-rajapintoja.
"""
from __future__ import annotations

import collections
import datetime as dt
import json
import os
import re
import sys
import traceback
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from fbmodel import http  # noqa: E402

OUT = Path("probe")
OUT.mkdir(exist_ok=True)
summary: list[dict] = []
KAMBI = "https://eu-offering-api.kambicdn.com/offering/v2018"


def record(name: str, url: str, **kw):
    entry = {"name": name, "url": url, **kw}
    summary.append(entry)
    print(json.dumps(entry, ensure_ascii=False)[:400], flush=True)


def save_text(fname: str, text: str, limit: int | None = None):
    (OUT / fname).write_text(text[:limit] if limit else text, encoding="utf-8")


def save_json(fname: str, obj, limit: int | None = 3_000_000):
    save_text(fname, json.dumps(obj, ensure_ascii=False, indent=1), limit)


def fetch(name: str, url: str, fname: str | None = None, limit: int | None = 400_000, params=None, headers=None):
    try:
        r = http.get(url, params=params, timeout=60, headers=headers)
        record(name, r.url, status=r.status_code, bytes=len(r.content), content_type=r.headers.get("Content-Type", ""))
        if fname and r.status_code == 200:
            save_text(fname, r.text, limit)
        return r
    except Exception as e:  # noqa: BLE001
        record(name, url, error=f"{type(e).__name__}: {e}")
        return None


def kambi_tree(off: str, params: dict):
    r = fetch(f"kambi_group_{off}", f"{KAMBI}/{off}/group.json", params=params)
    if r is None or r.status_code != 200:
        return None
    js = r.json()

    def find(node, depth=0):
        if node.get("termKey") == "football" or node.get("sport") == "FOOTBALL" and depth == 1:
            return node
        for c in node.get("groups", []) or []:
            f = find(c, depth + 1)
            if f:
                return f
        return None

    fb = find(js.get("group", js))
    if fb:
        slim = []
        for c in fb.get("groups", []) or []:
            slim.append({"name": c.get("englishName") or c.get("name"), "termKey": c.get("termKey"),
                         "eventCount": c.get("eventCount"),
                         "groups": [{"name": g.get("englishName") or g.get("name"), "termKey": g.get("termKey"),
                                     "eventCount": g.get("eventCount")} for g in c.get("groups", []) or []]})
        save_json(f"kambi_{off}_football_tree.json", slim)
        record(f"kambi_{off}_tree", "-", countries=len(slim))
    return fb


def kambi_event_summary(off: str, params: dict, path: str, tag: str, save_full: bool):
    r = fetch(f"kambi_{off}_{tag}_list", f"{KAMBI}/{off}/listView/{path}/all/matches.json", params=params)
    if r is None or r.status_code != 200:
        return
    evs = [e.get("event", {}) for e in r.json().get("events", [])]
    evs = [e for e in evs if e.get("state") == "NOT_STARTED"]
    record(f"kambi_{off}_{tag}_events", "-", n=len(evs), first=[(e.get("id"), e.get("name"), e.get("start")) for e in evs[:3]])
    for i, ev in enumerate(evs[:2]):
        r2 = fetch(f"kambi_{off}_{tag}_event{i}", f"{KAMBI}/{off}/betoffer/event/{ev['id']}.json",
                   params={**params, "includeParticipants": "true"})
        if r2 is None or r2.status_code != 200:
            continue
        js = r2.json()
        if save_full and i == 0:
            save_json(f"kambi_{off}_{tag}_event.json", js)
        c = collections.Counter()
        ex = {}
        for bo in js.get("betOffers", []):
            crit = bo.get("criterion", {})
            k = (crit.get("englishLabel"), crit.get("occurrenceType"), crit.get("lifetime"),
                 (bo.get("betOfferType") or {}).get("englishName"),
                 "|".join(sorted({o.get("type", "") for o in bo.get("outcomes", [])})))
            c[k] += 1
            if k not in ex:
                o = bo.get("outcomes", [])[:3]
                ex[k] = [{kk: oo.get(kk) for kk in ("label", "englishLabel", "line", "odds", "participant", "type",
                                                   "participantId", "status")} for oo in o]
        rows = [{"n": n, "label": k[0], "occurrence": k[1], "lifetime": k[2], "type": k[3], "outcomes": k[4],
                 "example": ex[k]} for k, n in c.most_common()]
        save_json(f"kambi_{off}_{tag}_event{i}_criteria.json", rows)
        record(f"kambi_{off}_{tag}_event{i}_offers", "-", n_offers=len(js.get("betOffers", [])), n_criteria=len(rows))


def main():
    today = dt.date.today()
    # --- football-data.co.uk ---
    for name, url in (("fd_E0_2627", "https://www.football-data.co.uk/mmz4281/2627/E0.csv"),
                      ("fd_E0_1516", "https://www.football-data.co.uk/mmz4281/1516/E0.csv"),
                      ("fd_SP1_1213", "https://www.football-data.co.uk/mmz4281/1213/SP1.csv"),
                      ("fd_fixtures", "https://www.football-data.co.uk/fixtures.csv"),
                      ("fd_new_FIN", "https://www.football-data.co.uk/new/FIN.csv")):
        r = fetch(name, url)
        if r is not None and r.status_code == 200:
            lines = r.text.splitlines()
            save_text(f"{name}_head.csv", "\n".join(lines[:5]))
            record(f"{name}_info", "-", n_lines=len(lines), header=lines[0][:600] if lines else "")

    # --- Kambi (Unibet ym.) ---
    for off, params in (("ubse", {"lang": "en_GB", "market": "SE"}), ("ub", {"lang": "en_GB", "market": "GB"}),
                        ("paf", {"lang": "en_GB", "market": "FI"}), ("pafse", {"lang": "en_GB", "market": "SE"}),
                        ("ubdk", {"lang": "en_GB", "market": "DK"}), ("ubnl", {"lang": "en_GB", "market": "NL"})):
        fb = kambi_tree(off, params)
        if fb is None:
            continue
        full = off == "ubse"
        kambi_event_summary(off, params, "football/england/premier_league", "epl", full)
        if full:
            kambi_event_summary(off, params, "football/england/the_championship", "efl", True)
            kambi_event_summary(off, params, "football/germany/bundesliga", "bl", False)
            kambi_event_summary(off, params, "football/champions_league", "ucl", False)

    # --- Understat (uudet JSON-rajapinnat ja vanha sivu) ---
    xh = {"X-Requested-With": "XMLHttpRequest", "Referer": "https://understat.com/league/EPL/2026"}
    r = fetch("understat_league_api", "https://understat.com/getLeagueData/EPL/2026", headers=xh)
    match_id = player_id = None
    if r is not None and r.status_code == 200:
        try:
            js = r.json()
            save_json("understat_league_api.json", js, limit=600_000)
            dates = js.get("dates") or js.get("datesData") or []
            done = [d for d in dates if d.get("isResult")]
            if done:
                match_id = done[-1].get("id")
            players = js.get("players") or js.get("playersData") or []
            if players:
                player_id = players[0].get("id")
            record("understat_league_api_keys", "-", keys=list(js.keys()) if isinstance(js, dict) else str(type(js)),
                   n_dates=len(dates), match_id=match_id, player_id=player_id)
        except Exception as e:  # noqa: BLE001
            save_text("understat_league_api.txt", r.text, 100_000)
            record("understat_league_api_parse", "-", error=str(e))
    r = fetch("understat_league_page", "https://understat.com/league/EPL/2026")
    if r is not None and r.status_code == 200:
        record("understat_league_page_vars", "-", vars=re.findall(r"var\s+(\w+)\s*=\s*JSON\.parse", r.text)[:10],
               scripts=re.findall(r'src="([^"]+\.js[^"]*)"', r.text)[:15])
        save_text("understat_league_page.html", r.text, 200_000)
    if match_id:
        xh2 = {**xh, "Referer": f"https://understat.com/match/{match_id}"}
        r = fetch("understat_match_api", f"https://understat.com/getMatchData/{match_id}", headers=xh2)
        if r is not None and r.status_code == 200:
            save_json("understat_match_api.json", r.json())
    if player_id:
        xh3 = {**xh, "Referer": f"https://understat.com/player/{player_id}"}
        r = fetch("understat_player_api", f"https://understat.com/getPlayerData/{player_id}", headers=xh3)
        if r is not None and r.status_code == 200:
            save_json("understat_player_api.json", r.json(), limit=800_000)

    # --- ESPN (piilotettu API) ---
    espn = "https://site.api.espn.com/apis/site/v2/sports/soccer"
    d0 = (today - dt.timedelta(days=2)).strftime("%Y%m%d")
    d1 = (today + dt.timedelta(days=2)).strftime("%Y%m%d")
    finished = upcoming = None
    for slug in ("eng.1", "eng.2", "eng.3", "eng.4", "sco.1", "ger.1", "ger.2", "ita.1", "ita.2", "esp.1", "esp.2",
                 "fra.1", "fra.2", "ned.1", "bel.1", "por.1", "tur.1", "gre.1", "uefa.champions", "fin.1"):
        r = fetch(f"espn_scoreboard_{slug}", f"{espn}/{slug}/scoreboard", params={"dates": f"{d0}-{d1}"})
        if r is None or r.status_code != 200:
            continue
        evs = r.json().get("events", [])
        states = collections.Counter(e.get("status", {}).get("type", {}).get("state") for e in evs)
        record(f"espn_{slug}_events", "-", n=len(evs), states=dict(states))
        if slug == "eng.1":
            save_json("espn_scoreboard_eng1.json", r.json(), limit=400_000)
            for e in evs:
                st = e.get("status", {}).get("type", {}).get("state")
                if st == "post" and finished is None:
                    finished = e["id"]
                if st == "pre" and upcoming is None:
                    upcoming = e["id"]
    for tag, eid in (("finished", finished), ("upcoming", upcoming)):
        if eid:
            r = fetch(f"espn_summary_{tag}", f"{espn}/eng.1/summary", params={"event": eid})
            if r is not None and r.status_code == 200:
                js = r.json()
                save_json(f"espn_summary_{tag}.json", js)
                record(f"espn_summary_{tag}_keys", "-", keys=list(js.keys()))
    fetch("espn_teams_eng1", f"{espn}/eng.1/teams", "espn_teams_eng1.json", limit=200_000)

    # --- Muut ---
    r = fetch("clubelo_day", f"http://api.clubelo.com/{today:%Y-%m-%d}")
    if r is not None and r.status_code == 200:
        save_text("clubelo_head.csv", "\n".join(r.text.splitlines()[:30]))
    fetch("clubelo_fixtures", "http://api.clubelo.com/Fixtures", "clubelo_fixtures_head.csv", limit=20_000)
    fetch("oddspapi_nokey", "https://api.oddspapi.io/v4/sports", "oddspapi_nokey.json", limit=5000)
    key = os.environ.get("ODDSPAPI_KEY")
    if key:
        # Ilmainen avain (250 pyyntöä/kk): tallennetaan raakavastaukset jäsentimen kirjoittamista varten.
        base = "https://api.oddspapi.io/v4"
        fetch("oddspapi_markets", f"{base}/markets", "oddspapi_markets.json", limit=3_000_000, params={"apiKey": key})
        r = fetch("oddspapi_tournaments", f"{base}/tournaments", "oddspapi_tournaments.json", limit=3_000_000,
                  params={"sportId": 10, "apiKey": key})
        tid = None
        try:
            for t in r.json():
                if "premier league" in str(t.get("tournamentName", "")).lower() and "england" in str(t).lower():
                    tid = t.get("tournamentId")
                    break
        except Exception as e:  # noqa: BLE001
            record("oddspapi_tournaments_parse", "-", error=str(e))
        if tid:
            r = fetch("oddspapi_fixtures", f"{base}/fixtures", "oddspapi_fixtures.json", limit=1_000_000,
                      params={"tournamentId": tid, "apiKey": key})
            try:
                fx = r.json()
                fid = fx[0].get("fixtureId") if isinstance(fx, list) and fx else None
            except Exception:  # noqa: BLE001
                fid = None
            if fid:
                fetch("oddspapi_odds", f"{base}/odds", "oddspapi_odds.json", limit=3_000_000,
                      params={"fixtureId": fid, "bookmakers": "pinnacle", "apiKey": key})
                fetch("oddspapi_hist", f"{base}/historical-odds", "oddspapi_hist.json", limit=3_000_000,
                      params={"fixtureId": fid, "bookmakers": "pinnacle", "apiKey": key})
    fetch("theoddsapi_nokey", "https://api.the-odds-api.com/v4/sports", "theoddsapi_nokey.json", limit=5000)
    fetch("openmeteo", "https://api.open-meteo.com/v1/forecast", "openmeteo.json", limit=20000,
          params={"latitude": 51.556, "longitude": -0.106, "hourly": "wind_speed_10m,precipitation", "forecast_days": 2})
    fetch("veikkaus_ebet", "https://www.veikkaus.fi/api/sport-open-games/v1/games/EBET/draws", "veikkaus_ebet.json",
          limit=50_000, headers={"Accept": "application/json", "X-ESA-API-Key": "ROBOT"})
    fetch("fbref_home", "https://fbref.com/en/comps/9/Premier-League-Stats", None)

    save_json("summary.json", summary)
    print("valmis:", len(summary), "luotausta")


if __name__ == "__main__":
    try:
        main()
    except Exception:  # noqa: BLE001
        traceback.print_exc()
        save_json("summary.json", summary)
