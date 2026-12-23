"""Сборщик RSS/Atom-источников (P1-SEC).

Использует feedparser — стандарт де-факто для парсинга RSS/Atom фидов.
Записывает элементы в raw_queue через StateManager.
"""

from __future__ import annotations

import hashlib
from datetime import datetime, timezone

import feedparser  # type: ignore[import-untyped]
import httpx
from bs4 import BeautifulSoup

from kb_agent import __version__
from kb_agent.storage.state import StateManager
from kb_agent.utils.logger import setup_logger
from kb_agent.utils.net_security import UnsafeURLError, safe_fetch_bytes

logger = setup_logger("kb_agent.sources.rss")


def _parse_published(entry: dict) -> str | None:
    """Извлекает дату публикации из entry в ISO-формате."""
    for field in ("published_parsed", "updated_parsed"):
        parsed = entry.get(field)
        if parsed:
            try:
                year, month, day, hour, minute, second = parsed[:6]
                return datetime(
                    year, month, day, hour, minute, second, tzinfo=timezone.utc
                ).isoformat()
            except (TypeError, ValueError):
                continue
    return entry.get("published") or entry.get("updated") or None


def collect_rss_source(
    state: StateManager,
    source_id: str,
    feed_url: str,
    limit: int,
) -> dict:
    """Собирает элементы из одного RSS/Atom-фида и пишет в raw_queue.

    feed_url — URL фида (http/https).
    limit — максимум новых элементов за запуск.
    """
    try:
        raw_feed, _final_url, _enc = safe_fetch_bytes(
            feed_url,
            timeout=30.0,
            headers={
                "User-Agent": f"personal-kb-agent/{__version__} (+https://github.com/DenisZakharov2/personal-kb-agent)"
            },
        )
        parsed = feedparser.parse(raw_feed)
    except (httpx.HTTPError, UnsafeURLError, Exception) as exc:  # noqa: BLE001
        logger.error("Ошибка парсинга RSS %s: %s", feed_url, exc)
        return {"source": "rss", "new": 0, "skipped": 0, "error": str(exc)}

    if parsed.bozo and not parsed.entries:
        logger.warning("RSS-фид не распознан: %s (bozo=%s)", feed_url, parsed.bozo)
        return {"source": "rss", "new": 0, "skipped": 0, "error": "не распознан как RSS/Atom"}

    entries = parsed.entries or []
    if limit and limit > 0:
        entries = entries[:limit]

    new_count = 0
    skipped_count = 0

    feed_title = (parsed.feed or {}).get("title", feed_url)

    for entry in entries:
        external_id = entry.get("id") or entry.get("link") or ""
        if not external_id:
            skipped_count += 1
            continue

        canonical_url = entry.get("link", "")
        title = entry.get("title", "") or "Без названия"
        content_items = entry.get("content") or []
        content_val = (
            content_items[0].get("value", "")
            if isinstance(content_items, list)
            and content_items
            and isinstance(content_items[0], dict)
            else ""
        )
        summary_val = entry.get("summary") or entry.get("description") or ""
        raw_html = content_val if len(str(content_val)) > len(str(summary_val)) else summary_val
        raw_text = BeautifulSoup(str(raw_html or ""), "html.parser").get_text("\n", strip=True)
        published_at = _parse_published(entry)

        raw_hash = hashlib.sha256((title + raw_text + canonical_url).encode("utf-8")).hexdigest()

        # Проверка на дубликаты
        if state.is_processed(external_id):
            skipped_count += 1
            continue

        queue_id = state.enqueue(
            source_id=source_id,
            external_id=external_id,
            canonical_url=canonical_url,
            title=title,
            raw_text=raw_text,
            raw_hash=raw_hash,
            published_at=published_at,
        )
        if queue_id is None:
            skipped_count += 1
            continue
        new_count += 1

    logger.info(
        "RSS %s (%s): новых=%s, пропущено=%s",
        feed_title,
        source_id,
        new_count,
        skipped_count,
    )

    return {
        "source": "rss",
        "new": new_count,
        "skipped": skipped_count,
    }
