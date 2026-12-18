"""Локальный Web UI базы знаний (P4-optional, extra `webui`).

Минимальная read-only оболочка поверх StateManager: главная со списком
последних заметок и формой поиска, JSON API поиска/заметки/метрик.
Слушается по умолчанию только localhost (127.0.0.1) — наружу не торчит.
"""

from __future__ import annotations

import hmac
import html
import os
from typing import Any
from urllib.parse import quote

from kb_agent.config import AppConfig
from kb_agent.storage.state import StateManager
from kb_agent.utils.logger import setup_logger

logger = setup_logger("kb_agent.webui")

# FastAPI импортируется внутри create_app: без extra webui модуль не нужен.


def create_app(config: AppConfig | None = None, state: StateManager | None = None) -> Any:
    """Создаёт FastAPI-приложение; без extra webui — понятная ошибка."""
    try:
        from fastapi import FastAPI, HTTPException, Query, Request
        from fastapi.middleware.trustedhost import TrustedHostMiddleware
        from fastapi.responses import HTMLResponse, JSONResponse
    except ImportError as exc:
        raise RuntimeError(
            "Web UI недоступен: установите extra webui (pip install '.[webui]')"
        ) from exc
    from kb_agent.config import load_config
    from kb_agent.core.metrics import get_metrics

    app = FastAPI(title="kb-agent Web UI")
    cfg_init = config or load_config()
    db_path = state.db_path if state is not None else cfg_init.db_file
    # Инициализируем схему один раз на старте, а не на каждый HTTP-запрос.
    init_state = StateManager(db_path)
    try:
        init_state.init_db()
    finally:
        init_state.close()

    app.state.kb_config = cfg_init
    app.state.kb_state = state
    app.state.kb_db_path = db_path

    auth_token = os.environ.get("KB_WEBUI_TOKEN", "").strip()
    if not auth_token:
        # Защита от DNS Rebinding на локальном loopback-сервере.
        app.add_middleware(
            TrustedHostMiddleware,
            allowed_hosts=["127.0.0.1", "localhost", "[::1]", "testserver"],
        )

    @app.middleware("http")
    async def _security_middleware(request: Request, call_next: Any) -> Any:
        if auth_token:
            header = request.headers.get("authorization", "")
            expected = f"Bearer {auth_token}"
            if not hmac.compare_digest(header, expected):
                return JSONResponse({"detail": "Unauthorized"}, status_code=401)
        response = await call_next(request)
        response.headers.setdefault(
            "Content-Security-Policy",
            "default-src 'self'; style-src 'unsafe-inline'; frame-ancestors 'none'",
        )
        response.headers.setdefault("X-Frame-Options", "DENY")
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("Referrer-Policy", "no-referrer")
        return response

    def _fresh_state() -> StateManager:
        """Новый StateManager на запрос: соединение SQLite нельзя делить между потоками FastAPI."""
        return StateManager(app.state.kb_db_path)

    @app.get("/api/health")
    def health() -> Any:
        fresh_state = _fresh_state()
        try:
            return get_metrics(fresh_state)
        finally:
            fresh_state.close()

    @app.get("/api/search")
    def api_search(q: str = Query(default=""), limit: int = Query(default=20, ge=1, le=100)) -> Any:
        fresh_state = _fresh_state()
        try:
            rows = fresh_state.search(q, limit=limit, include_private=False) if q.strip() else []
        finally:
            fresh_state.close()
        return {
            "query": q,
            "results": [
                {
                    "note_id": r.get("note_id"),
                    "title": r.get("title"),
                    "topic": r.get("topic"),
                    "tags": r.get("tags"),
                    "snippet": (r.get("content") or "")[:300],
                }
                for r in rows
            ],
        }

    @app.get("/api/notes/{note_id}")
    def api_note(note_id: str) -> Any:
        fresh_state = _fresh_state()
        try:
            note = fresh_state.get_note(note_id)
        finally:
            fresh_state.close()
        if note is None or note.get("is_private"):
            raise HTTPException(status_code=404, detail="note not found")
        return note

    @app.get("/", response_class=HTMLResponse)
    def index(q: str = Query(default="")) -> Any:
        state_obj = _fresh_state()
        try:
            if q.strip():
                notes = state_obj.search(q, limit=20, include_private=False)
            else:
                notes = state_obj.list_notes_by_period(
                    include_archived=False, include_private=False, limit=20
                )
        finally:
            state_obj.close()
        items = "\n".join(
            "<li>"
            f"<a href='/api/notes/{html.escape(quote(str(n.get('note_id') or ''), safe=''))}'>"
            f"{html.escape(str(n.get('title') or 'Без названия'))}</a> "
            f"<small>{html.escape(str(n.get('topic') or ''))} · "
            f"{html.escape(str(n.get('created_at') or '')[:10])}</small></li>"
            for n in notes
        )
        page = f"""<!DOCTYPE html>
<html lang="ru"><head><meta charset="utf-8">
<title>kb-agent — база знаний</title></head>
<body style="font-family:system-ui;max-width:860px;margin:2em auto;padding:0 1em">
<h1>База знаний</h1>
<form method="get" action="/">
<input name="q" value="{html.escape(q)}" placeholder="Поиск по заметкам" size="40">
<button type="submit">Найти</button></form>
<ul>{items or "<li>Заметок не найдено</li>"}</ul>
<p><small>API: <a href="/api/health">/api/health</a> ·
<a href="/api/search?q=test">/api/search</a></small></p>
</body></html>"""
        return HTMLResponse(page)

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
    if (
        host not in ("127.0.0.1", "localhost", "::1")
        and not os.environ.get("KB_WEBUI_TOKEN", "").strip()
    ):
        raise RuntimeError(
            "Запуск Web UI на не-loopback адресе запрещён без переменной окружения KB_WEBUI_TOKEN"
        )
    app = create_app(config=config, state=state)
    uvicorn.run(app, host=host, port=port)


__all__ = ["create_app", "run_webui"]
