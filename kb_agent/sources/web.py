"""Сборщик web-страниц (P3): извлекает основной текст статьи по URL.

Лёгкая альтернатива readability/trafilatura на уже имеющихся зависимостях
(httpx + beautifulsoup4): убирает мусорные теги, выбирает <article>/<main>,
иначе — тело страницы; заголовок/автор/дата берутся из meta-тегов.
"""

from __future__ import annotations

import hashlib
import re
from datetime import datetime, timezone

import httpx
from bs4 import BeautifulSoup, Tag

from kb_agent.storage.state import StateManager
from kb_agent.utils.logger import setup_logger
from kb_agent.utils.net_security import UnsafeURLError, safe_fetch_bytes

logger = setup_logger("kb_agent.sources.web")

_USER_AGENT = "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 Chrome/120 Safari/537.36"
_NOISE_TAGS = ("script", "style", "nav", "header", "footer", "aside", "form", "noscript", "iframe")
_WS_RE = re.compile(r"\s+")


def _meta(soup: BeautifulSoup, *names: str) -> str | None:
    for name in names:
        tag = soup.find("meta", attrs={"property": name}) or soup.find("meta", attrs={"name": name})
        if tag is not None:
            content = tag.get("content")
            if content and str(content).strip():
                return str(content).strip()
    return None


def _clean_text(element: Tag) -> str:
    """Текст элемента: абзацы построчно, пустые строки схлопываются."""
    for noise in element.find_all(list(_NOISE_TAGS)):
        noise.decompose()
    parts: list[str] = []
    for paragraph in element.find_all(["p", "h2", "h3", "li", "blockquote"]):
        text = _WS_RE.sub(" ", paragraph.get_text(" ", strip=True)).strip()
        if text and (not parts or parts[-1] != text):
            parts.append(text)
    if not parts:
        raw = _WS_RE.sub(" ", element.get_text(" ", strip=True)).strip()
        return raw
    return "\n\n".join(parts)


def extract_web_page(html: str, url: str) -> dict:
    """Извлекает title/author/published_at/text из HTML страницы."""
    soup = BeautifulSoup(html or "", "html.parser")
    title = (
        _meta(soup, "og:title", "twitter:title")
        or (soup.title.get_text(strip=True) if soup.title else None)
        or url
    )
    author = _meta(soup, "author", "article:author")
    published = _meta(soup, "article:published_time", "date", "publish_date", "pubdate")
    time_tag = soup.find("time", attrs={"datetime": True})
    if not published and time_tag is not None:
        published = str(time_tag.get("datetime"))
    container = soup.find("article") or soup.find("main") or soup.body or soup
    text = _clean_text(container)
    return {
        "title": _WS_RE.sub(" ", str(title)).strip() or url,
        "author": author,
        "published_at": published,
        "text": text,
        "url": url,
    }


def collect_web_source(
    state: StateManager,
    source_id: str,
    url: str,
    limit: int = 1,
    *,
    transport: httpx.BaseTransport | None = None,
) -> dict:
    """Скачивает страницу (limit не используется: источник — один URL)
    и пишет извлечённый текст в raw_queue.
    """
    _ = limit
    try:
        raw_bytes, final_url, encoding = safe_fetch_bytes(
            url,
            timeout=30.0,
            headers={"User-Agent": _USER_AGENT},
            transport=transport,
        )
        html = raw_bytes.decode(encoding or "utf-8", errors="replace")
    except (httpx.HTTPError, UnsafeURLError) as exc:
        logger.error("Ошибка загрузки web-страницы %s: %s", url, exc)
        return {"source": "web", "new": 0, "skipped": 0, "error": str(exc)}

    page = extract_web_page(html, final_url)
    text = str(page["text"] or "")
    if not text.strip():
        logger.warning("Web-страница %s не содержит извлекаемого текста", url)
        return {"source": "web", "new": 0, "skipped": 1, "error": "пустой текст страницы"}

    title = str(page["title"])
    raw_hash = hashlib.sha256((title + text).encode("utf-8")).hexdigest()
    if state.is_processed(final_url):
        return {"source": "web", "new": 0, "skipped": 1}

    published_at = page.get("published_at")
    published_iso: str | None = None
    if published_at:
        try:
            parsed_dt = datetime.fromisoformat(str(published_at).replace("Z", "+00:00"))
            if parsed_dt.tzinfo is None:
                parsed_dt = parsed_dt.replace(tzinfo=timezone.utc)
            published_iso = parsed_dt.astimezone(timezone.utc).isoformat()
        except ValueError:
            published_iso = str(published_at)
    author_suffix = f"\n\nАвтор: {page['author']}" if page.get("author") else ""
    queue_id = state.enqueue(
        source_id=source_id,
        external_id=final_url,
        canonical_url=final_url,
        title=title,
        raw_text=text + author_suffix,
        raw_hash=raw_hash,
        published_at=published_iso,
    )
    if queue_id is None:
        return {"source": "web", "new": 0, "skipped": 1}
    return {"source": "web", "new": 1, "skipped": 0}
