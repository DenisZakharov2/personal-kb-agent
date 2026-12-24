"""Определение локального Ollama и нормализация его URL (выделено в v0.8.0)."""

from __future__ import annotations

import os
from urllib.parse import urlparse

import httpx


def _normalize_ollama_base_url(base_url: str) -> str:
    """Убирает завершающий ``/v1`` (и ``/``) из базового URL Ollama."""
    parsed = urlparse(base_url)
    path = parsed.path
    while path.endswith("/") and len(path) > 1:
        path = path[:-1]
    path = path.removesuffix("/v1")
    return parsed._replace(path=path).geturl()


def _is_loopback_hostname(hostname: str | None) -> bool:
    """True, если хост — loopback (127.0.0.0/8, localhost, ::1)."""
    import ipaddress

    if not hostname:
        return False
    cleaned = hostname.strip().lower().rstrip(".")
    if cleaned in ("localhost", "localhost.localdomain"):
        return True
    try:
        return ipaddress.ip_address(cleaned).is_loopback
    except ValueError:
        return False


def _probe_local_ollama_model() -> tuple[str | None, str | None]:
    """Первая доступная модель локального Ollama + нормализованный base_url.

    Пробуем только loopback-хост; иначе возвращаем (None, None), чтобы не
    слать внешний GET-запрос. Нормализуем base_url (убираем /v1) перед
    добавлением /api/tags.
    """
    base_url = os.environ.get("KB_OPENAI_BASE_URL", "http://localhost:11434").rstrip("/")
    parsed = urlparse(base_url)
    if not _is_loopback_hostname(parsed.hostname):
        return None, None
    probe_url = _normalize_ollama_base_url(base_url) + "/api/tags"
    try:
        with httpx.Client(timeout=0.5, trust_env=False) as client:
            response = client.get(probe_url)
            if response.status_code != 200:
                return None, None
            models = response.json().get("models") or []
            if models:
                name = models[0].get("name")
                normalized = _normalize_ollama_base_url(base_url)
                return (str(name) if name else None), normalized
    except Exception:  # noqa: BLE001 - проба не должна ломать создание клиента
        return None, None
    return None, None
