"""Walk-forward-testit. Jokainen ottelu ennustetaan vain sitä edeltävällä datalla.

  python scripts/backtest.py --what team      # joukkuemallit (kulmat, SOT, laukaukset) vs. vertailukohdat
  python scripts/backtest.py --what players   # pelaajamalli (laukaukset, SOT) ESPN-datalla
  --write-calibration  päivittää config/calibration.json:n jakaumaparametrit (k, rho) viritysjakson ennusteista

Tulokset: <data>/reports/backtest/*.md ja *.csv
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import numpy as np  # noqa: E402
import pandas as pd  # noqa: E402

from fbmodel import backtest as bt, dist, espn, names, store  # noqa: E402
from fbmodel.config import LEAGUES, REPORT_DIR, ROOT, country_of  # noqa: E402
from fbmodel.players import PlayerModel  # noqa: E402

OUT = REPORT_DIR / "backtest"
CALIB = ROOT / "config" / "calibration.json"


def team(start: str, tune_end: str, write_calibration: bool) -> list[str]:
    m = store.read("hist/matches")
    m = m[m["lam_h"].notna()]
    calib = json.loads(CALIB.read_text())
    md = ["# Joukkuemallien walk-forward-testi", "",
          f"Data: {m['league'].nunique()} sarjaa, {len(m)} ottelua. Testi alkaa {start}; viritys < {tune_end}, "
          f"raportointi ≥ {tune_end}. Brier: pienempi on parempi.", ""]
    rows = []
    for stat in ("corners", "sot", "shots"):
        c = calib[stat]
        cfgs = {"malli": {k: c[k] for k in ("half_life", "ridge", "league_hl") if k in c},
                "vain markkina": {"use_teams": False},
                "sarjan keskitaso": {"use_market": False, "use_teams": False}}
        preds = {name: bt.walk_forward(m, stat, p, start=start) for name, p in cfgs.items()}
        preds["10 viime ottelua"] = bt.naive_last10(m, stat)
        d = m.set_index("match_id")["date"]
        for name, p in preds.items():
            p = p.dropna()
            pdates = p["match_id"].map(d)
            tune, rep = p[pdates < pd.Timestamp(tune_end)], p[pdates >= pd.Timestamp(tune_end)]
            disp = bt.fit_dispersion(tune, m, stat)
            ev = bt.evaluate(rep, m, stat, disp)
            rows.append({"tilasto": stat, "malli": name, **disp, **ev})
            if name == "malli" and write_calibration:
                calib[stat].update(disp)
            if name == "malli":
                p.to_parquet(OUT / f"pred_{stat}.parquet", index=False)
    res = pd.DataFrame(rows)
    res.to_csv(OUT / "joukkue.csv", index=False)
    md += team_markdown(res)
    if write_calibration:
        CALIB.write_text(json.dumps(calib, ensure_ascii=False, indent=2), encoding="utf-8")
    return md


def team_markdown(res: pd.DataFrame) -> list[str]:
    md = []
    for stat, g in res.groupby("tilasto", sort=False):
        bcols = [c for c in g.columns if c.startswith("brier") and g[c].notna().any()]
        bcols = sorted(bcols, key=lambda c: ("tha".index(c[6]), float(c[7:])))
        md += [f"## {stat}", "", "| malli | n | logscore yht. | korr. yht. | " + " | ".join(bcols) + " |",
               "|" + "---|" * (4 + len(bcols))]
        for rr in g.to_dict("records"):
            md.append(f"| {rr['malli']} | {rr['n']} | {rr['ls_total']:.4f} | {rr['corr_t']:.3f} | "
                      + " | ".join(f"{rr[c]:.4f}" for c in bcols) + " |")
        md.append("")
    return md


def map_espn_to_fd(ev: pd.DataFrame, m: pd.DataFrame) -> dict:
    """ESPN-ottelu -> football-datan match_id (sarja, päivä ±1, joukkueparin nimet)."""
    out = {}
    m = m.copy()
    m["day"] = m["date"].dt.normalize()
    by = {k: g for k, g in m.groupby("league")}
    for r in ev.itertuples(index=False):
        g = by.get(r.league)
        if g is None:
            continue
        day = pd.Timestamp(r.start).tz_convert(None).normalize() if pd.Timestamp(r.start).tzinfo else pd.Timestamp(r.start).normalize()
        cand = g[(g["day"] - day).abs() <= pd.Timedelta(days=1)]
        if cand.empty:
            continue
        pair = names.match_pair(r.home_name, r.away_name, list(zip(cand["home"], cand["away"])))
        if pair:
            hit = cand[(cand["home"] == pair[0]) & (cand["away"] == pair[1])]
            out[str(r.espn_id)] = hit["match_id"].iloc[0]
    return out


def players(start: str, tune_end: str) -> list[str]:
    pl, tm, ev = store.read("hist/espn_players"), store.read("hist/espn_teams"), store.read("hist/espn_events")
    m = store.read("hist/matches")
    if pl is None or pl.empty:
        return ["# Pelaajamalli", "", "Ei ESPN-dataa (aja backfill)."]
    pm = espn.player_matches(pl, tm)
    pm = pm[pm["team_shots"].notna()]
    # joukkueen odotetut laukaukset: joukkuemallin walk-forward-ennusteet
    tp = OUT / "pred_shots.parquet"
    if not tp.exists():
        return ["# Pelaajamalli", "", "Aja ensin joukkuetesti (pred_shots puuttuu)."]
    tpred = pd.read_parquet(tp)
    mp = map_espn_to_fd(ev, m)
    pm["match_id"] = pm["espn_id"].astype(str).map(mp)
    pm = pm.merge(tpred, on="match_id", how="left")
    pm["team_mu"] = np.where(pm["side"] == "home", pm["mu_h"], pm["mu_a"])
    pcfg = json.loads(CALIB.read_text()).get("players", {})
    model = PlayerModel(**{k: v for k, v in pcfg.items() if k in PlayerModel.__dataclass_fields__})
    t = pd.Timestamp(start)
    end = pm["date"].max() + pd.Timedelta(days=1)
    rows = []
    while t < end:
        nxt = t + pd.Timedelta(days=7)
        test = pm[(pm["date"] >= t) & (pm["date"] < nxt) & pm["starter"] & pm["team_mu"].notna()
                  & (pm["position"].map(lambda p: p != "G"))]
        if len(test):
            model.fit(pm, t)
            for (mk, side), g in test.groupby(["match_key", "side"]):
                L = g[["player_key", "position"]].assign(starter=True)
                P = model.predict(L, float(g["team_mu"].iloc[0]))
                P = P.merge(g[["player_key", "shots", "sot", "minutes"]], on="player_key")
                P["date"] = g["date"].iloc[0]
                rows.append(P[["player_key", "date", "mu_shots", "mu_sot", "shots", "sot", "minutes"]])
            # vertailu: pelaajan omat viime 10 aloitusta (laukaukset / SOT per ottelu)
        t = nxt
    if not rows:
        return ["# Pelaajamalli", "", "Ei testattavia otteluita."]
    r = pd.concat(rows, ignore_index=True)
    hist = pm[pm["starter"]].sort_values("date")
    g = hist.groupby("player_key")
    hist["naive_sot"] = g["sot"].transform(lambda x: x.shift(1).rolling(10, min_periods=3).mean())
    hist["naive_shots"] = g["shots"].transform(lambda x: x.shift(1).rolling(10, min_periods=3).mean())
    r = r.merge(hist[["player_key", "date", "naive_sot", "naive_shots"]], on=["player_key", "date"], how="left")
    tune = r[r["date"] < pd.Timestamp(tune_end)]
    rep = r[(r["date"] >= pd.Timestamp(tune_end)) & r["naive_sot"].notna()]
    k_sot = dist.fit_nb_size(tune["sot"].values, tune["mu_sot"].values) if len(tune) > 500 else model.k_nb_sot
    k_sh = dist.fit_nb_size(tune["shots"].values, tune["mu_shots"].values) if len(tune) > 500 else model.k_nb_shots
    md = ["# Pelaajamallin walk-forward-testi", "",
          f"Aloittaneet kenttäpelaajat, {len(rep)} pelaaja-ottelua raportointijaksolla (≥ {tune_end}). "
          "Kokoonpanona toteutunut aloitus (livenä vahvistettu kokoonpano). Joukkueen laukausodotus joukkuemallin "
          f"walk-forward-ennusteesta. NB-koko viritysjaksolta: SOT k={k_sot:.1f}, laukaukset k={k_sh:.1f}.", "",
          "| markkina | malli Brier | 10 viime aloitusta Brier | malli logloss | vertailu logloss | toteuma % |",
          "|---|---|---|---|---|---|"]
    out = []
    for what, line, mu, nv in (("SOT yli 0.5", 0.5, "mu_sot", "naive_sot"), ("SOT yli 1.5", 1.5, "mu_sot", "naive_sot"),
                               ("laukaukset yli 0.5", 0.5, "mu_shots", "naive_shots"),
                               ("laukaukset yli 1.5", 1.5, "mu_shots", "naive_shots"),
                               ("laukaukset yli 2.5", 2.5, "mu_shots", "naive_shots")):
        k = k_sot if "SOT" in what else k_sh
        y = (rep["sot"] if "SOT" in what else rep["shots"]).values > line
        pm_ = dist.line_probs(dist.nb_pmf_matrix(rep[mu].values, k, kmax=20), line)[0]
        pn = dist.line_probs(dist.nb_pmf_matrix(np.clip(rep[nv].values, 0.01, None), 1e6, kmax=20), line)[0]
        ll = lambda p: -np.mean(y * np.log(np.clip(p, 1e-6, 1)) + (1 - y) * np.log(np.clip(1 - p, 1e-6, 1)))
        md.append(f"| {what} | {np.mean((pm_ - y) ** 2):.4f} | {np.mean((pn - y) ** 2):.4f} | {ll(pm_):.4f} | "
                  f"{ll(pn):.4f} | {100 * y.mean():.1f} |")
        out.append({"markkina": what, "brier": np.mean((pm_ - y) ** 2), "brier_naive": np.mean((pn - y) ** 2)})
        if what == "SOT yli 0.5":
            q = pd.qcut(pm_, 8, duplicates="drop")
            cal = pd.DataFrame({"p": pm_, "y": y}).groupby(q, observed=True).agg(n=("y", "size"), malli=("p", "mean"),
                                                                                 toteuma=("y", "mean"))
            md += ["", "Kalibrointi, SOT yli 0.5:", "", "| väli | n | malli | toteuma |", "|---|---|---|---|"]
            md += [f"| {i} | {row.n} | {row.malli:.3f} | {row.toteuma:.3f} |" for i, row in cal.iterrows()]
            md.append("")
    pd.DataFrame(out).to_csv(OUT / "pelaajat.csv", index=False)
    calib = json.loads(CALIB.read_text())
    calib.setdefault("players", {}).update({"k_nb_sot": round(float(k_sot), 2), "k_nb_shots": round(float(k_sh), 2)})
    CALIB.write_text(json.dumps(calib, ensure_ascii=False, indent=2), encoding="utf-8")
    (OUT / "calibration.json").write_text(json.dumps(calib, ensure_ascii=False, indent=2), encoding="utf-8")
    return md


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--what", default="all")
    ap.add_argument("--start", default="2021-08-01")
    ap.add_argument("--tune-end", default="2023-08-01")
    ap.add_argument("--player-start", default="2025-10-01")
    ap.add_argument("--player-tune-end", default="2026-02-01")
    ap.add_argument("--write-calibration", action="store_true")
    a = ap.parse_args()
    OUT.mkdir(parents=True, exist_ok=True)
    if a.what in ("team", "all"):
        md = team(a.start, a.tune_end, a.write_calibration)
        (OUT / "joukkue.md").write_text("\n".join(md), encoding="utf-8")
        print("\n".join(md))
    if a.what in ("players", "all"):
        md = players(a.player_start, a.player_tune_end)
        (OUT / "pelaajat.md").write_text("\n".join(md), encoding="utf-8")
        print("\n".join(md))


if __name__ == "__main__":
    main()
