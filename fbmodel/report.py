"""Raportti (Markdown), vetokortit (BettingsyndikaattiFI-tyyliin) ja Telegram-viestit."""
from __future__ import annotations

import datetime as dt
import html

import numpy as np
import pandas as pd

from . import bets, tracking
from .config import (FEASIBLE_MAX_PREMIUM, HELSINKI, LEAGUES, MODEL_VERSION, SAFE_MAX_N, SAFE_MIN_ODDS,
                     SAFE_MIN_P, USER_MAX_ODDS)
from .market import MAX_GAP, MAX_GAP_DEFAULT, MAX_ODDS, MIN_P

MARKET_FI = {
    "corners_total": "Kulmat yhteensä", "corners_team": "Joukkueen kulmat", "corners_hcp": "Kulmatasoitus", "corners_hcp3": "Kulmatasoitus (1X2)",
    "corners_1x2": "Eniten kulmia", "sot_total": "Laukaukset maalia kohti yhteensä",
    "sot_team": "Joukkueen laukaukset maalia kohti", "shots_total": "Laukaukset yhteensä",
    "shots_team": "Joukkueen laukaukset", "player_sot": "Pelaajan laukaukset maalia kohti",
    "player_shots": "Pelaajan laukaukset",
}
SEL_FI = {"over": "yli", "under": "alle", "yes": "kyllä", "no": "ei", "1": "koti", "X": "tasan", "2": "vieras"}


def _isnull(x) -> bool:
    return x is None or (isinstance(x, float) and x != x) or str(x) in ("nan", "None", "", "NaT")


def local_time(start) -> str:
    t = pd.Timestamp(start)
    if t.tzinfo is None:
        t = t.tz_localize("UTC")
    return t.tz_convert(HELSINKI).strftime("%d.%m. klo %H.%M")


def pick_text(r) -> str:
    m = r["market"]
    sel = SEL_FI.get(str(r["selection"]), str(r["selection"]))
    line = None if _isnull(r.get("line")) else float(r["line"])
    if m.startswith("player_"):
        what = "laukaukset maalia kohti" if m == "player_sot" else "laukaukset"
        return f"{r['participant']}: {what} {sel} {line:g}" if line is not None else f"{r['participant']}: {what} {sel}"
    if m.endswith("_team"):
        team = r["home_name"] if r.get("side") == "home" else r["away_name"]
        what = {"corners_team": "kulmat", "sot_team": "laukaukset maalia kohti", "shots_team": "laukaukset"}[m]
        return f"{team}: {what} {sel} {line:g}"
    if m == "corners_hcp":
        team = r["home_name"] if r["selection"] == "1" else r["away_name"]
        return f"{team} kulmatasoitus {line:+g}"
    if m == "corners_hcp3":
        return f"Kulmatasoitus {r['home_name']} {line:+g}: {sel}"
    if m == "corners_1x2":
        return f"Eniten kulmia: {sel}"
    what = {"corners_total": "Kulmat", "sot_total": "Laukaukset maalia kohti", "shots_total": "Laukaukset"}[m]
    return f"{what} {sel} {line:g}"


def bet_card(r) -> str:
    lg = LEAGUES.get(r["league"], {}).get("nimi", r["league"])
    return "\n".join([
        f"⚽ {r['home_name']} – {r['away_name']} ({local_time(r['start'])})",
        f"🎯 {pick_text(r)}",
        f"💰 Kerroin {r['odds']:.2f} (alin pelattava {r['min_odds']:.2f})",
        f"📊 Panos {r['stake_u']:g}U · Arvio {int(r['rating'])}/10 · EV {100 * r['ev']:+.1f} %",
        f"🏆 {lg} · {MARKET_FI.get(r['market'], r['market'])}",
    ])


def _table(df: pd.DataFrame, cols: list[str], heads: list[str]) -> list[str]:
    if df is None or df.empty:
        return ["_ei rivejä_", ""]
    out = ["| " + " | ".join(heads) + " |", "|" + "---|" * len(heads)]
    for r in df[cols].itertuples(index=False):
        cells = []
        for v in r:
            if isinstance(v, float):
                cells.append("–" if v != v else f"{v:.2f}")
            else:
                cells.append(str(v))
        out.append("| " + " | ".join(cells) + " |")
    out.append("")
    return out


