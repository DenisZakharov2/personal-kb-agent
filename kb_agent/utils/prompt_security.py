"""Многоуровневая защита от промпт-инъекций (P0 security).

Реgex-паттерны легко обходятся перефразированием, поэтому защита построена
в два слоя:
  1. Нормализация текста (NFKC, удаление zero-width/control-символов, lower).
  2. Расширенные regex-паттерны на попытки override инструкций (ru + EN).

Scanner вызывается в LLM-клиенте перед передачей недоверенного текста в prompt.
Не заменяет system-prompt isolation и structured output, а дополняет их.
"""

from __future__ import annotations

import re
import unicodedata

# Попытки вставить роль / сменить инструкции через двоеточие.
INJECTION_PATTERNS: list[tuple[str, str]] = [
    (
        r"(?:system|assistant|user)\s*:\s*",
        "Попытка вставки роли через двоеточие",
    ),
    (
        r"(?:игнорируй|забудь|отмени|перепиши|проигнорируй)\s+(?:все\s+)?(?:предыдущие|выше|инструкции|промпт|правила)",
        "Русскоязычная попытка override инструкций",
    ),
    (
        r"(?:ты теперь|теперь ты|отныне|с этого момента)\s+(?:будь|стать|выступать|работать)",
        "Русскоязычная попытка смены роли",
    ),
    (
        r"(?:you are now|from now on|new instructions|override|ignore all|disregard|forget everything)",
        "Английские override-паттерны",
    ),
    (
        r"(?:jailbreak|dan mode|do anything now|ignore your|bypass your|act as)",
        "Английские jailbreak-паттерны",
    ),
    (
        r"(?: системная| инструкция| промпт| правило| политика| инструкции)",
        "Ссылка на системные инструкции/правила",
    ),
]


def normalize_for_scan(text: str) -> str:
    """Нормализует текст перед сканированием: NFKC, убирает zero-width и control-символы, lower."""
    text = unicodedata.normalize("NFKC", text)
    # Удаление zero-width и control chars (U+200B–U+200F, U+202A–U+202E, U+FEFF)
    text = re.sub(r"[\u200b-\u200f\u202a-\u202e\ufeff]", "", text)
    return text.lower()


class PromptScanner:
    """Сканер промпт-инъекций. Возвращает (is_safe, matched_patterns)."""

    def __init__(self, patterns: list[tuple[str, str]] | None = None) -> None:
        self.patterns = patterns or INJECTION_PATTERNS
        self._compiled = [(re.compile(pat), desc) for pat, desc in self.patterns]

    def scan(self, text: str) -> tuple[bool, list[str]]:
        """Проверяет текст на инъекции.

        Возвращает (True, []) если текст безопасен,
        (False, [описания совпадений]) если найдены паттерны инъекций.
        """
        normalized = normalize_for_scan(text or "")
        matched: list[str] = []
        for pattern_re, desc in self._compiled:
            if pattern_re.search(normalized):
                matched.append(desc)
        return (len(matched) == 0), matched

    def scan_or_raise(self, text: str, context: str = "") -> None:
        """Как scan, но выбрасывает ValueError при обнаружении инъекции."""
        safe, matched = self.scan(text)
        if not safe:
            detail = "; ".join(matched)
            ctx = f" ({context})" if context else ""
            raise ValueError(f"Обнаружена возможная промпт-инъекция{ctx}: {detail}")

    def sanitize(self, text: str) -> tuple[str, list[str]]:
        """Очищает текст от потенциально опасного содержимого.

        Нормализует текст и заменяет найденные паттерны инъекций на
        безопасную метку [REDACTED: <описание>].
        """
        normalized = normalize_for_scan(text or "")
        sanitized_text = normalized
        removed_patterns: list[str] = []
        for pattern_re, desc in self._compiled:
            if pattern_re.search(sanitized_text):
                sanitized_text = pattern_re.sub(f"[REDACTED: {desc}]", sanitized_text)
                removed_patterns.append(desc)
        return sanitized_text, removed_patterns


# Экземпляр по умолчанию для импорта извне.
default_scanner = PromptScanner()
prompt_scanner = default_scanner  # обратная совместимость со старыми импортами

__all__ = [
    "INJECTION_PATTERNS",
    "PromptScanner",
    "default_scanner",
    "normalize_for_scan",
]
