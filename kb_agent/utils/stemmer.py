"""Лёгкий стеммер RU/EN для поисковых запросов (P4-optional).

Полноценный Porter's Russian стеммер не тянем зависимостью: для FTS5
используется префиксный поиск по обрезанной основе (`"нейросет"*` находит
«нейросети», «нейросеть», «нейросетей»). Индекс при этом не меняется —
стеммится только запросная сторона, поэтому содержимое заметок не портится.
"""

from __future__ import annotations

# Окончания от длинных к коротким; основа должна остаться >= 3 символов.
_RU_ENDINGS = (
    "ого",
    "его",
    "ому",
    "ему",
    "ыми",
    "ими",
    "ах",
    "ях",
    "ов",
    "ев",
    "ам",
    "ям",
    "ом",
    "ем",
    "ах",
    "ой",
    "ей",
    "ый",
    "ий",
    "ая",
    "яя",
    "ое",
    "ее",
    "ие",
    "ые",
    "ую",
    "юю",
    "ть",
    "ти",
    "ешь",
    "ет",
    "ем",
    "ете",
    "ут",
    "ют",
    "ат",
    "ят",
    "ать",
    "ять",
    "ить",
    "ыть",
    "ть",
    "ся",
    "сь",
    "а",
    "я",
    "е",
    "ё",
    "и",
    "ы",
    "у",
    "ю",
    "о",
    "ь",
)
_EN_ENDINGS = ("ingly", "edly", "ing", "edly", "ed", "es", "ly", "s")


def _stem_ru(word: str) -> str:
    for ending in _RU_ENDINGS:
        if word.endswith(ending) and len(word) - len(ending) >= 3:
            return word[: -len(ending)]
    return word


def _stem_en(word: str) -> str:
    for ending in _EN_ENDINGS:
        if word.endswith(ending) and len(word) - len(ending) >= 3:
            stem = word[: -len(ending)]
            # running -> runn (prefix всё равно найдёт), но лучше базовая форма
            if len(stem) >= 2 and stem[-1] == stem[-2] and ending in ("ing", "ed"):
                stem = stem[:-1]
            return stem
    return word


def stem_word(word: str) -> str:
    """Основа слова: русское или английское отбрасывание окончаний."""
    lowered = (word or "").lower()
    if len(lowered) <= 3 or "-" in lowered:
        return lowered
    if any("\u0400" <= ch <= "\u04ff" for ch in lowered):
        return _stem_ru(lowered)
    return _stem_en(lowered)
