"""Lähettää päivän ehdolliset vedot Telegramiin suoraan data-haaran linjat.csv:stä.

Tämä on erillinen "lähetä nyt" -polku: ei aja mallia uudelleen, vaan käyttää viimeisintä jo laskettua
reports/PÄIVÄ/linjat.csv-tiedostoa. Käyttää samoja TELEGRAM_TOKEN- ja TELEGRAM_CHAT_ID-salaisuuksia kuin muut ajot.
"""
from __future__ import annotations

import datetime as dt
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import pandas as pd  # noqa: E402

from fbmodel import report  # noqa: E402
from fbmodel.config import DATA_DIR, HELSINKI  # noqa: E402
from fbmodel.telegram import Telegram  # noqa: E402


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


def _private_chats(tg: Telegram, limit: int = 5) -> list[str]:
    """Viimeisimmät yksityischatit getUpdatesista. Käytetään manuaalisessa lähetyksessä, jotta viesti ei jää
    vanhaan chattiin, jos käyttäjä on joskus kirjoittanut botille useammasta keskustelusta."""
    try:
        js = tg._kutsu("getUpdates", {"limit": 100, "timeout": 0})
    except Exception:  # noqa: BLE001
        return []
    ids: list[str] = []
    for u in js.get("result", []):
        for k in ("message", "edited_message", "channel_post", "my_chat_member"):
            m = u.get(k)
            if isinstance(m, dict) and isinstance(m.get("chat"), dict):
                c = m["chat"]
                if c.get("type") == "private":
                    cid = str(c["id"])
                    if cid not in ids:
                        ids.append(cid)
    return ids[-limit:]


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
    chats = _private_chats(tg)
    if chats:
        sent = sum(1 for cid in chats if tg._laheta_osa(cid, text))
        ok = sent > 0
        if sent:
            tg.virhe = None
        print(f"Lähetettiin {sent}/{len(chats)} chatille: {', '.join(chats)}")
    else:
        ok = tg.laheta(text)
    print(f"Tiedosto: {p}")
    print(f"Telegram: {'OK' if ok else 'VIRHE'} {tg.virhe or ''} (viestejä {tg.lahetetty})")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