def watchlist(value: pd.DataFrame, max_n: int = 8) -> pd.DataFrame:
    """Ehdolliset vedot: rivi ei ole veto Kambin hinnalla, mutta olisi jos kerroin olisi vähintään min_odds.

    Mukaan otetaan vain rivit, jotka läpäisevät muut säännöt (osuma > 50 %, gap-cap, kerroin korkeintaan
    MAX_ODDS) ja joilla min_odds on suurempi kuin nykyinen kerroin. Pelaajavedot jätetään pois, koska ne ovat
    toistaiseksi pois päältä.
    """
    need = {"value", "p_final", "gap", "min_odds", "odds", "market", "event_id", "side", "line", "p_model", "ev_model"}
    if value is None or value.empty or not need <= set(value.columns):
        return pd.DataFrame()
    v = value.copy()
    cap = v["market"].map(MAX_GAP).fillna(MAX_GAP_DEFAULT)
    v["min_odds"] = pd.to_numeric(v["min_odds"], errors="coerce")
    v["odds"] = pd.to_numeric(v["odds"], errors="coerce")
    ok = (
        (~v["value"].fillna(False).astype(bool))
        & (v["p_final"] > MIN_P)
        & (v["gap"].abs() <= cap)
        & v["min_odds"].notna()
        & np.isfinite(v["min_odds"])
        & (v["min_odds"] <= MAX_ODDS)
        & (v["min_odds"] > v["odds"])
        & v["p_model"].between(0.03, 0.97)
        & (~v["market"].astype(str).str.startswith("player_"))
    )
    w = v[ok].copy()
    if w.empty:
        return w
    # Korkeimmat (arvokkaimmat) ehdolliset rivit ensin; matalien kertoimien rivi jää listan häntään.
    w = w.sort_values(["min_odds", "ev_model"], ascending=[False, False])
    # Yksi rivi per ottelu ja markkina: useat linjat samasta markkinasta eivät täytä listaa.
    w = w.drop_duplicates(["event_id", "market"], keep="first")
    return w.head(max_n)


def safe_watchlist(value: pd.DataFrame, max_n: int = SAFE_MAX_N) -> pd.DataFrame:
    """Varmimmat ehdolliset rivit: korkea mallin osuma, järkevä kerroin ja oma kerroinkatto.

    Kriteeri: p_final >= SAFE_MIN_P, min_odds välillä SAFE_MIN_ODDS..USER_MAX_ODDS. Järjestys osuman mukaan,
    joten "varmin" on ensimmäisenä. Yksi rivi per ottelu ja markkina.
    """
    w = watchlist(value, max_n=10_000)
    if w.empty:
        return w
    yla = min(float(USER_MAX_ODDS), float(MAX_ODDS))
    min_odds = pd.to_numeric(w["min_odds"], errors="coerce")
    odds = pd.to_numeric(w["odds"], errors="coerce")
    ok = ((pd.to_numeric(w["p_final"], errors="coerce") >= SAFE_MIN_P)
          & (min_odds >= SAFE_MIN_ODDS)
          & (min_odds <= yla)
          # Vain realistisesti saatavat kertoimet: ei 20 %:n ylilyöntejä markkinaan.
          & (min_odds <= odds * (1.0 + FEASIBLE_MAX_PREMIUM)))
    w = w[ok].sort_values(["p_final", "min_odds"], ascending=[False, True])
    # Vain yksi rivi per ottelu: estää saman ottelun päällekkäiset/korreloituneet rivit (esim. yli 10.5 ja alle 12.5).
    w = w.drop_duplicates(["event_id"], keep="first")
    return w.head(max_n)


def watchlist_lines(value: pd.DataFrame, max_n: int = SAFE_MAX_N) -> str | None:
    """Telegram-teksti vain varmimmista riveistä: 'pelaa vain jos kerroin ≥ X'."""
    w = safe_watchlist(value, max_n=max_n)
    if w.empty:
        return ("🎯 <b>Varmimmat vedot</b>\n\nEi rivejä tänään: mallin vaatima kerroin on yli "
                f"{100 * FEASIBLE_MAX_PREMIUM:.0f} % markkinahintaa korkeampi. Se on mallin ja markkinan "
                "erimielisyys, ei vetokohde.")

    def card(r) -> str:
        ev_min = 100 * (float(r["p_final"]) * float(r["min_odds"]) - 1)
        return (
            f"<b>{html.escape(str(r['home_name']))} – {html.escape(str(r['away_name']))}</b> "
            f"({html.escape(local_time(r['start']))})\n"
            f"{html.escape(pick_text(r))}\n"
            f"Kambi {float(r['odds']):.2f} · <b>pelaa vain jos kerroin ≥ {float(r['min_odds']):.2f}</b> · "
            f"mallin osuma {100 * float(r['p_final']):.0f} % · EV {ev_min:+.0f} %"
        )

    parts = [f"🎯 <b>Varmimmat vedot (top {len(w)})</b>\n"
             f"Kriteeri: mallin osuma ≥ {100 * SAFE_MIN_P:.0f} %, kerroin "
             f"{SAFE_MIN_ODDS:.2f}–{min(USER_MAX_ODDS, MAX_ODDS):.2f}, yksi rivi per ottelu."]
    parts.extend(card(r) for r in w.to_dict("records"))
    parts.append("Jos et saa vähintään ilmoitettua kerrointa: älä lyö. Koko lista on raportissa.")
    return "\n\n".join(parts)


