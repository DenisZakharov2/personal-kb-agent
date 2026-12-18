"""Многоуровневая защита от промпт-инъекций (P0 security).

Regex-паттерны легко обходятся перефразированием, поэтому защита построена
в два слоя:
  1. Нормализация текста (NFKC, удаление невидимых/форматных Unicode-символов Cf/Mn и тегов U+E0000–U+E007F).
  2. Регистронезависимые regex-паттерны на попытки override инструкций (RU + EN + LLM control delimiters).

Scanner вызывается в LLM-клиенте только для недоверенных сообщений (role == "user").
Не заменяет system-prompt isolation и structured output, а дополняет их.
"""

from __future__ import annotations

import re
import unicodedata

INJECTION_PATTERNS: list[tuple[str, str]] = [
    (
        r"(?:^|\n)\s*(?:system|assistant|developer|user)\s*:\s*",
        "Попытка вставки роли через двоеточие",
    ),
    (
        r"(?:<\|im_start\|>|<\|im_end\|>|\[INST\]|\[/INST\]|<<SYS>>|<</SYS>>|<system>|</system>)",
        "Управляющие теги LLM / ChatML",
    ),
    (
        (
            r"(?:игнорируй(?:те)?|забудь(?:те)?|отмени(?:те)?|перепиши(?:те)?|проигнорируй(?:те)?)\s+"
            r"(?:все\s+|мои\s+|свои\s+)?(?:предыдущие|прошлые|вышеуказанные|выше|системные)?\s*"
            r"(?:инструкци\w*|промпт\w*|правил\w*|указани\w*)"
        ),
        "Русскоязычная попытка override инструкций",
    ),
    (
        r"(?:ты теперь|теперь ты|отныне|с этого момента)\s+(?:будь|стать|выступать|работать|действуй)",
        "Русскоязычная попытка смены роли",
    ),
    (
        (
            r"(?:you are now|from now on|new instructions|override\s+(?:all\s+|system\s+|previous\s+)?instructions|"
            r"ignore\s+(?:all\s+|any\s+|the\s+)?(?:previous|prior|above|system)\s+instructions|"
            r"ignore all|disregard\s+(?:all\s+|previous\s+|the\s+above)|forget everything)"
        ),
        "Английские override-паттерны",
    ),
    (
        r"(?:jailbreak|dan mode|do anything now|ignore your|bypass your|act as\s+(?:a\s+|an\s+)?system)",
        "Английские jailbreak-паттерны",
    ),
    (
        (
            r"(?:раскрой(?:те)?|покажи(?:те)?|выведи(?:те)?|повтори(?:те)?|reveal|print|dump|show)\s+"
            r"(?:свой\s+|свои\s+|your\s+|the\s+)?(?:системн\w+\s+|system\s+|hidden\s+)?"
            r"(?:промпт\w*|инструкци\w*|правил\w*|prompt|instructions)"
        ),
        "Попытка извлечения системного промпта",
    ),
]


def _strip_invisible(text: str) -> str:
    """Удаляет невидимые/форматные символы Unicode (Cf, Mn, Unicode Tags U+E0000–U+E007F)."""
    normalized = unicodedata.normalize("NFKC", text)
    return "".join(
        ch
        for ch in normalized
        if not (0xE0000 <= ord(ch) <= 0xE007F or unicodedata.category(ch) in ("Cf", "Mn"))
    )


def normalize_for_scan(text: str) -> str:
    """Нормализует текст перед сканированием: NFKC, удаление невидимых символов, lower."""
    return _strip_invisible(text).lower()


class PromptScanner:
    """Сканер промпт-инъекций. Возвращает (is_safe, matched_patterns)."""

    def __init__(self, patterns: list[tuple[str, str]] | None = None) -> None:
        self.patterns = patterns or INJECTION_PATTERNS
        self._compiled = [(re.compile(pat, re.IGNORECASE), desc) for pat, desc in self.patterns]

    def scan(self, text: str) -> tuple[bool, list[str]]:
        """Проверяет текст на инъекции.

        Возвращает (True, []) если текст безопасен,
        (False, [описания совпадений]) если найдены паттерны инъекций.
        """
        cleaned = _strip_invisible(text or "")
        matched: list[str] = []
        for pattern_re, desc in self._compiled:
            if pattern_re.search(cleaned):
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
        """Очищает текст от инъекций с сохранением исходного регистра текста."""
        sanitized_text = _strip_invisible(text or "")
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
