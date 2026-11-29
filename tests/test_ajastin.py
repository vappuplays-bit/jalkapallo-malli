import importlib.util
import json
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("ajastin", ROOT / "scripts" / "ajastin.py")
aj = importlib.util.module_from_spec(spec)
spec.loader.exec_module(aj)


def test_cron_kentat():
    s = aj.cron_to_schedule("48 10-19 * * 6,0")
    assert s["minutes"] == [48] and s["hours"] == list(range(10, 20)) and s["wdays"] == [0, 6]
    assert s["mdays"] == [-1] and s["months"] == [-1] and s["timezone"] == "UTC"
    s = aj.cron_to_schedule("20,48 16-23,0-3 * * *")
    assert s["minutes"] == [20, 48] and s["hours"] == [0, 1, 2, 3] + list(range(16, 24)) and s["wdays"] == [-1]
    assert aj.cron_to_schedule("37 */2 * * *")["hours"] == list(range(0, 24, 2))
    assert aj.cron_to_schedule("5/15 * * * *")["minutes"] == [5, 20, 35, 50]
    assert aj.cron_to_schedule("0 0 * * 1-7")["wdays"] == [-1]
    assert aj.cron_to_schedule("0 0 * * 7")["wdays"] == [0]
    assert aj.cron_to_schedule("0 0-23 * * 1-5")["hours"] == [-1]
    with pytest.raises(ValueError):
        aj.cron_to_schedule("0 0 1 * 1")
    with pytest.raises(ValueError):
        aj.cron_to_schedule("61 0 * * *")


def test_konfiguraation_tyot():
    # config/ajastus.json on nykyään ajosuunnittelijan generoima; vanha cron-job.org-synkronointi testataan
    # kiinteällä esimerkillä
    cfg = {"omistaja": "vappuplays-bit", "aikavyohyke": "UTC", "ajot": [
        {"repo": "jalkapallo-malli", "workflow": "daily.yml", "cron": ["36 7 * * *"]},
        {"repo": "jalkapallo-malli", "workflow": "pregame.yml", "cron": ["48 10-19 * * 6,0", "55 17 * * 1-5"]},
        {"repo": "nhl-malli", "workflow": "closing.yml", "cron": ["51 21 29 11 *"], "suunniteltu": True}]}
    jobs = aj.desired_jobs(cfg, "TOKEN", {"jalkapallo-malli": "main"})
    assert len(jobs) == 4 and all(t.startswith(aj.PREFIX) for t in jobs)
    j = jobs["malli: jalkapallo-malli/pregame.yml #1"]
    assert j["url"].endswith("/repos/vappuplays-bit/jalkapallo-malli/actions/workflows/pregame.yml/dispatches")
    assert j["requestMethod"] == 1 and json.loads(j["extendedData"]["body"]) == {"ref": "main"}
    assert j["extendedData"]["headers"]["Authorization"] == "Bearer TOKEN"
