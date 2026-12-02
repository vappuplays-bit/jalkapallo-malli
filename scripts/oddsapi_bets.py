"""Pinnacle-ankkuri jalkapallon kulma- ja laukausmarkkinoille (OddsPapi v4).

Hakee OddsPapin ilmaisella avaimella Pinnaclen kertoimet, devigaa ne ja vertaa Kambin/Unibetin
hintoihin. Veto syntyy vain, jos Pinnaclen reilu todennÃ¤kÃ¶isyys antaa Unibetin kertoimella vÃ¤hintÃ¤Ã¤n
2 % EV:n, osuma on yli 50 % ja kerroin enintÃ¤Ã¤n 2,00.
"""
from __future__ import annotations

import datetime as dt
import os
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import pandas as pd  # noqa: E402

from fbmodel import http, kambi, names  # noqa: E402
from fbmodel.config import DATA_DIR  # noqa: E402
from fbmodel.telegram import Telegram  # noqa: E402

API = "https://api.oddspapi.io/v4"
MIN_EV = 0.02
MIN_P = 0.50
MAX_ODDS = 2.00
MAX_FIXTURES = 8          # free-plané…é¢: 250 pyyntÃ¶Ã¤/kk
BOOK = "pinnacle"
WAIT = 2.2                # v4:n minimivÃ¤li samaan endpointtiin

TARGET = {
    "totals-corners": ("corners_total", None),
    "teamtotals-corners-team1": ("corners_team", "home"),
    "teamtotals-corners-team2": ("corners_team", "away"),
    "totals-shots": ("shots_total", None),
    "teamtotals-shots-team1": ("shots_team", "home"),
    "teamtotals-shots-team2": ("shots_team", "away"),
}
MKT_FI = {"corners_total": "Kulmat", "corners_team": "Joukkueen kulmat",
          "shots_total": "Laukaukset", "shots_team": "Joukkueen laukaukset"}
SEL_FI = {"over": "yli", "under": "alle"}
_last = 0.0


def _key() -> str | None:
    k = (os.environ.get("ODDSPAPI_KEY") or "").strip().strip('"').strip("'")
    return k or None


def _get(path: str, params: dict | None = None):
    global _last
    key = _key()
    if not key:
        raise RuntimeError("ODDSPAPI_KEY puuttuu")
    wait = WAIT - (time.time() - _last)
    if wait > 0:
        time.sleep(wait)
    p = dict(params or {})
    p["apiKey"] = key
    try:
        return http.get_json(f"{API}/{path}", params=p, timeout=60.0)
    finally:
        _last = time.time()


def _fixtures() -> list[dict]:
    today = dt.datetime.now(dt.timezone.utc).date()
    js = _get("fixtures", {"sportId": 10, "from": today.isoformat(),
                           "to": (today + dt.timedelta(days=1)).isoformat()})
    lst = js if isinstance(js, list) else (js.get("fixtures") or js.get("data") or [])
    return lst


def _markets() -> dict[int, dict]:
    js = _get("markets", {"sportId": 10})
    lst = js if isinstance(js, list) else (js.get("markets") or js.get("data") or [])
    return {int(m["marketId"]): m for m in lst if m.get("marketId") is not None}


def _match(ev: dict, home: str, away: str) -> bool:
    a, b = ev.get("participant1Name"), ev.get("participant2Name")
    if not a or not b:
        return False
    h = names.best_match(home, [a, b])
    aw = names.best_match(away, [a, b])
    return bool(h and aw and h != aw)


