"""Ennusteet tuleville otteluille ja vertailu kertoimiin.

1. Ottelut ja kertoimet Kambista (kohdesarjat, seuraavat tunnit)
2. Voimasuhde (lambda_k, lambda_v) Kambin omista 1X2- ja maalimarkkinoista, ja jos saatavilla, football-datan
   fixtures.csv:n Betfair Exchange -kertoimista (painotettu keskiarvo)
3. Joukkuetilastomallit (kulmat, SOT, laukaukset) -> jakaumat
4. Jokaiselle kerroinriville mallin todennäköisyys -> market.apply_rules -> arvovedot ja tarkista-lista
5. Pelaajavedot (laukaukset, SOT), kun pelaajadata ja kokoonpano ovat saatavilla
"""
from __future__ import annotations

import json

import numpy as np
import pandas as pd

from . import dist, market, names
from .config import LEAGUES, ROOT, STATS, country_of
from .marketstrength import devig_mult, devig_power, implied_lambdas
from .teamstats import StatModel

CALIB_PATH = ROOT / "config" / "calibration.json"
STAT_OF_MARKET = {"corners_total": "corners", "corners_team": "corners", "corners_hcp": "corners",
                  "corners_hcp3": "corners", "corners_1x2": "corners", "sot_total": "sot", "sot_team": "sot", "shots_total": "shots",
                  "shots_team": "shots"}
SOURCE_WEIGHT = {"kambi": 1.0, "betfair_ex": 1.5, "pinnacle": 2.0}


def load_calibration() -> dict:
    if CALIB_PATH.exists():
        return json.loads(CALIB_PATH.read_text(encoding="utf-8"))
    return {}


def fit_stat_models(hist: pd.DataFrame, asof, calib: dict | None = None) -> dict[str, StatModel]:
    calib = calib or load_calibration()
    models = {}
    for stat in STATS:
        c = calib.get(stat, {})
        params = {k: c[k] for k in ("half_life", "ridge", "league_hl", "league_prior") if k in c}
        sm = StatModel(stat, **params)
        for k in ("k_home", "k_away", "rho"):
            if k in c:
                setattr(sm, k, c[k])
        models[stat] = sm.fit(hist, asof=asof)
    return models


# ---------------------------------------------------------------- ottelut ja voimasuhde

def team_candidates(hist: pd.DataFrame, league: str) -> list[str]:
    cur = hist[hist["league"] == league]
    if cur.empty:
        return []
    last = cur["season"].max()
    x = cur[cur["season"] >= last]
    return sorted(set(x["home"]) | set(x["away"]))


def events_from_odds(odds: pd.DataFrame, hist: pd.DataFrame) -> pd.DataFrame:
    """Kambin tapahtumat -> ottelut joukkueavaimineen ja Kambin omasta 1X2/maalit 2.5 -hinnasta lasketuin lambdoin."""
    if odds is None or odds.empty:
        return pd.DataFrame()
    ev = odds.drop_duplicates("event_id")[["event_id", "league", "home_name", "away_name", "start"]].copy()
    cands = {lg: team_candidates(hist, lg) for lg in ev["league"].unique()}
    country_teams = {}
    for lg in ev["league"].unique():
        c = country_of(lg)
        x = hist[(hist["home_key"].str.startswith(c + "|")) & (hist["season"] >= hist["season"].max() - 1)]
        country_teams[lg] = sorted(set(x["home"]) | set(x["away"]))
    hk, ak = [], []
    for r in ev.itertuples(index=False):
        h = names.best_match(r.home_name, cands.get(r.league, [])) or names.best_match(r.home_name, country_teams[r.league])
        a = names.best_match(r.away_name, cands.get(r.league, [])) or names.best_match(r.away_name, country_teams[r.league])
        c = country_of(r.league)
        hk.append(f"{c}|{h}" if h else None)
        ak.append(f"{c}|{a}" if a else None)
    ev["home_key"], ev["away_key"] = hk, ak
    # Kambin 1X2 ja maalit yli/alle 2.5
    x12 = odds[odds["market"] == "x12"].pivot_table(index="event_id", columns="selection", values="odds", aggfunc="last")
    ou = odds[(odds["market"] == "ou_goals") & (odds["line"] == 2.5)].pivot_table(
        index="event_id", columns="selection", values="odds", aggfunc="last")
    ev = ev.merge(x12.reindex(columns=["1", "X", "2"]).rename(columns={"1": "k_h", "X": "k_d", "2": "k_a"}),
                  left_on="event_id", right_index=True, how="left")
    ev = ev.merge(ou.reindex(columns=["over", "under"]).rename(columns={"over": "k_o25", "under": "k_u25"}),
                  left_on="event_id", right_index=True, how="left")
    return ev


