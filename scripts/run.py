"""Ajot (GitHub Actions kutsuu näitä; toimii myös paikallisesti).

  aamu:     python scripts/run.py --refresh --fixtures --espn-update --settle --odds --predict --log-bets --telegram
  ennen ottelua: python scripts/run.py --odds --lineups --predict --log-bets --closing --telegram
  sulku:    python scripts/run.py --odds --closing
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import shutil
import sys
import traceback
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import pandas as pd  # noqa: E402

from fbmodel import bets, espn, footballdata, kambi, marketstrength, predict, report, store, tila, tracking  # noqa: E402
from fbmodel.config import DATA_DIR, FIRST_SEASON, HELSINKI, LEAGUES, REPORT_DIR, current_season_start  # noqa: E402
from fbmodel.players import PlayerModel  # noqa: E402


CTX: dict = {"vaiheet": [], "luvut": {}}   # ohjauspaneelin tila (fbmodel/tila.py), täytetään ajon aikana


def log(msg: str):
    print(f"[{dt.datetime.now(HELSINKI):%H:%M:%S}] {msg}", flush=True)


def today_str() -> str:
    return dt.datetime.now(HELSINKI).date().isoformat()


# ---------------------------------------------------------------- data

def refresh_hist(full: bool = False):
    existing = None if full else store.read("hist/matches")
    m = footballdata.download_all(first_season=FIRST_SEASON, existing=existing)
    if m.empty:
        log("football-data: ei dataa (verkkovirhe?) – vanha data jää voimaan")
        return existing
    m = marketstrength.add_match_lambdas(m, "c")
    # jos sulkukerroin puuttuu, käytetään avauskerrointa
    miss = m["lam_h"].isna()
    if miss.any():
        o = marketstrength.add_match_lambdas(m[miss], "o")
        m.loc[miss, ["lam_h", "lam_a", "sup", "tot"]] = o[["lam_h", "lam_a", "sup", "tot"]].values
    store.write(m, "hist/matches")
    log(f"football-data: {len(m)} ottelua, viimeisin {m['date'].max():%Y-%m-%d}")
    return m


def refresh_fixtures():
    try:
        fx = footballdata.fixtures()
        if len(fx):
            store.write(fx, "live/fixtures")
            log(f"fixtures.csv: {len(fx)} tulevaa ottelua")
    except Exception as e:  # noqa: BLE001
        log(f"fixtures.csv epäonnistui: {e}")


def espn_slugs() -> dict[str, str]:
    return {k: v["espn"] for k, v in LEAGUES.items() if v.get("espn")}


def espn_update(days_back: int = 5, start: str | None = None, budget_s: float = 1500):
    pl, tm, ev = store.read("hist/espn_players"), store.read("hist/espn_teams"), store.read("hist/espn_events")
    end = dt.date.today()
    st = dt.date.fromisoformat(start) if start else end - dt.timedelta(days=days_back)
    pl, tm, ev, done = espn.update_history(espn_slugs(), st, end, pl, tm, ev, time_budget_s=budget_s)
    if ev is not None and len(ev):
        store.write(pl, "hist/espn_players")
        store.write(tm, "hist/espn_teams")
        store.write(ev, "hist/espn_events")
    return done


def snapshot_odds(hours_ahead: float) -> pd.DataFrame:
    odds, unknown = kambi.snapshot(hours_ahead=hours_ahead)
    now = dt.datetime.now(HELSINKI)
    CTX["luvut"]["kerroinrivit"] = int(len(odds))
    if len(odds):
        store.write(odds, f"live/{now.date().isoformat()}/odds_{now:%H%M}")
        log(f"Kambi: {odds['event_id'].nunique()} ottelua, {len(odds)} kerroinriviä, markkinat: "
            + ", ".join(f"{k} {v}" for k, v in odds['market'].value_counts().items()))
    else:
        log("Kambi: ei kertoimia")
    if unknown is not None and len(unknown):
        old = store.read("logs/kambi_unknown")
        allu = unknown if old is None else pd.concat([old, unknown], ignore_index=True)
        allu = allu.groupby([c for c in allu.columns if c != "n"], dropna=False)["n"].sum().reset_index()
        store.write(allu.sort_values("n", ascending=False), "logs/kambi_unknown")
    return odds


def latest_odds() -> pd.DataFrame:
    d = DATA_DIR / "live" / today_str()
    files = sorted(d.glob("odds_*.parquet")) if d.exists() else []
    return kambi.drop_invalid(pd.read_parquet(files[-1])) if files else pd.DataFrame()


# ---------------------------------------------------------------- ennuste

def fetch_lineups(odds: pd.DataFrame, hours_ahead: float = 2.5) -> tuple[dict, dict]:
    """ESPN-kokoonpanot otteluille, joilla on pelaajamarkkinoita ja jotka alkavat pian."""
    if odds is None or odds.empty:
        return {}, {}
    pm = odds[odds["market"].isin(["player_sot", "player_shots"])]
    if pm.empty:
        return {}, {}
    now = pd.Timestamp.now(tz="UTC")
    evs = pm.drop_duplicates("event_id")
    evs = evs[pd.to_datetime(evs["start"], utc=True) <= now + pd.Timedelta(hours=hours_ahead)]
    slugs = espn_slugs()
    ids, lineups = {}, {}
    sched_cache = {}
    for r in evs.to_dict("records"):
        slug = slugs.get(r["league"])
        if not slug:
            continue
        day = pd.Timestamp(r["start"]).date()
        if (slug, day) not in sched_cache:
            try:
                rows = espn.scoreboard(slug, day=day) + espn.scoreboard(slug, day=day - dt.timedelta(days=1))
                sched_cache[(slug, day)] = pd.DataFrame(rows)
            except Exception as e:  # noqa: BLE001
                log(f"ESPN scoreboard {slug} epäonnistui: {e}")
                sched_cache[(slug, day)] = pd.DataFrame()
        eid = predict.espn_event_for(r, sched_cache[(slug, day)])
        if not eid:
            continue
        ids[r["event_id"]] = eid
        try:
            pl, _ = espn.summary(slug, eid)
            lineups[eid] = pl
        except Exception as e:  # noqa: BLE001
            log(f"ESPN summary {eid} epäonnistui: {e}")
    n_conf = sum(1 for v in lineups.values() if len(v) and v["starter"].sum() >= 20)
    log(f"ESPN-kokoonpanot: {len(lineups)} ottelua, vahvistettu {n_conf}")
    return ids, lineups


def run_predict(odds: pd.DataFrame, with_lineups: bool) -> pd.DataFrame:
    hist = store.read("hist/matches")
    if hist is None or hist.empty:
        log("Ei historiadataa (aja --refresh)")
        return pd.DataFrame()
    if odds is None or odds.empty:
        log("Ei kertoimia ennusteeseen")
        return pd.DataFrame()
    asof = pd.Timestamp(dt.date.today())
    calib = predict.load_calibration()
    models = predict.fit_stat_models(hist, asof, calib)
    ev = predict.events_from_odds(odds, hist)
    ev = predict.attach_lambdas(ev, hist, store.read("live/fixtures"))
    pred = predict.team_predictions(ev, models)
    value = predict.price_team_markets(odds, pred, models)
    # pelaajat (virhe pelaajaosassa ei kaada joukkue-ennusteita)
    pv = pd.DataFrame()
    try:
        tm_hist = store.read("hist/espn_teams")
        pm_hist = espn.player_matches(store.read("hist/espn_players"), tm_hist)
        if len(pm_hist):
            mapping = espn.map_to_fd(store.read("hist/espn_events"), hist, store.read("hist/espn_fd_map"))
            if len(mapping):
                store.write(mapping, "hist/espn_fd_map")
            scale = espn.shots_scale(tm_hist, mapping, hist)
            for c in ("shots_mu_h", "shots_mu_a"):
                pred[c + "_espn"] = pred[c] * pred["league"].map(scale).fillna(1.0)
            pc = calib.get("players", {})
            pmodel = PlayerModel(**{k: v for k, v in pc.items() if k in PlayerModel.__dataclass_fields__})
            pmodel.fit(pm_hist, asof)
            ids, lineups = fetch_lineups(odds) if with_lineups else ({}, {})
            pv = predict.price_player_markets(odds, pred, pmodel, pm_hist, lineups, ids)
            log(f"Pelaajamalli: {pm_hist['player_key'].nunique()} pelaajaa historiassa, "
                f"{len(pv)} pelaajariviä hinnoiteltu, laukausasteikko {scale}")
    except Exception:  # noqa: BLE001
        traceback.print_exc()
        log("Pelaajaosa epäonnistui – joukkue-ennusteet jatkuvat")
    allv = pd.concat([value, pv], ignore_index=True) if len(pv) else value
    date = today_str()
    if len(allv):
        tracking.save_model_snapshot(allv, date)
    out = REPORT_DIR / date
    out.mkdir(parents=True, exist_ok=True)
    if len(allv):
        allv.to_csv(out / "linjat.csv", index=False)
    pred.to_csv(out / "ottelut.csv", index=False)
    info = {"otteluita": int(pred["event_id"].nunique()) if len(pred) else 0,
            "kerroinrivejä hinnoiteltu": int(len(allv)),
            "arvovetoja": int(allv["value"].sum()) if len(allv) else 0}
    CTX.update({"value": allv, "pred": pred})
    CTX["luvut"].update({"ottelut": info["otteluita"], "hinnoiteltu": info["kerroinrivejä hinnoiteltu"],
                         "arvovedot": info["arvovetoja"]})
    md = report.build(allv, pred, info)
    (out / "raportti.md").write_text(md, encoding="utf-8")
    (REPORT_DIR / "viimeisin.md").write_text(md, encoding="utf-8")
    log(f"Raportti: {info}")
    return allv


def telegram(new_bets: pd.DataFrame):
    token, chat = os.environ.get("TELEGRAM_TOKEN"), os.environ.get("TELEGRAM_CHAT_ID")
    if not token or not chat:
        log("Telegram ei käytössä (TELEGRAM_TOKEN / TELEGRAM_CHAT_ID puuttuu)")
        return
    txt = report.telegram_text(new_bets)
    if not txt:
        return
    import requests
    r = requests.post(f"https://api.telegram.org/bot{token}/sendMessage",
                      json={"chat_id": chat, "text": txt[:4000], "disable_web_page_preview": True}, timeout=30)
    log(f"Telegram: {r.status_code}")


def prune_live(keep_days: int = 10):
    root = DATA_DIR / "live"
    if not root.exists():
        return
    cutoff = (dt.date.today() - dt.timedelta(days=keep_days)).isoformat()
    for p in root.iterdir():
        if p.is_dir() and p.name < cutoff:
            shutil.rmtree(p)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--refresh", action="store_true", help="football-data: kuluva ja edellinen kausi")
    ap.add_argument("--refresh-full", action="store_true", help="football-data: kaikki kaudet alusta")
    ap.add_argument("--fixtures", action="store_true")
    ap.add_argument("--espn-update", action="store_true")
    ap.add_argument("--espn-from", default=None, help="ESPN-historian alkupäivä (täyttöajo)")
    ap.add_argument("--espn-budget", type=float, default=1500)
    ap.add_argument("--odds", action="store_true")
    ap.add_argument("--hours", type=float, default=36.0, help="kuinka pitkälle eteen kertoimet haetaan")
    ap.add_argument("--lineups", action="store_true")
    ap.add_argument("--predict", action="store_true")
    ap.add_argument("--log-bets", action="store_true")
    ap.add_argument("--closing", action="store_true")
    ap.add_argument("--settle", action="store_true")
    ap.add_argument("--telegram", action="store_true")
    a = ap.parse_args()
    status = {}

    CTX["liput"] = [k for k, v in vars(a).items() if v is True]

    def step(name, fn, *args, **kw):
        try:
            res = fn(*args, **kw)
            status[name] = "ok"
            tila.vaihe(CTX, name, True)
            return res
        except Exception as e:  # noqa: BLE001
            traceback.print_exc()
            status[name] = "virhe"
            tila.vaihe(CTX, name, False, f"{type(e).__name__}: {e}")
            return None

    if a.refresh or a.refresh_full:
        step("refresh", refresh_hist, a.refresh_full)
    if a.fixtures:
        step("fixtures", refresh_fixtures)
    if a.espn_update or a.espn_from:
        step("espn", espn_update, 5, a.espn_from, a.espn_budget)
    if a.settle:
        hist = store.read("hist/matches")
        pm = espn.player_matches(store.read("hist/espn_players"), store.read("hist/espn_teams"))
        n = step("settle", bets.settle, hist, pm) if hist is not None else 0
        log(f"Ratkaistu {n or 0} vetoa")
    odds = pd.DataFrame()
    if a.odds:
        odds = step("odds", snapshot_odds, a.hours)
        if odds is None:
            odds = pd.DataFrame()
    elif a.predict or a.closing:
        odds = latest_odds()
    value = pd.DataFrame()
    if a.predict:
        value = step("predict", run_predict, odds, a.lineups)
        if value is None:
            value = pd.DataFrame()
    new = pd.DataFrame()
    if a.log_bets and len(value):
        new = step("log", bets.log_value_bets, value)
        log(f"Kirjattu {0 if new is None else len(new)} uutta paperivetoa")
    if a.closing and len(odds):
        n = step("closing", bets.record_closing, odds)
        c = step("closing_snap", tracking.save_closing_snapshot, odds, today_str())
        log(f"Sulkukertoimet: {n or 0} vetoa, {c or 0} kerroinriviä linjaliiketestiin")
        step("line_moves", tracking.update_line_moves)
    if a.telegram and new is not None and len(new):
        step("telegram", telegram, new)
    prune_live()
    (DATA_DIR / "status.json").write_text(json.dumps({"utc": dt.datetime.now(dt.timezone.utc).isoformat(), **status}),
                                          encoding="utf-8")
    log(f"Valmis: {status}")
    if "virhe" in status.values():
        sys.exit(1)


if __name__ == "__main__":
    CTX.update(tila.aloita())
    try:
        main()
    finally:
        tila.tallenna(CTX)   # ohjauspaneelin tila myös virheen jälkeen
