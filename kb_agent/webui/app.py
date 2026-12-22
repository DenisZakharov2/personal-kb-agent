"""Локальный Web UI базы знаний (Трек D2, extra `webui`).

Пакет заменяет монолитный ``kb_agent/webui/app.py`` на модули:
- ``app.py`` — точка входа (create_app, run_webui)
- ``security.py`` — Bearer-токен, CSRF double-submit, заголовки безопасности
- ``routes_api.py`` — JSON API (health, search, notes, pending, approve, reject, feedback, graph, stats/llm)
- ``routes_ui.py`` — HTML страницы (главная, заметка, pending)

Слушает по умолчанию только localhost (127.0.0.1) — наружу не торчит.
"""

from __future__ import annotations

from typing import Any

from fastapi import FastAPI

from kb_agent.config import AppConfig, load_config
from kb_agent.storage.state import StateManager
from kb_agent.utils.logger import setup_logger
from kb_agent.webui.routes_api import router as api_router
from kb_agent.webui.routes_ui import router as ui_router
from kb_agent.webui.security import (
    add_security_middleware,
    add_trusted_host_middleware,
    get_auth_token,
)

logger = setup_logger("kb_agent.webui")


def create_app(config: AppConfig | None = None, state: StateManager | None = None) -> Any:
    """Создаёт FastAPI-приложение; без extra webui — понятная ошибка."""
    try:
        from fastapi.responses import HTMLResponse, JSONResponse  # noqa: F401
    except ImportError as exc:
        raise RuntimeError(
            "Web UI недоступен: установите extra webui (pip install '.[webui]')"
        ) from exc

    app = FastAPI(title="kb-agent Web UI")

    cfg_init = config or load_config()
    db_path = state.db_path if state is not None else cfg_init.db_file
    # Инициализируем схему один раз на старте.
    init_state = StateManager(db_path)
    try:
        init_state.init_db()
    finally:
        init_state.close()

    app.state.kb_config = cfg_init
    app.state.kb_state = state
    app.state.kb_db_path = db_path

    auth_token = get_auth_token()

    # Безопасность: TrustedHostMiddleware + Bearer-токен + заголовки.
    add_trusted_host_middleware(app)
    add_security_middleware(app, auth_token)

    # Подключаем маршруты.
    app.include_router(api_router)
    app.include_router(ui_router)

    # Передаём db_path в маршруты через state.
    @api_router.get("/api/_db_path")
    def _db_path() -> Any:
        return {"db_path": db_path}

    @ui_router.get("/ui/_db_path")
    def _ui_db_path() -> Any:
        return {"db_path": db_path}

    return app


def run_webui(
    config: AppConfig | None = None,
    state: StateManager | None = None,
    *,
    host: str = "127.0.0.1",
    port: int = 8000,
) -> None:
    """Запускает сервер (uvicorn из extra webui)."""
    try:
        import uvicorn
    except ImportError as exc:
        raise RuntimeError(
            "Web UI недоступен: установите extra webui (pip install '.[webui]')"
        ) from exc
    if host not in ("127.0.0.1", "localhost", "::1") and not get_auth_token():
        raise RuntimeError(
            "Запуск Web UI на не-loopback адресе запрещён без переменной окружения KB_WEBUI_TOKEN"
        )
    app = create_app(config=config, state=state)
    uvicorn.run(app, host=host, port=port)


__all__ = ["create_app", "run_webui"]