def attach_lambdas(ev: pd.DataFrame, hist: pd.DataFrame, fixtures: pd.DataFrame | None = None) -> pd.DataFrame:
    """Lisää lam_h, lam_a: Kambin hinnasta ja (jos löytyy) football-datan Betfair Exchange -hinnasta."""
    if ev.empty:
        return ev
    prior = hist.groupby("league")[["fthg", "ftag"]].mean().sum(axis=1)
    pr = ev["league"].map(prior).fillna(2.7).to_numpy()
    srcs = []
    ok = ev[["k_h", "k_d", "k_a"]].notna().all(axis=1).to_numpy()
    lh = np.full(len(ev), np.nan)
    la = np.full(len(ev), np.nan)
    if ok.any():
        p12 = devig_power(ev.loc[ok, ["k_h", "k_d", "k_a"]].to_numpy(float))
        ouv = ev.loc[ok, ["k_o25", "k_u25"]].to_numpy(float)
        pov = np.full(ok.sum(), np.nan)
        good = np.all(ouv > 1, axis=1)
        if good.any():
            pov[good] = devig_mult(ouv[good])[:, 0]
        a, b = implied_lambdas(p12, pov, pr[ok])
        lh[ok], la[ok] = a, b
    srcs.append(("kambi", lh, la))
    if fixtures is not None and len(fixtures):
        fx = fixtures.copy()
        bf = fx.dropna(subset=["o_h", "o_d", "o_a"])
        bf = bf[bf["o_src"] == "betfair_ex"]
        lh2 = np.full(len(ev), np.nan)
        la2 = np.full(len(ev), np.nan)
        if len(bf):
            a, b = implied_lambdas(devig_power(bf[["o_h", "o_d", "o_a"]].to_numpy(float)),
                                   np.where(bf[["o_o25", "o_u25"]].notna().all(axis=1),
                                            devig_mult(bf[["o_o25", "o_u25"]].fillna(2.0).to_numpy(float))[:, 0],
                                            np.nan), bf["league"].map(prior).fillna(2.7).to_numpy())
            key = {(r.home_key, r.away_key): (x, y) for r, x, y in zip(bf.itertuples(index=False), a, b)}
            for i, r in enumerate(ev.itertuples(index=False)):
                v = key.get((r.home_key, r.away_key))
                if v:
                    lh2[i], la2[i] = v
        srcs.append(("betfair_ex", lh2, la2))
    num_h = np.zeros(len(ev))
    num_a = np.zeros(len(ev))
    den = np.zeros(len(ev))
    used = [[] for _ in range(len(ev))]
    for name, a, b in srcs:
        w = SOURCE_WEIGHT[name]
        m = np.isfinite(a) & np.isfinite(b)
        num_h[m] += w * np.log(a[m])
        num_a[m] += w * np.log(b[m])
        den[m] += w
        for i in np.where(m)[0]:
            used[i].append(name)
    out = ev.copy()
    with np.errstate(invalid="ignore", divide="ignore"):
        out["lam_h"] = np.where(den > 0, np.exp(num_h / np.maximum(den, 1e-9)), np.nan)
        out["lam_a"] = np.where(den > 0, np.exp(num_a / np.maximum(den, 1e-9)), np.nan)
    out["strength_src"] = ["+".join(u) for u in used]
    return out


