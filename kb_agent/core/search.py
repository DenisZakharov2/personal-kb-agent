"""Поисковая система базы знаний (Этап 3).

Поиск через SQLite FTS5 + LLM-синтез ответа со ссылками на заметки.
"""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass, field
from typing import Any

from kb_agent.config import AppConfig
from kb_agent.core.embeddings import EmbeddingEngine
from kb_agent.core.prompts import (
    AGENT_PROMPT_EN_NAME,
    DEFAULT_PROMPT_NAME,
    get_active_system_prompt,
)
from kb_agent.processing.llm_client import LLMClient
from kb_agent.storage.state import _WORD_RE, StateManager
from kb_agent.utils.logger import setup_logger

logger = setup_logger("kb_agent.core.search")

# Окно релевантного фрагмента (в символах) вокруг совпадения, используемое
# в контексте LLM вместо первых 1500 символов заметки (P2-11).
SNIPPET_WINDOW = 240

# Размер чанка (в символах) при разбиении длинного контента и перекрытие
# между соседними чанками, чтобы цитата не обрывалась mid-sentence.
CHUNK_TARGET_SIZE = 1500
CHUNK_OVERLAP = 200


@dataclass
class SearchResult:
    """Результат поиска одной заметки."""

    note_id: str
    title: str
    tags: str
    topic: str
    content: str
    score: float = 0.0
    # Релевантный фрагмент вокруг совпадения запроса (P2-11).
    snippet: str = ""
    # Смещение фрагмента в исходном контенте (start, end) для цитирования.
    snippet_offset: tuple[int, int] | None = None
    # Поля provenience (из таблицы notes): источник, путь, версия и hash.
    canonical_url: str | None = None
    source_id: str | None = None
    external_id: str | None = None
    file_path: str | None = None
    content_hash: str | None = None
    revision: int | None = None
    # Метка приватности / чувствительности (6.2)
    is_private: bool = False
    sensitivity: str = "public"
    # Структурированные факты (P2-D/P3)
    entities: list[str] = field(default_factory=list)
    key_claims: list[str] = field(default_factory=list)
    confidence: float | None = None
    rerank_score: float | None = None


@dataclass
class Chunk:
    """Один фрагмент контента со смещениями для цитирования."""

    text: str
    start: int
    end: int


def chunk_text(
    text: str, target_size: int = CHUNK_TARGET_SIZE, overlap: int = CHUNK_OVERLAP
) -> list[Chunk]:
    """Разбивает длинный контент на чанки с сохранением смещений (offsets).

    Каждый чанк содержит ``text`` и смещения ``start``/``end`` относительно
    исходного текста, что позволяет цитировать фрагмент со ссылкой на место
    в источнике. Перекрытие между чанками не даёт обрывать цитаты
    посередине предложения.
    """
    text = text or ""
    n = len(text)
    if n == 0:
        return []
    chunks: list[Chunk] = []
    start = 0
    while start < n:
        end = min(n, start + target_size)
        if end < n:
            # Постараться оборвать чанк на границе абзаца/предложения.
            cut = end
            for sep in ("\n\n", ". ", "! ", "? ", "。", " ", ""):
                idx = text.rfind(sep, start, end)
                if idx != -1:
                    cut = idx + len(sep) if sep else idx
                    break
            end = max(cut, start + 1)
        chunks.append(Chunk(text=text[start:end], start=start, end=end))
        if end >= n:
            break
        start = end - overlap
        if start <= chunks[-1].start:
            start = chunks[-1].end
    return chunks


