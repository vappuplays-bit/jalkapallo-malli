"""Linjaliiketesti: liikkuuko kirjan hinta ennen ottelua mallin suuntaan?

Ei tarvitse vetoja: jokaiselle kerroinriville verrataan mallin todennäköisyyttä kirjan marginaalittomaan hintaan
ensimmäisellä havaintokerralla ja mitataan, mihin suuntaan reilu sulkuhinta liikkui. Jos markkina liikkuu
toistuvasti mallin suuntaan, mallilla on tietoa, jota markkina ei vielä hinnoittele.
"""
from __future__ import annotations

import glob
import os

import numpy as np
import pandas as pd

from . import store
from .bets import fair_probs

MOVES = "logs/line_moves"
MIN_EDGE = 0.03
FLAT = 0.002


def save_model_snapshot(value: pd.DataFrame, date: str) -> None:
    """Tallentaa mallin ja kirjan todennäköisyydet jokaiselta ajolta (ensimmäinen havainto ratkaisee)."""
    if value is None or value.empty:
        return
    cols = ["snap_utc", "event_id", "league", "market", "side", "selection", "line", "participant", "outcome_id",
            "bet_offer_id", "odds", "p_model", "p_book", "start"]
    snap = value[[c for c in cols if c in value.columns]].copy()
    old = store.read(f"logs/model_snaps/{date}")
    store.write(snap if old is None else pd.concat([old, snap], ignore_index=True), f"logs/model_snaps/{date}")


def save_closing_snapshot(odds: pd.DataFrame, date: str, minutes_ahead: int = 90) -> int:
    """Tallentaa pian alkavien otteluiden kertoimet sulkuhinnoiksi (viimeisin ennen alkua jää voimaan)."""
    if odds is None or odds.empty:
        return 0
    now = pd.Timestamp.now(tz="UTC")
    st = pd.to_datetime(odds["start"], utc=True)
    due = odds[(st > now) & (st <= now + pd.Timedelta(minutes=minutes_ahead))]
    if due.empty:
        return 0
    old = store.read(f"logs/odds/close_{date}")
    allc = due if old is None else pd.concat([old, due], ignore_index=True)
    allc = allc.sort_values("snap_utc").drop_duplicates("outcome_id", keep="last")
    store.write(allc, f"logs/odds/close_{date}")
    return int(len(due))


def line_moves_for_date(date: str) -> pd.DataFrame:
    snaps = store.read(f"logs/model_snaps/{date}")
    close = store.read(f"logs/odds/close_{date}")
    if snaps is None or close is None or snaps.empty or close.empty:
        return pd.DataFrame()
    first = snaps.sort_values("snap_utc").drop_duplicates("outcome_id", keep="first")
    fc = fair_probs(close)[["outcome_id", "p_fair", "odds"]].rename(columns={"p_fair": "p_close", "odds": "close_odds"})
    m = first.merge(fc, on="outcome_id", how="inner")
    if m.empty:
        return m
    m["date"] = date
    m["edge"] = m["p_model"] - m["p_book"]
    m["move"] = m["p_close"] - m["p_book"]
    return m


def update_line_moves(days_back: int = 5) -> int:
    paths = glob.glob(str(store.path("logs/model_snaps/x").parent / "*.parquet"))
    dates = sorted(os.path.basename(p)[:-8] for p in paths)[-days_back:]
    fresh = [line_moves_for_date(d) for d in dates]
    fresh = [f for f in fresh if len(f)]
    if not fresh:
        return 0
    new = pd.concat(fresh, ignore_index=True)
    old = store.read(MOVES)
    if old is not None and len(old):
        new = pd.concat([old[~old["date"].isin(set(new["date"]))], new], ignore_index=True)
    store.write(new, MOVES)
    return int(len(new))


def line_move_summary(min_edge: float = MIN_EDGE) -> dict:
    m = store.read(MOVES)
    if m is None or m.empty:
        return {"n": 0}
    sig = m[m["edge"].abs() >= min_edge]
    if sig.empty:
        return {"n": int(len(m)), "n_sig": 0, "days": int(m["date"].nunique())}
    signed = np.sign(sig["edge"]) * sig["move"]
    toward = int((signed > FLAT).sum())
    against = int((signed < -FLAT).sum())
    return {"n": int(len(m)), "n_sig": int(len(sig)), "days": int(m["date"].nunique()), "toward": toward,
            "against": against, "flat": int(len(sig) - toward - against),
            "move_pp": round(float(100 * signed.mean()), 3)}
