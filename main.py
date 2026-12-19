"""Точка входа приложения Video Converter.

Локальный запуск (общее окружение в корне проектов):
    ..\\.venv\\Scripts\\python.exe main.py
"""

from __future__ import annotations

import flet as ft

from ui.app_view import main

if __name__ == "__main__":
    ft.run(main, assets_dir="assets")
