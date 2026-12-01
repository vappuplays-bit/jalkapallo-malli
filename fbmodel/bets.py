"""Paperivetojen kirjanpito: kirjaus, sulkukertoimet (CLV) ja ratkaisu tuloksista.

Ratkaisu: joukkuemarkkinat football-datan tilastoista (sama lähde kuin mallin opetusdata) tai ESPN:n
joukkuetilastoista, pelaajamarkkinat ESPN:n pelaajatilastoista. Jos pelaaja ei pelannut, veto mitätöityy
(Kambin sääntö pelaajamarkkinoille).
"""
from __future__ import annotations

import datetime as dt

import numpy as np
import pandas as pd

from . import store
from .market import book_probs
from .config import MODEL_VERSION

LOG = "logs/bets"
KEY = ["event_id", "market", "side", "selection", "line", "participant"]
STAT_COL = {"corners": ("hc", "ac"), "sot": ("hst", "ast"), "shots": ("hs", "as_")}


def _key(df: pd.DataFrame) -> pd.Series:
    k = df[KEY].astype(object).where(df[KEY].notna(), "")
    return k.apply(lambda r: "|".join(str(x) for x in r), axis=1)


def _start_utc(s: pd.Series) -> pd.Series:
    return pd.to_datetime(s, utc=True, errors="coerce").dt.tz_localize(None)


def log_value_bets(value: pd.DataFrame) -> pd.DataFrame:
    """Kirjaa uudet arvovedot (ensimmäinen havaittu kerroin jää voimaan). Alkaneisiin otteluihin ei kirjata."""
    if value is None or value.empty:
        return pd.DataFrame()
    new = value[value["value"]].copy()
    if new.empty:
        return new
    now = pd.Timestamp.now(tz="UTC").tz_localize(None)
    new = new[_start_utc(new["start"]) > now + pd.Timedelta(minutes=2)]
    if new.empty:
        return new
    new["logged_utc"] = dt.datetime.now(dt.timezone.utc).replace(tzinfo=None)
    new["model_version"] = MODEL_VERSION
    keep = KEY + ["league", "home_name", "away_name", "home_key", "away_key", "start", "book", "criterion", "odds",
                  "p_model", "p_book", "p_final", "ev", "min_odds", "stake_u", "rating", "lineup_ok", "outcome_id",
                  "bet_offer_id", "logged_utc", "model_version", "player_key"]
    new = new[[c for c in keep if c in new.columns]]
    old = store.read(LOG)
    if old is not None and len(old):
        new = new[~_key(new).isin(set(_key(old)))]
        allb = pd.concat([old, new], ignore_index=True)
    else:
        allb = new
    if len(new):
        store.write(allb.reset_index(drop=True), LOG)
    return new


def fair_probs(snapshot: pd.DataFrame) -> pd.DataFrame:
    """Kirjan marginaaliton hinta samalla devigillä kuin hinnoittelussa.

    Tärkeä: yksipuoliset linjat (SOT, laukaukset, pelaajavedot) devigataan samalla tikapuumenetelmällä kuin
    hinnoittelussa (market.book_probs). Ennen tässä oli kiinteä 8 %:n marginaali, jolloin sama rivi sai kaksi
    eri "reilua" hintaa ja CLV oli osittain pelkkä marginaalioletus.
    """
    s = snapshot.copy()
    s["p_fair"] = book_probs(s)
    return s


def _prepare(b: pd.DataFrame | None) -> pd.DataFrame | None:
    """Yhdenmukaistaa vanhat lokit: clv = hinnan muutos, clv_fair = reilu sulkutodennäköisyys.

    Ennen 1.12.2026 ``clv`` oli reilua sulkutodennäköisyyttä vastaan laskettu. Jotta vanhat ja uudet rivit ovat
    vertailukelpoisia, vanha ``clv`` siirretään sarakkeeseen ``clv_fair`` ja ``clv`` lasketaan hinnasta.
    """
    if b is None or b.empty:
        return b
    b = b.copy()
    if "clv_fair" not in b.columns:
        b["clv_fair"] = b["clv"] if "clv" in b.columns else np.nan
    if {"odds", "close_odds"} <= set(b.columns):
        co = pd.to_numeric(b["close_odds"], errors="coerce")
        od = pd.to_numeric(b["odds"], errors="coerce")
        b["clv"] = np.where(co > 1, od / co - 1, np.nan)
    return b


