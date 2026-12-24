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


def _validate_and_resolve_url(url: str, *, resolve_dns: bool = True) -> tuple[str, list[str]]:
    """Проверяет URL на SSRF и возвращает ``(cleaned_url, validated_ips)``."""
    cleaned = (url or "").strip()
    parsed = urlparse(cleaned)
    if parsed.scheme not in ("http", "https"):
        raise UnsafeURLError(f"Недопустимая схема URL (разрешены только http/https): {cleaned}")
    host = (parsed.hostname or "").strip().lower().rstrip(".")
    if not host:
        raise UnsafeURLError(f"Отсутствует хост в URL: {cleaned}")
    if host in ("localhost", "localhost.localdomain") or host.endswith(".local"):
        raise UnsafeURLError(f"Локальный хост запрещён: {host}")

    # Если хост — литеральный IP, проверяем сразу без DNS.
    # Важно: UnsafeURLError наследуется от ValueError, поэтому проверку выносим
    # за пределы try/except ValueError, иначе непубличные IP проглатываются.
    literal_ip: ipaddress.IPv4Address | ipaddress.IPv6Address | None = None
    try:
        literal_ip = ipaddress.ip_address(host)
    except ValueError:
        literal_ip = None

    if literal_ip is not None:
        if not _is_public_ip(host):
            raise UnsafeURLError(f"Запрещённый непубличный IP-адрес: {host}")
        return cleaned, [str(literal_ip)]

    if not resolve_dns:
        return cleaned, []

    try:
        infos = socket.getaddrinfo(
            host, parsed.port or (443 if parsed.scheme == "https" else 80), type=socket.SOCK_STREAM
        )
    except OSError as exc:
        raise UnsafeURLError(f"Не удалось разрешить DNS для {host}: {exc}") from exc

    if not infos:
        raise UnsafeURLError(f"DNS не вернул адресов для {host}")

    validated_ips: list[str] = []
    for info in infos:
        ip_str = str(info[4][0])
        if not _is_public_ip(ip_str):
            raise UnsafeURLError(f"Хост {host} разрешается в непубличный IP {ip_str}")
        if ip_str not in validated_ips:
            validated_ips.append(ip_str)
    return cleaned, validated_ips


def validate_public_url(url: str, *, resolve_dns: bool = True) -> str:
    """Проверяет, что URL использует http/https и не указывает на локальный/приватный адрес."""
    cleaned, _ips = _validate_and_resolve_url(url, resolve_dns=resolve_dns)
    return cleaned


def _build_pinned_request(
    client: httpx.Client,
    url: str,
    validated_ips: list[str],
    *,
    pin_ip: bool,
) -> httpx.Request:
    """Строит GET-запрос, фиксируя проверенный IP против DNS rebinding (TOCTOU)."""
    if not pin_ip or not validated_ips:
        return client.build_request("GET", url)

    parsed = urlparse(url)
    host = (parsed.hostname or "").strip()
    pinned_ip = validated_ips[0]
    try:
        ipaddress.ip_address(host)
        return client.build_request("GET", url)
    except ValueError:
        pass

    ip_netloc = f"[{pinned_ip}]" if ":" in pinned_ip else pinned_ip
    if parsed.port is not None:
        ip_netloc = f"{ip_netloc}:{parsed.port}"
    pinned_url = parsed._replace(netloc=ip_netloc).geturl()

    req_headers = {"Host": parsed.netloc}
    extensions: dict[str, object] = {}
    if parsed.scheme == "https":
        extensions["sni_hostname"] = host.encode("idna")
    return client.build_request(
        "GET",
        pinned_url,
        headers=req_headers,
        extensions=extensions or None,
    )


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
    current_url, validated_ips = _validate_and_resolve_url(url, resolve_dns=resolve_dns)

    initial_origin = (urlparse(current_url).scheme, urlparse(current_url).netloc.lower())
    active_headers = dict(headers) if headers else None
    sensitive_hdrs = {"authorization", "cookie", "proxy-authorization"}

    with httpx.Client(
        transport=transport,
        timeout=timeout,
        follow_redirects=False,
        trust_env=False,
    ) as client:
        for _ in range(max_redirects + 1):
            request = _build_pinned_request(
                client,
                current_url,
                validated_ips,
                pin_ip=resolve_dns,
            )
            if active_headers:
                for k, v in active_headers.items():
                    if k.lower() != "host":
                        request.headers[k] = v
            response = client.send(request, stream=True)
            try:
                if response.status_code in (301, 302, 303, 307, 308):
                    location = (response.headers.get("location") or "").strip()
                    if not location:
                        raise UnsafeURLError(
                            f"Ответ {response.status_code} без заголовка Location для {current_url}"
                        )
                    next_url = urljoin(current_url, location)
                    current_url, validated_ips = _validate_and_resolve_url(
                        next_url, resolve_dns=resolve_dns
                    )
                    next_origin = (
                        urlparse(current_url).scheme,
                        urlparse(current_url).netloc.lower(),
                    )
                    if active_headers and next_origin != initial_origin:
                        active_headers = {
                            k: v
                            for k, v in active_headers.items()
                            if k.lower() not in sensitive_hdrs
                        }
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
                final_url = current_url if resolve_dns else str(response.url)
                return b"".join(chunks), final_url, response.encoding
            finally:
                response.close()

    raise UnsafeURLError(f"Превышено максимальное число редиректов ({max_redirects}) для {url}")


__all__ = [
    "MAX_REDIRECTS",
    "MAX_RESPONSE_BYTES",
    "UnsafeURLError",
    "safe_fetch_bytes",
    "validate_public_url",
]
