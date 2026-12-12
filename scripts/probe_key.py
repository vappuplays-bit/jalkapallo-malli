"""Diagnostiikka (12.12.): mitä OddsPapin ilmaisavaimella saa – tili, kirjat ja monen kirjan kertoimet yhdellä
pyynnöllä. Ei koskaan tulosta avainta."""
from __future__ import annotations

import datetime as dt
import json
import os
import time

import requests

KEY = (os.environ.get("ODDSPAPI_KEY") or "").strip().strip('"').strip("'")
API = "https://api.oddspapi.io/v4"
if not KEY:
    print("NO KEY")
    raise SystemExit(1)


def get(path, **p):
    time.sleep(2.3)
    p["apiKey"] = KEY
    r = requests.get(f"{API}/{path}", params=p, timeout=60)
    try:
        js = r.json()
    except ValueError:
        js = r.text[:300]
    return r.status_code, js


st, acc = get("account")
subs = (acc.get("subscriptions") or [{}]) if isinstance(acc, dict) else [{}]
print("account", st, "kirjoja tilauksessa", len((subs[0] or {}).get("bookmakers") or {}))   # ei sähköpostia lokiin
st, bm = get("bookmakers")
lst = bm if isinstance(bm, list) else (bm.get("bookmakers") or bm.get("data") or []) if isinstance(bm, dict) else []
print("bookmakers", st, len(lst))
print(sorted({str(b.get("slug") or b.get("bookmaker") or b) for b in lst})[:400])
today = dt.date.today()
st, fx = get("fixtures", sportId=10, **{"from": today.isoformat(), "to": (today + dt.timedelta(days=1)).isoformat()})
fl = fx if isinstance(fx, list) else (fx.get("fixtures") or fx.get("data") or [])
champ = [f for f in fl if str(f.get("tournamentName")) in ("Premier League", "Championship") and f.get("hasOdds")]
print("fixtures", st, len(fl), "EPL/Championship", len(champ))
if champ:
    tid = champ[0]["tournamentId"]
    for bk in ("pinnacle,betsson,unibet,coolbet,nordicbet,leovegas,bet365", "betsson"):
        st, js = get("odds-by-tournaments", tournamentIds=str(tid), bookmaker=bk)
        l2 = js if isinstance(js, list) else (js.get("fixtures") or js.get("data") or []) if isinstance(js, dict) else []
        books = sorted({b for ev in l2 for b in (ev.get("bookmakerOdds") or {})})
        print("odds-by-tournaments", bk, st, "otteluita", len(l2), "kirjat", books, str(js)[:200] if st != 200 else "")
        if l2 and books:
            ev = l2[0]
            for b in books[:3]:
                m = (ev["bookmakerOdds"][b].get("markets") or {})
                print("  ", b, "markkinoita", len(m), "esim", list(m)[:8])
