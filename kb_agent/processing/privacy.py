"""Политика приватности при работе с внешним LLM (раздел 6.2 документации).

Модуль реализует заявленные, но ранее не работавшие настройки:

- ``KB_LOCAL_PROCESSING_MODE=true`` — запрет отправки данных внешнему LLM;
  разрешены только локальные провайдеры (Ollama/локальный endpoint).
- ``KB_REDACT_FIELDS`` — список чувствительных полей (email, phone, canonical_url, …),
  которые вырезаются из текста запроса к внешнему LLM.
- ``KB_REDACT_SOURCES`` — список ``source_id``, контент которых не отправляется
  внешнему LLM вообще.

Локальные провайдеры (данные не покидают машину) не требуют ни redaction полей,
 ни исключения источников — иначе локальная база знаний теряла бы полезные данные.
"""

from __future__ import annotations

import functools
import ipaddress
import re
from dataclasses import dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:  # pragma: no cover - только для типизации
    from kb_agent.config import AppConfig

# Провайдеры, работающие локально (данные не покидают машину).
LOCAL_PROVIDERS = ("ollama", "local")

# Хосты, которые считаются локальными для провайдера «custom» и локальных провайдеров.
LOOPBACK_HOSTS = ("localhost", "127.0.0.1", "::1")

# Маркер, который вставляется вместо удалённого значения.
REDACTION_MARKER = "[REDACTED]"

# Регулярные выражения для известных имён полей.
_PHONE_RE = re.compile(
    r"(?<![\w.])(?:\+?\d{1,3}[\s\-]?)?(?:\(\d{2,4}\)|\d{2,4})[\s\-]\d{2,4}[\s\-]\d{2,4}(?:[\s\-]\d{2,4})?(?![\w.])"
)
_FIELD_PATTERNS: dict[str, re.Pattern[str]] = {
    "email": re.compile(r"[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}"),
    "mail": re.compile(r"[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}"),
    "phone": _PHONE_RE,
    "телефон": _PHONE_RE,
    "url": re.compile(r"https?://[^\s<>\"'`)\]]+"),
    "canonical_url": re.compile(r"https?://[^\s<>\"'`)\]]+"),
    "username": re.compile(r"(?<![\w@])@[A-Za-z0-9_]{4,}"),
    "telegram_id": re.compile(r"(?<![\w@])@[A-Za-z0-9_]{4,}"),
    "secret": re.compile(
        r"(?:\bsk-[A-Za-z0-9_\-]{12,}|\bAKIA[0-9A-Z]{16}\b|\bAIza[0-9A-Za-z_\-]{35}\b|"
        r"-----BEGIN [A-Z ]+PRIVATE KEY-----[\s\S]*?-----END [A-Z ]+PRIVATE KEY-----)"
    ),
    "token": re.compile(
        r"(?:\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9_]{10,}|\bxox[baprs]-[A-Za-z0-9\-]{10,}|"
        r"\beyJ[A-Za-z0-9_\-]{10,}\.[A-Za-z0-9_\-]{10,}\.[A-Za-z0-9_\-]{10,}|"
        r"\b\d{8,10}:[A-Za-z0-9_\-]{35}\b)"
    ),
    "password": re.compile(
        r"""(?i)\b(?:password|passwd|пароль)\b\s*[:=]\s*(?:"[^"]+"|'[^']+'|\S+)"""
    ),
}


@functools.lru_cache(maxsize=128)
def _generic_field_pattern(name: str) -> re.Pattern[str]:
    """Резервный шаблон для неизвестного имени поля (кэшируется)."""
    return re.compile(rf"(?im)^.*\b{re.escape(name)}\b.*$")


def _split_csv(value: str | None) -> tuple[str, ...]:
    """Разбирает список через запятую в кортеж нормализованных значений."""
    if not value:
        return ()
    return tuple(part.strip().lower() for part in value.split(",") if part.strip())


def is_loopback_url(base_url: str | None) -> bool:
    """Проверяет, что URL использует http/https и указывает строго на loopback."""
    if not base_url:
        return False
    from urllib.parse import urlparse

    try:
        parsed = urlparse(base_url.strip())
    except ValueError:
        return False
    if parsed.scheme not in ("http", "https"):
        return False
    host = (parsed.hostname or "").lower()
    if not host:
        return False
    if host == "localhost":
        return True
    try:
        ip = ipaddress.ip_address(host)
        if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
            ip = ip.ipv4_mapped
        return ip.is_loopback
    except ValueError:
        return False


@dataclass(frozen=True)
class Redactor:
    """Редактирование чувствительных данных перед отправкой во внешний LLM."""

    fields: tuple[str, ...] = ()
    sources: tuple[str, ...] = ()

    @classmethod
    def from_config(cls, config: AppConfig) -> Redactor:
        """Собирает редактор из настроек приложения."""
        return cls(
            fields=_split_csv(getattr(config, "redact_fields", "")),
            sources=_split_csv(getattr(config, "redact_sources", "")),
        )

    @property
    def has_fields(self) -> bool:
        return bool(self.fields)

    @property
    def has_sources(self) -> bool:
        return bool(self.sources)

    def redact_text(self, text: str) -> str:
        """Вырезает чувствительные значения из текста.

        Для известных имён полей используются точные регулярные выражения,
        для неизвестных — резервный шаблон «строка с упоминанием поля».
        """
        if not text or not self.fields:
            return text
        result = text
        for name in self.fields:
            pattern = _FIELD_PATTERNS.get(name)
            if pattern is None:
                pattern = _generic_field_pattern(name)
            result = pattern.sub(f"{REDACTION_MARKER}:{name}", result)
        return result

    def is_source_redacted(self, source_id: str | None) -> bool:
        """Проверяет, что источник исключён политикой redaction."""
        if not source_id or not self.sources:
            return False
        return source_id.strip().lower() in self.sources


def is_local_provider(provider: str | None, base_url: str | None = None) -> bool:
    """Определяет, работает ли провайдер локально (данные не покидают машину)."""
    name = (provider or "").strip().lower()
    if name in LOCAL_PROVIDERS:
        if base_url and base_url.strip():
            return is_loopback_url(base_url)
        return True
    if name == "custom":
        return is_loopback_url(base_url)
    return False
