"""Runtime path resolution.

All mutable state lives under the data directory:
  data/settings.json          app configuration (contains the API key; keep private)
  data/campaigns/<slug>/      one directory per campaign (Markdown memories + images + campaign.db)

Tests override the data directory with the GM_DATA_DIR environment variable.
"""
from __future__ import annotations

import os
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent


def data_dir() -> Path:
    env = os.environ.get("GM_DATA_DIR")
    if env:
        return Path(env).resolve()
    return PROJECT_ROOT / "data"


def campaigns_dir() -> Path:
    return data_dir() / "campaigns"


def settings_path() -> Path:
    return data_dir() / "settings.json"


def ensure_data_dir() -> Path:
    d = data_dir()
    d.mkdir(parents=True, exist_ok=True)
    campaigns_dir().mkdir(parents=True, exist_ok=True)
    return d