"""MemoryEngine: долговременная память агента (P4 memory 2.0).

Обёртка над StateManager.add_memory/recall_memories с:
- семантическим переранжированием (embeddings, если доступны) +
  importance;
- приоритетом текущей сессии (current_session_id) без жёсткого фильтра;
- суммаризацией сессии агента в agent_sessions.summary;
- плановой очисткой истёкших фактов.
"""

from __future__ import annotations

from kb_agent.core.embeddings import EmbeddingEngine, _cosine_similarity
from kb_agent.processing.llm_client import LLMClient
from kb_agent.storage.state import StateManager
from kb_agent.utils.logger import setup_logger
from kb_agent.utils.vector_math import cosine_scores_matrix

logger = setup_logger("kb_agent.core.memory")


class MemoryEngine:
    """Память агента поверх agent_memories."""

    def __init__(
        self,
        state: StateManager,
        llm: LLMClient | None = None,
        embedding_engine: EmbeddingEngine | None = None,
    ) -> None:
        self.state = state
        self.llm = llm
        self.embedding_engine = embedding_engine

    def remember(
        self,
        content: str,
        tags: list[str] | None = None,
        importance: int = 3,
        session_id: str | None = None,
        ttl_days: int | None = None,
        *,
        namespace: str = "default",
        agent_id: str = "",
        source_note_ids: list[str] | None = None,
    ) -> str:
        """Сохраняет факт (session_id также обновляет метаданные сессии).

        Если доступен ``embedding_engine``, сразу считает
        ``passage:``-эмбеддинг и кэширует ``embedding_blob`` в БД — чтобы
        ``recall`` не пересчитывал эмбеддинги на лету.
        """
        embedding_blob: bytes | None = None
        embedding_model: str | None = None
        engine = self.embedding_engine
        if engine is not None and engine.is_available():
            result = engine.embed(content, is_query=False)
            if result is not None:
                from kb_agent.utils.vector_math import pack_vector

                embedding_blob = pack_vector(result.embedding)
                embedding_model = result.model
        return self.state.add_memory(
            content=content,
            tags=",".join(tags or []),
            importance=importance,
            session_id=session_id,
            ttl_days=ttl_days,
            embedding_blob=embedding_blob,
            embedding_model=embedding_model,
            namespace=namespace,
            agent_id=agent_id,
            source_note_ids=source_note_ids,
        )

    def forget(self, memory_id: str) -> bool:
        """Удаляет факт по memory_id."""
        return self.state.forget_memory(memory_id)

    def cleanup_expired(self) -> int:
        """Удаляет истёкшие факты, возвращает число удалённых."""
        return self.state.cleanup_expired_memories()

    def recall(
        self,
        query: str,
        *,
        session_id: str | None = None,
        current_session_id: str | None = None,
        limit: int = 5,
        min_importance: int = 1,
        include_kb: bool = True,
        namespace: str = "default",
        agent_id: str | None = None,
    ) -> dict:
        """Вспоминает факты: FTS-recall → семантический boost → сессионный приоритет.

        session_id — жёсткий фильтр по сессии (как раньше); current_session_id —
        только приоритет (свои факты выше), без отсечения остальных.
        namespace — изоляция памяти между агентами (только default и указанный).
        agent_id — идентификатор агента-источника факта (пробрасывается в хранилище).
        """
        candidates = self.state.recall_memories(
            query=query,
            session_id=session_id,
            limit=max(limit * 3, limit),
            min_importance=min_importance,
            namespace=namespace,
            agent_id=agent_id,
        )
        memories = self._rerank(query, candidates, current_session_id)[:limit]
        kb_notes: list[dict] = []
        if include_kb:
            kb_notes = self.state.search(query, limit=limit, include_private=False)
        return {"memories": memories, "kb_notes": kb_notes}

    def _rerank(
        self,
        query: str,
        candidates: list[dict],
        current_session_id: str | None,
    ) -> list[dict]:
        ranked = [dict(m) for m in candidates]
        engine = self.embedding_engine
        if engine is not None and candidates and engine.is_available():
            query_result = engine.embed(query, is_query=True)
            if query_result is not None:
                # Сначала пробуем использовать кэшированные embedding_blob из БД.
                blobs: list[bytes] = []
                idx_map: list[int] = []
                for i, m in enumerate(ranked):
                    blob = m.get("embedding_blob")
                    if blob is not None:
                        blobs.append(bytes(blob))
                        idx_map.append(i)

                if blobs:
                    # Размерность берём из эмбеддинга запроса; блобы
                    # несовпадающей размерности (смена модели) пропускаются.
                    dim = len(query_result.embedding)
                    valid_blobs: list[bytes] = []
                    valid_idx: list[int] = []
                    for idx, blob in zip(idx_map, blobs):
                        if len(blob) == dim * 4:
                            valid_blobs.append(blob)
                            valid_idx.append(idx)
                        else:
                            logger.warning(
                                "Пропущен эмбеддинг памяти с размерностью %s, ожидается %s",
                                len(blob) // 4,
                                dim,
                            )
                    if not valid_blobs:
                        for m in ranked:
                            m["_final_score"] = 0.0
                        ranked.sort(key=lambda m: m["_final_score"], reverse=True)
                    else:
                        scores = cosine_scores_matrix(valid_blobs, query_result.embedding, dim)
                        for idx, sim in zip(valid_idx, scores):
                            memory = ranked[idx]
                            memory["semantic_score"] = round(max(0.0, sim), 4)
                            importance_norm = float(memory.get("importance") or 1) / 5.0
                            memory["_final_score"] = 0.7 * max(0.0, sim) + 0.3 * importance_norm
                        for m in ranked:
                            if "_final_score" not in m:
                                m["_final_score"] = 0.0
                        ranked.sort(key=lambda m: m["_final_score"], reverse=True)
                else:
                    # Fallback для старых записей без embedding_blob — считаем на лету
                    # и дописываем кэш в БД (update, а не insert — чтобы не плодить дубли).
                    def _score(memory: dict) -> float:
                        embedded = engine.embed(str(memory.get("content") or ""), is_query=False)
                        cosine = (
                            _cosine_similarity(query_result.embedding, embedded.embedding)
                            if embedded is not None
                            else 0.0
                        )
                        memory["semantic_score"] = round(max(0.0, cosine), 4)
                        importance_norm = float(memory.get("importance") or 1) / 5.0
                        final = 0.7 * max(0.0, cosine) + 0.3 * importance_norm
                        memory["_final_score"] = final
                        # Дописываем кэш в БД для будущих вызовов — обновляем на месте,
                        # не создавая новую строку agent_memories.
                        try:
                            from kb_agent.utils.vector_math import pack_vector

                            blob = pack_vector(embedded.embedding) if embedded is not None else None
                            if blob is not None:
                                mem_id = memory.get("memory_id")
                                if mem_id:
                                    self.state.update_memory_embedding(mem_id, blob)
                        except Exception:
                            logger.exception("Не удалось кэшировать эмбеддинг памяти в БД")
                        return final

                    ranked.sort(key=_score, reverse=True)
                    if current_session_id:
                        ranked.sort(
                            key=lambda m: 0 if m.get("session_id") == current_session_id else 1
                        )

                for m in ranked:
                    if "_final_score" not in m:
                        m["_final_score"] = 0.0
                ranked.sort(key=lambda m: m["_final_score"], reverse=True)

        if current_session_id:
            ranked.sort(key=lambda m: 0 if m.get("session_id") == current_session_id else 1)
        # Удаляем вспомогательное поле перед возвратом (во всех ветках).
        for m in ranked:
            m.pop("_final_score", None)
        return ranked

    def summarize_session_if_needed(self, session_id: str, *, min_new_messages: int = 20) -> bool:
        """Авто-суммаризация: True, если сессия доссуммаризирована сейчас.

        Срабатывает, когда с последней суммаризации скопилось не меньше
        min_new_messages новых фактов этой сессии.
        """
        if min_new_messages <= 0:
            return False
        session = self.state.get_session(session_id)
        if session is None:
            return False
        pending = int(session.get("message_count") or 0) - int(session.get("summarized_count") or 0)
        if pending < min_new_messages:
            return False
        self.summarize_session(session_id)
        return True

    def summarize_session(self, session_id: str) -> str:
        """Суммаризирует факты сессии через LLM и сохраняет в agent_sessions."""
        if self.llm is None:
            raise ValueError("MemoryEngine без LLM не может суммаризировать сессию")
        memories = self.state.list_memories(session_id=session_id, limit=100)
        if not memories:
            raise ValueError(f"В сессии {session_id} нет фактов для суммаризации")
        lines = [
            f"- [{m['memory_id']}] (важность {m['importance']}) {m['content']}" for m in memories
        ]
        response = self.llm.complete(
            [
                {
                    "role": "system",
                    "content": (
                        "Вы — редактор памяти агента. Кратко суммаризируйте факты "
                        "сессии в связный текст от третьего лица: что пользователь "
                        "делал, какие предпочтения и решения зафиксированы. "
                        "Без выдуманных фактов."
                    ),
                },
                {
                    "role": "user",
                    "content": "Факты сессии:\n" + "\n".join(lines),
                },
            ]
        )
        if response.error:
            raise RuntimeError(f"LLM не сформировала суммаризацию сессии: {response.error}")
        summary = (response.text or "").strip()
        self.state.save_session_summary(session_id, summary)
        return summary
