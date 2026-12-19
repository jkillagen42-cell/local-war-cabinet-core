"""Settings storage (JSON, local only)."""
from __future__ import annotations

import json
from dataclasses import dataclass, asdict, field
from pathlib import Path

from .paths import config_path

GAMES = ("call_of_war", "supremacy_1914")


@dataclass
class Settings:
    game: str = "call_of_war"
    doctrine: str = "Allies"
    ocr_enabled: bool = True
    vision_enabled: bool = True
    text_model: str = "qwen3.5:4b"
    vision_model: str = "qwen3-vl:4b-instruct"
    vision_num_ctx: int = 4096        # small context keeps the model inside 8 GB of VRAM
    vision_image_width: int = 1536    # map labels are small; 1024 was too coarse for the map
    ollama_url: str = "http://127.0.0.1:11434"
    tesseract_cmd: str = "tesseract"
    monitor_interval_s: int = 60
    change_threshold: int = 8          # mean abs pixel difference that counts as a change
    analyse_only_changes: bool = True  # monitor: read only the changed region when it is small
    reuse_cached_seconds: int = 90     # a manual Analyze inside this window reuses the last result
    always_on_top: bool = True
    overlay_geometry: str = "360x430+40+80"
    overlay_expanded: bool = False
    overlay_compact: bool = False
    overlay_alpha: float = 1.0
    backup_keep: int = 12
    recording_keep_days: int = 7      # cleanup preview: remove disposable recordings older than this
    recording_keep_mb: int = 500      # cleanup preview: keep total recordings under this size
    live_capture_interval_s: float = 1.0   # live recon: seconds between cheap capture checks
    live_settle_seconds: float = 1.2       # live recon: quiet time before a changed screen is read
    live_min_confidence: float = 0.65      # live recon: readings below this go to review, not the DB
    live_auto_pause_minimized: bool = True # live recon: skip capture and OCR when the game is minimised
    live_max_review_items: int = 50        # live recon: bounded in-memory review list
    workspace_browser: str = "chrome"       # workspace browser: chrome, edge or steam
    workspace_sidebar_width: int = 460     # Game workspace: sidebar width in pixels
    workspace_auto_start_live: bool = True # start LiveRecon when the workspace attaches
    keep_model_loaded: bool = True  # reload takes ~70s on this PC, so keep it until the user releases it
    active_campaign_id: int | None = None
    campaign_name: str = "New Campaign"
    show_raw_json: bool = False
    extra: dict = field(default_factory=dict)

    @classmethod
    def load(cls, path: Path | None = None) -> "Settings":
        path = path or config_path()
        if path.exists():
            try:
                raw = json.loads(path.read_text(encoding="utf-8"))
            except (json.JSONDecodeError, OSError):
                raw = {}
            known = {f for f in cls.__dataclass_fields__}
            return cls(**{k: v for k, v in raw.items() if k in known})
        return cls()

    def save(self, path: Path | None = None) -> None:
        path = path or config_path()
        path.write_text(json.dumps(asdict(self), indent=2), encoding="utf-8")
