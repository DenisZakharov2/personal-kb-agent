"""Relevance Gate (Этап 5).

Оценка сырого материала по user_profile.yaml (соответствие целям,
отсечение рекламы/воды). Пропуск помечается как 'skipped' с причиной.

Scoring (P2-03):
- Оценивается ``лучшее совпадение``: для каждой темы профиля считается
  доля её токенов, найденных в тексте (0.0 - 1.0), и берётся максимум.
  Так одна сильная совпавшая тема даёт высокий скор независимо от
  общего числа тем в профиле (ранее считалась доля всех тем, и при 4+
  темах одно совпадение давало < 0.3 и материал отбрасывался).
- goal и tasks из профиля тоже участвуют в оценке.
- Порог настраивается через ``profile['relevance_threshold']``
  (по умолчанию 0.3).
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass

from kb_agent.utils.spam import SPAM_PATTERNS

logger = logging.getLogger(__name__)

_WORD_RE = re.compile(r"[а-яёa-z0-9]{2,}", re.IGNORECASE)

# Русские и английские стоп-слова (союзы, предлоги, частицы, местоимения)
STOP_WORDS = {
    # Союзы
    "и",
    "или",
    "но",
    "а",
    "да",
    "либо",
    "ни",
    "то",
    "же",
    "бы",
    "б",
    "ли",
    "ль",
    # Предлоги
    "в",
    "во",
    "на",
    "с",
    "со",
    "к",
    "ко",
    "по",
    "из",
    "за",
    "от",
    "до",
    "для",
    "про",
    "о",
    "об",
    "обо",
    "при",
    "через",
    "над",
    "под",
    "перед",
    "после",
    "между",
    "около",
    "возле",
    "вокруг",
    "без",
    "вместо",
    "кроме",
    "как",
    "будто",
    "словно",
    "ибо",
    "дабы",
    "пока",
    "едва",
    "лишь",
    "только",
    "уж",
    "не",
    "нет",
    "всего",
    "всех",
    "вся",
    "все",
    "всё",
    # Местоимения
    "этот",
    "эта",
    "это",
    "эти",
    "тот",
    "та",
    "те",
    "мой",
    "твой",
    "свой",
    "наш",
    "ваш",
    "их",
    "её",
    "его",
    "кто",
    "что",
    "который",
    "какой",
    "чей",
    "где",
    "куда",
    "откуда",
    "когда",
    "сколько",
    "такой",
    "столько",
    "весь",
    "всякий",
    "любой",
    "другой",
    "иной",
    "самый",
    "каждый",
    "никто",
    "ничто",
    "никакой",
    "ничей",
    "некого",
    "нечего",
    "некакой",
    "нечей",
    "кое-кто",
    "кое-что",
    "кое-какой",
    "кое-чей",
    "какой-то",
    "чей-то",
    "какой-нибудь",
    "чей-нибудь",
    "какой-либо",
    "чей-либо",
    # Английские стоп-слова
    "and",
    "or",
    "but",
    "the",
    "in",
    "on",
    "to",
    "for",
    "of",
    "with",
    "a",
    "an",
    "is",
    "are",
    "was",
    "were",
    "be",
    "been",
    "have",
    "has",
    "had",
    "do",
    "does",
    "did",
    "will",
    "would",
    "could",
    "should",
    "may",
    "might",
    "must",
    "as",
    "at",
    "by",
    "from",
    "up",
    "down",
    "out",
    "off",
    "over",
    "under",
    "again",
    "further",
    "then",
    "once",
    "here",
    "there",
    "when",
    "where",
    "why",
    "how",
    "all",
    "any",
    "both",
    "each",
    "few",
    "more",
    "most",
    "other",
    "some",
    "such",
    "no",
    "nor",
    "not",
    "only",
    "own",
    "same",
    "so",
    "than",
    "too",
    "very",
    "can",
    "just",
    "don",
    "now",
}

DEFAULT_THRESHOLD = 0.3


@dataclass
class RelevanceResult:
    """Результат проверки релевантности."""

    relevant: bool
    reason: str
    score: float  # 0.0 - 1.0


class RelevanceGate:
    """Оценивает сырой материал на релевантность профилю пользователя."""

    def __init__(self, profile: dict, embedding_engine=None) -> None:  # type: ignore[no-untyped-def]
        if not isinstance(profile, dict):
            raise TypeError("профиль должен быть словарём")

        self.profile = profile
        self.embedding_engine = embedding_engine

        topics = profile.get("topics", [])
        if not isinstance(topics, list):
            raise TypeError("profile['topics'] должен быть списком")
        self.topics = [str(t).lower().strip() for t in topics if str(t).strip()]

        self.goal = str(profile.get("goal", "")).lower().strip()
        self.tasks = str(profile.get("tasks", "")).lower().strip()

        try:
            self.threshold = float(profile.get("relevance_threshold", DEFAULT_THRESHOLD))
        except (TypeError, ValueError):
            self.threshold = DEFAULT_THRESHOLD
        self.threshold = max(0.0, min(1.0, self.threshold))

    # ---- helpers ----

    @staticmethod
    def _tokens(text: str) -> set[str]:
        """Нормализует текст во множество стеммированных токенов.

        Исключает стоп-слова (союзы, предлоги) и слишком короткие токены;
        стемминг RU/EN (utils.stemmer) связывает формы одного слова.
        """
        from kb_agent.utils.stemmer import stem_word

        tokens = _WORD_RE.findall(text or "")
        return {stem_word(t) for t in tokens if t not in STOP_WORDS}

    @staticmethod
    def _coverage(query_tokens: set[str], text_tokens: set[str]) -> float:
        """Доля токенов запроса, найденных в тексте (0.0 - 1.0)."""
        if not query_tokens:
            return 0.0
        return len(query_tokens & text_tokens) / len(query_tokens)

    def _topic_score(self, text_tokens: set[str]) -> float:
        """Лучшее покрытие любой темы профиля токенами текста (0.0 - 1.0)."""
        if not self.topics:
            return 0.0
        return max(
            (self._coverage(self._tokens(t), text_tokens) for t in self.topics),
            default=0.0,
        )

    def _goal_task_score(self, text_tokens: set[str]) -> float:
        """Лучшее покрытие goal/tasks профиля токенами текста (0.0 - 1.0)."""
        parts = [p for p in (self.goal, self.tasks) if p]
        if not parts:
            return 0.0
        return max(
            (self._coverage(self._tokens(p), text_tokens) for p in parts),
            default=0.0,
        )

    # ---- public API ----

    def check(self, raw_text: str, title: str = "") -> RelevanceResult:
        """Проверяет сырой материал на релевантность.

        Возвращает RelevanceResult с флагом relevant, причиной и score.
        """
        text = (title + " " + raw_text).lower()
        text_tokens = self._tokens(text)

        # 1. Спам-паттерны — всегда пропускаем (проверка по границам слов)
        if SPAM_PATTERNS.search(text):
            return RelevanceResult(
                relevant=False,
                reason="спам: обнаружен спам-паттерн",
                score=0.0,
            )

        # 2. Если профиль не задан — считаем релевантным
        if not self.topics and not self.goal and not self.tasks:
            return RelevanceResult(
                relevant=True,
                reason="профиль не задан, материал принят",
                score=0.5,
            )

        # 3. Лучшее совпадение по темам профиля (не доля всех тем)
        topic_score = self._topic_score(text_tokens)

        # 4. Лучшее совпадение по goal / tasks
        goal_task_score = self._goal_task_score(text_tokens)

        # Итоговый скор — максимум из тематического и goal/tasks.
        score = max(topic_score, goal_task_score)

        # P4: embedding-boost — семантическое сходство с профилем спасает
        # парафразы без ключевых слов; keyword-проход не ухудшаем (max).
        embedding_note = ""
        engine = self.embedding_engine
        if engine is not None:
            try:
                if engine.is_available():
                    from kb_agent.core.embeddings import _cosine_similarity

                    profile_text = " ".join(p for p in (self.goal, self.tasks, *self.topics) if p)
                    profile_vec = engine.embed(profile_text)
                    text_vec = engine.embed(text)
                    if profile_vec is not None and text_vec is not None:
                        cosine = max(
                            0.0,
                            _cosine_similarity(profile_vec.embedding, text_vec.embedding),
                        )
                        combined = 0.5 * score + 0.5 * cosine
                        if combined > score:
                            score = combined
                            embedding_note = f", embedding cosine={cosine:.2f}"
            except Exception as exc:  # noqa: BLE001 - эмбеддинг не должен ронять гейт
                logger.debug("Embedding-boost в Relevance Gate пропущен: %s", exc)

        # 5. Порог релевантности (настраиваемый)
        if score >= self.threshold:
            return RelevanceResult(
                relevant=True,
                reason=f"соответствует профилю ({score:.0%}{embedding_note})",
                score=score,
            )
        elif score >= self.threshold / 2:
            return RelevanceResult(
                relevant=False,
                reason=f"слабое соответствие профилю ({score:.0%})",
                score=score,
            )
        else:
            return RelevanceResult(
                relevant=False,
                reason="не соответствует профилю пользователя",
                score=score,
            )
