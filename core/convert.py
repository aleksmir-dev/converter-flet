"""Конвертация видео через ffmpeg.

Логика «без потери качества»:
  1. Если кодеки исходного файла допустимы в целевом контейнере —
     потоки копируются как есть (``-c copy``): качество не меняется вообще,
     конвертация занимает секунды.
  2. Если кодек несовместим (например, webm/vp9 → mp4) — ffmpeg перекодирует
     видео с максимально возможным качеством (CRF 16–18) и копирует аудио,
     если оно совместимо.
  3. Если целевой формат — аудио (mp3/m4a/...), берём только аудиодорожку.

Прогресс читается из stderr ffmpeg (``-progress pipe:1``): строки
``out_time_ms=...`` относительно длительности файла дают процент.
"""

from __future__ import annotations

import re
import shutil
import subprocess
import threading
from dataclasses import dataclass
from pathlib import Path

from . import paths
from .media_probe import ProbeInfo

# --- допустимые кодеки для каждого контейнера ------------------------------ #
# Только то, что реально проигрывается «из коробки» на Windows/браузерах,
# чтобы результат не был «битым» на другом устройстве.
CONTAINER_VIDEO_CODECS: dict[str, set[str]] = {
    "mp4": {"h264", "hevc", "mpeg4", "av1"},
    "mkv": {"h264", "hevc", "vp8", "vp9", "av1", "mpeg4", "mpeg2video", "theora"},
    "webm": {"vp8", "vp9", "av1"},
    "mov": {"h264", "hevc", "mpeg4", "prores"},
    "avi": {"mpeg4", "h264", "xvid", "divx", "mjpeg"},
    "ts": {"h264", "hevc", "mpeg2video"},
    "m4v": {"h264", "hevc"},
    "wmv": {"wmv2", "wmv3", "msmpeg4v3"},
    "flv": {"h264", "flv1"},
}

CONTAINER_AUDIO_CODECS: dict[str, set[str]] = {
    "mp4": {"aac", "mp3", "ac3", "eac3", "alac"},
    "mkv": {"aac", "mp3", "opus", "vorbis", "ac3", "eac3", "flac", "dts", "truehd"},
    "webm": {"opus", "vorbis"},
    "mov": {"aac", "mp3", "ac3", "alac", "pcm_s16le", "pcm_s16be"},
    "avi": {"mp3", "ac3", "aac", "mp2", "pcm_s16le"},
    "ts": {"aac", "mp3", "ac3", "eac3", "mp2"},
    "m4v": {"aac", "mp3", "ac3"},
    "wmv": {"wmav2", "mp3"},
    "flv": {"aac", "mp3"},
}

# Целевые форматы для интерфейса: ключ -> (подпись, расширение)
TARGET_FORMATS: dict[str, tuple[str, str]] = {
    "mp4": ("MP4 (H.264 + AAC) — универсальный", "mp4"),
    "mkv": ("MKV (без перекодирования, если возможно)", "mkv"),
    "webm": ("WebM (VP9 + Opus)", "webm"),
    "mov": ("MOV (QuickTime)", "mov"),
    "avi": ("AVI (старые плееры)", "avi"),
    "ts": ("TS (транспортный поток)", "ts"),
    "mp3": ("MP3 (только звук)", "mp3"),
    "m4a": ("M4A (только звук, AAC)", "m4a"),
    "wav": ("WAV (только звук, без сжатия)", "wav"),
    "flac": ("FLAC (только звук, lossless)", "flac"),
}

AUDIO_TARGETS = {"mp3", "m4a", "wav", "flac"}


@dataclass
class ConvertResult:
    ok: bool
    source: Path
    output: Path | None = None
    error: str = ""
    skipped: bool = False


class ConvertError(RuntimeError):
    pass


