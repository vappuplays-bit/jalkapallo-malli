"""HTTP-apurit: uudelleenyritykset, aikakatkaisut ja kohtelias tahti."""
from __future__ import annotations

import io
import json
import threading
import time
import zipfile
from typing import Any

import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

from .config import USER_AGENT

_local = threading.local()
_last_call: dict[str, float] = {}
_lock = threading.Lock()

# Minimiväli samaan hostiin (sekunteina): kohtelias tahti, jottei kukaan lähde joudu kuormitetuksi.
MIN_INTERVAL = {
    "www.football-data.co.uk": 1.0,
    "understat.com": 1.5,
    "site.api.espn.com": 0.4,
    "site.web.api.espn.com": 0.4,
    "eu-offering-api.kambicdn.com": 0.25,
    "api.clubelo.com": 1.0,
    "api.oddspapi.io": 1.0,
}


def session() -> requests.Session:
    s = getattr(_local, "session", None)
    if s is None:
        s = requests.Session()
        retry = Retry(
            total=6,
            backoff_factor=1.5,
            status_forcelist=(429, 500, 502, 503, 504),
            allowed_methods=("GET", "HEAD"),
            respect_retry_after_header=True,
        )
        adapter = HTTPAdapter(max_retries=retry, pool_connections=8, pool_maxsize=8)
        s.mount("https://", adapter)
        s.mount("http://", adapter)
        s.headers.update({"User-Agent": USER_AGENT, "Accept-Encoding": "gzip, deflate"})
        _local.session = s
    return s


def _throttle(url: str) -> None:
    host = url.split("/")[2]
    gap = MIN_INTERVAL.get(host, 0.2)
    with _lock:
        now = time.monotonic()
        wait = _last_call.get(host, 0.0) + gap - now
        _last_call[host] = max(now, _last_call.get(host, 0.0) + gap)
    if wait > 0:
        time.sleep(wait)


def get(url: str, params: dict | None = None, timeout: float = 30.0, headers: dict | None = None) -> requests.Response:
    _throttle(url)
    r = session().get(url, params=params, timeout=timeout, headers=headers)
    return r


def get_json(url: str, params: dict | None = None, timeout: float = 30.0, headers: dict | None = None) -> Any:
    r = get(url, params=params, timeout=timeout, headers=headers)
    r.raise_for_status()
    return r.json()


def get_bytes(url: str, timeout: float = 300.0) -> bytes:
    r = get(url, timeout=timeout)
    r.raise_for_status()
    return r.content


def zip_members(content: bytes) -> list[str]:
    with zipfile.ZipFile(io.BytesIO(content)) as z:
        return z.namelist()


def dump_json(obj: Any, path) -> None:
    with open(path, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, indent=1)
