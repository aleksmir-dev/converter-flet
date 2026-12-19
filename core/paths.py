"""Поиск ffmpeg/ffprobe и папок приложения.

Работает и при локальном запуске (``flet run``, ``python main.py``),
и в собранном exe (assets по FLET_ASSETS_DIR / рядом с exe).
"""

from __future__ import annotations

import os
import shutil
import sys
from pathlib import Path

APP_NAME = "VideoConverterFlet"

PROJECT_DIR = Path(__file__).resolve().parent.parent

APP_VERSION_FALLBACK = "1.0.0"


def app_version() -> str:
    """Версия программы из pyproject.toml (в собранном виде — зашитая)."""
    try:
        text = (PROJECT_DIR / "pyproject.toml").read_text(encoding="utf-8")
    except OSError:
        return APP_VERSION_FALLBACK
    for line in text.splitlines():
        line = line.strip()
        if line.startswith("version"):
            _, _, value = line.partition("=")
            value = value.strip().strip('"').strip("'")
            if value:
                return value
    return APP_VERSION_FALLBACK


def assets_dir() -> Path:
    """Абсолютный путь к папке assets."""
    env = os.environ.get("FLET_ASSETS_DIR")
    if env and Path(env).is_dir():
        return Path(env)
    return PROJECT_DIR / "assets"


def data_dir() -> Path:
    """Пользовательская папка данных (доступна для записи в собранном exe)."""
    if sys.platform == "win32":
        base = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
    elif sys.platform == "darwin":
        base = str(Path.home() / "Library" / "Application Support")
    else:
        base = os.environ.get("XDG_DATA_HOME") or str(Path.home() / ".local" / "share")
    p = Path(base) / APP_NAME
    p.mkdir(parents=True, exist_ok=True)
    return p


def _find_tool(name: str) -> Path | None:
    """Ищет exe: сначала в assets, затем рядом с exe, затем в PATH."""
    exe = f"{name}.exe" if sys.platform == "win32" else name
    dirs: list[Path] = [
        assets_dir(),
        assets_dir() / "ffmpeg",
        PROJECT_DIR,
    ]
    if getattr(sys, "frozen", False):
        dirs += [Path(sys.executable).parent, Path(sys.executable).parent / "ffmpeg"]
    for d in dirs:
        for cand in (d / exe, d / name):
            if cand.is_file():
                return cand
    found = shutil.which(name)
    return Path(found) if found else None


def find_ffmpeg() -> Path | None:
    return _find_tool("ffmpeg")


def find_ffprobe() -> Path | None:
    return _find_tool("ffprobe")


def default_output_dir() -> Path:
    """Папка для результатов по умолчанию: рядом с папкой загрузок."""
    home = Path.home()
    for cand in (home / "Downloads", home / "Загрузки"):
        if cand.is_dir():
            return cand
    d = data_dir() / "output"
    d.mkdir(parents=True, exist_ok=True)
    return d
