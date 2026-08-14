from __future__ import annotations

import os
import platform
from pathlib import Path


def default_data_dir() -> Path:
    if platform.system() == "Windows":
        return Path(os.environ.get("LOCALAPPDATA", str(Path.home()))) / "ao3-qq-bot"
    return Path.home() / ".local" / "share" / "ao3-qq-bot"


def resolve_dir(value: str | None, default: Path) -> Path:
    return Path(value).expanduser().resolve() if value else default
