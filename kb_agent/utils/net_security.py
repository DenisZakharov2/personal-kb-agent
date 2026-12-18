"""Сетевые проверки и SSRF-безопасный HTTP-клиент.

Защищает сборщики web/rss от SSRF, redirect-SSRF и неограниченного чтения в память:
- разрешает только схемы http/https;
- резолвит DNS и отклоняет loopback, private, link-local, multicast и reserved IP;
- перепроверяет каждый шаг редиректа (follow_redirects=False + ручной цикл);
- ограничивает максимальный размер тела ответа (по умолчанию 10 МБ).
"""

from __future__ import annotations

import ipaddress
import socket
from urllib.parse import urljoin, urlparse

import httpx

MAX_RESPONSE_BYTES = 10 * 1024 * 1024  # 10 MB
MAX_REDIRECTS = 5


class UnsafeURLError(ValueError):
    """URL не прошёл проверку безопасности (SSRF / недопустимая схема или адрес)."""


def _is_public_ip(ip_str: str) -> bool:
    """Возвращает True только для глобально маршрутизируемых публичных IP."""
    try:
        ip = ipaddress.ip_address(ip_str)
    except ValueError:
        return False
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped
    return bool(
        ip.is_global
        and not ip.is_private
        and not ip.is_loopback
        and not ip.is_link_local
        and not ip.is_multicast
        and not ip.is_reserved
        and not ip.is_unspecified
    )


def validate_public_url(url: str, *, resolve_dns: bool = True) -> str:
    """Проверяет, что URL использует http/https и не указывает на локальный/приватный адрес."""
    cleaned = (url or "").strip()
    parsed = urlparse(cleaned)
    if parsed.scheme not in ("http", "https"):
        raise UnsafeURLError(f"Недопустимая схема URL (разрешены только http/https): {cleaned}")
    host = (parsed.hostname or "").strip().lower()
    if not host:
        raise UnsafeURLError(f"Отсутствует хост в URL: {cleaned}")
    if host in ("localhost", "localhost.localdomain") or host.endswith(".local"):
        raise UnsafeURLError(f"Локальный хост запрещён: {host}")

    # Если хост — литеральный IP, проверяем сразу без DNS.
    try:
        if not _is_public_ip(host):
            raise UnsafeURLError(f"Запрещённый непубличный IP-адрес: {host}")
        return cleaned
    except ValueError:
        pass

    if not resolve_dns:
        return cleaned

    try:
        infos = socket.getaddrinfo(
            host, parsed.port or (443 if parsed.scheme == "https" else 80), type=socket.SOCK_STREAM
        )
    except OSError as exc:
        raise UnsafeURLError(f"Не удалось разрешить DNS для {host}: {exc}") from exc

    if not infos:
        raise UnsafeURLError(f"DNS не вернул адресов для {host}")

    for info in infos:
        ip_str = str(info[4][0])
        if not _is_public_ip(ip_str):
            raise UnsafeURLError(f"Хост {host} разрешается в непубличный IP {ip_str}")
    return cleaned


def safe_fetch_bytes(
    url: str,
    *,
    timeout: float = 30.0,
    headers: dict[str, str] | None = None,
    max_bytes: int = MAX_RESPONSE_BYTES,
    max_redirects: int = MAX_REDIRECTS,
    transport: httpx.BaseTransport | None = None,
) -> tuple[bytes, str, str | None]:
    """Безопасно скачивает URL с проверкой SSRF на каждом редиректе и лимитом размера.

    Возвращает кортеж ``(content_bytes, final_url, encoding)``.
    При переданном mock ``transport`` DNS-резолюция пропускается, но проверки схемы
    и литеральных приватных/loopback IP сохраняются.
    """
    resolve_dns = transport is None
    current_url = validate_public_url(url, resolve_dns=resolve_dns)

    with httpx.Client(
        transport=transport,
        timeout=timeout,
        follow_redirects=False,
        headers=headers,
    ) as client:
        for _ in range(max_redirects + 1):
            with client.stream("GET", current_url) as response:
                if response.status_code in (301, 302, 303, 307, 308):
                    location = response.headers.get("location")
                    if not location:
                        response.raise_for_status()
                    next_url = urljoin(current_url, location)
                    current_url = validate_public_url(next_url, resolve_dns=resolve_dns)
                    continue

                response.raise_for_status()
                chunks: list[bytes] = []
                total = 0
                for chunk in response.iter_bytes():
                    total += len(chunk)
                    if total > max_bytes:
                        raise UnsafeURLError(
                            f"Превышен лимит размера ответа ({max_bytes} байт) для {current_url}"
                        )
                    chunks.append(chunk)
                return b"".join(chunks), str(response.url), response.encoding

    raise UnsafeURLError(f"Превышено максимальное число редиректов ({max_redirects}) для {url}")


__all__ = [
    "MAX_REDIRECTS",
    "MAX_RESPONSE_BYTES",
    "UnsafeURLError",
    "safe_fetch_bytes",
    "validate_public_url",
]
