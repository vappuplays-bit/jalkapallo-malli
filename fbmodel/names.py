"""Joukkueiden nimien yhdistäminen lähteiden välillä (football-data ↔ Kambi ↔ ESPN ↔ Understat).

Ehdokkaat rajataan saman sarjan kuluvan (tai edellisen) kauden joukkueisiin, joten sumea vertailu on luotettava.
Epävarmat osumat jätetään yhdistämättä ja kirjataan raporttiin.
"""
from __future__ import annotations

import difflib
import re
import unicodedata

STOP = {"fc", "afc", "cf", "sc", "ac", "as", "ss", "us", "ssc", "sv", "vfl", "vfb", "tsg", "fsv", "rb", "rc", "cd",
        "ud", "sd", "rcd", "ca", "cp", "sl", "fk", "sk", "bk", "if", "calcio", "club", "de", "del", "la", "le", "1",
        "04", "05", "1846", "1899", "1900", "1907", "1909", "1913", "1919", "hsc", "spvgg", "sg", "bv", "kv", "krc",
        "rsc", "royal", "the", "and", "city"}

# football-data-nimi (normalisoituna) -> yleisempi muoto
ALIASES = {
    "man united": "manchester united", "man utd": "manchester united", "man city": "manchester city",
    "nott m forest": "nottingham forest", "nottm forest": "nottingham forest", "wolves": "wolverhampton",
    "spurs": "tottenham", "sheffield weds": "sheffield wednesday", "sheffield utd": "sheffield united",
    "qpr": "queens park rangers", "mk dons": "milton keynes dons", "west brom": "west bromwich",
    "ath madrid": "atletico madrid", "ath bilbao": "athletic bilbao", "betis": "real betis",
    "sociedad": "real sociedad", "vallecano": "rayo vallecano", "espanol": "espanyol", "celta": "celta vigo",
    "sp gijon": "sporting gijon", "ein frankfurt": "eintracht frankfurt", "m gladbach": "monchengladbach",
    "fc koln": "koln", "paris sg": "paris saint germain", "st etienne": "saint etienne", "milan": "ac milan",
    "verona": "hellas verona", "sp lisbon": "sporting lisbon", "sp braga": "braga", "for sittard": "fortuna sittard",
    "psv eindhoven": "psv", "nijmegen": "nec nijmegen", "zwolle": "pec zwolle", "st truiden": "sint truiden",
    "st gilloise": "union saint gilloise", "oud heverlee leuven": "oh leuven", "dortmund": "borussia dortmund",
    "leverkusen": "bayer leverkusen", "bayern munich": "bayern munchen", "hertha": "hertha berlin",
    "greuther furth": "greuther furth", "inter": "inter milan", "roma": "as roma", "lazio": "lazio",
    "guimaraes": "vitoria guimaraes", "famalicao": "famalicao", "olympiakos": "olympiacos",
    "aek": "aek athens", "paok": "paok", "buyuksehyr": "istanbul basaksehir", "basaksehir": "istanbul basaksehir",
    "dundee united": "dundee utd", "hearts": "heart of midlothian", "st mirren": "saint mirren",
    "st johnstone": "saint johnstone", "wycombe": "wycombe wanderers", "bristol rvs": "bristol rovers",
    "leicester": "leicester city", "brighton": "brighton hove albion", "bournemouth": "afc bournemouth",
    "newcastle": "newcastle united", "west ham": "west ham united", "tottenham": "tottenham hotspur",
}


def norm(s: str | None) -> str:
    if not s:
        return ""
    s = unicodedata.normalize("NFKD", str(s)).encode("ascii", "ignore").decode()
    s = re.sub(r"[^a-z0-9 ]", " ", s.lower())
    s = re.sub(r"\s+", " ", s).strip()
    return ALIASES.get(s, s)


def tokens(s: str) -> set[str]:
    return {t for t in norm(s).split() if t not in STOP}


def similarity(a: str, b: str) -> float:
    na, nb = norm(a), norm(b)
    if not na or not nb:
        return 0.0
    if na == nb:
        return 1.0
    ta, tb = tokens(a), tokens(b)
    jac = len(ta & tb) / max(len(ta | tb), 1)
    seq = difflib.SequenceMatcher(None, " ".join(sorted(ta)), " ".join(sorted(tb))).ratio()
    contain = 0.0
    sa, sb = " ".join(sorted(ta)), " ".join(sorted(tb))
    if sa and sb and (sa in sb or sb in sa):
        contain = 0.9
    # yksittäinen pitkä yhteinen sana (esim. 'arsenal')
    long_hit = 0.85 if any(len(t) >= 5 and t in tb for t in ta) else 0.0
    return max(jac, seq * 0.95, contain, long_hit * (0.8 + 0.2 * jac))


def best_match(name: str, candidates: list[str], min_score: float = 0.6, min_margin: float = 0.08) -> str | None:
    if not candidates:
        return None
    scored = sorted(((similarity(name, c), c) for c in candidates), reverse=True)
    top = scored[0]
    second = scored[1][0] if len(scored) > 1 else 0.0
    if top[0] >= min_score and (top[0] - second >= min_margin or top[0] >= 0.99):
        return top[1]
    return None


def match_pair(home: str, away: str, fixtures: list[tuple[str, str]]) -> tuple[str, str] | None:
    """Valitsee ottelulistasta parhaiten sopivan (koti, vieras) -parin."""
    if not fixtures:
        return None
    scored = sorted(((similarity(home, h) + similarity(away, a), (h, a)) for h, a in fixtures), reverse=True)
    if scored[0][0] >= 1.2 and (len(scored) == 1 or scored[0][0] - scored[1][0] >= 0.15):
        return scored[0][1]
    return None
