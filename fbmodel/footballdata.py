"""football-data.co.uk: tulokset, ottelutilastot (kulmat, laukaukset, SOT, rikkeet, kortit, xG 2026-27 alkaen)
ja kertoimet (avaus ja sulku). Ilmainen, ei avainta.

Sarjatiedostot: https://www.football-data.co.uk/mmz4281/<kausi>/<sarja>.csv (kausi esim. 2627)
Tulevat ottelut nykykertoimin: https://www.football-data.co.uk/fixtures.csv

Kertoimien lähdejärjestys sulkukertoimille: Pinnacle (PSC*, poistui kesken 2025-26, kun Pinnaclen avoin API
suljettiin), Betfair Exchange (BFEC*, 2024-25 alkaen), markkinan keskiarvo (AvgC*), Bet365 (B365C*).
"""
from __future__ import annotations

import hashlib
import io
from pathlib import Path

import numpy as np
import pandas as pd

from . import http
from .config import FIRST_SEASON, LEAGUES, country_of, current_season_start, season_code

BASE = "https://www.football-data.co.uk"

STAT_COLS = {
    "FTHG": "fthg", "FTAG": "ftag", "HTHG": "hthg", "HTAG": "htag",
    "HS": "hs", "AS": "as_", "HST": "hst", "AST": "ast", "HC": "hc", "AC": "ac",
    "HF": "hf", "AF": "af", "HFKC": "hfkc", "AFKC": "afkc", "HY": "hy", "AY": "ay", "HR": "hr", "AR": "ar",
    "HxG": "hxg", "AxG": "axg",
}

# (tuloste-etuliite, [(H, D, A) -sarakkeet lähdejärjestyksessä])
X12_SOURCES = {
    "c": [("PSCH", "PSCD", "PSCA", "pinnacle"), ("BFECH", "BFECD", "BFECA", "betfair_ex"),
          ("AvgCH", "AvgCD", "AvgCA", "avg"), ("B365CH", "B365CD", "B365CA", "b365")],
    "o": [("PSH", "PSD", "PSA", "pinnacle"), ("BFEH", "BFED", "BFEA", "betfair_ex"),
          ("AvgH", "AvgD", "AvgA", "avg"), ("B365H", "B365D", "B365A", "b365")],
}
OU_SOURCES = {
    "c": [("PC>2.5", "PC<2.5", "pinnacle"), ("BFEC>2.5", "BFEC<2.5", "betfair_ex"),
          ("AvgC>2.5", "AvgC<2.5", "avg"), ("B365C>2.5", "B365C<2.5", "b365")],
    "o": [("P>2.5", "P<2.5", "pinnacle"), ("BFE>2.5", "BFE<2.5", "betfair_ex"),
          ("Avg>2.5", "Avg<2.5", "avg"), ("B365>2.5", "B365<2.5", "b365")],
}
AH_SOURCES = {
    "c": [("AHCh", "PCAHH", "PCAHA"), ("AHCh", "BFECAHH", "BFECAHA"), ("AHCh", "AvgCAHH", "AvgCAHA")],
    "o": [("AHh", "PAHH", "PAHA"), ("AHh", "BFEAHH", "BFEAHA"), ("AHh", "AvgAHH", "AvgAHA")],
}


def read_csv_bytes(content: bytes) -> pd.DataFrame:
    for enc in ("utf-8-sig", "latin-1"):
        try:
            df = pd.read_csv(io.BytesIO(content), encoding=enc, on_bad_lines="skip", low_memory=False)
            break
        except UnicodeDecodeError:
            continue
    df.columns = [str(c).replace("﻿", "").replace("ï»¿", "").strip() for c in df.columns]
    return df


def _parse_dates(s: pd.Series) -> pd.Series:
    d = pd.to_datetime(s, format="%d/%m/%Y", errors="coerce")
    m = d.isna()
    if m.any():
        d[m] = pd.to_datetime(s[m], format="%d/%m/%y", errors="coerce")
    return d


def match_id(league: str, date: pd.Timestamp, home: str, away: str) -> str:
    key = f"{league}|{date:%Y-%m-%d}|{home}|{away}"
    return hashlib.sha1(key.encode()).hexdigest()[:12]


def _pick(df: pd.DataFrame, sources: list[tuple], n_out: int) -> tuple[np.ndarray, np.ndarray]:
    """Valitsee riveittäin ensimmäisen lähteen, jonka kaikki sarakkeet ovat kelvollisia (> 1.0)."""
    out = np.full((len(df), n_out), np.nan)
    src = np.full(len(df), None, dtype=object)
    for spec in sources:
        cols, name = spec[:n_out], spec[n_out] if len(spec) > n_out else spec[0]
        if not all(c in df.columns for c in cols):
            continue
        vals = df[list(cols)].apply(pd.to_numeric, errors="coerce").to_numpy(dtype=float)
        ok = np.all(vals > 1.0, axis=1) & np.isnan(out[:, 0])
        out[ok] = vals[ok]
        src[ok] = name
    return out, src


