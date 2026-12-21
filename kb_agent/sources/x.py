"""Сборщик X (Twitter) через публичный syndication endpoint — P4-optional.

Ограничение бесплатного доступа: источник — один твит по URL
(https://x.com/<user>/status/<id>); лента профиля без API-ключа недоступна,
поэтому несколько твитов добавляются несколькими источниками типа x.
"""

from __future__ import annotations

import hashlib
import json
import re
from datetime import datetime, timezone

import httpx

from kb_agent.storage.state import StateManager
from kb_agent.utils.logger import setup_logger
from kb_agent.utils.net_security import safe_fetch_bytes

logger = setup_logger("kb_agent.sources.x")

_TWEET_ID_RE = re.compile(r"status(?:es)?/(\d+)")
_SYNDICATION_URL = "https://cdn.syndication.twimg.com/tweet-result?id={tweet_id}&token=a"


def extract_tweet_id(url: str) -> str | None:
    """ID твита из URL вида x.com/<user>/status/<id>."""
    match = _TWEET_ID_RE.search(url or "")
    return match.group(1) if match else None


def _parse_twitter_date(value: str | None) -> str | None:
    if not value:
        return None
    try:
        parsed = datetime.strptime(value, "%a %b %d %H:%M:%S %z %Y")
        return parsed.astimezone(timezone.utc).isoformat()
    except ValueError:
        return None


def collect_x_source(
    state: StateManager,
    source_id: str,
    url: str,
    limit: int = 1,
    *,
    transport: httpx.BaseTransport | None = None,
) -> dict:
    """Скачивает один твит по URL и пишет его текст в raw_queue."""
    _ = limit
    tweet_id = extract_tweet_id(url)
    if not tweet_id:
        return {
            "source": "x",
            "new": 0,
            "skipped": 0,
            "error": f"Не найден ID твита в URL: {url}",
        }
    try:
        body, _final_url, encoding = safe_fetch_bytes(
            _SYNDICATION_URL.format(tweet_id=tweet_id),
            timeout=30.0,
            transport=transport,
        )
        data = json.loads(body.decode(encoding or "utf-8"))
    except Exception as exc:  # noqa: BLE001
        logger.error("Ошибка загрузки твита %s: %s", tweet_id, exc)
        return {"source": "x", "new": 0, "skipped": 0, "error": str(exc)}

    text = str(data.get("text") or "").strip()
    if not text:
        return {"source": "x", "new": 0, "skipped": 1, "error": "пустой текст твита"}
    user = data.get("user") or {}
    screen_name = str(user.get("screen_name") or "")
    author_line = f"\n\nАвтор: @{screen_name}" if screen_name else ""
    title = f"Твит @{screen_name}" if screen_name else "Твит"
    canonical_url = f"https://x.com/{screen_name}/status/{tweet_id}" if screen_name else url
    published_at = _parse_twitter_date(data.get("created_at"))
    raw_hash = hashlib.sha256((title + text).encode("utf-8")).hexdigest()
    if state.is_processed(canonical_url):
        return {"source": "x", "new": 0, "skipped": 1}
    queue_id = state.enqueue(
        source_id=source_id,
        external_id=canonical_url,
        canonical_url=canonical_url,
        title=title,
        raw_text=text + author_line,
        raw_hash=raw_hash,
        published_at=published_at,
    )
    if queue_id is None:
        return {"source": "x", "new": 0, "skipped": 1}
    return {"source": "x", "new": 1, "skipped": 0}
