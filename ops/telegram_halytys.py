"""Työnkulun viimeinen askel (if: failure()): Telegram-hälytys, jos ajo kaatui ennen kuin malli ehti käsitellä
virheen itse (esim. riippuvuuksien asennus, datan haku tai julkaisu data-haaraan).

Vain standardikirjasto, joten toimii, vaikka pip install olisi epäonnistunut. Ei koskaan kaada työnkulkua.
"""
import importlib.util
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def main() -> int:
    try:
        spec = importlib.util.spec_from_file_location("telegram_ilmoitus", ROOT / "fbmodel" / "telegram.py")
        T = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(T)
        repo, rid = os.environ.get("GITHUB_REPOSITORY"), os.environ.get("GITHUB_RUN_ID")
        url = f"{os.environ.get('GITHUB_SERVER_URL', 'https://github.com')}/{repo}/actions/runs/{rid}" if repo and rid else None
        data_dir = Path(os.environ.get("FB_DATA_DIR") or ROOT / "data")
        ok = T.tyonkulun_halytys(data_dir, "Jalkapallo", os.environ.get("GITHUB_WORKFLOW", "?"), rid, url)
        print("Telegram-hälytys lähetetty" if ok else "Telegram-hälytys ohitettu (ei tokenia tai malli käsitteli virheen)")
    except Exception as e:  # noqa: BLE001
        print(f"Telegram-hälytys epäonnistui: {type(e).__name__}: {e}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
