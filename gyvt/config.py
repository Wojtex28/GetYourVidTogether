"""Ładowanie konfiguracji: config.toml (domyślne, w repo) + config.local.toml (Twoje, poza repo)."""

from __future__ import annotations

import copy
import tomllib
from pathlib import Path
from typing import Any

ROOT_DIR = Path(__file__).resolve().parent.parent
DEFAULT_CONFIG = ROOT_DIR / "config.toml"
LOCAL_CONFIG = ROOT_DIR / "config.local.toml"
DATA_DIR = ROOT_DIR / "data"


def _deep_merge(base: dict, override: dict) -> dict:
    out = copy.deepcopy(base)
    for key, value in override.items():
        if isinstance(value, dict) and isinstance(out.get(key), dict):
            out[key] = _deep_merge(out[key], value)
        else:
            out[key] = value
    return out


def _read(path: Path) -> dict:
    if not path.exists():
        return {}
    with path.open("rb") as fh:
        return tomllib.load(fh)


def load_config() -> dict[str, Any]:
    cfg = _deep_merge(_read(DEFAULT_CONFIG), _read(LOCAL_CONFIG))
    cfg["_paths"] = {
        "default": str(DEFAULT_CONFIG),
        "local": str(LOCAL_CONFIG),
        "local_exists": LOCAL_CONFIG.exists(),
        "data": str(DATA_DIR),
    }
    return cfg
