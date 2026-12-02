"""Pinnacle-ankkuri jalkapallon kulma- ja laukausmarkkinoille (OddsPapi).

Hakee OddsPapin ilmaisella avaimella Pinnaclen kertoimet, devigaa ne ja vertaa Kambin/Unibetin
hintoihin. Veto syntyy vain, jos Pinnaclen reilu todennäköisyys antaa Unibetin kertoimella
vähintään 2 % EV:n, osuma on yli 50 % ja kerroin enintään 2,00.

Tämä on erillinen "lähetä nyt" -polku: ei vaadi koko mallin ajamista. Käyttää samoja
TELEGRAM_TOKEN- ja ODDSPAPI_KEY-salaisuuksia kuin muut ajot.
"""
from __future__ import annotations

import datetime as dt
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import pandas as pd  # noqa: E402

from fbmodel import http, kambi, names  # noqa: E402
from fbmodel.config import DATA_DIR, HELSINKI  # noqa: E402
from fbmodel.telegram import Telegram  # noqa: E402

API = "https://v5.oddspapi.io/en"
SPORT_SOCCER = 10
BOOK = "pinnacle"
MIN_EV = 0.02
MIN_P = 0.50
MAX_ODDS = 2.00
MAX_FIXTURES = 30

TARGET_TYPES = {
    "totals-corners": ("corners_total", None),
    "totals-shots": ("shots_total", None),
}
for i, side in ((1, "home"), (2, "away")):
    TARGET_TYPES[f"teamtotals-corners-team{i}"] = ("corners_team", side)
    TARGET_TYPES[f"teamtotals-shots-team{i}"] = ("shots_team", side)


_OK: tuple[str, str] | None = None


def _key() -> str | None:
    k = (os.environ.get("ODDSPAPI_KEY") or "").strip().strip('"').strip("'")
    return k or None


def _get(path: str, params: dict | None = None):
    global _OK
    key = _key()
    if not key:
        raise RuntimeError("ODDSPAPI_KEY puuttuu")
    bases = list(dict.fromkeys([os.environ.get("ODDSPAPI_BASE") or API,
                                "https://api.oddspapi.io/v1", "https://api.oddspapi.io"]))
    modes = [("param", {}), ("header", {"X-API-Key": key}), ("bearer", {"Authorization": f"Bearer {key}"})]
    cand = [_OK] if _OK else [(b, m) for b in bases for m, _ in modes]
    last = None
    for base, mode in cand:
        p = dict(params or {})
        headers = {}
        if mode == "param":
            p["apiKey"] = key
        elif mode == "header":
            headers = {"X-API-Key": key}
        else:
            headers = {"Authorization": f"Bearer {key}"}
        try:
            js = http.get_json(f"{base}/{path}", params=p, headers=headers, timeout=60.0)
            _OK = (base, mode)
            return js
        except Exception as exc:  # noqa: BLE001
            last = exc
    raise last or RuntimeError("OddsPapi-haku epäonnistui")


def _fixtures():
    js = _get("fixtures/today", {"sportId": SPORT_SOCCER, "bookmakers": BOOK})
    return js if isinstance(js, list) else (js.get("fixtures") or [])


def _markets() -> dict[int, dict]:
    js = _get("markets", {"sportId": SPORT_SOCCER})
    lst = js if isinstance(js, list) else (js.get("markets") or [])
    return {int(m["marketId"]): m for m in lst if m.get("marketId") is not None}


def _odds(fixture_id: str) -> dict:
    js = _get("fixtures/odds", {"fixtureId": fixture_id, "bookmakers": BOOK})
    return (js or {}).get("odds", {}).get(BOOK, {}) or {}


def _fixture_match(fixture: dict, home: str, away: str) -> bool:
    p = fixture.get("participants") or {}
    a, b = p.get("participant1Name"), p.get("participant2Name")
    if not a or not b:
        return False
    h = names.best_match(home, [a, b])
    aw = names.best_match(away, [a, b])
    return bool(h and aw and h != aw)


def _sharp_map(fixtures: list[dict], events: pd.DataFrame, markets: dict[int, dict]) -> dict:
    """(event_id, market, side, line) -> p_sharp Pinnaclen devigatuista hinnoista."""
    out = {}
    used = 0
    for ev in events.drop_duplicates("event_id").itertuples(index=False):
        fx = next((f for f in fixtures if _fixture_match(f, ev.home_name, ev.away_name)), None)
        if fx is None or used >= MAX_FIXTURES:
            continue
        if not ((fx.get("bookmakers") or {}).get(BOOK) or {}).get("hasOdds"):
            continue
        try:
            odds = _odds(str(fx["fixtureId"]))
        except Exception as exc:  # noqa: BLE001
            print(f"OddsPapi: {ev.home_name}-{ev.away_name} haku epäonnistui: {exc}", flush=True)
            continue
        used += 1
        by_market: dict[int, list] = {}
        for row in odds.values():
            by_market.setdefault(int(row.get("marketId")), []).append(row)
        for mid, rows in by_market.items():
            m = markets.get(mid) or {}
            typ = str(m.get("marketType") or "")
            if typ not in TARGET_TYPES:
                continue
            market, side = TARGET_TYPES[typ]
            line = m.get("handicap")
            if line is None:
                continue
            # outcomeId -> outcomeName
            oname = {int(o["outcomeId"]): str(o.get("outcomeName") or "") for o in (m.get("outcomes") or [])
                     if o.get("outcomeId") is not None}
            prices = {}
            for r in rows:
                if not r.get("active", True):
                    continue
                oid = int(r.get("outcomeId"))
                nm = oname.get(oid, "").lower()
                if nm.startswith("over"):
                    prices["over"] = float(r["price"])
                elif nm.startswith("under"):
                    prices["under"] = float(r["price"])
            if len(prices) != 2 or min(prices.values()) <= 1.0:
                continue
            inv = {k: 1.0 / v for k, v in prices.items()}
            s = sum(inv.values())
            if s <= 0:
                continue
            for sel, p in (("over", inv["over"] / s), ("under", inv["under"] / s)):
                out[(ev.event_id, market, side, float(line), sel)] = float(p)
    print(f"OddsPapi: {used} ottelua, {len(out)} sharp-riviä", flush=True)
    return out


MKT_FI = {"corners_total": "Kulmat", "corners_team": "Joukkueen kulmat",
          "shots_total": "Laukaukset", "shots_team": "Joukkueen laukaukset"}
SEL_FI = {"over": "yli", "under": "alle"}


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
                "Yksikään kulma- tai laukausrivi ei yltänyt 2 %:n EV:hen Pinnaclen reilua hintaa vastaan "
                "(osuma > 50 %, kerroin ≤ 2,00).")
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
    o = o[o["market"].isin(["corners_total", "corners_team", "shots_total", "shots_team"])].copy()
    try:
        fixtures = _fixtures()
        markets = _markets()
    except Exception as exc:  # noqa: BLE001
        print(f"OddsPapi-haku epäonnistui: {exc}")
        _status("⚽ <b>Pinnacle-ankkuri ei ole käytössä</b>\n\n"
                f"OddsPapi vastasi virheellä: {exc}. Tarkista <code>ODDSPAPI_KEY</code> "
                "(ilmainen avain, aktivoitu) ja aja uudelleen. Ei vetoja tänään.")
        return 1
    sharp = _sharp_map(fixtures, o, markets)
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
