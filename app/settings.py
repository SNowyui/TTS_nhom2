"""Persistent settings shared by the launcher and the HTTP API."""
from __future__ import annotations

import logging
import os
import tempfile
import threading
from pathlib import Path
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, StringConstraints, ValidationError

log = logging.getLogger("vieneu.app")
DEFAULT_VOICE = "Thục Đoan"
DEFAULT_PRECISION = "fp32"
CPU_PRECISIONS = (DEFAULT_PRECISION, "int8")
_settings_lock = threading.Lock()


class Settings(BaseModel):
    model_config = ConfigDict(extra="forbid")

    default_voice: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)] = DEFAULT_VOICE
    precision: Literal["fp32", "int8"] = DEFAULT_PRECISION


def environment_precision() -> str | None:
    value = os.environ.get("VIENEU_PRECISION", "").strip().lower()
    return value if value in CPU_PRECISIONS else None


def read_settings(data_dir: Path) -> Settings:
    path = data_dir / "settings.json"
    try:
        with _settings_lock:
            content = path.read_bytes()
        return Settings.model_validate_json(content)
    except FileNotFoundError:
        pass
    except (OSError, ValidationError):
        log.warning("Could not read %s. Using default settings.", path)
    return Settings()


def write_settings(data_dir: Path, settings: Settings) -> None:
    data_dir.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=data_dir, prefix="settings-") as folder:
        staged = Path(folder) / "settings.json"
        staged.write_text(settings.model_dump_json(indent=2), encoding="utf-8")
        with _settings_lock:
            staged.replace(data_dir / "settings.json")
