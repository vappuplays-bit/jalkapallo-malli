"""Ehdollisten vetojen (watchlist) testit: 'pelaa vain jos kerroin ≥ X'."""
from __future__ import annotations

import pandas as pd

from fbmodel import report


def _row(**over):
    base = {
        "event_id": "e1", "market": "corners_total", "side": None, "line": 10.5, "selection": "over",
        "participant": None, "league": "E0", "home_name": "A", "away_name": "B",
        "start": "2026-12-02T20:00:00Z", "odds": 1.95, "p_model": 0.56, "p_final": 0.505,
        "gap": 0.02, "min_odds": 2.09, "ev_model": 0.092, "ev": 0.0, "value": False,
        "stake_u": 0.0, "rating": 5,
    }
    base.update(over)
    return base


def _frame(*rows):
    return pd.DataFrame(rows)


def test_watchlist_selects_only_conditional_rows():
    w = report.watchlist(_frame(_row()))
    assert len(w) == 1
    assert float(w.iloc[0]["min_odds"]) == 2.09


def test_watchlist_excludes_value_and_invalid_rows():
    rows = [
        _row(value=True),
        _row(p_final=0.49),
        _row(gap=0.10),
        _row(min_odds=2.60),
        _row(market="player_shots"),
        _row(min_odds=1.90),
    ]
    assert report.watchlist(_frame(*rows)).empty


def test_watchlist_lines_has_conditional_instruction_and_cap_warning():
    txt = report.watchlist_lines(_frame(_row()))
    assert txt is not None
    assert "pelaa vain jos kerroin ≥ 2.09" in txt
    assert "Vaatii poikkeuksen (yli 2.00)" in txt
    assert "älä lyö" in txt


def test_watchlist_lines_marks_rows_under_user_cap():
    txt = report.watchlist_lines(_frame(_row(min_odds=1.98)))
    assert txt is not None
    assert "Sopii 2.00-kattoon" in txt


def test_watchlist_lines_groups_fit_and_exception_rows():
    txt = report.watchlist_lines(_frame(_row(min_odds=1.98), _row(event_id="e2", min_odds=2.09)))
    assert txt is not None
    assert txt.index("Sopii 2.00-kattoon") < txt.index("Vaatii poikkeuksen")


def test_watchlist_empty_when_no_rows():
    assert report.watchlist(_frame(_row(value=True))).empty
    assert report.watchlist_lines(_frame(_row(value=True))) is None
