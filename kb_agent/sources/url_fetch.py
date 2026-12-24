"""Общая helper-функция извлечения контента по URL (P0-05).

Переиспользуется и ``kb-agent capture <url>``, и MCP ``kb_ingest_url``.
Все внешние запросы идут через ``safe_fetch_bytes`` (SSRF-защита, лимит размера,
контроль редиректов, ``trust_env=False``).
"""

from __future__ import annotations

import hashlib
from urllib.parse import parse_qsl, urlencode, urlparse

from kb_agent import __version__
from kb_agent.sources.web import extract_web_page
from kb_agent.utils.logger import setup_logger
from kb_agent.utils.net_security import UnsafeURLError, safe_fetch_bytes, validate_public_url

logger = setup_logger("kb_agent.sources.url_fetch")

_USER_AGENT = f"Mozilla/5.0 (X11; Linux x86_64) kb-agent/{__version__}"


_TRACKING_QUERY_PARAMS = frozenset(
    {"fbclid", "gclid", "si", "igshid", "mc_cid", "mc_eid", "ref_src", "ref_url"}
)


def _host_matches(host: str, domains: tuple[str, ...]) -> bool:
    clean = host.strip().lower().rstrip(".")
    return any(clean == d or clean.endswith("." + d) for d in domains)


def _is_youtube(host: str) -> bool:
    return _host_matches(host, ("youtube.com", "youtu.be"))


def _is_telegram(host: str) -> bool:
    return _host_matches(host, ("t.me", "telegram.me", "telegram.org"))


def build_url_external_id(url: str) -> str:
    """Строит стабильный external_id с учётом значимых query-параметров."""
    parsed = urlparse(url)
    base = (parsed.netloc or "").lower() + (parsed.path or "")
    if not parsed.query:
        return base
    kept = [
        (k, v)
        for k, v in parse_qsl(parsed.query, keep_blank_values=False)
        if not k.lower().startswith("utm_") and k.lower() not in _TRACKING_QUERY_PARAMS
    ]
    if not kept:
        return base
    kept.sort()
    return f"{base}?{urlencode(kept)}"



def fetch_and_extract_url(url: str) -> dict:
    """Скачивает URL и извлекает контент.

    Возвращает dict с ключами:
      raw_text, title, raw_hash, canonical_url, external_id, source_type.

    Поднимает ``UnsafeURLError`` при SSRF-риске и ``RuntimeError`` при ошибке
    скачивания/извлечения (вызывающий код должен сообщить об ошибке пользователю
    и НЕ класть текст ошибки в raw_queue на суммаризацию LLM).

    Для YouTube/Telegram используется безопасный fallback: страница часто не
    содержит извлекаемого текста, поэтому пишем заглушку с уникальным хешем,
    чтобы raw_hash не был пустым и raw_text не отбрасывался Relevance Gate.
    """
    validate_public_url(url, resolve_dns=False)

    parsed = urlparse(url)
    host = (parsed.hostname or "").lower()
    if _is_youtube(host):
        source_type = "youtube"
    elif _is_telegram(host):
        source_type = "telegram"
    else:
        source_type = "web"

    external_id = build_url_external_id(url)
    canonical_url = parsed.geturl()

    raw_text = ""
    title = url
    try:
        raw_bytes, final_url, _encoding = safe_fetch_bytes(
            url,
            timeout=30.0,
            headers={"User-Agent": _USER_AGENT},
        )
        page = extract_web_page(raw_bytes.decode("utf-8", errors="replace"), final_url)
        raw_text = str(page.get("text") or "").strip()
        title = str(page.get("title") or url).strip()
        canonical_url = str(final_url)
        if not raw_text:
            raw_text = (
                f"Захват URL: {url}\n\n"
                "(Контент не извлечён автоматически — требуется ручная обработка.)"
            )
            title = url
    except UnsafeURLError:
        raise
    except Exception as exc:
        logger.debug("Не удалось извлечь контент для %s: %s", url, exc)
        raise RuntimeError(f"Ошибка извлечения контента для {url}: {exc}") from exc

    raw_hash = hashlib.sha256((title + raw_text).encode("utf-8")).hexdigest()
    return {
        "raw_text": raw_text,
        "title": title,
        "raw_hash": raw_hash,
        "canonical_url": canonical_url,
        "external_id": external_id,
        "source_type": source_type,
    }
