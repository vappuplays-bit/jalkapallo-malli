"""Lähettää päivän ehdolliset vedot Telegramiin suoraan data-haaran linjat.csv:stä.

Tämä on erillinen "lähetä nyt" -polku: ei aja mallia uudelleen, vaan käyttää viimeisintä jo laskettua
reports/PÄIVÄ/linjat.csv-tiedostoa. Käyttää samoja TELEGRAM_TOKEN- ja TELEGRAM_CHAT_ID-salaisuuksia kuin muut ajot.
"""
from __future__ import annotations

import datetime as dt
import sys
from pathlib import Path

import pandas as pd

from fbmodel import report
from fbmodel.config import DATA_DIR, HELSINKI
from fbmodel.telegram import Telegram


def latest_linjat() -> Path | None:
    today = dt.datetime.now(HELSINKI).date().isoformat()
    p = DATA_DIR / "reports" / today / "linjat.csv"
    if p.exists():
        return p
    dirs = sorted((DATA_DIR / "reports").glob("20??-??-??"))
    for d in reversed(dirs):
        q = d / "linjat.csv"
        if q.exists():
            return q
    return None


def main() -> int:
    p = latest_linjat()
    if p is None:
        print("Ei linjat.csv-tiedostoa data-haarassa")
        return 1
    df = pd.read_csv(p)
    text = report.watchlist_lines(df)
    if not text:
        print(f"Ei ehdollisia rivejä tiedostossa {p}")
        return 0
    tg = Telegram(DATA_DIR, "Jalkapallo")
    bot = tg._bot_username()
    if bot:
        text = f"🤖 @{bot}\n\n{text}"
    ok = tg.laheta(text)
    print(f"Tiedosto: {p}")
    print(f"Telegram: {'OK' if ok else 'VIRHE'} {tg.virhe or ''} (viestejä {tg.lahetetty})")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
