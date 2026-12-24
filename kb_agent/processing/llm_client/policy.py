"""Политика приватности и sanitization сообщений LLMClient (v0.8.0)."""

from __future__ import annotations

from kb_agent.processing.llm_client.base import LLMClientBase
from kb_agent.utils.logger import setup_logger

logger = setup_logger("kb_agent.processing.llm_client")


class LLMPolicyMixin(LLMClientBase):
    """Проверка локального режима, redaction и защита от prompt injection."""

    def privacy_policy_error(self) -> str | None:
        """Возвращает текст ошибки, если политика приватности запрещает запрос.

        ``None`` — запрос разрешён.
        """
        if self.local_processing_mode and not self.is_local:
            return (
                "Режим локальной обработки (KB_LOCAL_PROCESSING_MODE=true) запрещает "
                f"отправку данных внешнему провайдеру '{self.provider}'. "
                "Используйте локальный провайдер (ollama) или отключите режим."
            )
        return None

    def is_source_excluded(self, source_id: str | None) -> bool:
        """Проверяет, исключён ли источник из обработки внешним LLM.

        Для локальных провайдеров источники не исключаются: данные не покидают
        машину, поэтому полнота локальной базы знаний не страдает.
        """
        if self.is_local:
            return False
        return self.redactor.is_source_redacted(source_id)

    def redact(self, text: str) -> str:
        """Вырезает чувствительные поля из текста (только для внешних провайдеров)."""
        if self.is_local:
            return text
        return self.redactor.redact_text(text)

    def _prepare_messages(self, messages: list[dict[str, str]]) -> list[dict[str, str]]:
        """Готовит сообщения к отправке: применяет redaction и защиту от prompt injection."""
        from kb_agent.utils.prompt_security import prompt_scanner

        prepared_messages = []
        for message in messages:
            role = (message.get("role") or "").strip().lower()
            content = message.get("content", "")

            # Сканируем и санитизируем только недоверенные пользовательские сообщения,
            # чтобы не повреждать доверенные системные промпты.
            if role != "system":
                is_safe, patterns = prompt_scanner.scan(content)
                if not is_safe:
                    logger.warning(
                        "Prompt injection attempt detected in message! Patterns: %s. "
                        "Content will be sanitized.",
                        patterns,
                    )
                    # Санитизация содержимого (с сохранением регистра)
                    content, _ = prompt_scanner.sanitize(content)

            # Применение redaction для нелокальных провайдеров
            if not self.is_local and self.redactor.has_fields:
                content = self.redactor.redact_text(content)

            prepared_messages.append({**message, "content": content})

        return prepared_messages
