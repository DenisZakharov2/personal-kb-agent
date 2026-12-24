"""Сборщик постов из Telegram-каналов (Этап 2).

Логика перенесена из scripts/legacy/collect_telegram.py, но запись теперь ведётся
в SQLite-таблицу raw_queue вместо файла _queue.jsonl.
"""

from __future__ import annotations

import hashlib
import os
import random
import re
import time

from bs4 import BeautifulSoup

from kb_agent.storage.state import StateManager
from kb_agent.utils.logger import setup_logger
from kb_agent.utils.net_security import UnsafeURLError, safe_fetch_bytes
from kb_agent.utils.spam import SPAM_KEYWORDS, detect_spam, is_spam

logger = setup_logger("kb_agent.sources.telegram")

HEADERS = {
    "User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120 Safari/537.36"
}

__all__ = [
    "SPAM_KEYWORDS",
    "collect_telegram_source",
    "detect_spam",
    "fetch_channel_posts",
    "is_spam",
]


def _is_spam(text: str) -> bool:
    """Проверка на спам (алиас на ``kb_agent.utils.spam.is_spam``)."""
    return is_spam(text)


def _extract_message_id(link: str) -> str:
    if not link:
        return ""
    m = re.search(r"/(\d+)$", link)
    return m.group(1) if m else ""


def _clean_html(raw_html: str | None) -> str:
    if not raw_html:
        return ""
    return BeautifulSoup(raw_html, "html.parser").get_text(" ", strip=True)


def _fetch_channel_html(url: str, channel: str, *, attempts: int = 3) -> str:
    """GET страницы канала с экспоненциальным backoff при сетевых/5xx ошибках.

    Все внешние запросы через ``safe_fetch_bytes`` (SSRF-защита, лимит размера,
    контроль редиректов, ``trust_env=False``).
    """
    last_error = ""
    for attempt in range(max(1, attempts)):
        try:
            raw_bytes, _final_url, encoding = safe_fetch_bytes(url, timeout=20.0, headers=HEADERS)
            return raw_bytes.decode(encoding or "utf-8", errors="replace")
        except UnsafeURLError:
            raise
        except Exception as exc:  # noqa: BLE001
            last_error = str(exc)
            if attempt + 1 < attempts:
                delay = 0.5 * (2**attempt) + random.uniform(0, 0.5)
                logger.warning(
                    "Telegram %s: запрос не удался (%s), повтор через %.1f с",
                    channel,
                    last_error,
                    delay,
                )
                time.sleep(delay)
    raise RuntimeError(f"Не удалось открыть {channel} ({last_error})")


def _fetch_via_telethon_sync(channel: str, limit: int) -> list[dict] | None:
    """Fallback через Telethon (extra telegram), если заданы KB_TELEGRAM_API_ID/HASH.

    Возвращает None, когда fallback не настроен/недоступен.
    """
    try:
        from kb_agent.config import load_config

        config = load_config()
        api_id = (getattr(config, "telegram_api_id", "") or "").strip()
        api_hash = (getattr(config, "telegram_api_hash", "") or "").strip()
    except Exception:  # noqa: BLE001
        return None
    if not api_id or not api_hash:
        return None
    try:
        import asyncio

        from telethon import TelegramClient  # type: ignore[import-not-found]
    except ImportError:
        logger.warning("Telethon не установлен (extra telegram) — fallback недоступен")
        return None

    async def _run() -> list[dict] | None:
        session_name = os.environ.get("KB_TELEGRAM_SESSION", "kb_agent_telegram")
        client = TelegramClient(session_name, int(api_id), api_hash)
        try:
            await client.connect()
            if not await client.is_user_authorized():
                logger.warning(
                    "Telethon сессия %s не авторизована — установите KB_TELEGRAM_SESSION "
                    "или пройдите интерактивную авторизацию отдельно.",
                    session_name,
                )
                return None
            entity = await client.get_entity(channel)
            posts: list[dict] = []
            async for message in client.iter_messages(entity, limit=limit if limit > 0 else None):
                text = (message.message or "").strip()
                if not text:
                    continue
                posts.append(
                    {
                        "channel": channel,
                        "message_id": str(message.id),
                        "date": message.date.isoformat() if message.date else "",
                        "link": f"https://t.me/{channel}/{message.id}",
                        "text": text,
                        "spam_reason": detect_spam(text),
                    }
                )
            return list(reversed(posts))
        finally:
            await client.disconnect()

    try:
        return asyncio.run(_run())
    except Exception as exc:  # noqa: BLE001
        logger.warning("Telethon fallback для %s не удался: %s", channel, exc)
        return None


_TG_CHANNEL_RE = re.compile(r"^[A-Za-z0-9_]{4,64}$")


