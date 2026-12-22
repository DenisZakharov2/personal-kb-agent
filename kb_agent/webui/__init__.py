"""Web UI пакет `kb-agent` (Трек D2).

Модули:
- ``app`` — точка входа (create_app, run_webui)
- ``security`` — Bearer-токен, CSRF double-submit, заголовки безопасности
- ``routes_api`` — JSON API эндпоинты
- ``routes_ui`` — HTML страницы
"""

from __future__ import annotations

from kb_agent.webui.app import create_app, run_webui

__all__ = ["create_app", "run_webui"]
