"""Pinnacle-ankkuri jalkapallon kulma- ja laukausmarkkinoille (OddsPapi v4).

Hakee OddsPapin ilmaisella avaimella Pinnaclen kertoimet, devigaa ne ja vertaa Kambin/Unibetin
hintoihin. Veto syntyy vain, jos Pinnaclen reilu todennäköisyys antaa Unibetin kertoimella vähintään
2 % EV:n, osuma on yli 50 % ja kerroin 1,50–2,50.

Ottelut yhdistetään sekä nimillä että alkamisajalla, jotta esim. eri sarjojen samannimiset
joukkueet tai simulaatiosarjat (SRL) eivät sekoitu keskenään. Kertoimet haetaan kerralla koko
liigasta (/odds-by-tournaments), jotta ilmaisen planin pyyntökiintiö riittää pidemmälle.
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
MAX_ODDS = 2.50          # käyttäjän raja 1,50–2,50 (8.12.)
MIN_ODDS = 1.50          # käyttäjän rajaus 6.12.
MAX_MATCHES = 20          # korkeintaan näin monta ottelua per skannaus
BOOK = "pinnacle"
WAIT = 2.2                # v4:n minimiväli samaan endpointtiin
KICKOFF_H = 3.0           # sallittu ero Kambin ja OddsPapin alkamisajassa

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
        return http.get_json(f"{API}/{path}", params=p, timeout=90.0)
    finally:
        _last = time.time()


def _fixtures() -> list[dict]:
    today = dt.datetime.now(dt.timezone.utc).date()
    js = _get("fixtures", {"sportId": 10, "from": today.isoformat(),
                           "to": (today + dt.timedelta(days=2)).isoformat()})
    lst = js if isinstance(js, list) else (js.get("fixtures") or js.get("data") or [])
    return lst


def _markets() -> dict[int, dict]:
    js = _get("markets", {"sportId": 10})
    lst = js if isinstance(js, list) else (js.get("markets") or js.get("data") or [])
    return {int(m["marketId"]): m for m in lst if m.get("marketId") is not None}


def _kickoff(value) -> pd.Timestamp | None:
    try:
        t = pd.Timestamp(value)
    except (TypeError, ValueError):
        return None
    if pd.isna(t):
        return None
    return t.tz_localize("UTC") if t.tzinfo is None else t.tz_convert("UTC")


EI_ALKAMATON = ("live", "finish", "ended", "cancel", "postpon", "interrupt", "abandon", "suspend", "1st", "2nd",
                "half", "break")


def _ennen_alkua(f: dict) -> bool:
    """Alkamaton ottelu. OddsPapin tilanimi on vaihdellut ("pre-game", "Not started", "Scheduled"...), joten
    hylätään vain selvästi alkaneet tai päättyneet."""
    st = str(f.get("statusName") or "").lower()
    return not any(x in st for x in EI_ALKAMATON)


def _fixture_for(ev, fixtures: list[dict]) -> dict | None:
    """Valitse ottelu, jonka molemmat nimet täsmäävät ja joka alkaa samaan aikaan."""
    t0 = _kickoff(getattr(ev, "start", None))
    scored = []
    for f in fixtures:
        if not f.get("hasOdds"):
            continue
        if not _ennen_alkua(f):
            continue
        a, b = f.get("participant1Name"), f.get("participant2Name")
        if not a or not b:
            continue
        if t0 is not None:
            t1 = _kickoff(f.get("startTime"))
            if t1 is None or abs((t1 - t0).total_seconds()) > KICKOFF_H * 3600:
                continue
        sh, sa = names.similarity(ev.home_name, a), names.similarity(ev.away_name, b)
        if min(sh, sa) < 0.85:
            continue
        scored.append((sh + sa, f))
    if not scored:
        return None
    scored.sort(key=lambda x: -x[0])
    if len(scored) > 1 and scored[0][0] - scored[1][0] < 0.10:
        return None
    return scored[0][1]


def _odds_by_tournaments(fixtures: list[dict]) -> dict[str, dict]:
    """Hae koko liigan kertoimet yhdellä pyynnöllä (max 5 liigaa / pyyntö)."""
    tids: list[int] = []
    for f in fixtures:
        try:
            tid = int(f["tournamentId"])
        except (KeyError, TypeError, ValueError):
            continue
        if tid not in tids:
            tids.append(tid)
    out: dict[str, dict] = {}
    for i in range(0, len(tids), 5):
        chunk = tids[i:i + 5]
        js = _get("odds-by-tournaments", {"tournamentIds": ",".join(map(str, chunk)),
                                          "bookmaker": BOOK})
        lst = js if isinstance(js, list) else (js.get("fixtures") or js.get("data") or [])
        for ev in lst:
            bo = (ev.get("bookmakerOdds") or {}).get(BOOK) or {}
            if bo.get("bookmakerIsActive") is False or bo.get("suspended"):
                continue
            mdict = bo.get("markets") if isinstance(bo.get("markets"), dict) else bo
            if isinstance(mdict, dict) and mdict:
                out[str(ev.get("fixtureId"))] = mdict
    return out


def _sharp_map(k_events: pd.DataFrame, fixtures: list[dict], markets: dict[int, dict]) -> dict:
    out = {}
    matched = []
    for ev in k_events.drop_duplicates("event_id").itertuples(index=False):
        if len(matched) >= MAX_MATCHES:
            break
        fx = _fixture_for(ev, fixtures)
        if fx is None:
            print(f"ei otteluparia: {ev.home_name}-{ev.away_name}", flush=True)
            continue
        matched.append((ev, fx))
    odds_map = _odds_by_tournaments([fx for _, fx in matched])
    used = 0
    for ev, fx in matched:
        mdict = odds_map.get(str(fx.get("fixtureId")))
        if not mdict:
            continue
        used += 1
        for mid, md in mdict.items():
            if not str(mid).isdigit():
                continue
            if md.get("marketActive") is False:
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
                entry = (od.get("players") or {}).get("0") or {}
                if entry.get("active") is False:
                    continue
                try:
                    price = float(entry.get("price"))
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
    print(f"OddsPapi: {used}/{len(matched)} ottelua, {len(out)} sharp-riviä", flush=True)
    return out


def _pick(r) -> str:
    line = float(r.line) if pd.notna(r.line) else None
    sel = SEL_FI.get(str(r.selection), str(r.selection))
    label = MKT_FI.get(str(r.market), str(r.market))
    if str(r.market).endswith("_total"):
        return f"{label} {sel} {line:g}"
    team = str(getattr(r, "participant", "") or "")
    if not team or team.lower() == "nan":
        team = r.home_name if str(r.side) == "home" else r.away_name
    return f"{team}: {label} {sel} {line:g}"


def _row_text(r: dict) -> str:
    return (f"<b>{r['home']} – {r['away']}</b>\n"
            f"{r['pick']}\n"
            f"Unibet {r['odds']:.2f} · EV {100 * r['ev']:+.1f} % · Pinnacle {100 * r['p']:.0f} %")


def _message(rows: list[dict], near: list[dict] | None = None) -> str:
    near = near or []
    if not rows:
        lines = ["⚽ <b>Pinnacle-ankkuri: ei vetoja tänään</b>",
                 "Yksikään kulma- tai laukausrivi ei yltänyt 2 %:n EV:hen Pinnaclen reilua hintaa "
                 "vastaan (osuma > 50 %, kerroin ≤ 2,00)."]
        if near:
            lines.append("<b>Parhaat erot (ei pelata)</b>")
            lines.extend(_row_text(r) for r in near[:3])
            if max(r["ev"] for r in near) <= 0:
                lines.append("Kaikki rivit ovat Pinnaclen reilua hintaa huonompia.")
        return "\n\n".join(lines)
    lines = ["⚽ <b>Pinnacle-ankkuri – tämän päivän vedot</b>",
             "Reilu hinta Pinnaclelta, vastapuoli Unibet. Pelaa vain alla olevalla kertoimella."]
    lines.extend(_row_text(r) for r in rows[:10])
    if near:
        lines.append("<b>Parhaat erot (ei pelata)</b>")
        lines.extend(_row_text(r) for r in near[:3])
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
        # Ei tulevia otteluita ikkunassa: ei virhe, ei Telegram-viestiä eikä hälytystä.
        print("Ei Kambi-kertoimia (ei tulevia otteluita)")
        return 0
    o = o[o["market"].isin(["corners_total", "corners_team", "shots_total", "shots_team"])].copy()
    if o.empty:
        # Otteluita voi olla, mutta ei kulma-/laukausmarkkinoita: ei raportoitavaa.
        print("Ei kulma- tai laukausmarkkinoita")
        return 0
    try:
        fixtures = _fixtures()
        markets = _markets()
    except Exception as exc:  # noqa: BLE001
        print(f"OddsPapi-haku epäonnistui: {exc}")
        if "429" in str(exc):
            # Ilmaiskiintiö täynnä: ei viestiä Telegramiin eikä kaatunutta ajoa, yritetään seuraavalla ajolla.
            print("OddsPapin kiintiö täynnä (429) – ohitetaan hiljaa")
            return 0
        _status("⚽ <b>Pinnacle-ankkuri ei ole käytössä</b>\n\n"
                f"OddsPapi vastasi virheellä: {exc}. Tarkista avain ja aja uudelleen. Ei vetoja tänään.")
        return 1
    n_odds = sum(1 for f in fixtures if f.get("hasOdds"))
    n_pre = sum(1 for f in fixtures if f.get("hasOdds") and _ennen_alkua(f))
    tilat = sorted({str(f.get("statusName")) for f in fixtures})
    turn = sorted({str(f.get("tournamentName") or f.get("tournamentId")) for f in fixtures})
    print(f"OddsPapi fixtures: {len(fixtures)}, kertoimia {n_odds}, pre-game {n_pre}; sarjoja {len(turn)}: "
          f"{', '.join(turn[:25])}; tilat {tilat}", flush=True)
    sharp = _sharp_map(o, fixtures, markets)
    rows = []
    near = []
    for r in o.itertuples(index=False):
        side = r.side if isinstance(r.side, str) and r.side else None
        p = sharp.get((r.event_id, r.market, side, float(r.line) if pd.notna(r.line) else None, r.selection))
        if p is None:
            continue
        ev = p * float(r.odds) - 1
        row = {"home": r.home_name, "away": r.away_name, "pick": _pick(r),
               "odds": float(r.odds), "p": p, "ev": ev}
        if ev >= MIN_EV and p > MIN_P and MIN_ODDS <= float(r.odds) <= MAX_ODDS:
            rows.append(row)
        elif p > MIN_P:
            near.append(row)
    rows.sort(key=lambda x: -x["ev"])
    near.sort(key=lambda x: -x["ev"])
    for r in rows:
        print(f"VETO {r['home']}-{r['away']} | {r['pick']} | {r['odds']:.2f} | "
              f"p={r['p']:.3f} ev={r['ev']:.3%}", flush=True)
    for r in near[:3]:
        print(f"LAHELLA {r['home']}-{r['away']} | {r['pick']} | {r['odds']:.2f} | "
              f"p={r['p']:.3f} ev={r['ev']:.3%}", flush=True)
    tg = Telegram(DATA_DIR, "Jalkapallo")
    ok = tg.laheta(_message(rows, near))
    print(f"Vetoja {len(rows)}; Telegram: {'OK' if ok else 'VIRHE'} {tg.virhe or ''}")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
