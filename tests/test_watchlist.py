"""Ehdollisten vetojen (watchlist) testit: 'pelaa vain jos kerroin ≥ X'."""
from __future__ import annotations

import pandas as pd

from fbmodel import report


def _row(**over):
    base = {
        "event_id": "e1", "market": "corners_total", "side": None, "line": 10.5, "selection": "over",
        "participant": None, "league": "E0", "home_name": "A", "away_name": "B",
        "start": "2026-12-02T20:00:00Z", "odds": 1.50, "p_model": 0.70, "p_final": 0.66,
        "gap": 0.05, "min_odds": 1.60, "ev_model": 0.10, "ev": 0.0, "value": False,
        "stake_u": 0.0, "rating": 5,
    }
    base.update(over)
    return base


def _frame(*rows):
    return pd.DataFrame(rows)


def test_watchlist_selects_only_conditional_rows():
    w = report.watchlist(_frame(_row()))
    assert len(w) == 1
    assert float(w.iloc[0]["min_odds"]) == 1.60


def test_watchlist_excludes_value_and_invalid_rows():
    rows = [
        _row(value=True),
        _row(p_final=0.49),
        _row(gap=0.10),
        _row(min_odds=2.60),
        _row(market="player_shots"),
        _row(min_odds=1.30),
    ]
    assert report.watchlist(_frame(*rows)).empty


def test_watchlist_lines_has_safe_instruction():
    txt = report.watchlist_lines(_frame(_row()))
    assert txt is not None
    assert "Varmimmat vedot" in txt
    assert "pelaa vain jos kerroin ≥ 1.60" in txt
    assert "mallin osuma 66 %" in txt
    assert "älä lyö" in txt


def test_safe_watchlist_requires_min_probability():
    assert report.safe_watchlist(_frame(_row(p_final=0.59))).empty


def test_safe_watchlist_requires_odds_in_range():
    assert report.safe_watchlist(_frame(_row(min_odds=1.30))).empty
    assert report.safe_watchlist(_frame(_row(min_odds=2.09))).empty


def test_safe_watchlist_one_row_per_match():
    rows = [
        _row(event_id="e1", market="corners_total", p_final=0.72, min_odds=1.60),
        _row(event_id="e1", market="corners_1x2", p_final=0.69, min_odds=1.53),
    ]
    w = report.safe_watchlist(_frame(*rows))
    assert len(w) == 1


def test_safe_watchlist_sorts_by_probability():
    rows = [
        _row(event_id="e1", home_name="Matala", p_final=0.62, odds=1.55, min_odds=1.70),
        _row(event_id="e2", home_name="Korkea", p_final=0.72, odds=1.45, min_odds=1.55),
    ]
    w = report.safe_watchlist(_frame(*rows))
    assert list(w["home_name"]) == ["Korkea", "Matala"]


def test_safe_watchlist_excludes_unreachable_odds():
    # 1.46 vs 1.22 on ~20 % markkinahinnan yläpuolella -> ei vetokohde.
    assert report.safe_watchlist(_frame(_row(odds=1.22, min_odds=1.46))).empty


def test_watchlist_empty_when_no_rows():
    assert report.watchlist(_frame(_row(value=True))).empty
    txt = report.watchlist_lines(_frame(_row(value=True)))
    assert txt is not None and "Ei rivejä" in txt
