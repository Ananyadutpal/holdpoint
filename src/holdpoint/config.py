"""Configuration: config/holdpoint.toml plus environment overrides."""
from __future__ import annotations

import os
import tomllib
from functools import lru_cache
from pathlib import Path
from typing import Any

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parents[2]


def _load_env() -> None:
    # .env in the working directory first, then the repo root. Never printed.
    load_dotenv(Path.cwd() / ".env", override=False)
    load_dotenv(ROOT / ".env", override=False)


_load_env()


@lru_cache(maxsize=1)
def settings() -> dict[str, Any]:
    path = Path(os.environ.get("HOLDPOINT_CONFIG", ROOT / "config" / "holdpoint.toml"))
    with open(path, "rb") as fh:
        cfg = tomllib.load(fh)
    if os.environ.get("HOLDPOINT_HOLD_THRESHOLD"):
        cfg["trust"]["hold_threshold"] = float(os.environ["HOLDPOINT_HOLD_THRESHOLD"])
    if os.environ.get("HOLDPOINT_MAX_CALLS"):
        cfg["run"]["max_calls"] = int(os.environ["HOLDPOINT_MAX_CALLS"])
    return cfg


def trust(key: str) -> Any:
    return settings()["trust"][key]


def runs_dir() -> Path:
    p = Path(os.environ.get("HOLDPOINT_RUNS_DIR", ROOT / "runs"))
    p.mkdir(parents=True, exist_ok=True)
    return p


def cache_dir() -> Path:
    p = Path(os.environ.get("HOLDPOINT_CACHE_DIR", ROOT / ".holdpoint_cache"))
    return p


def cache_enabled() -> bool:
    return os.environ.get("HOLDPOINT_CACHE", "1").strip() not in ("0", "false", "no", "")
