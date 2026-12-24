"""Безопасность Web UI (Трек D2).

- Bearer-токен (KB_WEBUI_TOKEN) для не-loopback доступа
- CSRF double-submit токен для всех POST-маршрутов
- Заголовки безопасности: CSP, X-Frame-Options, X-Content-Type-Options
- Loopback-only по умолчанию
"""

from __future__ import annotations

import hmac
import os
import secrets
from typing import Any

from fastapi import Request
from fastapi.middleware.trustedhost import TrustedHostMiddleware
from fastapi.responses import JSONResponse

from kb_agent.utils.logger import setup_logger

logger = setup_logger("kb_agent.webui.security")


def get_auth_token() -> str:
    """Возвращает KB_WEBUI_TOKEN из окружения."""
    return os.environ.get("KB_WEBUI_TOKEN", "").strip()


def is_loopback_host(host: str) -> bool:
    """Проверяет, является ли хост loopback."""
    cleaned = (host or "").strip().lower().rstrip(".")
    return cleaned in ("127.0.0.1", "localhost", "::1", "[::1]")


def _default_allowed_hosts() -> list[str]:
    """Динамические разрешённые хосты: loopback плюс KB_WEBUI_ALLOWED_HOSTS из окружения.

    ``testserver`` НЕ входит в дефолт продового запуска; он разрешается только
    через явную переменную окружения / параметр create_app для тестов.
    """
    hosts = ["127.0.0.1", "localhost", "::1", "[::1]"]
    extra = os.environ.get("KB_WEBUI_ALLOWED_HOSTS", "").strip()
    if extra:
        for h in extra.split(","):
            h = h.strip()
            if h and h not in hosts:
                hosts.append(h)
    return hosts


def check_bearer_token(request: Request) -> JSONResponse | None:
    """Проверяет Bearer-токен. Возвращает JSONResponse с 401 если токен неверен."""
    auth_token = get_auth_token()
    if not auth_token:
        # Токен не задан — доступ разрешён (только loopback через TrustedHostMiddleware).
        return None
    header = request.headers.get("authorization", "")
    expected = f"Bearer {auth_token}"
    if not hmac.compare_digest(header, expected):
        return JSONResponse({"detail": "Unauthorized"}, status_code=401)
    return None


def generate_csrf_token() -> str:
    """Генерирует новый CSRF-токен."""
    return secrets.token_urlsafe(32)


def verify_csrf_token(request: Request, csrf_token: str | None) -> bool:
    """Проверяет CSRF-токен (double-submit pattern: cookie + заголовок/поле формы).

    Токен передаётся в заголовке X-CSRF-Token или в поле формы csrf_token.
    Сверяется со значением в cookie csrf_token.
    """
    cookie_token = request.cookies.get("csrf_token", "")
    if not cookie_token:
        return False

    provided = (request.headers.get("x-csrf-token") or csrf_token or "").strip()
    if not provided:
        return False

    # Сверяем токен из cookie с токеном из заголовка/формы (double-submit).
    return hmac.compare_digest(cookie_token, provided)


def security_headers(request: Request, response: Any) -> Any:
    """Добавляет заголовки безопасности к ответу.

    Поддерживает per-request CSP nonce (request.state.csp_nonce) для inline-скриптов.
    """
    nonce = getattr(request.state, "csp_nonce", None)
    script_src = f"script-src 'self' 'nonce-{nonce}'" if nonce else "script-src 'self'"
    response.headers.setdefault(
        "Content-Security-Policy",
        f"default-src 'self'; style-src 'unsafe-inline'; {script_src}; frame-ancestors 'none'",
    )
    response.headers.setdefault("X-Frame-Options", "DENY")
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("Referrer-Policy", "no-referrer")
    return response


def add_trusted_host_middleware(
    app: Any, host: str | None = None, allowed_hosts: list[str] | None = None
) -> None:
    """Добавляет TrustedHostMiddleware для защиты от DNS Rebinding.

    ``host`` (из ``run_webui(host=...)``) добавляется в список разрешённых,
    чтобы внешний запуск с ``KB_WEBUI_TOKEN`` принимал запросы на этот хост
    без ручного дублирования в ``KB_WEBUI_ALLOWED_HOSTS``.
    ``allowed_hosts`` — дополнительные хосты (например, ``testserver`` для
    фикстур TestClient в тестах).
    """
    allowed = list(_default_allowed_hosts())
    if host and host not in allowed:
        allowed.append(host)
    if allowed_hosts:
        for h in allowed_hosts:
            if h and h not in allowed:
                allowed.append(h)
    app.add_middleware(
        TrustedHostMiddleware,
        allowed_hosts=allowed,
    )


def add_security_middleware(app: Any, auth_token: str) -> Any:
    """Добавляет middleware для проверки Bearer-токена и заголовков безопасности."""

    @app.middleware("http")
    async def _security_middleware(request: Request, call_next: Any) -> Any:
        # Проверка Bearer-токена.
        error_response = check_bearer_token(request)
        if error_response is not None:
            return security_headers(request, error_response)

        response = await call_next(request)
        return security_headers(request, response)

    return app