# --------------------------------------------------------------------------- #
class Converter:
    """Конвертирует один файл в целевой формат."""

    def __init__(
        self,
        out_dir: Path,
        target: str,
        on_progress=None,      # (fraction: float) 0..1
        on_stage=None,         # (text: str)
        on_log=None,           # (text: str)
    ) -> None:
        self.out_dir = out_dir
        self.target = target.lower().lstrip(".")
        self.on_progress = on_progress or (lambda _p: None)
        self.on_stage = on_stage or (lambda _s: None)
        self.on_log = on_log or (lambda _m: None)
        self._proc: subprocess.Popen | None = None
        self._cancelled = False

    # ------------------------------------------------------------------ #
    def cancel(self) -> None:
        self._cancelled = True
        proc = self._proc
        if proc and proc.poll() is None:
            try:
                proc.terminate()
            except Exception:  # noqa: BLE001
                pass

    # ------------------------------------------------------------------ #
    def _audio_args(self, info: ProbeInfo, target: str) -> list[str]:
        """Аргументы для целевого формата-аудио."""
        if target == "mp3":
            return ["-vn", "-c:a", "libmp3lame", "-q:a", "0"]
        if target == "m4a":
            return ["-vn", "-c:a", "aac", "-b:a", "320k"]
        if target == "wav":
            return ["-vn", "-c:a", "pcm_s16le"]
        if target == "flac":
            return ["-vn", "-c:a", "flac"]
        return []

    def _video_args(self, info: ProbeInfo, target: str) -> tuple[list[str], str]:
        """Аргументы для видео-контейнера. Возвращает (args, описание режима)."""
        vcodecs = CONTAINER_VIDEO_CODECS.get(target, set())
        acodecs = CONTAINER_AUDIO_CODECS.get(target, set())

        copy_video = info.vcodec in vcodecs and target != "webm"
        # WebM требует перекодирования, если видео не vp8/vp9/av1
        if target == "webm":
            copy_video = info.vcodec in vcodecs
        copy_audio = info.acodec in acodecs and target != "webm"
        if target == "webm":
            copy_audio = info.acodec in acodecs

        args: list[str] = []
        if copy_video:
            args += ["-c:v", "copy"]
        else:
            # Максимальное качество без потери деталей (визуально без разницы)
            if target == "webm":
                args += ["-c:v", "libvpx-vp9", "-crf", "30", "-b:v", "0",
                         "-row-mt", "1", "-deadline", "good", "-cpu-used", "2"]
            elif target == "avi":
                args += ["-c:v", "mpeg4", "-q:v", "2"]
            elif target in ("wmv", "flv"):
                args += ["-c:v", "wmv2" if target == "wmv" else "flv",
                         "-q:v", "2"]
            else:
                # h264 в mp4/mkv/mov/ts: crf 18 — «визуально без потерь»
                args += ["-c:v", "libx264", "-crf", "18", "-preset", "medium",
                         "-pix_fmt", "yuv420p"]
                if target in ("mp4", "mov", "m4v"):
                    args += ["-movflags", "+faststart"]

        if not info.has_audio:
            args += ["-an"]
        elif copy_audio:
            if info.acodec == "aac" and target in ("mp4", "mov", "m4v"):
                args += ["-c:a", "copy"]
            else:
                args += ["-c:a", "copy"]
        else:
            if target == "webm":
                args += ["-c:a", "libopus", "-b:a", "192k"]
            elif target in ("mp4", "mov", "m4v", "ts"):
                args += ["-c:a", "aac", "-b:a", "256k"]
            elif target == "avi":
                args += ["-c:a", "mp3", "-q:a", "2"]
            elif target == "wmv":
                args += ["-c:a", "wmav2", "-b:a", "192k"]
            elif target == "flv":
                args += ["-c:a", "aac", "-b:a", "160k"]
            else:
                args += ["-c:a", "aac", "-b:a", "256k"]

        mode = "без перекодирования (копия)" if (copy_video and (copy_audio or not info.has_audio)) else "перекодирование"
        return args, mode

    # ------------------------------------------------------------------ #
    def _output_path(self, src: Path) -> Path:
        ext = TARGET_FORMATS.get(self.target, ("", self.target))[1]
        out = self.out_dir / f"{src.stem}.{ext}"
        if out.resolve() == src.resolve():
            out = self.out_dir / f"{src.stem} (конвертировано).{ext}"
        # не перезаписывать чужой файл: добавляем номер
        n = 2
        while out.exists():
            out = self.out_dir / f"{src.stem} ({n}).{ext}"
            n += 1
        return out

    # ------------------------------------------------------------------ #
    def convert(self, src: Path, info: ProbeInfo) -> ConvertResult:
        """Конвертирует src в self.target."""
        ffmpeg = paths.find_ffmpeg()
        if not ffmpeg:
            return ConvertResult(False, src, error="ffmpeg не найден")
        if not info.ok:
            return ConvertResult(False, src, error=info.error or "неизвестный формат")

        self.out_dir.mkdir(parents=True, exist_ok=True)
        out = self._output_path(src)

        if self.target in AUDIO_TARGETS:
            if not info.has_audio:
                return ConvertResult(False, src, error="в файле нет звука")
            args = self._audio_args(info, self.target)
            mode = f"только звук → {self.target}"
        elif self.target == src.suffix.lower().lstrip("."):
            # тот же контейнер: копия потоков
            args, _ = self._video_args(info, self.target)
            mode = "контейнер уже целевой — копия"
        else:
            args, mode = self._video_args(info, self.target)

        self.on_stage(f"{src.name} → {self.target.upper()} ({mode})")

        cmd = [str(ffmpeg), "-hide_banner", "-loglevel", "error", "-y",
               "-i", str(src), *args, str(out)]

        self._log(f"ffmpeg {' '.join(args)}")

        return self._run(cmd, src, out, info, mode)

    # ------------------------------------------------------------------ #
    def _run(self, cmd: list[str], src: Path, out: Path,
             info: ProbeInfo, mode: str) -> ConvertResult:
        self._cancelled = False
        try:
            proc = subprocess.Popen(
                cmd,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.PIPE,
                text=True, encoding="utf-8", errors="replace",
                bufsize=1,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
        except Exception as exc:  # noqa: BLE001
            return ConvertResult(False, src, error=f"не удалось запустить ffmpeg: {exc}")

        self._proc = proc
        err_lines: list[str] = []
        assert proc.stderr is not None

        # ffmpeg пишет прогресс в stderr как "time=00:01:23.45 ..."
        time_re = re.compile(r"time=(\d+):(\d+):(\d+(?:\.\d+)?)")
        for line in proc.stderr:
            if self._cancelled:
                break
            line = line.rstrip()
            if line.startswith("ERROR") or "Error" in line or "error" in line:
                err_lines.append(line)
            m = time_re.search(line)
            if m and info.duration > 0:
                h, mn, s = int(m.group(1)), int(m.group(2)), float(m.group(3))
                done = h * 3600 + mn * 60 + s
                self.on_progress(max(0.0, min(1.0, done / info.duration)))

        rc = proc.wait()
        self._proc = None

        if self._cancelled:
            try:
                out.unlink(missing_ok=True)
            except OSError:
                pass
            return ConvertResult(False, src, error="Отменено")

        if rc != 0 or not out.exists() or out.stat().st_size == 0:
            tail = err_lines[-1] if err_lines else f"код выхода {rc}"
            return ConvertResult(False, src, error=tail)

        self.on_progress(1.0)
        return ConvertResult(True, src, output=out)

    def _log(self, message: str) -> None:
        self.on_log(message)


def human_size(num: int | float) -> str:
    num = float(num or 0)
    for unit in ("Б", "КБ", "МБ", "ГБ"):
        if num < 1024.0:
            return f"{num:.1f} {unit}"
        num /= 1024.0
    return f"{num:.1f} ТБ"
