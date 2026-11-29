"""Synkronoi kaikkien mallien ajastukset cron-job.orgiin.

GitHub ei käynnistä ajastettuja (schedule) ajoja luotettavasti yksityisissä Free-repoissa. Siksi cron-job.org kutsuu
GitHubin workflow_dispatch-rajapintaa config/ajastus.json-tiedoston aikoina.

Salaisuudet (jalkapallo-malli → Settings → Secrets and variables → Actions):
  CRONJOB_API_KEY  cron-job.org → Settings → API key
  DISPATCH_TOKEN   GitHubin hienojakoinen token: vain mallirepot, Actions: Read and write

Skripti hallitsee vain töitä, joiden otsikko alkaa "malli: ". Muihin cron-job.org-töihin se ei koske.

Käyttö:
  python scripts/ajastin.py            synkronoi (luo, päivittää, poistaa)
  python scripts/ajastin.py --dry-run  näyttää halutut työt ilman API-kutsuja
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CONFIG = ROOT / "config" / "ajastus.json"
CJO = "https://api.cron-job.org"
GH = "https://api.github.com"
PREFIX = "malli: "
CREATE_PAUSE = 13  # cron-job.org: työn luonti enintään 5/min


def expand(field: str, lo: int, hi: int) -> list[int]:
    """Cron-kenttä → lista arvoja. Koko väli → [-1] (cron-job.orgin "joka")."""
    if field == "*":
        return [-1]
    vals: set[int] = set()
    for part in field.split(","):
        step = 1
        if "/" in part:
            part, s = part.split("/")
            step = int(s)
            if step < 1:
                raise ValueError(f"virheellinen askel: {field}")
        if part == "*":
            a, b = lo, hi
        elif "-" in part:
            a, b = (int(x) for x in part.split("-"))
        else:
            a = int(part)
            b = hi if step > 1 else a
        if not (lo <= a <= hi and lo <= b <= hi and a <= b):
            raise ValueError(f"arvo välin {lo}–{hi} ulkopuolella: {field}")
        vals.update(range(a, b + 1, step))
    out = sorted(vals)
    return [-1] if out == list(range(lo, hi + 1)) else out


def cron_to_schedule(expr: str, tz: str = "UTC") -> dict:
    f = expr.split()
    if len(f) != 5:
        raise ValueError(f"cron-lausekkeessa pitää olla 5 kenttää: {expr!r}")
    if f[2] != "*" and f[4] != "*":
        raise ValueError(f"sekä kuukaudenpäivä että viikonpäivä rajattu (cron-semantiikka eroaa): {expr!r}")
    return {"timezone": tz, "expiresAt": 0,
            "minutes": expand(f[0], 0, 59), "hours": expand(f[1], 0, 23), "mdays": expand(f[2], 1, 31),
            "months": expand(f[3], 1, 12), "wdays": expand_dow(f[4])}


def expand_dow(field: str) -> list[int]:
    """Viikonpäivät 0–7 (0 ja 7 = sunnuntai) → cron-job.orgin 0–6."""
    if field == "*":
        return [-1]
    v = expand(field, 0, 7)
    out = sorted({0 if d == 7 else d for d in v}) if v != [-1] else list(range(7))
    return [-1] if out == list(range(7)) else out


def desired_jobs(cfg: dict, token: str, branches: dict[str, str] | None = None) -> dict[str, dict]:
    owner, tz = cfg["omistaja"], cfg.get("aikavyohyke", "UTC")
    jobs = {}
    for e in cfg["ajot"]:
        repo, wf = e["repo"], e["workflow"]
        ref = (branches or {}).get(repo, e.get("ref", "main"))
        for i, expr in enumerate(e["cron"], 1):
            title = f"{PREFIX}{repo}/{wf} #{i}"
            jobs[title] = {
                "title": title,
                "url": f"{GH}/repos/{owner}/{repo}/actions/workflows/{wf}/dispatches",
                "enabled": True,
                "saveResponses": False,
                "requestMethod": 1,  # POST
                "requestTimeout": 30,
                "redirectSuccess": False,
                "schedule": cron_to_schedule(expr, tz),
                "extendedData": {
                    "headers": {"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json",
                                "X-GitHub-Api-Version": "2022-11-28", "Content-Type": "application/json",
                                "User-Agent": "cron-job.org-malliajastin"},
                    "body": json.dumps({"ref": ref}),
                },
                # Sähköposti, jos käynnistys epäonnistuu kahdesti peräkkäin (esim. token vanhentunut) tai työ poistuu käytöstä.
                "notification": {"onFailure": True, "onFailureCount": 2, "onSuccess": True, "onDisable": True,
                                 "onSslCertExpiry": False, "onSslCertExpirySeconds": 604800, "mode": 1,
                                 "selectedChannels": []},
                "_cron": expr,
            }
    return jobs


def _req(session, method: str, url: str, **kw):
    for attempt in range(3):
        r = session.request(method, url, timeout=30, **kw)
        if r.status_code == 429 and attempt < 2:
            time.sleep(15 * (attempt + 1))
            continue
        return r
    return r


def check_github(cfg: dict, token: str) -> dict[str, str]:
    """Tarkistaa, että token näkee jokaisen työnkulun. Palauttaa repojen oletushaarat."""
    import requests
    s = requests.Session()
    s.headers.update({"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json",
                      "X-GitHub-Api-Version": "2022-11-28"})
    owner, branches, bad = cfg["omistaja"], {}, []
    for e in cfg["ajot"]:
        repo, wf = e["repo"], e["workflow"]
        if repo not in branches:
            r = _req(s, "GET", f"{GH}/repos/{owner}/{repo}")
            if r.status_code != 200:
                bad.append(f"{repo}: token ei näe repoa (HTTP {r.status_code}) – valitse se tokenin Repository access -kohdassa")
                branches[repo] = "main"
                continue
            branches[repo] = r.json().get("default_branch", "main")
        r = _req(s, "GET", f"{GH}/repos/{owner}/{repo}/actions/workflows/{wf}")
        if r.status_code != 200:
            bad.append(f"{repo}/{wf}: työnkulkua ei näy (HTTP {r.status_code}) – tarvitaan Actions-oikeus")
        elif r.json().get("state") != "active":
            bad.append(f"{repo}/{wf}: työnkulku ei ole aktiivinen ({r.json().get('state')})")
    if bad:
        raise SystemExit("GitHub-tarkistus epäonnistui:\n  " + "\n  ".join(bad))
    return branches


def sync(cfg: dict, key: str, token: str) -> list[dict]:
    import requests
    branches = check_github(cfg, token)
    want = desired_jobs(cfg, token, branches)
    s = requests.Session()
    s.headers.update({"Authorization": f"Bearer {key}", "Content-Type": "application/json"})
    r = _req(s, "GET", f"{CJO}/jobs")
    if r.status_code != 200:
        raise SystemExit(f"cron-job.org: töiden haku epäonnistui (HTTP {r.status_code}). Tarkista CRONJOB_API_KEY.")
    have = {j["title"]: j for j in r.json().get("jobs", []) if str(j.get("title", "")).startswith(PREFIX)}
    log = []
    for title, job in want.items():
        body = {"job": {k: v for k, v in job.items() if not k.startswith("_")}}
        if title in have:
            jid = have[title]["jobId"]
            r = _req(s, "PATCH", f"{CJO}/jobs/{jid}", data=json.dumps(body))
            action = "päivitetty"
        else:
            r = _req(s, "PUT", f"{CJO}/jobs", data=json.dumps(body))
            jid = r.json().get("jobId") if r.ok else None
            action = "luotu"
            time.sleep(CREATE_PAUSE)
        if not r.ok:
            raise SystemExit(f"cron-job.org: {title} epäonnistui (HTTP {r.status_code}): {r.text[:200]}")
        log.append({"työ": title, "toiminto": action, "id": jid, "cron (UTC)": job["_cron"]})
    for title, j in have.items():
        if title not in want:
            r = _req(s, "DELETE", f"{CJO}/jobs/{j['jobId']}")
            log.append({"työ": title, "toiminto": "poistettu" if r.ok else f"poisto epäonnistui {r.status_code}",
                        "id": j["jobId"], "cron (UTC)": "-"})
    # Seuraavat käynnistykset
    r = _req(s, "GET", f"{CJO}/jobs")
    nxt = {j["title"]: j.get("nextExecution") for j in r.json().get("jobs", [])} if r.ok else {}
    for row in log:
        t = nxt.get(row["työ"])
        row["seuraava (UTC)"] = time.strftime("%d.%m. %H.%M", time.gmtime(t)) if t else "-"
    return log


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args()
    cfg = json.loads(CONFIG.read_text(encoding="utf-8"))
    if a.dry_run:
        for title, job in desired_jobs(cfg, "<token>").items():
            sch = job["schedule"]
            print(f"{title:42s} {job['_cron']:24s} min={sch['minutes']} h={sch['hours']} vk={sch['wdays']}")
        return
    key, token = os.environ.get("CRONJOB_API_KEY", "").strip(), os.environ.get("DISPATCH_TOKEN", "").strip()
    if not key or not token:
        puuttuu = [n for n, v in (("CRONJOB_API_KEY", key), ("DISPATCH_TOKEN", token)) if not v]
        print(f"Salaisuudet puuttuvat: {', '.join(puuttuu)}. Ajastuksia ei synkronoitu.")
        return
    log = sync(cfg, key, token)
    print(f"{'työ':42s} {'toiminto':12s} {'cron (UTC)':24s} seuraava (UTC)")
    for row in log:
        print(f"{row['työ']:42s} {row['toiminto']:12s} {row['cron (UTC)']:24s} {row['seuraava (UTC)']}")
    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary:
        with open(summary, "a", encoding="utf-8") as fh:
            fh.write("| työ | toiminto | cron (UTC) | seuraava (UTC) |\n|---|---|---|---|\n")
            for row in log:
                fh.write(f"| {row['työ']} | {row['toiminto']} | `{row['cron (UTC)']}` | {row['seuraava (UTC)']} |\n")


if __name__ == "__main__":
    sys.exit(main())
