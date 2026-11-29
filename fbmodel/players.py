"""Pelaajamalli: laukaukset ja laukaukset maalia kohti (SOT) pelaajavetoihin.

Pelaajan odotetut laukaukset ottelussa:
    mu_laukaukset = osuus x joukkueen odotetut laukaukset (joukkuemallista) x odotetut minuutit / 90
    mu_SOT        = mu_laukaukset x maalia kohti -osuus
- osuus = pelaajan laukaukset / joukkueen laukaukset hänen minuuteillaan (aikapainotettu), kutistettuna
  pelipaikan keskiarvoon (pseudo-altistus K_SHARE joukkueen laukausta)
- maalia kohti -osuus kutistetaan pelipaikan keskiarvoon (K_ACC laukausta)
- minuutit: vahvistettu kokoonpano -> aloittajan tyypilliset minuutit; muuten aloitusosuus viime otteluista
- kokoonpanokorjaus: aloittavan XI:n osuudet normalisoidaan osittain, jolloin poissaolevan tähden
  laukaukset jakautuvat kentällä oleville (tärkeä etu, kun kirja reagoi poissaoloihin hitaasti)
- jakauma: NB (koko k pelaajatasolla estimoitu), SOT saadaan NB:n ohennuksena
"""
from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np
import pandas as pd

from . import dist

POS_GROUP = {"G": "G", "GK": "G", "D": "D", "CB": "D", "LB": "D", "RB": "D", "LWB": "D", "RWB": "D", "CD-L": "D",
             "CD-R": "D", "SW": "D", "DM": "M", "CM": "M", "LM": "M", "RM": "M", "AM": "M", "CDM": "M", "CAM": "M",
             "M": "M", "F": "F", "CF": "F", "ST": "F", "LW": "F", "RW": "F", "SS": "F", "FW": "F", "A": "F"}


def pos_group(p) -> str | None:
    if not isinstance(p, str) or not p:
        return None
    p = p.upper().strip()
    if p in ("SUB", "SUBSTITUTE"):
        return None
    if p in POS_GROUP:
        return POS_GROUP[p]
    if p.startswith("G"):
        return "G"
    if "B" in p or p.startswith("D") or "BACK" in p or "DEF" in p:
        return "D"
    if p.startswith("F") or "W" in p or "ST" in p or "FORW" in p:
        return "F"
    return "M"


