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


def _email_body(message: Any) -> str:
    """Текст письма: text/plain часть или весь payload."""
    if message.is_multipart():
        for part in message.walk():
            if part.get_content_type() == "text/plain":
                payload = part.get_payload(decode=True)
                if payload:
                    charset = part.get_content_charset() or "utf-8"
                    return str(payload.decode(charset, errors="replace")).strip()
        return ""
    payload = message.get_payload(decode=True)
    if payload:
        charset = message.get_content_charset() or "utf-8"
        return str(payload.decode(charset, errors="replace")).strip()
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
    folder = mailbox or "INBOX"
    factory = imap_factory or (lambda h: imaplib.IMAP4_SSL(h))
    new_count = 0
    skipped_count = 0
    client = None
    try:
        client = factory(host)
        client.login(user, password)
        client.select(folder, readonly=True)
        _status, data = client.search(None, "ALL")
        all_ids = data[0].split() if data and data[0] else []
        ids = all_ids[-limit:] if limit and limit > 0 else []
        for uid in reversed(ids):
            uid_text = uid.decode("utf-8", errors="replace")
            _status, fetched = client.fetch(uid, "(RFC822)")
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
