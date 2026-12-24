"""Суммаризация и структурированный JSON-вывод LLMClient (выделено в v0.8.0)."""

from __future__ import annotations

import json
import time

from pydantic import ValidationError

from kb_agent.config import get_prompt_text
from kb_agent.processing.llm_client.base import LLMClientBase
from kb_agent.processing.llm_client.models import (
    SUMMARIZE_CHUNK_THRESHOLD,
    LLMResponse,
    SummaryData,
    _extract_json_block,
    _split_for_summarize,
)
from kb_agent.utils.logger import setup_logger

logger = setup_logger("kb_agent.processing.llm_client")


class LLMSummarizeMixin(LLMClientBase):
    """summarize / summarize_structured с валидацией темы и map-reduce."""

    def summarize(
        self,
        raw_text: str,
        source_type: str,
        source_name: str,
        topics: list[str] | None = None,
        system_prompt: str | None = None,
    ) -> LLMResponse:
        """Суммаризирует сырой текст в структурированную заметку."""
        if self.is_source_excluded(source_name):
            logger.warning(
                "Источник %s исключён политикой redaction (KB_REDACT_SOURCES) — "
                "запрос к LLM не выполняется.",
                source_name,
            )
            self.last_response = LLMResponse(
                text="",
                model=self.model,
                prompt_tokens=0,
                completion_tokens=0,
                latency_ms=0.0,
                error=f"источник {source_name} исключён политикой redaction",
            )
            return self.last_response

        topics_hint = ""
        if topics:
            topics_hint = (
                "\n\nТемы, интересующие пользователя (поле «Тема» должно быть одной из них "
                "или «Общее»): " + ", ".join(topics)
            )
        if system_prompt is None:
            system_prompt = (
                "Вы — опытный редактор базы знаний. Ваша задача — прочитать сырой текст "
                "из источника (Telegram или YouTube) и превратить его в структурированную "
                "заметку для Obsidian. Отвечайте ТОЛЬКО на русском языке.\n\n"
                "Формат ответа:\n"
                "1. Заголовок (краткий, по сути)\n"
                "2. Суть (2-3 предложения)\n"
                "3. Ключевые идеи (список с маркерами)\n"
                "4. Инструменты и ресурсы (упомянутые сервисы, библиотеки, книги)\n"
                "5. Практические выводы (что можно применить)\n"
                "6. Теги (через запятую)\n"
                "7. Тема (одна тема из списка тем пользователя или «Общее»)\n\n"
                "Не придумывайте фактов, которых нет в тексте. Если информации мало — "
                "честно укажите это. Не выходите за рамки предоставленного текста."
                f"{topics_hint}"
            )
        user_prompt = (
            f"Источник: {source_type} ({source_name})\n\n"
            f"Текст:\n{raw_text}\n\n"
            "Напишите структурированную заметку согласно формату выше."
        )

        messages = [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_prompt},
        ]
        return self.complete(messages)

    def summarize_structured(
        self,
        raw_text: str,
        source_type: str,
        source_name: str,
        topics: list[str] | None = None,
        system_prompt: str | None = None,
    ) -> SummaryData:
        """Суммаризирует текст в структурированный результат по JSON-схеме.

        Модель просится вернуть JSON по схеме ``SummaryData`` (заголовок,
        содержимое, теги, тема). Ответ парсится и валидируется через Pydantic;
        при невалидной схеме запрос повторяется до ``max_retries``.
        Тема валидируется против тем профиля: если модель вернула тему,
        отсутствующую в профиле, подбирается ближайшая или ``Общее``.

        Возвращает ``SummaryData`` (при полном отказе — заготовку с темой
        ``Общее`` и пустым содержимым), чтобы конвейер мог продолжить работу.
        """
        topics = topics or []
        if self.is_source_excluded(source_name):
            logger.warning(
                "Источник %s исключён политикой redaction (KB_REDACT_SOURCES) — "
                "запрос к LLM не выполняется.",
                source_name,
            )
            self.last_response = LLMResponse(
                text="",
                model=self.model,
                prompt_tokens=0,
                completion_tokens=0,
                latency_ms=0.0,
                error=f"источник {source_name} исключён политикой redaction",
            )
            return SummaryData(topic=self._validate_topic("Общее", topics))
        from kb_agent.utils.language import detect_language

        detected_language = detect_language(raw_text)
        if detected_language == "en":
            topics_hint = (
                f"\nAllowed topics (pick exactly one): {', '.join(topics)}" if topics else ""
            )
        else:
            topics_hint = (
                f"\nДопустимые темы (выберите ровно одну): {', '.join(topics)}" if topics else ""
            )
        if system_prompt is None:
            if detected_language == "en":
                system_prompt = get_prompt_text("summarize_prompt_en.md", self.config)
            if not system_prompt:
                system_prompt = (
                    "Вы — опытный редактор базы знаний. Прочитайте сырой текст источника "
                    "и верните структурированную заметку в формате JSON — только JSON, "
                    "без любого другого текста.\n"
                    "Обязательные поля: title (краткий заголовок), content (полный текст "
                    "заметки в формате обычного текста без markdown-разметки), tags "
                    "(список тегов, массив строк), "
                    f"topic (одна из допустимых тем{topics_hint}).\n"
                    "Опциональные поля: entities (список найденных сущностей — люди, "
                    "организации, места, концепты), key_claims (ключевые утверждения и "
                    "факты), confidence (ваша уверенность в точности суммаризации, 0.0-1.0).\n"
                    "Не придумывайте фактов, которых нет в тексте. "
                    "Если информации мало — честно укажите это в контенте."
                )
        elif topics_hint and ", ".join(topics) not in system_prompt:
            system_prompt = f"{system_prompt.rstrip()}{topics_hint}"
        language_hint = (
            f"\nЯзык исходного текста: {detected_language}. "
            "Создавайте title и content заметки на языке источника."
            if detected_language != "unknown"
            else ""
        )
        if len(raw_text) <= SUMMARIZE_CHUNK_THRESHOLD:
            user_prompt = (
                f"Источник: {source_type} ({source_name}){language_hint}\n\n"
                f"Текст:\n{raw_text}\n\n"
                "Верните только JSON по схеме выше."
            )
            result = self._summarize_once(system_prompt, user_prompt, topics)
            return result or SummaryData(topic=self._validate_topic("Общее", topics))

        # Map-reduce для длинных источников (видео/статьи): части → синтез.
        chunks = _split_for_summarize(raw_text)
        logger.info(
            "Длинный источник (%s символов): map-reduce из %s частей",
            len(raw_text),
            len(chunks),
        )
        partials: list[SummaryData] = []
        for index, chunk in enumerate(chunks, 1):
            part_prompt = (
                f"Источник: {source_type} ({source_name}){language_hint}\n\n"
                f"ЧАСТЬ {index}/{len(chunks)} длинного источника. Суммаризируйте "
                f"только эту часть.\n\nТекст части:\n{chunk}\n\n"
                "Верните только JSON по схеме выше."
            )
            part = self._summarize_once(system_prompt, part_prompt, topics)
            if part is not None and part.content.strip():
                partials.append(part)
        if not partials:
            return SummaryData(topic=self._validate_topic("Общее", topics))
        combined = "\n\n".join(
            f"[{p.topic}] {p.content}\nУтверждения: {'; '.join(p.key_claims)}" for p in partials
        )
        reduce_prompt = (
            f"Источник: {source_type} ({source_name}){language_hint}\n\n"
            f"Частичные суммаризации частей одного источника:\n\n{combined}\n\n"
            "Объедините их в итоговую структурированную заметку. "
            "Верните только JSON по схеме выше."
        )
        final = self._summarize_once(system_prompt, reduce_prompt, topics)
        if final is not None:
            return final
        # Reduce недоступен: детерминированное слияние частей.
        tags: list[str] = []
        entities: list[str] = []
        claims: list[str] = []
        for part in partials:
            for tag in part.tags:
                if tag not in tags:
                    tags.append(tag)
            for entity in part.entities:
                if entity not in entities:
                    entities.append(entity)
            claims.extend(part.key_claims)
        return SummaryData(
            title=partials[0].title,
            content="\n\n".join(p.content for p in partials),
            tags=tags[:10],
            topic=self._validate_topic(partials[0].topic, topics),
            entities=entities,
            key_claims=claims,
            confidence=sum(p.confidence for p in partials) / len(partials),
        )

    def _summarize_once(
        self, system_prompt: str, user_prompt: str, topics: list[str]
    ) -> SummaryData | None:
        """Один структурированный вызов с повторами; None при полном отказе."""
        messages = [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_prompt},
        ]
        last_error = ""
        for attempt in range(self.max_retries + 1):
            resp = self.complete(messages)
            if resp.error:
                # Сетевые/HTTP-повторы уже выполнены внутри complete(); не умножаем их повторно.
                last_error = resp.error or "пустой ответ от LLM"
                break
            try:
                data = json.loads(_extract_json_block(resp.text))
                summary = SummaryData(**data)
                summary.topic = self._validate_topic(summary.topic, topics)
                return summary
            except (ValidationError, ValueError, json.JSONDecodeError) as exc:
                last_error = str(exc)
                logger.warning(
                    "LLM структурированный ответ невалиден (попытка %s/%s): %s",
                    attempt + 1,
                    self.max_retries + 1,
                    exc,
                )
                if attempt + 1 <= self.max_retries:
                    time.sleep(0.5 * (2**attempt))
        logger.error("Не удалось получить валидную структуру от LLM: %s", last_error)
        return None

    @staticmethod
    def _validate_topic(topic: str, topics: list[str]) -> str:
        """Валидирует тему против списка тем профиля.

        Если тема отсутствует в профиле, ищется ближайшее совпадение (одна
        строка содержит другую), иначе возвращается «Общее».
        """
        if not topics:
            return topic or "Общее"
        if topic in topics:
            return topic
        lower = (topic or "").lower()
        for t in topics:
            if t.lower() in lower or lower in t.lower():
                return t
        return "Общее"
