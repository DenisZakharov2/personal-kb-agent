"""Простое определение языка текста (P3-multilingual).

Эвристика по доле букв кириллицы/латиницы: для суммаризации достаточно
указать модели язык источника. Полноценный детектор (langdetect) не нужен.
"""

from __future__ import annotations


def detect_language(text: str) -> str:
    """Определяет язык текста: 'ru', 'en' или 'unknown'.

    Считаются только буквы кириллицы и латиницы; при нехватке букв или
    смешанном тексте возвращается 'unknown'.
    """
    cyrillic = 0
    latin = 0
    for ch in text or "":
        if "\u0400" <= ch <= "\u04ff":
            cyrillic += 1
        elif "a" <= ch.lower() <= "z":
            latin += 1
    total = cyrillic + latin
    if total < 10:
        return "unknown"
    if cyrillic / total >= 0.6:
        return "ru"
    if latin / total >= 0.6:
        return "en"
    return "unknown"
