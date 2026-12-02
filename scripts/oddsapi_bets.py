"""Pinnacle-ankkuri jalkapallon kulma-, laukaus- ja SOT-markkinoille (Odds-API.io).

Hakee ilmaisella avaimella Pinnaclen kertoimet, devigaa ne ja vertaa Kambin/Unibetin hintoihin.
Veto syntyy vain, jos Pinnaclen reilu todennäköisyys antaa Unibetin kertoimella vähintään 2 % EV:n,
osuma on yli 50 % ja kerroin enintään 2,00.
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import pandas as pd  # noqa: E402

from fbmodel import http, kambi, names  # noqa: E402
from fbmodel.config import DATA_DIR  # noqa: E402
from fbmodel.telegram import Telegram  # noqa: E402

API = "https://api.odds-api.io/v3"
MIN_EV = 0.02
MIN_P = 0.50
MAX_ODDS = 2.00
MAX_EVENTS = 30
BOOKS = ["Pinnacle", "Betfair Exchange"]

MARKETS = {
    "Corners Totals": ("corners_total", None),
    "Corners Totals Home": ("corners_team", "home"),
    "Corners Totals Away": ("corners_team", "away"),
    "Total Shots": ("shots_total", None),
    "Total Shots Home": ("shots_team", "home"),
    "Total Shots Away": ("shots_team", "away"),
    "Total Shots on Target": ("sot_total", None),
    "Total Shots on Target Home": ("sot_team", "home"),
    "Total Shots on Target Away": ("sot_team", "away"),
}

MKT_FI = {"corners_total": "Kulmat", "corners_team": "Joukkueen kulmat",
          "shots_total": "Laukaukset", "shots_team": "Joukkueen laukaukset",
          "sot_total": "Laukaukset maalia kohti", "sot_team": "Joukkueen laukaukset maalia kohti"}
SEL_FI = {"over": "yli", "under": "alle"}


def _key() -> str | None:
    k = (os.environ.get("ODDS_API_KEY") or os.environ.get("ODDSPAPI_KEY") or "").strip().strip('"').strip("'")
    return k or None


def _get(path: str, params: dict | None = None):
    key = _key()
    if not key:
        raise RuntimeError("ODDS_API_KEY / ODDSPAPI_KEY puuttuu")
    p = dict(params or {})
    p["apiKey"] = key
    return http.get_json(f"{API}/{path}", params=p, timeout=60.0)


def _events() -> list[dict]:
    js = _get("events", {"sport": "football"})
    return js if isinstance(js, list) else (js.get("events") or js.get("data") or [])


def _match_event(ev: dict, home: str, away: str) -> bool:
    h = names.best_match(home, [ev.get("home"), ev.get("away")])
    a = names.best_match(away, [ev.get("home"), ev.get("away")])
    return bool(h and a and h != a)


def _odds_multi(ids: list[int]) -> list[dict]:
    if not ids:
        return []
    js = _get("odds/multi", {"eventIds": ",".join(str(i) for i in ids),
                             "bookmakers": ",".join(BOOKS),
                             "markets": ",".join(MARKETS)})
    return js if isinstance(js, list) else (js.get("data") or js.get("events") or [])


def _sharp_map(kambi_events: pd.DataFrame, api_events: list[dict]) -> dict:
    pairs = []
    for ev in kambi_events.drop_duplicates("event_id").itertuples(index=False):
        ae = next((x for x in api_events if _match_event(x, ev.home_name, ev.away_name)), None)
        if ae is not None and ae.get("id") is not None:
            pairs.append((int(ae["id"]), ev.event_id))
            if len(pairs) >= MAX_EVENTS:
                break
    by_api = {a: k for a, k in pairs}
    out = {}
    for i in range(0, len(pairs), 10):
        batch = [a for a, _ in pairs[i:i + 10]]
        try:
            events = _odds_multi(batch)
        except Exception as exc:  # noqa: BLE001
            print(f"odds/multi epäonnistui: {exc}", flush=True)
            continue
        for ev in events:
            eid = by_api.get(int(ev.get("id"))) if ev.get("id") is not None else None
            if eid is None:
                continue
            for bd in (ev.get("bookmakers") or {}).values():
                for m in bd.get("markets") or []:
                    name = str(m.get("name") or "")
                    if name not in MARKETS:
                        continue
                    market, side = MARKETS[name]
                    for o in m.get("odds") or []:
                        try:
                            line = float(o.get("hdp"))
                            ov = float(o.get("over"))
                            un = float(o.get("under"))
                        except (TypeError, ValueError):
                            continue
                        if line is None or ov <= 1 or un <= 1:
                            continue
                        inv = 1.0 / ov + 1.0 / un
                        if inv <= 0:
                            continue
                        for sel, p in (("over", (1.0 / ov) / inv), ("under", (1.0 / un) / inv)):
                            out[(eid, market, side, line, sel)] = float(p)
    print(f"Odds-API: {len(pairs)} ottelua, {len(out)} sharp-riviä", flush=True)
    return out


def _pick(r) -> str:
    line = float(r.line) if pd.notna(r.line) else None
    sel = SEL_FI.get(str(r.selection), str(r.selection))
    label = MKT_FI.get(str(r.market), str(r.market))
    if str(r.market).endswith("_total"):
        return f"{label} {sel} {line:g}"
    return f"{r.participant}: {label} {sel} {line:g}"


def _message(rows: list[dict]) -> str:
    if not rows:
        return ("⚽ <b>Pinnacle-ankkuri: ei vetoja tänään</b>\n\n"
                "Yksikään kulma-, laukaus- tai SOT-rivi ei yltänyt 2 %:n EV:hen Pinnaclen reilua hintaa "
                "vastaan (osuma > 50 %, kerroin ≤ 2,00).")
    lines = ["⚽ <b>Pinnacle-ankkuri – tämän päivän vedot</b>",
             "Reilu hinta Pinnaclelta, vastapuoli Unibet. Pelaa vain alla olevalla kertoimella."]
    for r in rows[:12]:
        lines.append(
            f"<b>{r['home']} – {r['away']}</b>\n"
            f"{r['pick']}\n"
            f"Unibet {r['odds']:.2f} · EV {100 * r['ev']:+.1f} % · Pinnacle {100 * r['p']:.0f} %"
        )
    return "\n\n".join(lines)


def _status(text: str) -> None:
    try:
        Telegram(DATA_DIR, "Jalkapallo").laheta(text)
    except Exception as exc:  # noqa: BLE001
        print(f"Telegram-status epäonnistui: {exc}", flush=True)


def main() -> int:
    try:
        o, _ = kambi.snapshot(hours_ahead=14)
    except Exception as exc:  # noqa: BLE001
        print(f"Kambi-haku epäonnistui: {exc}")
        _status("⚽ Pinnacle-ankkuri: Kambi-haku epäonnistui, ei vetoja tänään.")
        return 1
    if o is None or o.empty:
        print("Ei Kambi-kertoimia")
        return 1
    o = o[o["market"].isin(["corners_total", "corners_team", "shots_total", "shots_team",
                            "sot_total", "sot_team"])].copy()
    try:
        api_events = _events()
    except Exception as exc:  # noqa: BLE001
        print(f"Odds-API-haku epäonnistui: {exc}")
        _status("⚽ <b>Pinnacle-ankkuri ei ole käytössä</b>\n\n"
                f"Odds-API vastasi virheellä: {exc}. Tarkista avain ja aja uudelleen. Ei vetoja tänään.")
        return 1
    sharp = _sharp_map(o, api_events)
    rows = []
    for r in o.itertuples(index=False):
        side = r.side if isinstance(r.side, str) and r.side else None
        p = sharp.get((r.event_id, r.market, side, float(r.line) if pd.notna(r.line) else None, r.selection))
        if p is None:
            continue
        ev = p * float(r.odds) - 1
        if ev >= MIN_EV and p > MIN_P and float(r.odds) <= MAX_ODDS:
            rows.append({"home": r.home_name, "away": r.away_name, "pick": _pick(r),
                         "odds": float(r.odds), "p": p, "ev": ev})
    rows.sort(key=lambda x: -x["ev"])
    text = _message(rows)
    tg = Telegram(DATA_DIR, "Jalkapallo")
    ok = tg.laheta(text)
    print(f"Vetoja {len(rows)}; Telegram: {'OK' if ok else 'VIRHE'} {tg.virhe or ''}")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
