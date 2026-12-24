"""Модели и парсинг JSON/чанков для LLM-клиента (выделено в v0.8.0)."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass

from pydantic import BaseModel, Field


class SummaryData(BaseModel):
    """Структурированный результат суммаризации (P2-10).

    Вместо парсинга свободного Markdown по строкам «Теги:»/«Тема:» модель
    возвращает JSON по жёсткой схеме. Тема валидируется против тем профиля.
    """

    title: str = Field(default="Без названия", description="Краткий заголовок заметки")
    content: str = Field(
        default="",
        description="Полный текст заметки в формате обычного текста (без markdown-разметки)",
    )
    tags: list[str] = Field(default_factory=list, description="Теги (до 10)")
    topic: str = Field(default="Общее", description="Одна из тем профиля пользователя")
    entities: list[str] = Field(
        default_factory=list,
        description="Найденные сущности (люди, организации, места, концепты)",
    )
    key_claims: list[str] = Field(
        default_factory=list,
        description="Ключевые утверждения и факты из текста",
    )
    confidence: float = Field(
        default=0.5,
        description="Уверенность модели в точности суммаризации (0.0-1.0)",
        ge=0.0,
        le=1.0,
    )


_JSON_BLOCK_RE = re.compile(r"```(?:json)?\s*(\{.*?\})\s*```", re.DOTALL | re.IGNORECASE)

# Порог длины источника для map-reduce суммаризации (символы).
SUMMARIZE_CHUNK_THRESHOLD = 12000
_SUMMARIZE_CHUNK_SIZE = 6000


def _split_for_summarize(text: str, target: int = _SUMMARIZE_CHUNK_SIZE) -> list[str]:
    """Режет длинный текст на части ~target символов по границам абзацев."""
    paragraphs = [p for p in (text or "").split("\n\n") if p.strip()]
    if not paragraphs:
        return [text] if text else []
    chunks: list[str] = []
    current = ""
    for paragraph in paragraphs:
        while len(paragraph) > target:
            if current:
                chunks.append(current)
                current = ""
            chunks.append(paragraph[:target])
            paragraph = paragraph[target:]
        candidate = f"{current}\n\n{paragraph}" if current else paragraph
        if len(candidate) > target and current:
            chunks.append(current)
            current = paragraph
        else:
            current = candidate
    if current.strip():
        chunks.append(current)
    return chunks


def _extract_json_block(text: str) -> str:
    """Извлекает первый валидный JSON-объект из ответа модели (в т.ч. при вложенных ```-блоках)."""
    text = text or ""
    decoder = json.JSONDecoder()
    search_starts: list[int] = []
    for m in re.finditer(r"```(?:json)?\s*", text, re.IGNORECASE):
        brace_pos = text.find("{", m.end())
        if brace_pos != -1:
            search_starts.append(brace_pos)
    pos = text.find("{")
    while pos != -1:
        if pos not in search_starts:
            search_starts.append(pos)
        pos = text.find("{", pos + 1)

    for start_idx in search_starts:
        try:
            obj, end_idx = decoder.raw_decode(text, start_idx)
        except (ValueError, TypeError):
            continue
        if isinstance(obj, dict):
            return text[start_idx:end_idx]

    start = text.find("{")
    end = text.rfind("}")
    if 0 <= start < end:
        return text[start : end + 1]
    return text


@dataclass
class LLMResponse:
    text: str
    model: str
    prompt_tokens: int
    completion_tokens: int
    latency_ms: float
    error: str | None = None
