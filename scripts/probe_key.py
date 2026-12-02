"""Diagnostiikka: kokeile OddsPapin base-URL/auth-yhdistelmiä ja tulosta statuskoodit (ei avainta)."""
from __future__ import annotations

import os
import requests

KEY = (os.environ.get("ODDSPAPI_KEY") or "").strip().strip('"').strip("'")
BASES = [
    "https://v5.oddspapi.io/en",
    "https://v5.oddspapi.io",
    "https://api.oddspapi.io/v5/en",
    "https://api.oddspapi.io/v1",
    "https://api.oddspapi.io",
    "https://oddspapi.io/api/v5/en",
    "https://us.api.oddspapi.io/v5/en",
    "https://v5.oddspapi.io/us",
    "https://api.odds-api.io/v3",
    "https://api.the-odds-api.com/v4",
]
PATHS = ["/bookmakers", "/fixtures/today"]
MODES = ["param", "header", "bearer"]

if not KEY:
    print("NO KEY")
    raise SystemExit(1)

for base in BASES:
    for path in PATHS:
        for mode in MODES:
            p = {}
            h = {"User-Agent": "odds-probe/1.0"}
            if mode == "param":
                p["apiKey"] = KEY
            elif mode == "header":
                h["X-API-Key"] = KEY
            else:
                h["Authorization"] = f"Bearer {KEY}"
            try:
                r = requests.get(base + path, params=p, headers=h, timeout=20)
                body = r.text[:120].replace("\n", " ")
                print(f"{r.status_code} {mode:6} {base + path} :: {body}")
                if r.status_code == 200:
                    print("OK_BASE", base, mode)
            except Exception as exc:  # noqa: BLE001
                print(f"ERR {mode:6} {base + path} :: {exc}")