def _sharp_map(k_events: pd.DataFrame, fixtures: list[dict], markets: dict[int, dict]) -> dict:
    out = {}
    used = 0
    for ev in k_events.drop_duplicates("event_id").itertuples(index=False):
        if used >= MAX_FIXTURES:
            break
        fx = next((f for f in fixtures if _match(f, ev.home_name, ev.away_name) and f.get("hasOdds")), None)
        if fx is None:
            continue
        try:
            js = _get("odds", {"fixtureId": fx["fixtureId"], "bookmakers": BOOK})
        except Exception as exc:  # noqa: BLE001
            print(f"odds epÃ¤onnistui {ev.home_name}-{ev.away_name}: {exc}", flush=True)
            continue
        used += 1
        bo = (js.get("bookmakerOdds") or {}).get(BOOK) or {}
        mdict = bo.get("markets") if isinstance(bo.get("markets"), dict) else bo
        for mid, md in mdict.items():
            if not str(mid).isdigit():
                continue
            meta = markets.get(int(mid)) or {}
            typ = str(meta.get("marketType") or "")
            if typ not in TARGET or str(meta.get("period") or "") != "fulltime":
                continue
            market, side = TARGET[typ]
            try:
                line = float(meta.get("handicap"))
            except (TypeError, ValueError):
                continue
            oname = {int(o["outcomeId"]): str(o.get("outcomeName") or "").lower()
                     for o in (meta.get("outcomes") or []) if o.get("outcomeId") is not None}
            prices = {}
            for oid, od in (md.get("outcomes") or {}).items():
                try:
                    price = float((od.get("players") or {}).get("0", {}).get("price"))
                except (TypeError, ValueError):
                    continue
                nm = oname.get(int(oid), "")
                if nm.startswith("over"):
                    prices["over"] = price
                elif nm.startswith("under"):
                    prices["under"] = price
            if len(prices) != 2 or min(prices.values()) <= 1.0:
                continue
            inv = {k: 1.0 / v for k, v in prices.items()}
            s = sum(inv.values())
            for sel, p in (("over", inv["over"] / s), ("under", inv["under"] / s)):
                out[(ev.event_id, market, side, line, sel)] = float(p)
    print(f"OddsPapi: {used} ottelua, {len(out)} sharp-riviÃ¤", flush=True)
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
        return ("âš½ <b>Pinnacle-ankkuri: ei vetoja tÃ¤nÃ¤Ã¤n</b>\n\n"
                "YksikÃ¤Ã¤n kulma- tai laukausrivi ei yltÃ¤nyt 2 %:n EV:hen Pinnaclen reilua hintaa vastaan "
                "(osuma > 50 %, kerroin â‰¤ 2,00).")
    lines = ["âš½ <b>Pinnacle-ankkuri â€“ tÃ¤mÃ¤n pÃ¤ivÃ¤n vedot</b>",
             "Reilu hinta Pinnaclelta, vastapuoli Unibet. Pelaa vain alla olevalla kertoimella."]
    for r in rows[:10]:
        lines.append(
            f"<b>{r['home']} â€“ {r['away']}</b>\n"
            f"{r['pick']}\n"
            f"Unibet {r['odds']:.2f} Â· EV {100 * r['ev']:+.1f} % Â· Pinnacle {100 * r['p']:.0f} %"
        )
    return "\n\n".join(lines)


def _status(text: str) -> None:
    try:
        Telegram(DATA_DIR, "Jalkapallo").laheta(text)
    except Exception as exc:  # noqa: BLE001
        print(f"Telegram-status epÃ¤onnistui: {exc}", flush=True)


def main() -> int:
    try:
        o, _ = kambi.snapshot(hours_ahead=14)
    except Exception as exc:  # noqa: BLE001
        print(f"Kambi-haku epÃ¤onnistui: {exc}")
        _status("âš½ Pinnacle-ankkuri: Kambi-haku epÃ¤onnistui, ei vetoja tÃ¤nÃ¤Ã¤n.")
        return 1
    if o is None or o.empty:
        print("Ei Kambi-kertoimia")
        return 1
    o = o[o["market"].isin(["corners_total", "corners_team", "shots_total", "shots_team"])].copy()
    try:
        fixtures = _fixtures()
        markets = _markets()
    except Exception as exc:  # noqa: BLE001
        print(f"OddsPapi-haku epÃ¤onnistui: {exc}")
        _status("âš½ <b>Pinnacle-ankkuri ei ole kÃ¤ytÃ¶ssÃ¤</b>\n\n"
                f"OddsPapi vastasi virheellÃ¤: {exc}. Tarkista avain ja aja uudelleen. Ei vetoja tÃ¤nÃ¤Ã¤n.")
        return 1
    sharp = _sharp_map(o, fixtures, markets)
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
    for r in rows:
        print(f"VETO {r['home']}-{r['away']} | {r['pick']} | {r['odds']:.2f} | p={r['p']:.3f} ev={r['ev']:.3%}",
              flush=True)
    tg = Telegram(DATA_DIR, "Jalkapallo")
    ok = tg.laheta(_message(rows))
    print(f"Vetoja {len(rows)}; Telegram: {'OK' if ok else 'VIRHE'} {tg.virhe or ''}")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())

