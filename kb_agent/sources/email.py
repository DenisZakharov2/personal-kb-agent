"""Сборщик Email (IMAP) — P4-optional roadmap."""

from __future__ import annotations

import hashlib
import imaplib
from collections.abc import Callable
from datetime import timezone
from email import policy
from email.parser import BytesParser
from email.utils import parsedate_to_datetime
from typing import Any

from kb_agent.config import AppConfig
from kb_agent.storage.state import StateManager
from kb_agent.utils.logger import setup_logger

logger = setup_logger("kb_agent.sources.email")


def _decode_payload(payload: bytes, charset: str | None) -> str:
    try:
        return str(payload.decode(charset or "utf-8", errors="replace")).strip()
    except LookupError:
        return str(payload.decode("utf-8", errors="replace")).strip()


def _email_body(message: Any) -> str:
    """Текст письма: text/plain часть, fallback на очищенный text/html (без вложений)."""
    from bs4 import BeautifulSoup

    if message.is_multipart():
        html_fallback = ""
        for part in message.walk():
            if part.get_content_disposition() == "attachment":
                continue
            ctype = part.get_content_type()
            payload = part.get_payload(decode=True)
            if not payload:
                continue
            if ctype == "text/plain":
                return _decode_payload(payload, part.get_content_charset())
            if ctype == "text/html" and not html_fallback:
                raw_html = _decode_payload(payload, part.get_content_charset())
                html_fallback = BeautifulSoup(raw_html, "html.parser").get_text("\n", strip=True)
        return html_fallback
    payload = message.get_payload(decode=True)
    if payload:
        text = _decode_payload(payload, message.get_content_charset())
        if message.get_content_type() == "text/html":
            return BeautifulSoup(text, "html.parser").get_text("\n", strip=True)
        return text
    return str(message.get_payload() or "").strip()


def collect_email_source(
    state: StateManager,
    source_id: str,
    mailbox: str = "INBOX",
    limit: int = 10,
    *,
    config: AppConfig | None = None,
    imap_factory: Callable[[str], Any] | None = None,
) -> dict:
    """Собирает последние письма ящика в raw_queue.

    Параметры подключения — одна учётная запись на приложение
    (KB_EMAIL_IMAP_HOST/USER/PASSWORD); url источника = имя папки.
    """
    host = (getattr(config, "email_imap_host", "") or "").strip() if config else ""
    user = (getattr(config, "email_imap_user", "") or "").strip() if config else ""
    password = (getattr(config, "email_imap_password", "") or "") if config else ""
    if not host or not user or not password:
        return {
            "source": "email",
            "new": 0,
            "skipped": 0,
            "error": "IMAP не настроен: задайте KB_EMAIL_IMAP_HOST/USER/PASSWORD",
        }
    folder = (mailbox or "INBOX").strip()
    if any(ch in folder for ch in ("\r", "\n", "\x00")):
        return {
            "source": "email",
            "new": 0,
            "skipped": 0,
            "error": "Недопустимые управляющие символы в имени IMAP-папки",
        }
    escaped_folder = folder.replace("\\", "\\\\").replace('"', '\\"')
    quoted_folder = f'"{escaped_folder}"' if (" " in folder or '"' in folder or "\\" in folder) else folder
    factory = imap_factory or (lambda h: imaplib.IMAP4_SSL(h, timeout=30))
    new_count = 0
    skipped_count = 0
    client = None
    try:
        client = factory(host)
        client.login(user, password)
        sel_status, _ = client.select(quoted_folder, readonly=True)
        if sel_status != "OK":
            raise RuntimeError(f"IMAP select failed for {folder}: {sel_status}")
        use_uid = callable(getattr(client, "uid", None))
        search_status, data = (
            client.uid("SEARCH", "", "ALL") if use_uid else client.search(None, "ALL")
        )
        if search_status != "OK":
            raise RuntimeError(f"IMAP search failed: {search_status}")
        all_ids = data[0].split() if data and data[0] else []
        ids = all_ids[-limit:] if limit and limit > 0 else []
        for uid in reversed(ids):
            uid_text = uid.decode("utf-8", errors="replace") if isinstance(uid, bytes) else str(uid)
            fetch_status, fetched = (
                client.uid("fetch", uid, "(RFC822)") if use_uid else client.fetch(uid, "(RFC822)")
            )
            if fetch_status != "OK":
                skipped_count += 1
                continue
            raw_bytes = b""
            for item in fetched or []:
                if isinstance(item, tuple) and len(item) > 1 and isinstance(item[1], bytes):
                    raw_bytes = item[1]
                    break
            if not raw_bytes:
                skipped_count += 1
                continue
            message = BytesParser(policy=policy.default).parsebytes(raw_bytes)
            subject = str(message.get("Subject") or "Без темы")
            body = _email_body(message)
            from_header = str(message.get("From") or "")
            text = (f"От: {from_header}\n\n{body}" if from_header else body).strip()
            if not text:
                skipped_count += 1
                continue
            published_at = None
            date_header = message.get("Date")
            if date_header:
                try:
                    published_at = (
                        parsedate_to_datetime(str(date_header)).astimezone(timezone.utc).isoformat()
                    )
                except Exception:  # noqa: BLE001
                    published_at = None
            external_id = f"{folder}:{uid_text}"
            raw_hash = hashlib.sha256((subject + text).encode("utf-8")).hexdigest()
            if state.is_processed(external_id):
                skipped_count += 1
                continue
            queue_id = state.enqueue(
                source_id=source_id,
                external_id=external_id,
                canonical_url=f"imap://{host}/{folder}/{uid_text}",
                title=subject,
                raw_text=text,
                raw_hash=raw_hash,
                published_at=published_at,
            )
            if queue_id is None:
                skipped_count += 1
            else:
                new_count += 1
    except Exception as exc:  # noqa: BLE001
        logger.error("Ошибка сбора email (%s): %s", folder, exc)
        return {
            "source": "email",
            "new": new_count,
            "skipped": skipped_count,
            "error": str(exc),
        }
    finally:
        if client is not None:
            try:
                client.logout()
            except Exception as exc:  # noqa: BLE001
                logger.debug("Ошибка logout IMAP (игнорируется): %s", exc)
    return {"source": "email", "new": new_count, "skipped": skipped_count}