def record_closing(snapshot: pd.DataFrame, minutes_ahead: int = 90) -> int:
    """Päivittää pian alkavien otteluiden vedoille sulkukertoimen ja molemmat CLV:t.

    - clv      = avauskerroin / sulkukerroin - 1 (hinnan muutos; 0, jos kerroin ei liiku)
    - clv_fair = avauskerroin * reilu sulkutodennäköisyys - 1 (sama devig kuin hinnoittelussa)
    """
    bets = _prepare(store.read(LOG))
    if bets is None or bets.empty or snapshot is None or snapshot.empty:
        return 0
    now = pd.Timestamp.now(tz="UTC").tz_localize(None)
    start = _start_utc(bets["start"])
    for c in ("close_odds", "close_p", "clv", "clv_fair", "close_utc"):
        if c not in bets.columns:
            bets[c] = np.nan if c != "close_utc" else pd.NaT
    due = (start <= now + pd.Timedelta(minutes=minutes_ahead)) & (start > now)
    if not due.any():
        return 0
    snap = fair_probs(snapshot)
    by_outcome = snap.drop_duplicates("outcome_id", keep="last").set_index("outcome_id")[["odds", "p_fair"]]
    cnt = 0
    for i in bets[due].index:
        oid = bets.at[i, "outcome_id"]
        if oid not in by_outcome.index:
            continue
        close_odds = float(by_outcome.at[oid, "odds"])
        close_p = float(by_outcome.at[oid, "p_fair"])
        bets.at[i, "close_odds"] = close_odds
        bets.at[i, "close_p"] = close_p
        bets.at[i, "clv"] = float(bets.at[i, "odds"]) / close_odds - 1 if close_odds > 1 else np.nan
        bets.at[i, "clv_fair"] = float(bets.at[i, "odds"]) * close_p - 1
        bets.at[i, "close_utc"] = now
        cnt += 1
    if cnt:
        store.write(bets, LOG)
    return cnt


def _settle_ou(value: float, line: float, sel: str) -> float:
    """Palauttaa tuoton kertoimen osuutena: 1 = voitto, 0 = palautus, -1 = tappio, 0.5/-0.5 = puolikas (aasial.)."""
    frac = round(line * 4) % 4
    if frac in (1, 3):
        return (_settle_ou(value, line - 0.25, sel) + _settle_ou(value, line + 0.25, sel)) / 2
    if value == line:
        return 0.0
    win = value > line if sel == "over" else value < line
    return 1.0 if win else -1.0


def _profit(res: float, odds: float, stake: float) -> float:
    if res > 0:
        return stake * res * (odds - 1)
    return stake * res  # res <= 0: -1 tappio, -0.5 puolikas tappio, 0 palautus