def _make_snippet(
    content: str, query_terms: list[str], window: int = SNIPPET_WINDOW
) -> tuple[str, tuple[int, int] | None]:
    """Возвращает (фрагмент, (start, end)) вокруг первого совпадения запроса.

    Если ни один термин не найден — возвращает начало контента.
    Окружает фрагмент многоточиями, если он обрезан по краям.
    """
    if not content or not query_terms:
        snippet = content[:window] if content else ""
        return snippet, ((0, len(snippet)) if snippet else None)
    lower = content.lower()
    best_pos: int | None = None
    for term in query_terms:
        pos = lower.find(term.lower())
        if pos != -1 and (best_pos is None or pos < best_pos):
            best_pos = pos
    if best_pos is None:
        snippet = content[:window]
        return snippet, ((0, len(snippet)) if snippet else None)
    start = max(0, best_pos - window // 2)
    end = min(len(content), best_pos + window // 2)
    snippet = content[start:end]
    if start > 0:
        snippet = "…" + snippet
    if end < len(content):
        snippet = snippet + "…"
    return snippet.strip(), (start, end)


@dataclass
class SearchResponse:
    """Ответ на поисковый запрос."""

    query: str
    results: list[SearchResult] = field(default_factory=list)
    answer: str | None = None
    sources: list[str] = field(default_factory=list)
    enough_data: bool = True


class SearchEngine:
    """Поисковая система: FTS5 -> отбор топ-N -> LLM-ответ со ссылками."""

    def __init__(self, config: AppConfig, state: StateManager, llm: LLMClient) -> None:
        self.config = config
        self.state = state
        self.llm = llm

    def search(
        self,
        query: str,
        limit: int = 5,
        *,
        source_id: str | None = None,
        topic: str | None = None,
        tags: list[str] | None = None,
        date_from: str | None = None,
        date_to: str | None = None,
        include_archived: bool = False,
        include_private: bool = True,
        offset: int = 0,
        generate_answer: bool = True,
    ) -> SearchResponse:
        """Ищет заметки по запросу с фильтрами и возвращает релевантные результаты.

        Фильтры: ``source_id``, ``topic``, ``tags`` (список, все должны
        совпасть), ``date_from``/``date_to`` (по дате создания заметки).
        Архивные заметки исключаются по умолчанию.
        """
        logger.info("Поиск: %s", query)

        # FTS5 поиск с фильтрами по метаданным (provenance).
        rows = self.state.search(
            query,
            limit=limit,
            source_id=source_id,
            topic=topic,
            tags=tags,
            date_from=date_from,
            date_to=date_to,
            include_archived=include_archived,
            include_private=include_private,
            offset=offset,
        )
        query_terms = _WORD_RE.findall(query or "")
        results: list[SearchResult] = []
        best_rank: float | None = None
        for row in rows:
            rank = row.get("rank")
            if isinstance(rank, (int, float)):
                best_rank = rank if best_rank is None else min(best_rank, rank)
            # FTS5 rank (bm25): чем меньше (отрицательнее), тем выше релевантность.
            # Переводим в score 0.0-1.0: score = |rank| / (1 + |rank|).
            # Это монотонно возрастающая функция от |rank|, сохраняющая порядок.
            raw_rank = abs(float(rank)) if isinstance(rank, (int, float)) else 0.0
            # 6 знаков: на малых базах bm25 rank ~1e-6, округление до 4 обнуляет score.
            score = round(raw_rank / (1.0 + raw_rank), 6) if raw_rank > 0 else 0.0
            content = row.get("content", "") or ""
            snippet, snippet_offset = _make_snippet(content, query_terms)
            facts = self.state.get_note_facts(row["note_id"])
            results.append(
                SearchResult(
                    note_id=row["note_id"],
                    title=row["title"] or "Без названия",
                    tags=row["tags"] or "",
                    topic=row["topic"] or "",
                    content=content,
                    score=score,
                    snippet=snippet,
                    snippet_offset=snippet_offset,
                    canonical_url=row.get("canonical_url"),
                    source_id=row.get("source_id"),
                    external_id=row.get("external_id"),
                    file_path=row.get("file_path"),
                    content_hash=row.get("content_hash"),
                    revision=row.get("revision"),
                    is_private=bool(row.get("is_private", 0)),
                    sensitivity="private" if row.get("is_private") else "public",
                    entities=[e["name"] for e in facts["entities"]],
                    key_claims=facts["key_claims"],
                    confidence=facts["confidence"],
                )
            )

        # Feedback-weighted retrieval (P3): score *= (0.7 + 0.3 * avg/5);
        # без оценок — нейтральный множитель 0.85, порядок не меняется.
        averages = self.state.get_feedback_averages([r.note_id for r in results])
        if averages:
            for result in results:
                normalized = averages.get(result.note_id, 2.5) / 5.0
                result.score = round(result.score * (0.7 + 0.3 * normalized), 6)
            results.sort(key=lambda r: -r.score)

        response = SearchResponse(query=query, results=results)

        if not results:
            response.enough_data = False
            response.answer = "В базе недостаточно данных по вашему запросу."
            return response

        if not generate_answer:
            response.enough_data = True
            response.answer = None
            return response

        # Формируем контекст для LLM из топ-N заметок (релевантный фрагмент,
        # а не первые 1500 символов — P2-11).
        #
        # Политика redaction (6.2): заметки из исключённых источников не
        # попадают в контекст — их контент не отправляется внешнему LLM.
        context_parts: list[str] = []
        sources: list[str] = []
        excluded = 0
        for r in results:
            if self.llm.is_source_excluded(r.source_id):
                excluded += 1
                continue
            context_text = r.snippet or r.content[:SNIPPET_WINDOW]
            context_parts.append(
                f"--- Заметка: {r.title} (ID: {r.note_id}, теги: {r.tags}, score: {r.score:.2f}) ---\n{context_text}"
            )
            sources.append(f"{r.title} (ID: {r.note_id})")

        if excluded:
            logger.info(
                "Исключено из контекста LLM заметок из источников с redaction: %s",
                excluded,
            )

        if not context_parts:
            response.enough_data = False
            response.answer = (
                "В базе недостаточно данных по вашему запросу "
                "(найденные заметки исключены политикой redaction)."
            )
            return response

        context = "\n\n".join(context_parts)

        # LLM-ответ на основе найденных заметок.
        # Приоритет у активной версии промпта из prompt_history (её можно
        # редактировать и откатывать), иначе используется встроенный промпт.
        default_system_prompt = (
            "Вы — ассистент базы знаний. Отвечайте на вопрос пользователя, "
            "используя ТОЛЬКО предоставленные ниже заметки. Отвечайте на русском языке. "
            "Обязательно ссылайтесь на конкретные заметки (указывайте их ID и названия). "
            "Если информации в заметках недостаточно для ответа — честно скажите: "
            "'В базе недостаточно данных'. Не придумывайте фактов."
        )
        system_prompt = self._system_prompt_for(query, default_system_prompt)
        user_prompt = (
            f"Вопрос пользователя: {query}\n\n"
            f"Найденные заметки:\n{context}\n\n"
            f"Напишите ответ со ссылками на заметки (указывайте их названия и ID)."
        )

        llm_response = self.llm.complete(
            [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ]
        )

        if llm_response.error:
            logger.error("LLM ошибка при ответе на вопрос: %s", llm_response.error)
            response.enough_data = False
            response.answer = f"Ошибка при формировании ответа: {llm_response.error}"
            return response

        response.answer = llm_response.text
        response.sources = sources
        response.enough_data = True

        # Метаданные генерации ответа (prompt_type = search).
        active_prompt = self.state.get_active_prompt(DEFAULT_PROMPT_NAME, prompt_type="search")
        self.state.save_generation_log(
            note_id=None,
            operation="answer",
            model=getattr(self.llm, "model", "unknown"),
            prompt_name=DEFAULT_PROMPT_NAME,
            prompt_version=active_prompt["version"] if active_prompt else None,
            prompt_tokens=llm_response.prompt_tokens,
            completion_tokens=llm_response.completion_tokens,
            latency_ms=llm_response.latency_ms,
            cost_usd=0.0,
        )
        return response

    def _system_prompt_for(self, query: str, default_ru_prompt: str) -> str:
        """Системный промпт для вопроса с учётом его языка.

        Для EN-вопросов приоритет у английского варианта активного промпта:
        сначала ``agent_prompt_en`` из prompt_history, затем файл
        ``agent_prompt_en.md``, затем (совместимость) ``answer_prompt_en.md`` —
        и только если EN-вариантов нет, используется активный RU-промпт.
        Для остальных языков — активный RU-промпт или дефолт вызывающего кода.
        """
        from kb_agent.config import get_prompt_text
        from kb_agent.utils.language import detect_language

        if detect_language(query) == "en":
            active_en = get_active_system_prompt(self.state, AGENT_PROMPT_EN_NAME)
            if active_en:
                return active_en
            for filename in ("agent_prompt_en.md", "answer_prompt_en.md"):
                en_prompt = get_prompt_text(filename, self.config)
                if en_prompt and en_prompt.strip():
                    return en_prompt.strip()
        active = get_active_system_prompt(self.state)
        if active:
            return active
        return default_ru_prompt

    def rerank(
        self,
        query: str,
        results: list[SearchResult],
        *,
        reranker: Any = None,  # Reranker | fake с методом score(query, texts)
    ) -> list[SearchResult]:
        """Пересортировать результаты cross-encoder reranker-ом (no-op без модели)."""
        if not results:
            return results
        if reranker is None:
            reranker = getattr(self, "_cached_reranker", None)
            if reranker is None:
                from kb_agent.core.reranker import Reranker

                reranker = Reranker(config=self.config)
                self._cached_reranker = reranker
        texts = [f"{r.title}\n{r.content}" for r in results]
        scores = reranker.score(query, texts)
        if scores is None:
            return results
        for result, score in zip(results, scores, strict=True):
            result.rerank_score = round(float(score), 6)
        return sorted(
            results, key=lambda r: -(r.rerank_score if r.rerank_score is not None else 0.0)
        )

    def ask_with_sources(
        self,
        query: str,
        *,
        limit: int = 5,
        alpha: float = 0.6,
        include_private: bool = True,
        embedding_engine: EmbeddingEngine | None = None,
    ) -> dict:
        """Вопрос → hybrid search → LLM-ответ с цитатами [[note_id|title]] (P4).

        Без доступного embedding-движка откатывается к обычному FTS-поиску.
        Возвращает {"query", "answer", "enough_data", "sources": [...]}.
        """
        engine = embedding_engine or getattr(self, "_cached_embedding_engine", None)
        if engine is None:
            engine = EmbeddingEngine(config=self.config)
            self._cached_embedding_engine = engine
        hits: list[dict] = []
        if engine.is_available():
            hits = engine.hybrid_search(
                self.state,
                query,
                limit=limit,
                min_similarity=0.0,
                fts_limit=max(limit * 3, limit),
                include_private=include_private,
                alpha=alpha,
            )
        if hits:
            results = [
                SearchResult(
                    note_id=str(hit["note_id"]),
                    title=str(hit.get("title") or "Без названия"),
                    tags=str(hit.get("tags") or ""),
                    topic=str(hit.get("topic") or ""),
                    content=str(hit.get("content") or ""),
                    score=float(hit.get("score") or hit.get("similarity") or 0.0),
                    snippet=str(hit.get("content") or "")[:SNIPPET_WINDOW],
                    canonical_url=hit.get("canonical_url"),
                    source_id=hit.get("source_id"),
                    file_path=hit.get("file_path"),
                    entities=list(hit.get("entities") or []),
                    confidence=(
                        float(hit["confidence"])
                        if isinstance(hit.get("confidence"), (int, float))
                        else None
                    ),
                )
                for hit in hits
            ]
        else:
            results = self.search(
                query, limit=limit, include_private=include_private, generate_answer=False
            ).results
        sources = [
            {
                "note_id": r.note_id,
                "title": r.title,
                "topic": r.topic,
                "tags": r.tags,
                "score": r.score,
                "canonical_url": r.canonical_url,
            }
            for r in results
        ]
        if not results:
            return {
                "query": query,
                "answer": "В базе недостаточно данных по вашему запросу.",
                "enough_data": False,
                "sources": sources,
            }
        context_parts: list[str] = []
        for r in results:
            if self.llm.is_source_excluded(r.source_id):
                continue
            context_text = r.snippet or r.content[:SNIPPET_WINDOW]
            context_parts.append(
                f"--- Заметка: {r.title} (ID: {r.note_id}, теги: {r.tags}, score: {r.score:.2f}) ---\n{context_text}"
            )
        if not context_parts:
            return {
                "query": query,
                "answer": (
                    "В базе недостаточно данных по вашему запросу "
                    "(найденные заметки исключены политикой redaction)."
                ),
                "enough_data": False,
                "sources": sources,
            }
        default_system_prompt = (
            "Вы — ассистент базы знаний. Отвечайте на вопрос пользователя, "
            "используя ТОЛЬКО предоставленные ниже заметки. Отвечайте на русском языке. "
            "Обязательно ссылайтесь на конкретные заметки в формате [[note_id|название]]. "
            "Если информации в заметках недостаточно для ответа — честно скажите: "
            "'В базе недостаточно данных'. Не придумывайте фактов."
        )
        system_prompt = self._system_prompt_for(query, default_system_prompt)
        llm_response = self.llm.complete(
            [
                {"role": "system", "content": system_prompt},
                {
                    "role": "user",
                    "content": (
                        f"Вопрос пользователя: {query}\n\n"
                        f"Найденные заметки:\n{chr(10).join(context_parts)}\n\n"
                        "Напишите ответ со ссылками на заметки в формате [[note_id|название]]."
                    ),
                },
            ]
        )
        if llm_response.error:
            return {
                "query": query,
                "answer": f"Ошибка при формировании ответа: {llm_response.error}",
                "enough_data": False,
                "sources": sources,
            }
        return {
            "query": query,
            "answer": ensure_citations(llm_response.text or "", results),
            "enough_data": True,
            "sources": sources,
        }

    def stream_answer(
        self, query: str, *, limit: int = 5, include_private: bool = True
    ) -> Iterator[str]:
        """Потоковый ответ на вопрос: yield кусочков LLM-ответа с цитатами.

        Результат поиска сохраняется в ``self.last_stream_response`` для
        вывода источников вызывающим кодом.
        """
        response = self.search(
            query, limit=limit, include_private=include_private, generate_answer=False
        )
        self.last_stream_response = response
        if not response.results:
            yield "В базе недостаточно данных по вашему запросу."
            return
        context_parts: list[str] = []
        for r in response.results:
            if self.llm.is_source_excluded(r.source_id):
                continue
            context_text = r.snippet or r.content[:SNIPPET_WINDOW]
            context_parts.append(
                f"--- Заметка: {r.title} (ID: {r.note_id}, теги: {r.tags}, score: {r.score:.2f}) ---\n{context_text}"
            )
        if not context_parts:
            yield "В базе недостаточно данных по вашему запросу."
            return
        default_system_prompt = (
            "Вы — ассистент базы знаний. Отвечайте на вопрос пользователя, "
            "используя ТОЛЬКО предоставленные ниже заметки. Отвечайте на русском языке. "
            "Обязательно ссылайтесь на конкретные заметки в формате [[note_id|название]]. "
            "Если информации в заметках недостаточно для ответа — честно скажите: "
            "'В базе недостаточно данных'. Не придумывайте фактов."
        )
        system_prompt = self._system_prompt_for(query, default_system_prompt)
        user_prompt = (
            f"Вопрос пользователя: {query}\n\n"
            f"Найденные заметки:\n{chr(10).join(context_parts)}\n\n"
            "Напишите ответ со ссылками на заметки в формате [[note_id|название]]."
        )
        parts: list[str] = []
        complete_stream = getattr(self.llm, "complete_stream", None)
        if complete_stream is None:
            llm_response = self.llm.complete(
                [
                    {"role": "system", "content": system_prompt},
                    {"role": "user", "content": user_prompt},
                ]
            )
            if llm_response.error:
                yield f"Ошибка при формировании ответа: {llm_response.error}"
                return
            parts.append(llm_response.text or "")
            yield llm_response.text or ""
        else:
            for chunk in complete_stream(
                [
                    {"role": "system", "content": system_prompt},
                    {"role": "user", "content": user_prompt},
                ]
            ):
                parts.append(chunk)
                yield chunk
        full = "".join(parts)
        cited = ensure_citations(full, response.results)
        if cited != full:
            yield cited[len(full) :]


def ensure_citations(answer: str, results: list[SearchResult]) -> str:
    """Гарантирует цитаты [[note_id|title]] в ответе (P3 improved ask)."""
    if not answer or not results:
        return answer
    if any(r.note_id in answer for r in results):
        return answer
    suffix = "\n\nИсточники: " + "; ".join(f"[[{r.note_id}|{r.title}]]" for r in results)
    return answer.rstrip() + suffix


def format_search_response(
    question: str, response: SearchResponse, *, include_sources: bool = True
) -> str:
    """Форматирует результат поиска в текст для CLI (без повторного вызова LLM)."""
    lines: list[str] = []
    lines.append(f"## Вопрос: {question}")
    lines.append("")
    answer = response.answer or "В базе недостаточно данных."
    if response.enough_data and response.results:
        answer = ensure_citations(answer, response.results)
    lines.append(answer)
    lines.append("")
    if include_sources and response.sources:
        lines.append("## Источники:")
        for src in response.sources:
            lines.append(f"- {src}")
    if not response.enough_data:
        lines.append("")
        lines.append("> В базе недостаточно данных для ответа на этот вопрос.")

    return "\n".join(lines)


@dataclass
class SearchAnswerValidation:
    """Результат валидации ответа поиска (structured output для ответа LLM)."""

    passed: bool
    cited_note_ids: list[str] = field(default_factory=list)
    unknown_citations: list[str] = field(default_factory=list)
    forbidden_phrases_found: list[str] = field(default_factory=list)
    reason: str = ""


def _extract_cited_ids(text: str) -> list[str]:
    """Извлекает упоминания ID заметок вида 'ID: <note_id>' из текста ответа."""
    import re as _re

    ids: list[str] = []
    for match in _re.finditer(r"ID:\s*([A-Za-z0-9_\-:.]+)", text or ""):
        ids.append(match.group(1))
    return ids


def validate_search_answer(
    answer: str,
    results: list[SearchResult],
    forbidden_phrases: list[str] | None = None,
) -> SearchAnswerValidation:
    """Валидация структуры ответа поиска (валидация вывода LLM).

    Проверяет:
    - все упомянутые ID заметок ссылаются на реальные результаты выдачи
      (нет выдуманных ссылок);
    - в ответе нет запрещённых фраз/галюцинаций;
    - если ответ не «недостаточно данных», хоть одна заметка процитирована.
    """
    known_ids = {r.note_id for r in results}
    cited = _extract_cited_ids(answer or "")
    unknown = [cid for cid in cited if cid not in known_ids]
    forbidden_phrases = forbidden_phrases or []
    found_forbidden = [phrase for phrase in forbidden_phrases if phrase in (answer or "")]

    reason_parts: list[str] = []
    if unknown:
        reason_parts.append(f"выдуманные ссылки: {unknown}")
    if found_forbidden:
        reason_parts.append(f"запрещённые фразы: {found_forbidden}")
    if not cited and known_ids:
        reason_parts.append("нет цитат из найденных заметок")

    passed = bool(not unknown and not found_forbidden and (cited or not known_ids))
    return SearchAnswerValidation(
        passed=passed,
        cited_note_ids=[cid for cid in cited if cid in known_ids],
        unknown_citations=unknown,
        forbidden_phrases_found=found_forbidden,
        reason="; ".join(reason_parts) if reason_parts else "ответ валиден",
    )


def ask_question(config: AppConfig, state: StateManager, question: str) -> str:
    """Задаёт вопрос базе знаний и возвращает ответ с ссылками."""
    llm = LLMClient(config)
    engine = SearchEngine(config, state, llm)
    response = engine.search(question)
    return format_search_response(question, response)
