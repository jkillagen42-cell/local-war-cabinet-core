"""Filesystem locations. User data stays outside the code folder."""
from __future__ import annotations

import os
from pathlib import Path

APP_ID = "LocalWarCabinet"
CODE_DIR = Path(__file__).resolve().parents[1]
DATA_DIR = CODE_DIR / "lwc" / "data"


def user_dir() -> Path:
    override = os.environ.get("LWC_DATA_DIR")   # used by tests and demo screenshots
    if override:
        path = Path(override)
    else:
        base = os.environ.get("LOCALAPPDATA") or os.environ.get("APPDATA") or str(Path.home())
        path = Path(base) / APP_ID
    path.mkdir(parents=True, exist_ok=True)
    return path


def db_path() -> Path:
    return user_dir() / "cabinet.db"


def config_path() -> Path:
    return user_dir() / "settings.json"


def captures_dir() -> Path:
    path = user_dir() / "captures"
    path.mkdir(parents=True, exist_ok=True)
    return path


def log_path() -> Path:
    return user_dir() / "cabinet.log"


# ----------------------------------------------- Training Academy (separate DBs)

def academy_dir() -> Path:
    path = user_dir() / "academy"
    path.mkdir(parents=True, exist_ok=True)
    return path


def academy_db_path() -> Path:
    """Registry, designations, lessons and controlled knowledge transfer."""
    return academy_dir() / "academy.db"


def training_campaigns_dir() -> Path:
    path = academy_dir() / "campaigns"
    path.mkdir(parents=True, exist_ok=True)
    return path


def training_db_path(training_campaign_id: int) -> Path:
    """Each training campaign owns one independent SQLite file."""
    return training_campaigns_dir() / f"training_{int(training_campaign_id)}.db"


def evidence_db_path() -> Path:
    return academy_dir() / "evidence.db"


def evidence_library_dir() -> Path:
    path = academy_dir() / "evidence_library"
    path.mkdir(parents=True, exist_ok=True)
    return path
