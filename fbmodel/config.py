"""Yhteiset asetukset: polut, sarjat, aikavyöhykkeet ja mallin versio."""
from __future__ import annotations

import json
import os
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parent.parent
# Data-hakemisto: GitHub Actionsissa data-haara kloonataan tänne.
DATA_DIR = Path(os.environ.get("FB_DATA_DIR", ROOT / "data"))
REPORT_DIR = Path(os.environ.get("FB_REPORT_DIR", DATA_DIR / "reports"))

HELSINKI = ZoneInfo("Europe/Helsinki")
UTC = ZoneInfo("UTC")

MODEL_VERSION = "1.0"
# Käyttäjän päätös 30.11.2026: vain joukkuevedot. Pelaajamarkkinat hinnoitellaan edelleen (data ja seuranta),
# mutta niistä ei kirjata vetoja eikä lähetetä Telegramiin.
PELAAJAVEDOT = False
# Käyttäjän oma kerroinkatto (2.0). Ehdolliset vedot merkitään, jos vaadittu kerroin ylittää tämän.
USER_MAX_ODDS = 2.00
# Telegramin "varmimmat" -suodatin: vain korkean osumatodennäköisyyden rivit, järkevällä kertoimella.
SAFE_MIN_P = 0.60
SAFE_MIN_ODDS = 1.40
SAFE_MAX_N = 5
# Kuinka paljon vaadittu kerroin saa olla yli nykyisen markkinahinnan. Yli tämän se on mallin ja markkinan
# erimielisyys, ei realistinen vetokohde (kirjojen välinen hajonta on yleensä muutamia prosentteja).
FEASIBLE_MAX_PREMIUM = 0.10
USER_AGENT = "jalkapallo-malli/1.0 (personal research; github.com)"

# Ensimmäinen kausi, joka ladataan football-data.co.uk:sta (alkuvuosi). Tilastot (kulmat, laukaukset) ovat
# päätasoilla mukana 2000-luvun alusta, keskikertoimet (Avg*) ja sulkukertoimet 2019-20 alkaen.
FIRST_SEASON = int(os.environ.get("FB_FIRST_SEASON", "2016"))

# Tilastot, joille joukkuemalli tehdään: nimi -> (kotisarake, vierassarake)
STATS = {
    "corners": ("hc", "ac"),
    "sot": ("hst", "ast"),
    "shots": ("hs", "as_"),
}

with open(ROOT / "config" / "leagues.json", encoding="utf-8") as f:
    LEAGUES: dict[str, dict] = {k: v for k, v in json.load(f).items() if not k.startswith("_")}

# Maa football-data-koodin etuliitteestä (joukkueen tunniste on maa + nimi, jotta samannimiset eivät sekoitu)
COUNTRY_PREFIX = {"E": "ENG", "SC": "SCO", "D": "GER", "I": "ITA", "SP": "ESP", "F": "FRA", "N": "NED",
                  "B": "BEL", "P": "POR", "T": "TUR", "G": "GRE"}


def country_of(league: str) -> str:
    for p in sorted(COUNTRY_PREFIX, key=len, reverse=True):
        if league.startswith(p):
            return COUNTRY_PREFIX[p]
    return league


def season_code(start_year: int) -> str:
    return f"{start_year % 100:02d}{(start_year + 1) % 100:02d}"


def current_season_start(today=None) -> int:
    import datetime as dt
    today = today or dt.date.today()
    return today.year if today.month >= 7 else today.year - 1
