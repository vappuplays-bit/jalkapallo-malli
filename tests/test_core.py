"""Ydinlaskennan testit: voimasuhteen käänteislaskenta, jakaumat, linjat, Kambin luokittelu, nimet, säännöt."""
from __future__ import annotations

import numpy as np
import pandas as pd

from fbmodel import bets, dist, kambi, market, marketstrength as ms, names
from fbmodel.players import PlayerModel


def test_lambda_inversion_roundtrip():
    lh = np.array([0.8, 1.4, 2.2, 1.1])
    la = np.array([1.6, 1.1, 0.7, 1.1])
    p = ms.market_probs(lh, la)
    eh, ea = ms.implied_lambdas(p[:, :3], p[:, 3])
    assert np.allclose(eh, lh, atol=0.02) and np.allclose(ea, la, atol=0.02)


def test_lambda_without_ou_uses_prior():
    p = ms.market_probs(np.array([1.5]), np.array([1.2]))
    eh, ea = ms.implied_lambdas(p[:, :3], None, prior_total=2.7)
    assert abs((eh + ea)[0] - 2.7) < 0.35 and eh[0] > ea[0]


def test_devig_power_sums_to_one():
    p = ms.devig_power(np.array([[1.8, 3.6, 4.5], [2.5, 3.2, 2.9]]))
    assert np.allclose(p.sum(1), 1.0)


def test_nb_pmf_and_lines():
    pmf = dist.nb_pmf_matrix(np.array([10.0]), 12.0, kmax=80)
    assert abs((pmf * np.arange(81)).sum() - 10.0) < 1e-6
    o, u, push = dist.line_probs(pmf, 9.5)
    assert abs(o[0] + u[0] - 1) < 1e-9 and push[0] == 0
    o, u, push = dist.line_probs(pmf, 10.0)
    assert abs(o[0] + u[0] + push[0] - 1) < 1e-9 and push[0] > 0
    # neljännesviiva on kahden puolikkaan keskiarvo
    e1, p1 = dist.ev_ou(pmf, 9.75, np.array([1.9]), "over")
    e2, _ = dist.ev_ou(pmf, 9.5, np.array([1.9]), "over")
    e3, _ = dist.ev_ou(pmf, 10.0, np.array([1.9]), "over")
    assert abs(e1[0] - (e2[0] + e3[0]) / 2) < 1e-12


def test_total_moments_negative_rho_reduces_variance():
    m1, k1 = dist.total_moments_nb(np.array([5.5]), np.array([4.5]), 14, 12, 0.0)
    m2, k2 = dist.total_moments_nb(np.array([5.5]), np.array([4.5]), 14, 12, -0.2)
    assert m1[0] == m2[0] and k2[0] > k1[0]


def test_kambi_classify():
    c = kambi.classify
    assert c("Total Corners", "CORNERS", "FULL_TIME", "Over/Under", {"OT_OVER", "OT_UNDER"}) == "corners_total"
    assert c("Total Corners by Arsenal", "CORNERS", "FULL_TIME", "Over/Under", {"OT_OVER", "OT_UNDER"}) == "corners_team"
    assert c("Total Corners - 1st Half", "CORNERS", "FIRST_HALF", "Over/Under", {"OT_OVER", "OT_UNDER"}) is None
    assert c("Corner Handicap", "CORNERS", "FULL_TIME", "Handicap", {"OT_ONE", "OT_TWO"}) == "corners_hcp"
    assert c("Corners 3-Way Handicap", None, "FULL_TIME", "3-Way Handicap", {"OT_ONE", "OT_CROSS", "OT_TWO"}) == "corners_hcp3"
    assert c("Most Corners", None, "FULL_TIME", "Match", {"OT_ONE", "OT_CROSS", "OT_TWO"}) == "corners_1x2"
    assert c("Total Corners By Brighton - 1st Half", None, None, "Over/Under", {"OT_OVER", "OT_UNDER"}) is None
    assert c("Total Shots on Target (Settled using Opta data)", None, "FULL_TIME", "Over/Under", {"OT_OVER"}) == "sot_total"
    assert c("Total Shots by Brighton (Settled using Opta data)", None, "FULL_TIME", "Over/Under", {"OT_OVER"}) == "shots_team"
    assert c("Player's shots on target (Settled using Opta data)", None, "FULL_TIME", "Player Occurrence Line",
             {"OT_OVER"}) == "player_sot"
    assert c("Player’s Shots on Target - 1st Half (Settled using Opta data)", None, None, "Player Occurrence Line",
             {"OT_OVER"}) is None
    assert c("Most Shots on Target (Settled using Opta data)", None, "FULL_TIME", "Match",
             {"OT_ONE", "OT_CROSS", "OT_TWO"}) is None
    assert c("Total Shots on Target Interval - 0:00-14:59 (Settled using Opta data)", None, None, "Over/Under",
             {"OT_OVER"}) is None
    assert c("Player's Headed Shots on Target", None, None, "Player Occurrence Line", {"OT_OVER"}) is None
    assert c("Total Shots on Target", "SHOTS_ON_TARGET", None, "Over/Under", {"OT_OVER", "OT_UNDER"}) == "sot_total"
    assert c("Total Shots on Target by Chelsea", None, None, "Over/Under", {"OT_OVER", "OT_UNDER"}) == "sot_team"
    assert c("Player's shots on target", "SHOTS_ON_TARGET", None, "Player Occurrence Line",
             {"OT_OVER", "OT_UNDER"}) == "player_sot"
    assert c("Player's shots", None, None, "Player Occurrence Line", {"OT_OVER"}) == "player_shots"
    assert c("Full Time", "GOALS", "FULL_TIME", "Match", {"OT_ONE", "OT_CROSS", "OT_TWO"}) == "x12"
    assert c("Total Goals", "GOALS", "FULL_TIME", "Over/Under", {"OT_OVER", "OT_UNDER"}) == "ou_goals"
    assert c("Total Goals by Arsenal", "GOALS", None, "Over/Under", {"OT_OVER", "OT_UNDER"}) is None
    assert c("Total Cards", "CARDS", None, "Over/Under", {"OT_OVER", "OT_UNDER"}) is None


