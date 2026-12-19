"""Определение свойств медиафайла через ffprobe.

Что нужно конвертеру:
  * контейнер (расширение) — показывать в карточке очереди;
  * кодеки видео/аудио — сообщать, что «копировать без потери качества»;
  * длительность — для расчёта процента готовности;
  * размер файла.

Читаем только строки, нужные приложению: ``ffprobe -print_format json``.
"""

from __future__ import annotations

import json
import subprocess
from dataclasses import dataclass, field
from pathlib import Path

from . import paths

VIDEO_EXT = {
    ".mp4", ".mkv", ".webm", ".avi", ".mov", ".flv", ".ts", ".m4v",
    ".wmv", ".mpg", ".mpeg", ".m2ts", ".3gp", ".ogv",
}
AUDIO_EXT = {".mp3", ".m4a", ".aac", ".ogg", ".opus", ".wav", ".flac", ".wma"}


@dataclass
class ProbeInfo:
    """То, что мы знаем о входящем файле."""

    path: Path
    size: int = 0
    duration: float = 0.0
    container: str = ""
    vcodec: str = ""
    acodec: str = ""
    width: int = 0
    height: int = 0
    fps: float = 0.0
    bit_rate: int = 0
    has_video: bool = False
    has_audio: bool = False
    error: str = ""

    @property
    def ok(self) -> bool:
        return not self.error

    @property
    def resolution(self) -> str:
        if self.width and self.height:
            return f"{self.width}x{self.height}"
        return ""

    @property
    def summary(self) -> str:
        """Короткое описание: «MKV · h264 → aac · 1920x1080 · 1.2 ГБ»."""
        parts = [self.container.upper() or self.path.suffix.upper().lstrip(".")]
        codecs = []
        if self.vcodec:
            codecs.append(self.vcodec)
        if self.acodec:
            codecs.append(self.acodec)
        if codecs:
            parts.append(" + ".join(codecs))
        if self.resolution:
            parts.append(self.resolution)
        if self.size:
            parts.append(_human_size(self.size))
        return " · ".join(parts)


def _human_size(num: float) -> str:
    for unit in ("Б", "КБ", "МБ", "ГБ"):
        if num < 1024.0:
            return f"{num:.1f} {unit}"
        num /= 1024.0
    return f"{num:.1f} ТБ"


def probe(path: Path) -> ProbeInfo:
    """Запускает ffprobe и возвращает информацию о файле.

    Не бросает исключений: при ошибке заполняет ``error``.
    """
    p = Path(path)
    info = ProbeInfo(path=p, size=p.stat().st_size if p.is_file() else 0)
    if not p.is_file():
        info.error = "файл не найден"
        return info

    ffprobe = paths.find_ffprobe()
    if not ffprobe:
        info.error = "ffprobe не найден"
        return info

    try:
        res = subprocess.run(
            [
                str(ffprobe), "-v", "error",
                "-print_format", "json",
                "-show_format", "-show_streams",
                str(p),
            ],
            capture_output=True, text=True,
            encoding="utf-8", errors="replace",
            timeout=60,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except Exception as exc:  # noqa: BLE001
        info.error = f"ffprobe: {exc}"
        return info

    if res.returncode != 0:
        err = (res.stderr or "").strip().splitlines()
        info.error = err[-1] if err else "ffprobe не смог прочитать файл"
        return info

    try:
        data = json.loads(res.stdout or "{}")
    except json.JSONDecodeError:
        info.error = "некорректный ответ ffprobe"
        return info

    fmt = data.get("format") or {}
    # ffprobe для mp4 отдаёт "mov,mp4,m4a,3gp,3g2,mj2" — берём самый
    # узнаваемый: лучше по расширению, иначе первое имя.
    names = [n.strip() for n in str(fmt.get("format_name") or "").split(",") if n.strip()]
    ext = p.suffix.lstrip(".").lower()
    if ext in names:
        info.container = ext
    elif "mp4" in names:
        info.container = "mp4"
    else:
        info.container = names[0] if names else ext
    try:
        info.duration = float(fmt.get("duration") or 0.0)
    except (TypeError, ValueError):
        info.duration = 0.0
    try:
        info.bit_rate = int(fmt.get("bit_rate") or 0)
    except (TypeError, ValueError):
        info.bit_rate = 0

    for stream in data.get("streams") or []:
        codec_type = stream.get("codec_type")
        if codec_type == "video" and not info.has_video:
            info.has_video = True
            info.vcodec = str(stream.get("codec_name") or "")
            info.width = int(stream.get("width") or 0)
            info.height = int(stream.get("height") or 0)
            fps_txt = str(stream.get("avg_frame_rate") or stream.get("r_frame_rate") or "0/0")
            try:
                num, _, den = fps_txt.partition("/")
                fps = float(num) / float(den) if den and float(den) else float(num)
                info.fps = round(fps, 2) if fps > 0 else 0.0
            except (TypeError, ValueError, ZeroDivisionError):
                info.fps = 0.0
        elif codec_type == "audio" and not info.has_audio:
            info.has_audio = True
            info.acodec = str(stream.get("codec_name") or "")

    if not info.has_video and not info.has_audio:
        info.error = "в файле нет видео и аудио"
    return info


def collect_media_files(paths_in: list[Path]) -> list[Path]:
    """Разворачивает папки в списки видео/аудио файлов (рекурсивно)."""
    out: list[Path] = []
    for item in paths_in:
        p = Path(item)
        if p.is_file():
            out.append(p)
        elif p.is_dir():
            for cand in sorted(p.rglob("*")):
                if cand.is_file() and cand.suffix.lower() in (VIDEO_EXT | AUDIO_EXT):
                    out.append(cand)
    # убрать дубли, сохранить порядок
    seen: set[str] = set()
    unique: list[Path] = []
    for p in out:
        key = str(p).lower()
        if key in seen:
            continue
        seen.add(key)
        unique.append(p)
    return unique