def settle(hist: pd.DataFrame, player_stats: pd.DataFrame | None = None, espn_teams: pd.DataFrame | None = None) -> int:
    """Ratkaisee vedot, joiden ottelun tilastot löytyvät."""
    bets = _prepare(store.read(LOG))
    if bets is None or bets.empty:
        return 0
    for c in ("result", "profit_u", "settled_value"):
        if c not in bets.columns:
            bets[c] = np.nan if c != "result" else None
    h = hist.copy()
    h["date_only"] = pd.to_datetime(h["date"]).dt.normalize()
    hk = h.set_index(["home_key", "away_key", "date_only"])
    cnt = 0
    for i, b in bets[bets["result"].isna()].iterrows():
        start = pd.to_datetime(b["start"], utc=True).tz_localize(None)
        if start > pd.Timestamp.now() - pd.Timedelta(hours=3):
            continue
        m = str(b["market"])
        stat = m.split("_")[0]
        res = None
        val = None
        if stat in STAT_COL:
            row = None
            for dd in (0, -1, 1):
                k = (b.get("home_key"), b.get("away_key"), start.normalize() + pd.Timedelta(days=dd))
                if k in hk.index:
                    row = hk.loc[k]
                    if isinstance(row, pd.DataFrame):
                        row = row.iloc[0]
                    break
            if row is None:
                continue
            hc, ac = STAT_COL[stat]
            yh, ya = row[hc], row[ac]
            if not (np.isfinite(yh) and np.isfinite(ya)):
                continue
            line = float(b["line"]) if b["line"] == b["line"] and b["line"] is not None else None
            if m.endswith("_total"):
                val = yh + ya
                res = _settle_ou(val, line, b["selection"])
            elif m.endswith("_team"):
                val = yh if b["side"] == "home" else ya
                res = _settle_ou(val, line, b["selection"])
            elif m == "corners_hcp":
                val = yh - ya
                d = val if b["selection"] == "1" else -val
                frac = round(line * 4) % 4
                lines = (line - 0.25, line + 0.25) if frac in (1, 3) else (line,)
                parts = [0.0 if d + ln == 0 else (1.0 if d + ln > 0 else -1.0) for ln in lines]
                res = float(np.mean(parts))
            elif m == "corners_hcp3":
                val = yh - ya
                d3 = val + line
                res = 1.0 if {"1": d3 > 0, "X": d3 == 0, "2": d3 < 0}[b["selection"]] else -1.0
            elif m == "corners_1x2":
                val = yh - ya
                res = 1.0 if {"1": val > 0, "X": val == 0, "2": val < 0}[b["selection"]] else -1.0
        elif m.startswith("player_") and player_stats is not None and len(player_stats):
            ps = player_stats[player_stats["player_key"] == b.get("player_key")]
            ps = ps[(pd.to_datetime(ps["date"]) - start.normalize()).abs() <= pd.Timedelta(days=1)]
            if ps.empty:
                continue
            r0 = ps.iloc[0]
            if not r0.get("minutes", 0) or r0["minutes"] <= 0:
                res, val = 0.0, 0.0  # ei pelannut -> mitätöity
            else:
                col = "sot" if m == "player_sot" else "shots"
                val = r0[col]
                if not np.isfinite(val):
                    continue
                line = float(b["line"])
                res = _settle_ou(val, line, b["selection"]) if b["selection"] in ("over", "under") else (
                    1.0 if val > line else -1.0)
        if res is None:
            continue
        bets.at[i, "settled_value"] = val
        bets.at[i, "result"] = "win" if res > 0 else ("push" if res == 0 else "loss")
        bets.at[i, "profit_u"] = _profit(res, float(b["odds"]), float(b["stake_u"] or 0))
        cnt += 1
    if cnt:
        store.write(bets, LOG)
    return cnt


def summary(version: str = MODEL_VERSION) -> dict:
    bets = _prepare(store.read(LOG))
    if bets is None or bets.empty or "model_version" not in bets.columns:
        return {"n_logged": 0}
    b = bets[bets["model_version"] == version]
    out = {"n_logged": int(len(b))}
    if "result" in b.columns:
        s = b[b["result"].notna()]
        out["n_settled"] = int(len(s))
        if len(s):
            staked = float(s["stake_u"].sum())
            out.update({"wins": int((s["result"] == "win").sum()), "profit_u": round(float(s["profit_u"].sum()), 2),
                        "staked_u": round(staked, 2),
                        "roi": round(float(s["profit_u"].sum()) / staked, 4) if staked else None})
    if "clv" in b.columns and b["clv"].notna().any():
        out["mean_clv"] = round(float(b["clv"].mean()), 4)
        out["n_clv"] = int(b["clv"].notna().sum())
        out["clv_positive_share"] = round(float((b.loc[b["clv"].notna(), "clv"] > 0).mean()), 3)
    if "clv_fair" in b.columns and b["clv_fair"].notna().any():
        out["mean_clv_fair"] = round(float(b["clv_fair"].mean()), 4)
        out["n_clv_fair"] = int(b["clv_fair"].notna().sum())
        out["clv_fair_positive_share"] = round(float((b.loc[b["clv_fair"].notna(), "clv_fair"] > 0).mean()), 3)
    return out


def by_market(version: str = MODEL_VERSION) -> pd.DataFrame:
    b = _prepare(store.read(LOG))
    if b is None or b.empty or "model_version" not in b.columns:
        return pd.DataFrame()
    b = b[b["model_version"] == version].copy()
    for c in ("result", "profit_u", "clv", "clv_fair"):
        if c not in b.columns:
            b[c] = np.nan
    return b.groupby("market").agg(n=("market", "size"), ratkaistu=("result", lambda x: int(x.notna().sum())),
                                   voitot=("result", lambda x: int((x == "win").sum())),
                                   tulos_u=("profit_u", "sum"), clv=("clv", "mean"),
                                   clv_fair=("clv_fair", "mean"))
