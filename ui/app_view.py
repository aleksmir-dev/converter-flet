"""Главное окно Video Converter (Flet).

Структура окна:
  ┌ Верхняя панель ───────────────────────────────────────────────────┐
  │ иконка · Video Converter · v1.0.0                                 │
  ├ ЗАГРУЗКА ─────────────────────────────────────────────────────────┤
  │ [папка результатов] [Выбрать] [Проводник]  Куда: [формат ▾]        │
  ├ ФАЙЛЫ ────────────────────────────────────────────────────────────┤
  │ [кнопка «Выбрать файлы» · подсказка «можно несколько»]            │
  ├ ОЧЕРЕДЬ ──────────────────────────────────────────────────────────┤
  │ карточка: имя файла, строка «MKV · h264+aac · 1.2 ГБ», прогресс   │
  ├ ЖУРНАЛ ───────────────────────────────────────────────────────────┤
  │ текст + [▶ Старт] [■ Стоп] [Копировать журнал]                     │
  └───────────────────────────────────────────────────────────────────┘
"""

from __future__ import annotations

import threading
import time
from pathlib import Path

import flet as ft

from core import convert, media_probe, paths

APP_TITLE = "Video Converter"
LOG_MAX_LINES = 5000

CTRL_H = 34
MAIN_BTN_H = 38


# --------------------------------------------------------------------------- #
#  Карточка задачи
# --------------------------------------------------------------------------- #
class JobCard(ft.Container):
    """Карточка одного файла в очереди."""

    _STYLES = {
        "pending": (ft.Icons.HOURGLASS_EMPTY, ft.Colors.GREY_500, "В очереди"),
        "working": (ft.Icons.SYNC, ft.Colors.BLUE_400, "Конвертация…"),
        "done": (ft.Icons.CHECK_CIRCLE, ft.Colors.GREEN_500, "Готово"),
        "failed": (ft.Icons.ERROR_OUTLINE, ft.Colors.RED_400, "Ошибка"),
        "cancelled": (ft.Icons.CANCEL, ft.Colors.ORANGE_400, "Отменено"),
    }

    def __init__(self, path: Path, info: media_probe.ProbeInfo, on_remove) -> None:
        super().__init__()
        self.path = path
        self.info = info
        self.state = "pending"
        self.stage = ""
        self.title_text = ft.Text(path.name, size=13, weight=ft.FontWeight.W_500,
                                  max_lines=1, overflow=ft.TextOverflow.ELLIPSIS,
                                  selectable=True, tooltip=str(path), height=18)
        self.status_text = ft.Text(info.summary, size=12, weight=ft.FontWeight.W_500,
                                   color=ft.Colors.GREY_600, max_lines=1,
                                   overflow=ft.TextOverflow.ELLIPSIS, height=16)
        self.bar = ft.ProgressBar(value=0, bar_height=5, color=ft.Colors.BLUE_400,
                                  visible=False)
        self.remove_btn = ft.IconButton(icon=ft.Icons.CLOSE, tooltip="Убрать из списка",
                                        icon_size=18, width=32, height=32,
                                        padding=0,
                                        style=ft.ButtonStyle(
                                            padding=0,
                                            mouse_cursor=ft.MouseCursor.CLICK,
                                        ),
                                        on_click=lambda _e: on_remove(self))
        self.icon = ft.Icon(ft.Icons.HOURGLASS_EMPTY, size=18, color=ft.Colors.GREY_500)
        self._bar_target = 0.0

        self.padding = ft.Padding.symmetric(horizontal=10, vertical=4)
        self.border_radius = 6
        self.bgcolor = ft.Colors.with_opacity(0.04, ft.Colors.ON_SURFACE)
        self._build_content()

    # ------------------------------------------------------------------ #
    def _build_content(self) -> None:
        if self.bar.visible:
            self.bar.value = self._bar_target
        info = ft.Column(
            [self.title_text, self.status_text, self.bar],
            spacing=0, tight=True, expand=True,
        )
        self.content = ft.Row(
            [self.icon, info, self.remove_btn],
            vertical_alignment=ft.CrossAxisAlignment.CENTER, spacing=8,
        )

    def rebuild(self) -> None:
        self._build_content()
        try:
            self.update()
        except Exception:  # noqa: BLE001
            pass

    # ------------------------------------------------------------------ #
    def set_progress(self, fraction: float) -> None:
        if self.state != "working":
            return
        self._bar_target = max(0.0, min(1.0, fraction))
        self.bar.value = self._bar_target
        pct = self._bar_target * 100.0
        head = self.stage or "Конвертация"
        self.status_text.value = f"{head} · {pct:.1f}%"

    def finish_progress(self) -> None:
        if self.state != "working":
            return
        self._bar_target = 1.0
        self.bar.value = 1.0
        self.status_text.value = f"{self.stage or 'Конвертация'} · 100.0%"

    def set_state(self, state: str, message: str = "") -> None:
        icon, color, default = self._STYLES.get(state, self._STYLES["pending"])
        self.state = state
        self.icon.name = icon
        self.icon.color = color
        self.status_text.value = message or default
        self.status_text.color = color
        self._bar_target = 0.0 if state == "working" else 1.0
        self.bar.visible = state == "working"
        self._build_content()