# ---------------------------------------------------------------- joukkuemarkkinat

def team_predictions(ev: pd.DataFrame, models: dict[str, StatModel]) -> pd.DataFrame:
    """Ottelukohtaiset odotusarvot (mu) jokaiselle tilastolle."""
    out = ev.copy()
    ok = out["lam_h"].notna()
    for stat, sm in models.items():
        out[f"{stat}_mu_h"] = np.nan
        out[f"{stat}_mu_a"] = np.nan
        if ok.any():
            x = out[ok].copy()
            x["home_key"] = x["home_key"].fillna("?")
            x["away_key"] = x["away_key"].fillna("?")
            mh, ma = sm.predict_mu(x)
            out.loc[ok, f"{stat}_mu_h"] = mh
            out.loc[ok, f"{stat}_mu_a"] = ma
    return out


def _p_for_row(r, sm: StatModel, mh: float, ma: float, cache: dict) -> float | None:
    """Mallin todennäköisyys (palautukset pois laskettuna) yhdelle kerroinriville."""
    m, sel, line = r.market, r.selection, r.line
    if m.endswith("_total") or m.endswith("_team"):
        if line is None or not np.isfinite(line) or sel not in ("over", "under"):
            return None
        if m.endswith("_total"):
            key = ("t", r.event_id, m)
            if key not in cache:
                mt, kt = dist.total_moments_nb(np.array([mh]), np.array([ma]), sm.k_home, sm.k_away, sm.rho)
                cache[key] = dist.nb_pmf_matrix(mt, kt, kmax=2 * dist.KMAX)
            pmf = cache[key]
        else:
            if r.side not in ("home", "away"):
                return None
            mu, k = (mh, sm.k_home) if r.side == "home" else (ma, sm.k_away)
            key = ("s", r.event_id, m, r.side)
            if key not in cache:
                cache[key] = dist.nb_pmf_matrix(np.array([mu]), k)
            pmf = cache[key]
        _, p = dist.ev_ou(pmf, float(line), np.array([2.0]), sel)
        return float(p[0])
    if m in ("corners_hcp", "corners_hcp3", "corners_1x2"):
        key = ("j", r.event_id)
        if key not in cache:
            h, a = dist.joint_samples(np.array([mh]), np.array([ma]), sm.k_home, sm.k_away, sm.rho, n=20000)
            cache[key] = (h[0], a[0])
        h, a = cache[key]
        diff = h - a
        if m == "corners_1x2":
            return float({"1": np.mean(diff > 0), "X": np.mean(diff == 0), "2": np.mean(diff < 0)}.get(sel, np.nan))
        if m == "corners_hcp3":
            # tasoitus kotijoukkueelle; kaikilla kolmella vaihtoehdolla sama linja
            if line is None or not np.isfinite(line):
                return None
            d3 = diff + line
            return float({"1": np.mean(d3 > 0), "X": np.mean(d3 == 0), "2": np.mean(d3 < 0)}.get(sel, np.nan))
        if line is None or not np.isfinite(line) or sel not in ("1", "2"):
            return None
        d = diff + line if sel == "1" else -diff + line
        frac = round(line * 4) % 4
        if frac in (1, 3):
            res = []
            for l2 in (line - 0.25, line + 0.25):
                d2 = diff + l2 if sel == "1" else -diff + l2
                w, lo = np.mean(d2 > 0), np.mean(d2 < 0)
                res.append(w / max(w + lo, 1e-12))
            return float(np.mean(res))
        w, lo = np.mean(d > 0), np.mean(d < 0)
        return float(w / max(w + lo, 1e-12))
    return None