def build(value: pd.DataFrame, pred: pd.DataFrame, run_info: dict) -> str:
    now = dt.datetime.now(HELSINKI)
    out = [f"# Jalkapallomalli – {now:%d.%m.%Y %H.%M}", "",
           f"Malli {MODEL_VERSION}. Arvoveto = arvio 7–10: EV yli kynnyksen, osuma yli {100 * MIN_P:.0f} %, "
           f"kerroin enintään {MAX_ODDS:.2f}, ero kirjaan sallitun sisällä. Pelaajavedot vasta vahvistetulla kokoonpanolla.",
           ""]
    if run_info:
        out += ["**Ajo:** " + ", ".join(f"{k} {v}" for k, v in run_info.items()), ""]
    v = value if value is not None else pd.DataFrame()
    vv = v[v["value"]].sort_values(["rating", "ev"], ascending=False) if len(v) else v
    out += ["## Arvovedot", ""]
    if vv.empty:
        out += ["Ei arvovetoja tällä ajolla.", ""]
    else:
        for r in vv.to_dict("records"):
            out += ["```", bet_card(r), "```", ""]
    chk = v[v["check"] & ~v["value"]].sort_values("ev_model", ascending=False).head(15) if len(v) else v
    out += ["## Tarkista (malli ja kirja eroavat paljon)", "",
            "Iso ero johtuu yleensä tiedosta, jota malli ei näe (kokoonpano, loukkaantumiset, motivaatio). "
            "Ei vetoa ilman omaa tarkistusta.", ""]
    if len(chk):
        c = chk.assign(veto=[pick_text(r) for r in chk.to_dict("records")],
                       ottelu=chk["home_name"] + " – " + chk["away_name"],
                       malli=100 * chk["p_model"], kirja=100 * chk["p_book"])
        out += _table(c, ["ottelu", "veto", "odds", "malli", "kirja"], ["Ottelu", "Veto", "Kerroin", "Malli %", "Kirja %"])
    else:
        out += ["_ei rivejä_", ""]
    # parhaat lähes-arvovedot (arvio 5–6)
    near = v[(~v["value"]) & (v["rating"] >= 5)].sort_values("ev", ascending=False).head(15) if len(v) else v
    out += ["## Lähellä (arvio 5–6, ei vetoa)", ""]
    if len(near):
        n = near.assign(veto=[pick_text(r) for r in near.to_dict("records")],
                        ottelu=near["home_name"] + " – " + near["away_name"], ev_pct=100 * near["ev"])
        out += _table(n, ["ottelu", "veto", "odds", "min_odds", "ev_pct", "rating"],
                      ["Ottelu", "Veto", "Kerroin", "Alin", "EV %", "Arvio"])
    else:
        out += ["_ei rivejä_", ""]
    # reilut kertoimet päälinjoille: jos muualta löytyy kerroin >= alin pelattava, se on arvoveto mallin mukaan
    out += ["## Reilut kertoimet päälinjoille", "",
            "Kambin päälinjat. Reilu = 1 / (mallin ja kirjan yhdistelmä). Jos jokin muu vedonvälittäjä tarjoaa vähintään "
            "alimman pelattavan kertoimen, veto täyttää EV-kynnyksen. Unibetin/Pafin marginaali on kulmissa noin 9 %, "
            "joten arvoa löytyy useammin muualta.", ""]
    if len(v) and "main_line" in v.columns:
        ml = v[v["main_line"].fillna(False).astype(bool) & v["market"].isin(
            ["corners_total", "corners_team", "sot_total", "sot_team", "shots_team"])].copy()
        if len(ml):
            ml = ml.sort_values("ev_model", ascending=False).drop_duplicates(["event_id", "market", "side", "line"])
            ml = ml.assign(ottelu=ml["home_name"] + " – " + ml["away_name"],
                           veto=[pick_text(r) for r in ml.to_dict("records")], malli=100 * ml["p_model"],
                           reilu=1 / ml["p_final"]).sort_values(["start", "ottelu", "market"])
            out += _table(ml, ["ottelu", "veto", "odds", "malli", "reilu", "min_odds"],
                          ["Ottelu", "Veto", "Kambi", "Malli %", "Reilu", "Alin pelattava"])
        else:
            out += ["_ei päälinjoja_", ""]
    else:
        out += ["_ei päälinjoja_", ""]
    # ottelukohtaiset ennusteet
    if pred is not None and len(pred):
        p = pred.copy()
        p["ottelu"] = p["home_name"] + " – " + p["away_name"]
        p["aika"] = [local_time(s) for s in p["start"]]
        for stat in ("corners", "sot", "shots"):
            if f"{stat}_mu_h" in p:
                p[f"{stat}_k"] = p[f"{stat}_mu_h"]
                p[f"{stat}_v"] = p[f"{stat}_mu_a"]
        p["xg_k"], p["xg_v"] = p["lam_h"], p["lam_a"]
        out += ["## Ottelut: mallin odotusarvot", "",
                "xG = markkinan hinnoittelema maaliodotus. Kulmat, SOT ja laukaukset joukkueittain (koti / vieras).", ""]
        p = p.sort_values("start")
        out += _table(p, ["aika", "league", "ottelu", "xg_k", "xg_v", "corners_k", "corners_v", "sot_k", "sot_v",
                          "shots_k", "shots_v"],
                      ["Aika", "Sarja", "Ottelu", "xG k", "xG v", "Kulmat k", "Kulmat v", "SOT k", "SOT v",
                       "Laukaukset k", "Laukaukset v"])
        unm = p[p["home_key"].isna() | p["away_key"].isna()]
        if len(unm):
            out += ["Yhdistämättömät joukkueet (ei tyyliefektiä, vain markkina): " +
                    ", ".join(sorted(set(unm["ottelu"]))), ""]
    out += tracking_section()
    return "\n".join(out)