@dataclass
class PlayerModel:
    half_life: float = 365.0
    k_share: float = 25.0      # pseudo-altistus (joukkueen laukauksina) osuuden kutistukselle
    k_acc: float = 20.0        # pseudo-laukaukset maalia kohti -osuuden kutistukselle
    k_min: float = 4.0         # pseudo-aloitukset minuuttien kutistukselle
    norm_power: float = 0.6    # XI-normalisoinnin voimakkuus (0 = ei, 1 = täysi)
    k_nb_shots: float = 6.0
    k_nb_sot: float = 6.0
    priors_: dict = field(default_factory=dict)
    table_: pd.DataFrame | None = None
    asof_: pd.Timestamp | None = None

    def fit(self, pm: pd.DataFrame, asof) -> "PlayerModel":
        """pm: pelaaja-ottelurivit: date, player_key, team_key, position, starter, minutes, shots, sot, team_shots."""
        asof = pd.Timestamp(asof)
        d = pm[(pm["date"] < asof) & (pm["minutes"] > 0) & pm["shots"].notna() & pm["team_shots"].notna()].copy()
        self.asof_ = asof
        if d.empty:
            self.table_ = pd.DataFrame()
            return self
        d["w"] = 0.5 ** ((asof - d["date"]).dt.days / self.half_life)
        d["pos"] = d["position"].map(pos_group)
        # vaihdosta tulleen pelipaikka: pelaajan yleisin aloituspelipaikka
        common = d.dropna(subset=["pos"]).groupby("player_key")["pos"].agg(lambda s: s.mode().iat[0])
        d["pos"] = d["pos"].fillna(d["player_key"].map(common)).fillna("M")
        d["expo"] = d["team_shots"].clip(lower=0) * d["minutes"] / 90.0
        d["sot"] = d["sot"].fillna(0)
        pri = {}
        for g, x in d.groupby("pos"):
            share = (x["w"] * x["shots"]).sum() / max((x["w"] * x["expo"]).sum(), 1e-9)
            acc = (x["w"] * x["sot"]).sum() / max((x["w"] * x["shots"]).sum(), 1e-9)
            st = x[x["starter"]]
            mins = (st["w"] * st["minutes"]).sum() / max(st["w"].sum(), 1e-9) if len(st) else 80.0
            pri[g] = {"share": float(share), "acc": float(acc), "start_min": float(mins)}
        self.priors_ = pri
        agg = d.assign(ws=d["w"] * d["shots"], wsot=d["w"] * d["sot"], we=d["w"] * d["expo"],
                       wst=d["w"] * d["starter"], wstm=d["w"] * d["starter"] * d["minutes"])
        g = agg.groupby("player_key").agg(
            ws=("ws", "sum"), wsot=("wsot", "sum"), we=("we", "sum"), wst=("wst", "sum"), wstm=("wstm", "sum"),
            n=("w", "size"), last=("date", "max"), team_key=("team_key", "last"), player=("player", "last"),
            pos=("pos", lambda s: s.dropna().mode().iat[0] if len(s.dropna().mode()) else "M"))
        p_share = g["pos"].map(lambda p: pri.get(p, pri.get("M", {})).get("share", 0.08))
        p_acc = g["pos"].map(lambda p: pri.get(p, pri.get("M", {})).get("acc", 0.33))
        p_min = g["pos"].map(lambda p: pri.get(p, pri.get("M", {})).get("start_min", 80.0))
        g["share"] = (g["ws"] + self.k_share * p_share) / (g["we"] + self.k_share)
        g["acc"] = (g["wsot"] + self.k_acc * p_acc) / (g["ws"] + self.k_acc)
        g["start_min"] = (g["wstm"] + self.k_min * p_min) / (g["wst"] + self.k_min)
        self.table_ = g.reset_index()
        return self

    def recent_start_rate(self, pm: pd.DataFrame, n: int = 5) -> pd.Series:
        """Aloitusosuus joukkueen viimeisissä n ottelussa ennen asof-päivää."""
        d = pm[pm["date"] < self.asof_]
        last = d.sort_values("date").groupby("team_key")["match_key"].apply(lambda s: list(dict.fromkeys(s))[-n:])
        rows = []
        for team, mks in last.items():
            x = d[(d["team_key"] == team) & d["match_key"].isin(mks)]
            r = x.groupby("player_key")["starter"].sum() / max(len(mks), 1)
            rows.append(r)
        if not rows:
            return pd.Series(dtype=float)
        r = pd.concat(rows)
        # siirtyneellä pelaajalla voi olla rivi kahdessa joukkueessa: suurempi aloitusosuus (uusi joukkue)
        return r.groupby(level=0).max()

    def predict(self, lineup: pd.DataFrame, team_shots_mu: float) -> pd.DataFrame:
        """lineup: player_key, starter (bool) [, p_start]. Palauttaa mu_shots, mu_sot ja todennäköisyydet."""
        t = self.table_.set_index("player_key") if self.table_ is not None and len(self.table_) else pd.DataFrame()
        L = lineup.copy()
        for c, default in (("share", None), ("acc", None), ("start_min", None)):
            L[c] = L["player_key"].map(t[c]) if len(t) and c in t else np.nan
        L["pos"] = L.get("position", pd.Series(index=L.index, dtype=object)).map(pos_group)
        if len(t):
            known_pos = L["player_key"].map(t["pos"])
            L["pos"] = L["pos"].fillna(known_pos)
        L["pos"] = L["pos"].fillna("M")
        pri = self.priors_
        L["share"] = L["share"].fillna(L["pos"].map(lambda p: pri.get(p, {}).get("share", 0.06)))
        L["acc"] = L["acc"].fillna(L["pos"].map(lambda p: pri.get(p, {}).get("acc", 0.33)))
        L["start_min"] = L["start_min"].fillna(L["pos"].map(lambda p: pri.get(p, {}).get("start_min", 80.0)))
        if "p_start" not in L.columns:
            L["p_start"] = L["starter"].astype(float)
        # vaihtopelaajan odotetut minuutit, jos ei aloita: 0,4 x 22 min
        L["exp_min"] = L["p_start"] * L["start_min"] + (1 - L["p_start"]) * 0.4 * 22.0
        # XI-normalisointi: aloittajien osuuksien summa verrattuna tyypilliseen (~ 0,85 joukkueen laukauksista)
        xi = L[L["p_start"] >= 0.5]
        if len(xi) >= 9:
            s = float((xi["share"] * xi["start_min"] / 90.0).sum())
            target = 0.85
            if s > 0:
                L["share"] = L["share"] * (target / s) ** self.norm_power
        L["mu_shots"] = L["share"] * team_shots_mu * L["exp_min"] / 90.0
        L["mu_sot"] = L["mu_shots"] * L["acc"]
        return L

    def line_probs(self, mu: np.ndarray, line: float, what: str = "sot") -> tuple[np.ndarray, np.ndarray]:
        k = self.k_nb_sot if what == "sot" else self.k_nb_shots
        pmf = dist.nb_pmf_matrix(np.asarray(mu, float), k, kmax=20)
        o, u, _ = dist.line_probs(pmf, line)
        return o, u