def price_team_markets(odds: pd.DataFrame, pred: pd.DataFrame, models: dict[str, StatModel]) -> pd.DataFrame:
    if odds is None or odds.empty or pred.empty:
        return pd.DataFrame()
    o = odds[odds["market"].isin(STAT_OF_MARKET)].copy()
    if o.empty:
        return o
    o["p_book"], o["book_mu"] = market.book_probs(o, return_mu=True)
    p = pred.set_index("event_id")
    cache: dict = {}
    vals = []
    for r in o.itertuples(index=False):
        stat = STAT_OF_MARKET[r.market]
        if r.event_id not in p.index:
            vals.append(np.nan)
            continue
        mh, ma = p.at[r.event_id, f"{stat}_mu_h"], p.at[r.event_id, f"{stat}_mu_a"]
        if not (np.isfinite(mh) and np.isfinite(ma)):
            vals.append(np.nan)
            continue
        v = _p_for_row(r, models[stat], float(mh), float(ma), cache)
        vals.append(np.nan if v is None else v)
    o["p_model"] = vals
    o = o[o["p_model"].notna()].copy()
    # kirjan todennäköisyys samalla periaatteella (palautukset pois): kaksisuuntaisen tarjouksen devig riittää
    o = o.merge(p[["home_key", "away_key", "lam_h", "lam_a", "strength_src"]], left_on="event_id",
                right_index=True, how="left")
    o["lineup_ok"] = False
    return market.apply_rules(o)


# ---------------------------------------------------------------- pelaajamarkkinat

def _person_norm(s: str | None) -> str:
    s = names.norm(s or "")
    return s


def _flip(s: str | None) -> str:
    """'Saka, Bukayo' -> 'Bukayo Saka'."""
    if isinstance(s, str) and "," in s:
        a, b = s.split(",", 1)
        return f"{b.strip()} {a.strip()}"
    return s or ""


def person_similarity(a: str, b: str) -> float:
    import difflib
    na, nb = _person_norm(_flip(a)), _person_norm(_flip(b))
    if not na or not nb:
        return 0.0
    if na == nb:
        return 1.0
    ta, tb = na.split(), nb.split()
    last = 0.9 if ta[-1] == tb[-1] and len(ta[-1]) >= 3 else 0.0
    if last and ta[0][0] != tb[0][0] and len(ta) > 1 and len(tb) > 1:
        last = 0.75
    seq = difflib.SequenceMatcher(None, " ".join(sorted(ta)), " ".join(sorted(tb))).ratio()
    return max(seq, last)


def match_person(name: str, candidates: pd.DataFrame, col: str = "player", min_score: float = 0.8) -> int | None:
    if candidates is None or candidates.empty:
        return None
    sc = candidates[col].map(lambda c: person_similarity(name, c))
    i = sc.idxmax()
    top = sc.max()
    second = sc.drop(i).max() if len(sc) > 1 else 0.0
    if top >= min_score and top - second >= 0.05:
        return i
    return None


def espn_event_for(ev_row, espn_sched: pd.DataFrame) -> str | None:
    """Kambin ottelu -> ESPN:n ottelutunnus saman päivän otteluohjelmasta."""
    if espn_sched is None or espn_sched.empty:
        return None
    st = pd.Timestamp(ev_row["start"])
    st = st.tz_localize("UTC") if st.tzinfo is None else st
    s = espn_sched.copy()
    s["st"] = pd.to_datetime(s["start"], utc=True)
    s = s[(s["st"] - st).abs() <= pd.Timedelta(hours=3)]
    if s.empty:
        return None
    pair = names.match_pair(ev_row["home_name"], ev_row["away_name"], list(zip(s["home_name"], s["away_name"])))
    if pair is None:
        return None
    hit = s[(s["home_name"] == pair[0]) & (s["away_name"] == pair[1])]
    return str(hit["espn_id"].iloc[0]) if len(hit) else None