def tracking_section() -> list[str]:
    out = ["## Seuranta", ""]
    s = bets.summary()
    if not s.get("n_logged"):
        out += [f"Paperivedot (versio {MODEL_VERSION}): ei vielä kirjattuja vetoja.", ""]
    else:
        roi = s.get("roi")
        out += [f"Paperivedot (versio {MODEL_VERSION}): {s['n_logged']} kirjattu, {s.get('n_settled', 0)} ratkaistu"
                + (f", tulos {s['profit_u']:+.2f}U / {s['staked_u']:.2f}U (ROI {100 * roi:+.1f} %)" if roi is not None else "")
                + (f", CLV {100 * s['mean_clv']:+.2f} % (hinta, {s['n_clv']} vetoa, positiivisia {100 * s['clv_positive_share']:.0f} %)"
                   if s.get("n_clv") else "")
                + (f" · CLV reilu {100 * s['mean_clv_fair']:+.2f} % ({s['n_clv_fair']} vetoa)"
                   if s.get("n_clv_fair") else ""), ""]
        bm = bets.by_market()
        if len(bm):
            bm = bm.reset_index()
            bm["clv"] = 100 * bm["clv"]
            bm["clv_fair"] = 100 * bm["clv_fair"]
            out += _table(bm, ["market", "n", "ratkaistu", "voitot", "tulos_u", "clv", "clv_fair"],
                          ["Markkina", "Vetoja", "Ratkaistu", "Voitot", "Tulos U", "CLV % (hinta)", "CLV % (reilu)"])
    lm = tracking.line_move_summary()
    if lm.get("n_sig"):
        out += [f"Linjaliiketesti: {lm['n_sig']} riviä, joissa malli ≥ 3 pp eri mieltä kirjan kanssa ({lm['days']} pv). "
                f"Kohti mallia {lm['toward']}, poispäin {lm['against']}, ei liikettä {lm['flat']}; "
                f"keskiliike mallin suuntaan {lm['move_pp']:+.2f} pp.", ""]
    else:
        out += ["Linjaliiketesti: ei vielä dataa (tarvitsee ensimmäisen ennusteajon ja sulkukertoimet).", ""]
    out += ["Pelaa oikealla rahalla vasta, kun CLV (hinta) on usean sadan vedon otoksella positiivinen. "
            "CLV (reilu) on tiukempi mittari: se on marginaalin verran negatiivinen, jos kerroin ei liiku.", ""]
    return out


def telegram_text(new_bets: pd.DataFrame) -> str | None:
    if new_bets is None or new_bets.empty:
        return None
    cards = [bet_card(r) for r in new_bets.sort_values(["rating", "ev"], ascending=False).head(10).to_dict("records")]
    return "🆕 Jalkapallomallin arvovedot (paperi)\n\n" + "\n\n".join(cards)
