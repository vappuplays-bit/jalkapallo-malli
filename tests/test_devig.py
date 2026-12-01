"""Devig- ja CLV-yhdenmukaisuuden testit.

Nämä estävät regression, jossa yksipuoliset linjat devigattiin hinnoittelussa tikapuulla mutta CLV:ssä ja
linjaliikkeessä kiinteällä 8 %:n marginaalilla.
"""
from __future__ import annotations

import numpy as np
import pandas as pd
from scipy.stats import nbinom

from fbmodel import bets, market, tracking

MU = 5.0
LINES = np.array([3.5, 4.5, 5.5, 6.5])
MARGIN = 0.06


def _ladder_frame() -> pd.DataFrame:
    k = market.ladder_k("sot_team", "home")
    p = nbinom.sf(np.floor(LINES), k, k / (k + MU))
    odds = 1.0 / (p * (1.0 + MARGIN))
    rows = []
    for i, (line, o) in enumerate(zip(LINES, odds)):
        rows.append({
            "event_id": "e1", "market": "sot_team", "side": "home", "selection": "over",
            "line": float(line), "odds": float(o), "bet_offer_id": f"offer-{i}", "participant": "A",
            "outcome_id": f"o-{line}", "start": "2026-01-01T12:00:00Z",
            "home_name": "A", "away_name": "B",
        })
    return pd.DataFrame(rows)


def test_fair_probs_uses_pricing_devig():
    df = _ladder_frame()
    pricing = market.book_probs(df)
    closing = bets.fair_probs(df)["p_fair"]
    assert np.allclose(closing.values, pricing.values)
    # Yksipuolinen tikapuu ei enää käytä kiinteää 1/1.08-hintaa.
    assert not np.allclose(closing.values, 1.0 / df["odds"].values / 1.08)


def test_two_line_ladder_never_implies_negative_margin():
    # Kahdesta linjasta ei voi sovittaa kolmea parametria; tulos ei silti saa ylittää 1/kerrointa.
    df = _ladder_frame().iloc[[0, 1]].copy()
    df["bet_offer_id"] = ["a", "b"]
    pb = market.book_probs(df)
    assert (pb.values <= 1.0 / df["odds"].values + 1e-12).all()


def test_ladder_fit_recovers_dispersion_from_book_prices():
    # Kirjan omat linjat riittävät hajonnan sovittamiseen, kun linjoja on vähintään 3.
    k, mu, margin = 4.6, 1.2, 0.08
    lines = np.array([0.5, 1.5, 2.5, 3.5, 4.5])
    p = nbinom.sf(np.floor(lines), k, k / (k + mu))
    odds = 1.0 / (p * (1.0 + margin))
    fmu, fm, fk = market.fit_ladder(lines, odds, fit_k=True)
    assert abs(fmu - mu) < 0.15
    assert abs(fm - margin) < 0.02
    assert abs(fk - k) / k < 0.3


def test_ladder_k_comes_from_calibration():
    calib = market._calibration()
    assert market.ladder_k("player_sot") == calib["players"]["k_nb_sot"]
    assert market.ladder_k("player_shots") == calib["players"]["k_nb_shots"]
    assert market.ladder_k("corners_team", "home") == calib["corners"]["k_home"]
    assert market.ladder_k("corners_team", "away") == calib["corners"]["k_away"]
    # Kokonaisjakauman k lasketaan mu:sta, ei kiinteä 30/40.
    kt = market.ladder_k("corners_total", None, mu=10.0)
    assert np.isfinite(kt) and kt > 0


def test_record_closing_separates_price_and_fair_clv(monkeypatch):
    df = _ladder_frame()
    row = df[df["line"] == 4.5].iloc[0]
    now = pd.Timestamp.now(tz="UTC").tz_localize(None)
    old = pd.DataFrame([{
        "event_id": "e1", "market": "sot_team", "side": "home", "selection": "over", "line": 4.5,
        "participant": "A", "odds": float(row["odds"]), "outcome_id": "o-4.5",
        "start": now + pd.Timedelta(minutes=30), "stake_u": 1.0, "model_version": "1.0",
    }])
    written: dict = {}
    monkeypatch.setattr(bets.store, "read", lambda name: old.copy())
    monkeypatch.setattr(bets.store, "write", lambda frame, name: written.update({"df": frame.copy()}))
    assert bets.record_closing(df) == 1
    out = written["df"].iloc[0]
    # Kerroin ei liikkunut -> hinnan CLV on tasan 0.
    assert abs(float(out["clv"])) < 1e-12
    # Reilu sulkutodennäköisyys on kirjan marginaalin verran alle 1/kerroin (sovitus tuottaa ~6 %).
    assert abs(float(out["clv_fair"]) - (1.0 / (1.0 + MARGIN) - 1.0)) < 0.005


def test_old_log_clv_is_migrated(monkeypatch):
    old = pd.DataFrame([{
        "event_id": "e1", "market": "player_shots", "side": "home", "selection": "over", "line": 0.5,
        "participant": "A", "odds": 1.90, "close_odds": 1.90, "close_p": 1.0 / 1.90 / 1.08,
        "clv": 1.0 / 1.08 - 1.0, "model_version": "1.0", "result": "win", "stake_u": 1.0, "profit_u": 0.9,
    }])
    monkeypatch.setattr(bets.store, "read", lambda name: old.copy())
    s = bets.summary()
    assert abs(s["mean_clv"]) < 1e-12          # hinta ei liikkunut
    # summary pyöristää 4 desimaaliin
    assert abs(s["mean_clv_fair"] - (1.0 / 1.08 - 1.0)) < 1e-4


def test_line_move_uses_same_devig_for_open_and_close(monkeypatch):
    df = _ladder_frame()
    p_book = market.book_probs(df)
    open_snap = df.copy()
    open_snap["snap_utc"] = pd.Timestamp("2026-01-01T10:00:00Z")
    open_snap["p_book"] = p_book
    open_snap["p_model"] = p_book + 0.05
    close_snap = df.copy()

    def fake_read(name: str):
        return open_snap if "model_snaps" in name else close_snap

    monkeypatch.setattr(tracking.store, "read", fake_read)
    m = tracking.line_moves_for_date("2026-01-01")
    assert len(m) == len(df)
    # Sama devig molemmilla puolilla -> ei liikettä, kun kerroin ei muutu.
    assert abs(float(m["move"].max())) < 1e-9