def test_ladder_fit_recovers_mean():
    import numpy as np
    from scipy.stats import nbinom
    lines = np.array([6.5, 7.5, 8.5, 9.5, 10.5])
    mu, k = 8.7, 40.0
    p = nbinom.sf(np.floor(lines), k, k / (k + mu))
    odds = 1 / (p * 1.06)
    fmu, fm, fk = market.fit_ladder(lines, odds, k)
    assert abs(fmu - mu) < 0.15 and abs(fm - 0.06) < 0.01 and fk == k


def test_team_side():
    assert kambi.team_side("Total Corners by Manchester United", None, "Manchester United", "Chelsea") == "home"
    assert kambi.team_side("Total Corners by Chelsea", None, "Manchester United", "Chelsea") == "away"


def test_names():
    teams = ["Man United", "Man City", "Nott'm Forest", "Tottenham", "Brighton", "Newcastle", "West Ham"]
    assert names.best_match("Manchester United", teams) == "Man United"
    assert names.best_match("Manchester City", teams) == "Man City"
    assert names.best_match("Nottingham Forest", teams) == "Nott'm Forest"
    assert names.best_match("Brighton & Hove Albion", teams) == "Brighton"
    assert names.best_match("Wolverhampton Wanderers", teams) is None


def test_rules_and_rating():
    df = pd.DataFrame({"market": ["corners_total"] * 3, "odds": [1.95, 1.95, 3.2],
                       "p_model": [0.62, 0.50, 0.40], "p_book": [0.56, 0.49, 0.30], "lineup_ok": [True] * 3})
    r = market.apply_rules(df)
    assert bool(r.loc[0, "value"]) and r.loc[0, "rating"] >= 7
    assert not bool(r.loc[1, "value"]) and r.loc[1, "rating"] <= 6
    assert not bool(r.loc[2, "value"])  # kerroin yli 2,50 ja osuma alle 50 %
    raw = 1.05 / r.loc[0, "p_final"]
    assert r.loc[0, "min_odds"] >= raw - 1e-12 and r.loc[0, "min_odds"] - raw < 0.01  # pyöristys ylöspäin


def test_insane_ev_goes_to_check():
    df = pd.DataFrame({"market": ["sot_total"], "odds": [2.5], "p_model": [0.998], "p_book": [0.99],
                       "lineup_ok": [True]})
    r = market.apply_rules(df)
    assert not bool(r.loc[0, "value"]) and bool(r.loc[0, "check"])


def test_player_props_need_lineup():
    df = pd.DataFrame({"market": ["player_sot", "player_sot"], "odds": [2.0, 2.0], "p_model": [0.66, 0.66],
                       "p_book": [0.57, 0.57], "lineup_ok": [False, True]})
    r = market.apply_rules(df)
    assert not bool(r.loc[0, "value"]) and bool(r.loc[1, "value"])


def test_settle_ou():
    assert bets._settle_ou(10, 9.5, "over") == 1.0
    assert bets._settle_ou(10, 10.0, "over") == 0.0
    assert bets._settle_ou(10, 10.25, "under") == 0.5     # puolet palautus, puolet voitto
    assert bets._settle_ou(11, 10.25, "under") == -1.0
    assert bets._settle_ou(10, 9.75, "over") == 0.5


def test_player_model_basic():
    rng = np.random.default_rng(0)
    rows = []
    for g in range(40):
        date = pd.Timestamp("2026-08-01") + pd.Timedelta(days=7 * g)
        team_shots = rng.poisson(13)
        for pkey, pos, share in (("A", "F", 0.30), ("B", "M", 0.12), ("C", "D", 0.04)):
            sh = rng.binomial(team_shots, share)
            rows.append({"date": date, "player_key": pkey, "player": pkey, "team_key": "T", "match_key": str(g),
                         "position": pos, "starter": True, "minutes": 90, "shots": sh,
                         "sot": rng.binomial(sh, 0.4), "team_shots": team_shots})
    pm = pd.DataFrame(rows)
    m = PlayerModel().fit(pm, pd.Timestamp("2027-06-01"))
    t = m.table_.set_index("player_key")
    assert t.loc["A", "share"] > t.loc["B", "share"] > t.loc["C", "share"]
    L = pd.DataFrame({"player_key": ["A", "B", "C"], "starter": [True] * 3, "position": ["F", "M", "D"]})
    P = m.predict(L, 13.0)
    assert (P["mu_shots"] > 0).all() and P.loc[0, "mu_sot"] > P.loc[2, "mu_sot"]
