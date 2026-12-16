"""Persistent configuration and runtime secrets for PhoneDrop."""

from __future__ import annotations

import json
import os
import secrets
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Optional

APP_ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = APP_ROOT / "data"
THUMBS_DIR = DATA_DIR / "thumbs"
STAGING_DIR = DATA_DIR / "staging"
CONFIG_PATH = DATA_DIR / "config.json"
HISTORY_PATH = DATA_DIR / "history.json"


def default_save_dir() -> str:
    """Return the user's Pictures/PhoneDrop directory path."""
    user_profile = os.environ.get("USERPROFILE") or str(Path.home())
    pictures = Path(user_profile) / "Pictures"
    if not pictures.exists():
        pictures = Path.home()
    return str(pictures / "PhoneDrop")


@dataclass
class AppConfig:
    """Application settings persisted locally on the PC."""

    port: int = 8765
    token: str = field(default_factory=lambda: secrets.token_urlsafe(12))
    save_dir: str = field(default_factory=default_save_dir)
    preferred_nic: Optional[str] = None
    auto_copy_text: bool = True
    max_history: int = 300

    def ensure_dirs(self) -> None:
        """Create required data and destination directories."""
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        THUMBS_DIR.mkdir(parents=True, exist_ok=True)
        STAGING_DIR.mkdir(parents=True, exist_ok=True)
        Path(self.save_dir).mkdir(parents=True, exist_ok=True)


def load_config(path: Path = CONFIG_PATH) -> AppConfig:
    """Load configuration from JSON or initialize defaults."""
    if path.exists():
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
            cfg = AppConfig(
                port=int(raw.get("port", 8765)),
                token=str(raw.get("token") or secrets.token_urlsafe(12)),
                save_dir=str(raw.get("save_dir") or default_save_dir()),
                preferred_nic=raw.get("preferred_nic"),
                auto_copy_text=bool(raw.get("auto_copy_text", True)),
                max_history=int(raw.get("max_history", 300)),
            )
            cfg.ensure_dirs()
            return cfg
        except (OSError, ValueError, TypeError):
            pass

    cfg = AppConfig()
    cfg.ensure_dirs()
    save_config(cfg, path)
    return cfg


def save_config(cfg: AppConfig, path: Path = CONFIG_PATH) -> None:
    """Persist configuration atomically to disk."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(asdict(cfg), ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(path)