def price_player_markets(odds: pd.DataFrame, pred: pd.DataFrame, pmodel, pm_hist: pd.DataFrame,
                         lineups: dict[str, pd.DataFrame], espn_ids: dict) -> pd.DataFrame:
    """odds: Kambin rivit; lineups: espn_id -> parse_summary-pelaajarivit (tuleva ottelu);
    espn_ids: Kambin event_id -> espn_id."""
    if odds is None or odds.empty or pmodel is None or pmodel.table_ is None or pmodel.table_.empty:
        return pd.DataFrame()
    o = odds[odds["market"].isin(["player_sot", "player_shots"])].copy()
    if o.empty:
        return o
    o["p_book"], o["book_mu"] = market.book_probs(o, return_mu=True)
    p = pred.set_index("event_id")
    rate = pmodel.recent_start_rate(pm_hist) if pm_hist is not None and len(pm_hist) else pd.Series(dtype=float)
    out = []
    for eid, g in o.groupby("event_id"):
        if eid not in p.index:
            continue
        espn_id = espn_ids.get(eid)
        lu = lineups.get(espn_id) if espn_id else None
        ev = p.loc[eid]
        rows_side = {}
        for side in ("home", "away"):
            col = "shots_mu_h" if side == "home" else "shots_mu_a"
            mu_team = ev.get(col + "_espn", ev.get(col))
            if mu_team is None or not np.isfinite(mu_team):
                continue
            if lu is not None and len(lu) and (lu["side"] == side).any():
                L = lu[lu["side"] == side].copy()
                L["player_key"] = "espn|" + L["player_id"].astype(str)
                confirmed = bool(L["starter"].sum() >= 10)
                L["p_start"] = np.where(L["starter"], 1.0, 0.0) if confirmed else L["player_key"].map(rate).fillna(0.0)
            else:
                # ei kokoonpanoa: joukkueen viimeisimmät pelaajat aloitusosuuden mukaan
                if pm_hist is None or pm_hist.empty:
                    continue
                team_name = ev["home_name"] if side == "home" else ev["away_name"]
                recent = pm_hist[pm_hist["date"] >= pm_hist["date"].max() - pd.Timedelta(days=60)]
                tk = recent.drop_duplicates("team_key")
                hit = names.best_match(team_name, list(tk["team"].unique()))
                if not hit:
                    continue
                L = recent[recent["team"] == hit].drop_duplicates("player_key", keep="last")[
                    ["player_key", "player", "position"]].copy()
                L["starter"] = False
                L["p_start"] = L["player_key"].map(rate).fillna(0.0)
                confirmed = False
            P = pmodel.predict(L, float(mu_team))
            P["side"] = side
            P["confirmed"] = confirmed
            rows_side[side] = P
        if not rows_side:
            continue
        allp = pd.concat(rows_side.values(), ignore_index=True)
        for r in g.itertuples(index=False):
            j = match_person(r.participant, allp)
            if j is None or r.line is None or not np.isfinite(r.line):
                continue
            pr = allp.loc[j]
            what = "sot" if r.market == "player_sot" else "shots"
            mu = pr["mu_sot"] if what == "sot" else pr["mu_shots"]
            ov, un = pmodel.line_probs(np.array([mu]), float(r.line), what)
            if r.selection in ("over", "yes"):
                pm_ = float(ov[0])
            elif r.selection in ("under", "no"):
                pm_ = float(un[0])
            else:
                continue
            d = r._asdict()
            d.update({"p_model": pm_, "player_key": pr["player_key"], "mu": float(mu), "p_start": float(pr["p_start"]),
                      "lineup_ok": bool(pr["confirmed"] and pr["p_start"] >= 1.0), "side": pr["side"]})
            out.append(d)
    if not out:
        return pd.DataFrame()
    df = pd.DataFrame(out)
    df = df.merge(p[["home_key", "away_key", "lam_h", "lam_a", "strength_src"]], left_on="event_id",
                  right_index=True, how="left")
    return market.apply_rules(df)
