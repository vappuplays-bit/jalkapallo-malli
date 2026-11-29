"""Parquet-tallennus data-hakemistoon."""
from __future__ import annotations

from pathlib import Path

import pandas as pd

from .config import DATA_DIR


def path(name: str) -> Path:
    p = DATA_DIR / f"{name}.parquet"
    p.parent.mkdir(parents=True, exist_ok=True)
    return p


def read(name: str) -> pd.DataFrame | None:
    p = DATA_DIR / f"{name}.parquet"
    if not p.exists():
        return None
    return pd.read_parquet(p)


def write(df: pd.DataFrame, name: str) -> Path:
    p = path(name)
    df.to_parquet(p, index=False)
    return p


def exists(name: str) -> bool:
    return (DATA_DIR / f"{name}.parquet").exists()