def fetch_channel_posts(channel: str, limit: int) -> list[dict]:
    """Скачивает посты из публичного канала t.me/s/<channel>."""
    clean_channel = channel.strip().lstrip("@")
    if not _TG_CHANNEL_RE.match(clean_channel):
        raise ValueError(f"Некорректное имя Telegram-канала: {channel!r}")
    channel = clean_channel
    url = f"https://t.me/s/{channel}"
    try:
        html = _fetch_channel_html(url, channel)
    except RuntimeError:
        fallback = _fetch_via_telethon_sync(channel, limit)
        if fallback is not None:
            return fallback
        raise

    soup = BeautifulSoup(html, "html.parser")
    # Сообщения на странице идут от старых к новым — берём последние limit
    messages = list(soup.select(".tgme_widget_message"))
    if limit > 0:
        messages = messages[-limit:]
    # Если сообщений меньше limit, берём все

    posts: list[dict] = []
    for msg in messages:
        text_el = msg.select_one(".tgme_widget_message_text")
        text = _clean_html(str(text_el)) if text_el else ""
        # Пропускаем посты без текста (только медиа)
        if not text.strip():
            continue

        time_el = msg.select_one("time")
        date_attr = time_el.get("datetime") if time_el else None
        date = date_attr if isinstance(date_attr, str) else ""

        link_el = msg.select_one(".tgme_widget_message_date")
        link_attr = link_el.get("href") if link_el else None
        link = link_attr if isinstance(link_attr, str) else url
        if link and link.startswith("/"):
            link = f"https://t.me{link}"

        message_id = _extract_message_id(link)
        if not message_id:
            data_post_attr = msg.get("data-post", "")
            data_post = data_post_attr if isinstance(data_post_attr, str) else ""
            parts = data_post.split("/")
            if len(parts) == 2 and parts[1].strip():
                message_id = parts[1].strip()
        if not message_id:
            continue

        posts.append(
            {
                "channel": channel,
                "message_id": message_id,
                "date": date,
                "link": link,
                "text": text,
                "spam_reason": detect_spam(text),
            }
        )
    return posts


def collect_telegram_source(
    state: StateManager,
    source_id: str,
    channel: str,
    limit: int,
) -> dict:
    """Собирает посты из одного Telegram-канала и пишет в raw_queue.

    channel может быть как сокращённым именем (rubiconzone), так и полным URL
    (https://t.me/s/rubiconzone).
    """
    return _collect_one_channel(state, channel, limit, source_id=source_id)


def _extract_channel_name(channel: str) -> str:
    """Извлекает имя канала из URL или возвращает как есть."""
    channel = channel.strip()
    if channel.startswith("http"):
        # https://t.me/s/ragnarokzone -> ragnarokzone
        parts = channel.rstrip("/").split("/")
        return parts[-1]
    return channel


def _collect_one_channel(
    state: StateManager,
    channel: str,
    limit: int,
    source_id: str | None = None,
) -> dict:
    """Внутренняя функция сбора одного канала."""
    channel_name = _extract_channel_name(channel)
    if source_id is None:
        source_id = f"tg_{channel_name}"

    logger.info("Канал Telegram: %s", channel_name)
    posts = fetch_channel_posts(channel_name, limit)
    if not posts:
        logger.info("  Посты не найдены")
        return {"source": "telegram", "new": 0, "spam": 0, "existing": 0}

    new_for_channel = 0
    spam_for_channel = 0
    existing_for_channel = 0

    for p in posts:
        external_id = f"{channel_name}_{p['message_id']}"
        raw_hash = hashlib.sha256((p["text"] + p["link"]).encode("utf-8")).hexdigest()

        # Спам — не обрабатывается, но попадает в очередь как 'skipped' с причиной:
        # ошибочно отфильтрованный пост можно вернуть через `kb-agent retry <id>`.
        spam_reason = p.get("spam_reason")
        if spam_reason:
            spam_for_channel += 1
            queue_id = state.enqueue(
                source_id=source_id,
                external_id=external_id,
                canonical_url=p["link"],
                title=p["text"][:100],
                raw_text=p["text"],
                raw_hash=raw_hash,
                published_at=p.get("date"),
            )
            if queue_id is not None:
                state.mark_skipped(queue_id, spam_reason)
                logger.info("  Пропущен как спам (%s): %s", external_id, spam_reason)
            continue

        # Проверка на дубликаты в raw_queue (по external_id)
        if state.is_processed(external_id):
            existing_for_channel += 1
            continue

        queue_id = state.enqueue(
            source_id=source_id,
            external_id=external_id,
            canonical_url=p["link"],
            title=p["text"][:100],
            raw_text=p["text"],
            raw_hash=raw_hash,
            published_at=p.get("date"),
        )
        if queue_id is None:
            # Запись уже была в очереди (конфликт external_id или raw_hash)
            existing_for_channel += 1
            continue
        new_for_channel += 1

    logger.info(
        "  Новых: %s, спама: %s, уже было: %s",
        new_for_channel,
        spam_for_channel,
        existing_for_channel,
    )

    return {
        "source": "telegram",
        "new": new_for_channel,
        "spam": spam_for_channel,
        "existing": existing_for_channel,
    }