def _pick_ah(df: pd.DataFrame, sources: list[tuple]) -> np.ndarray:
    out = np.full((len(df), 3), np.nan)
    for line_c, hc, ac in sources:
        if not all(c in df.columns for c in (line_c, hc, ac)):
            continue
        vals = df[[line_c, hc, ac]].apply(pd.to_numeric, errors="coerce").to_numpy(dtype=float)
        ok = np.isfinite(vals[:, 0]) & (vals[:, 1] > 1.0) & (vals[:, 2] > 1.0) & np.isnan(out[:, 1])
        out[ok] = vals[ok]
    return out


def normalize(raw: pd.DataFrame, league: str, season: int) -> pd.DataFrame:
    df = raw.dropna(subset=["HomeTeam", "AwayTeam"]).copy()
    if df.empty:
        return pd.DataFrame()
    df["date"] = _parse_dates(df["Date"].astype(str))
    df = df[df["date"].notna()].copy()
    country = country_of(league)
    out = pd.DataFrame({
        "league": league, "season": season, "date": df["date"].values,
        "time": df["Time"].astype(str).values if "Time" in df.columns else None,
        "home": df["HomeTeam"].astype(str).str.strip().values,
        "away": df["AwayTeam"].astype(str).str.strip().values,
        "referee": df["Referee"].values if "Referee" in df.columns else None,
    })
    out["home_key"] = country + "|" + out["home"]
    out["away_key"] = country + "|" + out["away"]
    for src, dst in STAT_COLS.items():
        out[dst] = pd.to_numeric(df[src], errors="coerce").values if src in df.columns else np.nan
    for pre in ("c", "o"):
        x, s = _pick(df, X12_SOURCES[pre], 3)
        out[f"{pre}_h"], out[f"{pre}_d"], out[f"{pre}_a"] = x[:, 0], x[:, 1], x[:, 2]
        out[f"{pre}_src"] = s
        ou, s2 = _pick(df, OU_SOURCES[pre], 2)
        out[f"{pre}_o25"], out[f"{pre}_u25"] = ou[:, 0], ou[:, 1]
        ah = _pick_ah(df, AH_SOURCES[pre])
        out[f"{pre}_ahl"], out[f"{pre}_ahh"], out[f"{pre}_aha"] = ah[:, 0], ah[:, 1], ah[:, 2]
    out["match_id"] = [match_id(league, d, h, a) for d, h, a in zip(out["date"], out["home"], out["away"])]
    return out


def season_url(league: str, season: int) -> str:
    return f"{BASE}/mmz4281/{season_code(season)}/{league}.csv"


def download_season(league: str, season: int) -> pd.DataFrame:
    content = http.get_bytes(season_url(league, season), timeout=120)
    if b"HomeTeam" not in content[:2000]:
        return pd.DataFrame()
    return normalize(read_csv_bytes(content), league, season)


def load_local(root: str | Path, leagues=None, first_season: int = FIRST_SEASON) -> pd.DataFrame:
    """Lukee hakemistorakenteen <root>/<kausi>/<sarja>.csv (esim. GitHub-peili kehitystä varten)."""
    root = Path(root)
    frames = []
    for f in sorted(root.glob("*/*.csv")):
        code, lg = f.parent.name, f.stem
        if not code.isdigit() or len(code) != 4:
            continue
        season = 2000 + int(code[:2])
        if season < first_season or (leagues and lg not in leagues):
            continue
        frames.append(normalize(read_csv_bytes(f.read_bytes()), lg, season))
    return finalize(frames)


def download_all(leagues=None, first_season: int = FIRST_SEASON, last_season: int | None = None,
                 existing: pd.DataFrame | None = None) -> pd.DataFrame:
    """Lataa sarjat; aiemmin ladatuista kausista ladataan uudelleen vain kuluva ja edellinen."""
    leagues = leagues or list(LEAGUES)
    last_season = last_season or current_season_start()
    frames = []
    have = set()
    if existing is not None and len(existing):
        have = set(zip(existing["league"], existing["season"]))
    for lg in leagues:
        for s in range(first_season, last_season + 1):
            if (lg, s) in have and s < last_season - 1:
                frames.append(existing[(existing["league"] == lg) & (existing["season"] == s)])
                continue
            try:
                d = download_season(lg, s)
                if len(d):
                    frames.append(d)
                    print(f"football-data {lg} {season_code(s)}: {len(d)} ottelua")
            except Exception as e:  # noqa: BLE001
                print(f"football-data {lg} {season_code(s)} epäonnistui: {e}")
                if existing is not None and (lg, s) in have:
                    frames.append(existing[(existing["league"] == lg) & (existing["season"] == s)])
    return finalize(frames)


def finalize(frames: list[pd.DataFrame]) -> pd.DataFrame:
    frames = [f for f in frames if f is not None and len(f)]
    if not frames:
        return pd.DataFrame()
    df = pd.concat(frames, ignore_index=True)
    df = df.drop_duplicates("match_id", keep="last").sort_values(["date", "league", "home"]).reset_index(drop=True)
    return df


def fixtures() -> pd.DataFrame:
    """Tulevat ottelut ja nykykertoimet (football-data päivittää tiedoston yleensä pe ja ti)."""
    content = http.get_bytes(f"{BASE}/fixtures.csv", timeout=60)
    raw = read_csv_bytes(content)
    if "Div" not in raw.columns:
        return pd.DataFrame()
    frames = []
    for lg, g in raw.groupby("Div"):
        if lg in LEAGUES:
            frames.append(normalize(g, lg, current_season_start()))
    return finalize(frames)