# --------------------------------------------------------------------------- #
#  Приложение
# --------------------------------------------------------------------------- #
class App:
    def __init__(self, page: ft.Page) -> None:
        self.page = page
        self.cards: list[JobCard] = []
        self.worker: threading.Thread | None = None
        self.converter: convert.Converter | None = None
        self.stop_requested = threading.Event()
        self._last_update = 0.0
        self._log_lock = threading.Lock()
        self._pending_log: list[str] = []
        self._log_lines: list[str] = []
        self._build_ui()

    # ------------------------------------------------------------------ #
    #  UI
    # ------------------------------------------------------------------ #
    def _caption(self, text: str) -> ft.Container:
        return ft.Container(
            content=ft.Text(text, size=13, weight=ft.FontWeight.W_700,
                            color=ft.Colors.ON_SURFACE_VARIANT),
            width=104,
            alignment=ft.Alignment.CENTER_LEFT,
        )

    def _card(self, *controls, expand: bool = False) -> ft.Container:
        return ft.Container(
            content=ft.Column(list(controls), spacing=8, tight=not expand,
                              expand=expand),
            padding=ft.Padding.symmetric(horizontal=14, vertical=10),
            border_radius=10,
            bgcolor=ft.Colors.with_opacity(0.035, ft.Colors.ON_SURFACE),
            border=ft.Border.all(1, ft.Colors.with_opacity(0.08, ft.Colors.ON_SURFACE)),
            expand=expand,
        )

    def _build_ui(self) -> None:
        page = self.page
        page.title = f"{APP_TITLE} {paths.app_version()}"
        page.theme = ft.Theme(
            color_scheme_seed=ft.Colors.BLUE,
            use_material3=True,
            visual_density=ft.VisualDensity.COMPACT,
        )
        page.theme_mode = ft.ThemeMode.SYSTEM
        page.padding = 0
        try:
            page.window.width = 1120
            page.window.height = 820
            page.window.min_width = 900
            page.window.min_height = 640
            ico = paths.assets_dir() / "icon.ico"
            if ico.is_file():
                page.window.icon = str(ico)
        except Exception:  # noqa: BLE001
            pass

        h = CTRL_H
        self._btn_style = ft.ButtonStyle(mouse_cursor=ft.MouseCursor.CLICK)
        field_style = dict(
            height=h, text_size=13, filled=True, border_radius=6,
            border_color=ft.Colors.with_opacity(0.18, ft.Colors.ON_SURFACE),
            content_padding=ft.Padding.symmetric(horizontal=10, vertical=0),
        )

        # ------------------------------------------------------------ #
        #  Верхняя панель
        # ------------------------------------------------------------ #
        header = ft.Container(
            content=ft.Row(
                [
                    ft.Icon(ft.Icons.TRANSFORM, color=ft.Colors.BLUE_500, size=24),
                    ft.Text(APP_TITLE, size=17, weight=ft.FontWeight.W_600),
                    ft.Text(f"v{paths.app_version()}", size=12,
                            color=ft.Colors.with_opacity(
                                0.5, ft.Colors.ON_SURFACE_VARIANT)),
                    ft.Container(expand=True),
                ],
                spacing=10,
                vertical_alignment=ft.CrossAxisAlignment.CENTER,
            ),
            padding=ft.Padding.symmetric(horizontal=16, vertical=10),
            border=ft.Border.only(
                bottom=ft.BorderSide(1, ft.Colors.with_opacity(0.08, ft.Colors.ON_SURFACE))
            ),
        )

        # ------------------------------------------------------------ #
        #  КУДА СОХРАНЯТЬ + формат
        # ------------------------------------------------------------ #
        self.dir_field = ft.TextField(
            value=str(paths.default_output_dir()),
            expand=True,
            on_change=lambda _e: self._save_settings(),
            **field_style,
        )
        self.pick_dir_btn = ft.OutlinedButton(
            "Выбрать", icon=ft.Icons.FOLDER_OPEN, height=h,
            on_click=self.on_pick_dir, style=self._btn_style,
        )
        self.explorer_btn = ft.OutlinedButton(
            "Проводник", icon=ft.Icons.FOLDER, height=h,
            tooltip="Открыть папку результатов в Проводнике",
            on_click=self.on_open_dir, style=self._btn_style,
        )
        self.target_dd = ft.Dropdown(
            value="mp4", width=330, height=h, text_size=13, filled=True,
            border_radius=6,
            border_color=ft.Colors.with_opacity(0.18, ft.Colors.ON_SURFACE),
            content_padding=ft.Padding.symmetric(horizontal=10, vertical=0),
            options=[ft.DropdownOption(key=key, text=label)
                     for key, (label, _ext) in convert.TARGET_FORMATS.items()],
            on_select=lambda _e: self._save_settings(),
        )

        destination_row = ft.Row(
            [
                self._caption("КУДА"),
                ft.Container(content=self.dir_field, expand=True),
                self.pick_dir_btn,
                self.explorer_btn,
                ft.Container(
                    content=ft.Row(
                        [ft.Text("Формат", size=13,
                                 color=ft.Colors.ON_SURFACE_VARIANT),
                         self.target_dd],
                        spacing=8, tight=True,
                        vertical_alignment=ft.CrossAxisAlignment.CENTER,
                    ),
                ),
            ],
            spacing=10,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
        )
        destination_card = self._card(destination_row)

        # ------------------------------------------------------------ #
        #  ФАЙЛЫ
        # ------------------------------------------------------------ #
        self.add_btn = ft.FilledButton(
            "Выбрать файлы", icon=ft.Icons.ADD, height=h,
            on_click=self.on_pick_files, style=self._btn_style,
        )
        self.clear_btn = ft.OutlinedButton(
            "Очистить", icon=ft.Icons.DELETE_SWEEP, height=h,
            on_click=self.on_clear_list, style=self._btn_style,
        )
        self.summary_text = ft.Text("", size=13, weight=ft.FontWeight.W_600)

        files_row = ft.Row(
            [
                self._caption("ФАЙЛЫ"),
                self.add_btn,
                self.clear_btn,
                ft.Container(expand=True),
                self.summary_text,
            ],
            spacing=8,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
        )
        files_hint = ft.Row(
            [
                ft.Container(width=114),
                ft.Icon(ft.Icons.INFO_OUTLINE, size=14,
                        color=ft.Colors.with_opacity(0.5, ft.Colors.ON_SURFACE_VARIANT)),
                ft.Text(
                    "Выберите видео (можно несколько) или перетащите. "
                    "Если потоки совместимы с форматом — идут без перекодирования.",
                    size=12, color=ft.Colors.ON_SURFACE_VARIANT,
                ),
            ],
            spacing=6,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
        )
        files_card = self._card(files_row, files_hint)

        # ------------------------------------------------------------ #
        #  ОЧЕРЕДЬ
        # ------------------------------------------------------------ #
        self.jobs_list = ft.ListView(expand=True, spacing=6, auto_scroll=True,
                                     padding=ft.Padding.only(top=2, bottom=2))
        self.queue_empty = ft.Container(
            content=ft.Column(
                [
                    ft.Icon(ft.Icons.INBOX_OUTLINED, size=32,
                            color=ft.Colors.with_opacity(0.35, ft.Colors.ON_SURFACE)),
                    ft.Text("Список пуст", size=14, weight=ft.FontWeight.W_500,
                            color=ft.Colors.ON_SURFACE_VARIANT),
                ],
                horizontal_alignment=ft.CrossAxisAlignment.CENTER,
                spacing=4, tight=True,
            ),
            alignment=ft.Alignment.CENTER,
            expand=True,
        )
        queue_list = ft.Container(
            content=ft.Column([self.queue_empty, self.jobs_list], expand=True),
            expand=True,
        )
        queue_card = ft.Container(
            content=ft.Column(
                [
                    ft.Row(
                        [ft.Text("ОЧЕРЕДЬ", size=13,
                                 weight=ft.FontWeight.W_700,
                                 color=ft.Colors.ON_SURFACE_VARIANT),
                         ft.Container(expand=True), self.summary_text],
                        vertical_alignment=ft.CrossAxisAlignment.CENTER,
                    ),
                    ft.Row(
                        [ft.Container(width=114), queue_list],
                        spacing=10,
                        vertical_alignment=ft.CrossAxisAlignment.START,
                        expand=True,
                    ),
                ],
                spacing=6,
                expand=True,
            ),
            padding=ft.Padding.symmetric(horizontal=14, vertical=10),
            border_radius=10,
            bgcolor=ft.Colors.with_opacity(0.035, ft.Colors.ON_SURFACE),
            border=ft.Border.all(1, ft.Colors.with_opacity(0.08, ft.Colors.ON_SURFACE)),
            expand=True,
        )

        # ------------------------------------------------------------ #
        #  ЖУРНАЛ + кнопки
        # ------------------------------------------------------------ #
        self.log_list = ft.ListView(expand=True, spacing=2, auto_scroll=True,
                                    padding=ft.Padding.symmetric(
                                        horizontal=10, vertical=6))
        self.log_container = ft.Container(
            content=self.log_list,
            height=170,
            border_radius=8,
            bgcolor=ft.Colors.with_opacity(0.03, ft.Colors.ON_SURFACE),
            border=ft.Border.all(1, ft.Colors.with_opacity(0.08, ft.Colors.ON_SURFACE)),
            expand=True,
        )

        self.start_btn = ft.FilledButton(
            "Старт", icon=ft.Icons.PLAY_ARROW, height=MAIN_BTN_H, width=120,
            on_click=self.on_start, style=self._btn_style,
        )
        self.stop_btn = ft.OutlinedButton(
            "Стоп", icon=ft.Icons.STOP, height=MAIN_BTN_H, width=120,
            on_click=self.on_stop, disabled=True, style=self._btn_style,
        )
        self.save_failed_btn = ft.TextButton(
            "Сохранить ошибки", icon=ft.Icons.SAVE_ALT, height=h,
            on_click=self.on_save_failed, visible=False, style=self._btn_style,
        )
        log_actions = ft.Column(
            [
                self.start_btn,
                self.stop_btn,
                ft.TextButton("Копировать журнал", icon=ft.Icons.COPY, height=h,
                              on_click=self.on_copy_log, style=self._btn_style,
                              tooltip="Скопировать весь журнал в буфер обмена"),
                self.save_failed_btn,
                ft.Container(expand=True),
            ],
            spacing=6, tight=True,
        )
        log_row = ft.Row(
            [self._caption("ЖУРНАЛ"), self.log_container, log_actions],
            spacing=10,
            vertical_alignment=ft.CrossAxisAlignment.STRETCH,
            expand=True,
        )
        log_card = self._card(log_row, expand=True)

        # ------------------------------------------------------------ #
        #  Сборка
        # ------------------------------------------------------------ #
        page.add(
            ft.Column(
                [
                    header,
                    ft.Container(
                        content=ft.Column(
                            [destination_card, files_card, queue_card, log_card],
                            spacing=10, expand=True,
                        ),
                        padding=ft.Padding.symmetric(horizontal=16, vertical=12),
                        expand=True,
                    ),
                ],
                spacing=0, expand=True,
            )
        )
        self._toggle_queue_empty()

    # ------------------------------------------------------------------ #
    #  Настройки
    # ------------------------------------------------------------------ #
    def _save_settings(self) -> None:
        pass  # сохранение настроек пока не требуется

    def _toggle_queue_empty(self) -> None:
        self.queue_empty.visible = not self.cards

    # ------------------------------------------------------------------ #
    #  Журнал
    # ------------------------------------------------------------------ #
    def log(self, message: str, level: str = "info") -> None:
        colors = {"info": ft.Colors.ON_SURFACE_VARIANT, "warn": ft.Colors.ORANGE_600,
                  "error": ft.Colors.RED_400, "ok": ft.Colors.GREEN_600}
        stamp = time.strftime("%H:%M:%S")
        line = f"[{stamp}] {message}"
        row = ft.Text(line, size=13, selectable=True,
                      color=colors.get(level, ft.Colors.ON_SURFACE_VARIANT))
        with self._log_lock:
            self._pending_log.append(row)
            self._log_lines.append(line)
            if len(self._log_lines) > LOG_MAX_LINES:
                del self._log_lines[: len(self._log_lines) - LOG_MAX_LINES]
        now = time.monotonic()
        if level in ("warn", "error", "ok") or now - self._last_update > 0.15:
            self._last_update = now
            self.post(self._flush_log)

    async def _flush_log(self) -> None:
        with self._log_lock:
            rows = self._pending_log[:]
            self._pending_log.clear()
        if not rows:
            return
        self.log_list.controls.extend(rows)
        if len(self.log_list.controls) > 400:
            del self.log_list.controls[: len(self.log_list.controls) - 400]
        try:
            self.log_list.update()
        except Exception:  # noqa: BLE001
            pass

    def _log_text(self) -> str:
        with self._log_lock:
            return "\n".join(self._log_lines)

    async def on_copy_log(self, e) -> None:
        text = self._log_text()
        if not text.strip():
            self.log("Журнал пуст — копировать нечего", "warn")
            return
        copied = False
        try:
            clip = ft.Clipboard()
            self.page.services.append(clip)
            try:
                await clip.set(text)
                copied = True
            finally:
                self.page.services.remove(clip)
        except Exception:  # noqa: BLE001
            pass
        if not copied:
            self.log("Не удалось скопировать журнал в буфер обмена", "error")
            return
        rows = text.count("\n") + 1
        self.log(f"Скопирован весь журнал: {rows} стр., {len(text)} символов", "ok")

    # ------------------------------------------------------------------ #
    #  post / safe_update
    # ------------------------------------------------------------------ #
    def post(self, fn, *args) -> None:
        import inspect
        if not inspect.iscoroutinefunction(fn):
            sync_fn = fn

            async def task() -> None:
                try:
                    sync_fn(*args)
                except Exception as exc:  # noqa: BLE001
                    print(f"[ui] {sync_fn.__name__} failed: {exc!r}", flush=True)

            fn, args = task, ()
        try:
            self.page.run_task(fn, *args)
        except Exception:  # noqa: BLE001
            pass

    def safe_update(self, *controls: ft.Control) -> None:
        for c in controls:
            try:
                c.update()
            except Exception:  # noqa: BLE001
                pass

    # ------------------------------------------------------------------ #
    #  Обработчики: папка
    # ------------------------------------------------------------------ #
    async def on_pick_dir(self, e) -> None:
        fp = ft.FilePicker()
        self.page.services.append(fp)
        try:
            path = await fp.get_directory_path(
                dialog_title="Куда сохранять результаты",
                initial_directory=self.dir_field.value or None,
            )
        finally:
            self.page.services.remove(fp)
        if path:
            self.dir_field.value = path
            self.safe_update(self.dir_field)

    def on_open_dir(self, e) -> None:
        target = Path(self.dir_field.value or paths.default_output_dir())
        try:
            target.mkdir(parents=True, exist_ok=True)
            import subprocess
            if target.is_dir():
                subprocess.Popen(["explorer", str(target)])
                self.log(f"Открываю папку: {target}")
        except Exception as err:  # noqa: BLE001
            self.log(f"Не удалось открыть папку: {err}", "error")

    # ------------------------------------------------------------------ #
    #  Обработчики: выбор файлов
    # ------------------------------------------------------------------ #
    async def on_pick_files(self, e) -> None:
        fp = ft.FilePicker()
        self.page.services.append(fp)
        try:
            files = await fp.pick_files(
                dialog_title="Выберите видео для конвертации",
                allow_multiple=True,
            )
        finally:
            self.page.services.remove(fp)
        if not files:
            return
        chosen = [Path(f.path) for f in files if f.path]
        self._add_files(chosen)

    def _add_files(self, files: list[Path]) -> None:
        existing = {str(c.path).lower() for c in self.cards}
        added = 0
        for path in files:
            key = str(path).lower()
            if key in existing:
                continue
            existing.add(key)
            info = media_probe.probe(path)
            if not info.ok:
                self.log(f"Пропущен {path.name}: {info.error}", "warn")
                continue
            card = JobCard(path, info, self.on_remove_card)
            self.cards.append(card)
            self.jobs_list.controls.append(card)
            added += 1
        if added:
            self.log(f"Добавлено в очередь: {added}")
        else:
            self.log("Новых файлов не найдено", "warn")
        self._toggle_queue_empty()
        self.safe_update(self.jobs_list, self.queue_empty)

    def on_remove_card(self, card: JobCard) -> None:
        if card in self.cards:
            self.cards.remove(card)
            if card in self.jobs_list.controls:
                self.jobs_list.controls.remove(card)
            self._toggle_queue_empty()
            self.safe_update(self.jobs_list, self.queue_empty)

    def on_clear_list(self, e) -> None:
        running = self.worker is not None and self.worker.is_alive()
        if running:
            self.log("Сначала остановите конвертацию", "warn")
            return
        self.cards.clear()
        self.jobs_list.controls.clear()
        self._toggle_queue_empty()
        self.safe_update(self.jobs_list, self.queue_empty)

    # ------------------------------------------------------------------ #
    #  Обработчики: запуск / остановка
    # ------------------------------------------------------------------ #
    def on_start(self, e) -> None:
        if self.worker and self.worker.is_alive():
            return
        pending = [c for c in self.cards if c.state != "done"]
        if not pending:
            self.log("Сначала добавьте файлы в список", "warn")
            return
        if not paths.find_ffmpeg():
            self.log("ffmpeg не найден — конвертация невозможна", "error")
            return

        self.stop_requested.clear()
        self.start_btn.disabled = True
        self.stop_btn.disabled = False
        self.safe_update(self.start_btn, self.stop_btn)

        out_dir = Path(self.dir_field.value or paths.default_output_dir())
        target = self.target_dd.value or "mp4"

        def prepare() -> None:
            try:
                self.worker = threading.Thread(
                    target=self._worker_main,
                    args=(pending, out_dir, target),
                    daemon=True,
                )
                self.worker.start()
            except Exception as exc:  # noqa: BLE001
                self.log(f"Не удалось запустить конвертацию: {exc}", "error")
                self.post(self._start_aborted)

        threading.Thread(target=prepare, daemon=True).start()

    async def _start_aborted(self) -> None:
        self.start_btn.disabled = False
        self.stop_btn.disabled = True
        self.safe_update(self.start_btn, self.stop_btn)

    def on_stop(self, e) -> None:
        self.stop_requested.set()
        self.log("Останавливаю после текущего файла…", "warn")
        if self.converter:
            self.converter.cancel()

    def _worker_main(self, cards: list[JobCard], out_dir: Path, target: str) -> None:
        ok_count = 0
        failed: list[tuple[JobCard, str]] = []
        total = len(cards)
        try:
            for idx, card in enumerate(cards, 1):
                card.bar.value = 0
                card.bar.visible = False
                if self.stop_requested.is_set():
                    self._set_card(card, "cancelled", "Отменено")
                    failed.append((card, "отменено"))
                    continue

                self._set_card(card, "working", f"Подготовка… ({idx} из {total})")

                conv = convert.Converter(
                    out_dir=out_dir,
                    target=target,
                    on_progress=lambda p, c=card: self._on_progress(c, p),
                    on_stage=lambda s, c=card: self._set_card_stage(c, s),
                    on_log=lambda m: self.log(m),
                )
                self.converter = conv
                try:
                    result = conv.convert(card.path, card.info)
                finally:
                    self.converter = None

                if result.ok and result.output:
                    ok_count += 1
                    self.post(self._apply_finish_progress, card)
                    size = result.output.stat().st_size if result.output.exists() else 0
                    self.post(self._apply_card_state, card, "done",
                              f"Готово: {result.output.name} "
                              f"({convert.human_size(size)})")
                    self.log(f"✓ {card.path.name} → {result.output.name}", "ok")
                else:
                    err_text = result.error or "неизвестная ошибка"
                    self._set_card(card, "failed", f"Ошибка: {err_text}")
                    failed.append((card, err_text))
                    self.log(f"✗ {card.path.name}: {err_text}", "error")

            self._set_summary(
                f"Успешно: {ok_count} из {total}" +
                (f"   ·   ошибок: {len(failed)}" if failed else "")
            )
            self._last_failed = [(c.path.name, err) for c, err in failed]
            self.post(self._apply_failed_button)
        except Exception as exc:  # noqa: BLE001
            self.log(f"Критическая ошибка: {exc}", "error")
        finally:
            self.post(self._worker_finished)

    async def _worker_finished(self) -> None:
        self.start_btn.disabled = False
        self.stop_btn.disabled = True
        self.safe_update(self.start_btn, self.stop_btn)
        await self._apply_failed_button()

    # ------------------------------------------------------------------ #
    #  Колбэки из рабочего потока
    # ------------------------------------------------------------------ #
    def _set_card(self, card: JobCard, state: str, message: str) -> None:
        self.post(self._apply_card_state, card, state, message)

    def _set_card_stage(self, card: JobCard, message: str) -> None:
        card.stage = message
        self.post(self._apply_stage_text, card, message)

    async def _apply_stage_text(self, card: JobCard, message: str) -> None:
        if card.state != "working":
            card.state = "working"
            card.set_state("working", message)
            card._build_content()
            self.safe_update(card)
            return
        card.status_text.value = message
        self.safe_update(card.status_text)

    async def _apply_card_state(self, card: JobCard, state: str, message: str) -> None:
        card.state = state
        if state != "working":
            card.stage = ""
        card.set_state(state, message)
        self.safe_update(card)

    def _on_progress(self, card: JobCard, fraction: float) -> None:
        if card.state != "working":
            return
        now = time.monotonic()
        if now - getattr(card, "_last_paint", 0) < 0.1:
            return
        card._last_paint = now
        self.post(self._apply_progress, card, fraction)

    async def _apply_progress(self, card: JobCard, fraction: float) -> None:
        if card.state != "working":
            return
        card.set_progress(fraction)
        self.safe_update(card)

    async def _apply_finish_progress(self, card: JobCard) -> None:
        if card.state != "working":
            return
        card.finish_progress()
        self.safe_update(card, card.status_text)

    def _set_summary(self, text: str) -> None:
        self.post(self._apply_summary, text)

    async def _apply_summary(self, text: str) -> None:
        self.summary_text.value = text
        self.safe_update(self.summary_text)

    async def _apply_failed_button(self) -> None:
        self.save_failed_btn.visible = bool(getattr(self, "_last_failed", []))
        self.safe_update(self.save_failed_btn)

    async def on_save_failed(self, e) -> None:
        items = getattr(self, "_last_failed", [])
        if not items:
            return
        fp = ft.FilePicker()
        self.page.services.append(fp)
        try:
            path = await fp.save_file(
                dialog_title="Сохранить список ошибок",
                file_name="failed_files.txt",
                allowed_extensions=["txt"],
                src_bytes=("\n".join(f"{n}: {err}" for n, err in items)
                           + "\n").encode("utf-8"),
            )
        finally:
            self.page.services.remove(fp)
        if path:
            self.log(f"Список ошибок сохранён: {path}")


def main(page: ft.Page) -> None:
    App(page)
