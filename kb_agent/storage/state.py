"""Управление состоянием приложения в SQLite (Трек B1).

Тонкий фасад ``StateManager``, делегирующий все 78 публичных методов в
доменные репозитории ``kb_agent/storage/repos/*``. Сохраняет 100%
обратную совместимость импортов ``from kb_agent.storage.state import StateManager``
и сигнатур всех методов.
"""

from __future__ import annotations

import re
import sqlite3
from pathlib import Path
from types import TracebackType
from typing import ClassVar

from typing_extensions import Self

from kb_agent.storage.db import Database
from kb_agent.storage.migrations import SCHEMA_VERSION, init_schema
from kb_agent.storage.proactive import ProactiveRepository
from kb_agent.storage.repos.embeddings import EmbeddingRepository
from kb_agent.storage.repos.graph import GraphRepository
from kb_agent.storage.repos.memory import MemoryRepository
from kb_agent.storage.repos.meta import MetaRepository
from kb_agent.storage.repos.notes import NotesRepository
from kb_agent.storage.repos.queue import QueueRepository
from kb_agent.utils.logger import setup_logger

logger = setup_logger("kb_agent.storage.state")

# Токен для FTS5: буквы/цифры, допускается дефис внутри слова.
_WORD_RE = re.compile(r"[^\W_]+(?:-[^\W_]+)*", re.UNICODE)


class StateManager:
    """Каноническое изменяемое хранилище — один SQLite-файл.

    Все методы делегируются в доменные репозитории. Публичный API не меняется.
    """

    # Публичные методы, делегируемые в репозитории (для introspection и тестов).
    DELEGATED_METHODS: ClassVar[set[str]] = {
        # QueueRepository
        "enqueue",
        "get_queue_item",
        "get_queue_item_by_external",
        "update_queue_item_content",
        "set_queue_item_note_id",
        "get_queue_items_without_note_id",
        "get_next_new",
        "mark_processing",
        "mark_processed",
        "mark_skipped",
        "mark_failed",
        "claim_next",
        "release_lease",
        "list_queue",
        # NotesRepository
        "index_note",
        "remove_from_index",
        "save_raw_content",
        "get_raw_content",
        "get_note_by_external",
        "set_note_archived",
        "merge_notes",
        "rebuild_fts",
        "search",
        "count",
        "get_note",
        "list_notes_by_topic",
        # GraphRepository
        "save_note_facts",
        "get_note_facts",
        "get_notes_by_entity",
        "list_entities",
        "get_note_links",
        "add_link",
        # MemoryRepository
        "add_memory",
        "touch_session",
        "get_session",
        "save_session_summary",
        "list_sessions",
        "recall_memories",
        "list_memories",
        "forget_memory",
        "cleanup_expired_memories",
        # MetaRepository
        "save_generation_log",
        "get_feedback_averages",
        "save_digest",
        "list_digests",
        "has_digest_created_on",
        "add_feedback",
        "save_prompt",
        "get_active_prompt",
        "seed_prompt_from_file",
        "seed_prompt_from_text",
        "is_processed",
        "mark_processed_key",
        "add_source",
        "get_source",
        "list_sources",
        "set_source_enabled",
        "remove_source",
        "save_proposal",
        "get_proposal",
        "list_proposals",
        "update_proposal",
        "activate_prompt_version",
        "stats",
        # EmbeddingRepository
        "save_embedding",
        "get_embedding",
        "list_embeddings",
        "delete_embedding",
        "semantic_search",
    }

    def __init__(self, db_path: Path) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._db: Database | None = None
        # Доменные репозитории создаются сразу (не ждут connect),
        # чтобы методы работали и после close()/переподключения.
        self._db = Database(self.db_path)
        self.queue = QueueRepository(self._db)
        self.notes = NotesRepository(self._db)
        self.embeddings = EmbeddingRepository(self._db)
        self.graph = GraphRepository(self._db)
        self.memory = MemoryRepository(self._db)
        self.meta = MetaRepository(self._db)
        self.proactive = ProactiveRepository(self._db)

    # ------------------------------------------------------------------ connect
    def connect(self) -> sqlite3.Connection:
        if self._db is None:
            self._db = Database(self.db_path)
            self.queue = QueueRepository(self._db)
            self.notes = NotesRepository(self._db)
            self.embeddings = EmbeddingRepository(self._db)
            self.graph = GraphRepository(self._db)
            self.memory = MemoryRepository(self._db)
            self.meta = MetaRepository(self._db)
        self.proactive = ProactiveRepository(self._db)
        conn = self._db.connect()
        init_schema(conn)
        return conn

    def close(self) -> None:
        if self._db is not None:
            self._db.close()
            # Не обнуляем репозитории — они останутся рабочими после connect().

    @property
    def db(self) -> Database:
        """Возвращает экземпляр ``Database`` (создаёт при первом доступе)."""
        if self._db is None:
            self._db = Database(self.db_path)
        return self._db

    def __enter__(self) -> Self:
        self.connect()
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc_obj: BaseException | None,
        exc_tb: TracebackType | None,
    ) -> None:
        self.close()

    # ------------------------------------------------------------------ init_db
    def init_db(self) -> int:
        self.connect()
        return SCHEMA_VERSION

    # =========================================================================
    # Делегирование в QueueRepository
    # =========================================================================
    def enqueue(
        self,
        source_id: str,
        external_id: str,
        canonical_url: str,
        title: str,
        raw_text: str,
        raw_hash: str,
        published_at: str | None = None,
    ) -> int | None:
        return self._queue().enqueue(
            source_id, external_id, canonical_url, title, raw_text, raw_hash, published_at
        )

    def get_queue_item(self, queue_id: int) -> dict | None:
        return self._queue().get_queue_item(queue_id)

    def get_queue_item_by_external(self, source_id: str, external_id: str) -> dict | None:
        return self._queue().get_queue_item_by_external(source_id, external_id)

    def update_queue_item_content(
        self,
        source_id: str,
        external_id: str,
        *,
        title: str,
        raw_text: str,
        raw_hash: str,
        published_at: str | None = None,
    ) -> bool:
        return self._queue().update_queue_item_content(
            source_id,
            external_id,
            title=title,
            raw_text=raw_text,
            raw_hash=raw_hash,
            published_at=published_at,
        )

    def set_queue_item_note_id(self, queue_id: int, note_id: str) -> None:
        self._queue().set_queue_item_note_id(queue_id, note_id)

    def get_queue_items_without_note_id(self) -> list[dict]:
        return self._queue().get_queue_items_without_note_id()

    def get_next_new(self) -> dict | None:
        return self._queue().get_next_new()

    def mark_processing(self, queue_id: int) -> None:
        self._queue().mark_processing(queue_id)

    def mark_processed(self, queue_id: int) -> None:
        self._queue().mark_processed(queue_id)

    def mark_skipped(self, queue_id: int, reason: str) -> None:
        self._queue().mark_skipped(queue_id, reason)

    def mark_failed(
        self,
        queue_id: int,
        error: str,
        next_retry_at: str | None = None,
        *,
        backoff: bool = True,
    ) -> None:
        self._queue().mark_failed(queue_id, error, next_retry_at, backoff=backoff)

    def claim_next(
        self,
        lease_seconds: int = 300,
    ) -> dict | None:
        return self._queue().claim_next(lease_seconds)

    def release_lease(self, queue_id: int) -> None:
        self._queue().release_lease(queue_id)

    def list_queue(self, state: str | None = None, limit: int = 100) -> list[dict]:
        return self._queue().list_queue(state, limit)

    # =========================================================================
    # Делегирование в NotesRepository
    # =========================================================================
    def index_note(
        self,
        note_id: str,
        title: str,
        tags: str,
        topic: str,
        content: str,
        *,
        source_id: str | None = None,
        external_id: str | None = None,
        canonical_url: str | None = None,
        file_path: str | None = None,
        content_hash: str | None = None,
        revision: int = 1,
        is_private: int = 0,
        is_archived: int = 0,
        conn: sqlite3.Connection | None = None,
    ) -> None:
        self._notes().index_note(
            note_id,
            title,
            tags,
            topic,
            content,
            source_id=source_id,
            external_id=external_id,
            canonical_url=canonical_url,
            file_path=file_path,
            content_hash=content_hash,
            revision=revision,
            is_private=is_private,
            is_archived=is_archived,
            conn=conn,
        )

    def remove_from_index(self, note_id: str) -> None:
        self._notes().remove_from_index(note_id)

    def save_raw_content(
        self,
        note_id: str,
        raw_content: str,
        *,
        source_id: str | None = None,
        external_id: str | None = None,
        canonical_url: str | None = None,
        raw_hash: str | None = None,
        conn: sqlite3.Connection | None = None,
    ) -> None:
        self._notes().save_raw_content(
            note_id,
            raw_content,
            source_id=source_id,
            external_id=external_id,
            canonical_url=canonical_url,
            raw_hash=raw_hash,
            conn=conn,
        )

    def get_raw_content(self, note_id: str) -> dict | None:
        return self._notes().get_raw_content(note_id)

    def get_note_by_external(self, source_id: str, external_id: str) -> dict | None:
        return self._notes().get_note_by_external(source_id, external_id)

    def set_note_archived(self, note_id: str, archived: bool = True) -> bool:
        return self._notes().set_note_archived(note_id, archived)

    def merge_notes(
        self,
        keep_note_id: str,
        drop_note_id: str,
        conn: sqlite3.Connection | None = None,
    ) -> dict:
        return self._notes().merge_notes(keep_note_id, drop_note_id, conn)

    def rebuild_fts(self, vault_path: Path | None = None) -> int:
        return self._notes().rebuild_fts(str(vault_path) if vault_path else None)

    def search(
        self,
        query: str,
        limit: int = 10,
        *,
        source_id: str | None = None,
        topic: str | None = None,
        tags: list[str] | None = None,
        date_from: str | None = None,
        date_to: str | None = None,
        include_archived: bool = False,
        include_private: bool = True,
        offset: int = 0,
    ) -> list[dict]:
        return self._notes().search(
            query,
            limit,
            source_id=source_id,
            topic=topic,
            tags=tags,
            date_from=date_from,
            date_to=date_to,
            include_archived=include_archived,
            include_private=include_private,
            offset=offset,
        )

    def count(
        self,
        query: str,
        *,
        source_id: str | None = None,
        topic: str | None = None,
        tags: list[str] | None = None,
        date_from: str | None = None,
        date_to: str | None = None,
        include_archived: bool = False,
        include_private: bool = True,
    ) -> int:
        return self._notes().count(
            query,
            source_id=source_id,
            topic=topic,
            tags=tags,
            date_from=date_from,
            date_to=date_to,
            include_archived=include_archived,
            include_private=include_private,
        )

    def get_note(self, note_id: str) -> dict | None:
        return self._notes().get_note(note_id)

    def list_notes_by_topic(
        self, topic: str, *, limit: int = 200, include_private: bool = True
    ) -> list[dict]:
        return self._notes().list_notes_by_topic(
            topic,
            limit=limit,
            include_private=include_private,
        )

    def list_notes_by_period(
        self,
        *,
        date_from: str | None = None,
        date_to: str | None = None,
        include_archived: bool = False,
        include_private: bool = True,
        limit: int = 500,
        offset: int = 0,
    ) -> list[dict]:
        return self._notes().list_notes_by_period(
            date_from=date_from,
            date_to=date_to,
            include_archived=include_archived,
            include_private=include_private,
            limit=limit,
            offset=offset,
        )

    # =========================================================================
    # Делегирование в GraphRepository
    # =========================================================================
    def save_note_facts(
        self,
        note_id: str,
        entities: list[str] | list[dict] | None = None,
        key_claims: list[str] | None = None,
        confidence: float | None = None,
    ) -> None:
        self._graph().save_note_facts(note_id, entities, key_claims, confidence)

    def get_note_facts(self, note_id: str) -> dict:
        return self._graph().get_note_facts(note_id)

    def get_notes_by_entity(
        self,
        name: str,
        limit: int = 20,
        *,
        include_private: bool = False,
    ) -> list[dict]:
        return self._graph().get_notes_by_entity(
            name,
            limit,
            include_private=include_private,
        )

    def list_entities(self, limit: int = 200) -> list[dict]:
        return self._graph().list_entities(limit)

    def get_note_links(self, note_id: str) -> list[dict]:
        return self._graph().get_note_links(note_id)

    def add_link(self, source_note_id: str, target_note_id: str, link_type: str) -> None:
        self._graph().add_link(source_note_id, target_note_id, link_type)

    def add_note_entity(self, note_id: str, entity_id: int) -> None:
        self._graph().add_note_entity(note_id, entity_id)

    # =========================================================================
    # Делегирование в MemoryRepository
    # =========================================================================
    def add_memory(
        self,
        content: str,
        tags: str = "",
        importance: int = 3,
        session_id: str | None = None,
        source: str = "agent",
        ttl_days: int | None = None,
        *,
        embedding_blob: bytes | None = None,
        embedding_model: str | None = None,
        namespace: str = "default",
        agent_id: str | None = None,
        source_note_ids: list[str] | None = None,
    ) -> str:
        return self._memory().add_memory(
            content,
            tags,
            importance,
            session_id,
            source,
            ttl_days,
            embedding_blob=embedding_blob,
            embedding_model=embedding_model,
            namespace=namespace,
            agent_id=agent_id,
            source_note_ids=source_note_ids,
        )

    def update_memory_embedding(self, memory_id: str, embedding_blob: bytes) -> None:
        self._memory().update_memory_embedding(memory_id, embedding_blob)

    def touch_session(self, session_id: str) -> None:
        self._memory().touch_session(session_id)

    def get_session(self, session_id: str) -> dict | None:
        return self._memory().get_session(session_id)

    def save_session_summary(self, session_id: str, summary: str) -> None:
        self._memory().save_session_summary(session_id, summary)

    def list_sessions(self, limit: int = 100) -> list[dict]:
        return self._memory().list_sessions(limit)

    def recall_memories(
        self,
        query: str,
        session_id: str | None = None,
        limit: int = 5,
        min_importance: int = 1,
        namespace: str = "default",
        include_shared: bool = True,
        agent_id: str | None = None,
    ) -> list[dict]:
        return self._memory().recall_memories(
            query,
            session_id,
            limit,
            min_importance,
            namespace=namespace,
            include_shared=include_shared,
            agent_id=agent_id,
        )

    def list_memories(
        self,
        session_id: str | None = None,
        limit: int = 20,
        namespace: str = "default",
    ) -> list[dict]:
        return self._memory().list_memories(session_id, limit, namespace=namespace)

    def forget_memory(self, memory_id: str) -> bool:
        return self._memory().forget_memory(memory_id)

    def cleanup_expired_memories(self) -> int:
        return self._memory().cleanup_expired_memories()

    # =========================================================================
    # Делегирование в MetaRepository
    # =========================================================================
    def save_generation_log(
        self,
        note_id: str | None,
        operation: str,
        model: str,
        *,
        prompt_name: str | None = None,
        prompt_version: int | None = None,
        prompt_tokens: int = 0,
        completion_tokens: int = 0,
        latency_ms: float = 0.0,
        cost_usd: float = 0.0,
        conn: sqlite3.Connection | None = None,
    ) -> int:
        return self._meta().save_generation_log(
            note_id,
            operation,
            model,
            prompt_name=prompt_name,
            prompt_version=prompt_version,
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
            latency_ms=latency_ms,
            cost_usd=cost_usd,
            conn=conn,
        )

    def get_feedback_averages(self, note_ids: list[str]) -> dict[str, float]:
        return self._meta().get_feedback_averages(note_ids)

    def save_digest(
        self,
        period: str,
        period_start: str | None,
        period_end: str | None,
        file_path: str | None,
        content_hash: str | None,
    ) -> int:
        return self._meta().save_digest(
            period,
            period_start,
            period_end,
            file_path,
            content_hash,
        )

    def list_digests(self, limit: int = 20) -> list[dict]:
        return self._meta().list_digests(limit)

    def has_digest_created_on(self, day: str, period: str | None = None) -> bool:
        return self._meta().has_digest_created_on(day, period)

    def add_feedback(self, note_id: str, score: int, comment: str) -> int:
        return self._meta().add_feedback(note_id, score, comment)

    def save_prompt(
        self,
        prompt_name: str,
        version: int,
        content: str,
        *,
        prompt_type: str = "search",
        is_active: bool = False,
        approved_by: str | None = None,
        reverted_from: int | None = None,
        conn: sqlite3.Connection | None = None,
    ) -> int:
        return self._meta().save_prompt(
            prompt_name,
            version,
            content,
            prompt_type=prompt_type,
            is_active=is_active,
            approved_by=approved_by,
            reverted_from=reverted_from,
            conn=conn,
        )

    def get_active_prompt(self, prompt_name: str, prompt_type: str | None = None) -> dict | None:
        return self._meta().get_active_prompt(prompt_name, prompt_type)

    def seed_prompt_from_file(
        self, prompt_name: str, prompt_path: Path, prompt_type: str = "search"
    ) -> dict | None:
        if self._meta().get_active_prompt(prompt_name, prompt_type=prompt_type):
            return None
        prompt_path = Path(prompt_path)
        if not prompt_path.exists():
            logger.warning("Файл промпта не найден: %s", prompt_path)
            return None
        try:
            content = prompt_path.read_text(encoding="utf-8").strip()
        except OSError as exc:
            logger.warning("Не удалось прочитать промпт %s: %s", prompt_path, exc)
            return None
        if not content:
            return None
        self.save_prompt(
            prompt_name=prompt_name,
            version=1,
            content=content,
            prompt_type=prompt_type,
            is_active=True,
            approved_by="system",
        )
        return self._meta().get_active_prompt(prompt_name, prompt_type=prompt_type)

    def seed_prompt_from_text(
        self,
        prompt_name: str,
        content: str,
        prompt_type: str = "search",
    ) -> dict | None:
        if self._meta().get_active_prompt(prompt_name, prompt_type=prompt_type):
            return None
        content = (content or "").strip()
        if not content:
            return None
        self.save_prompt(
            prompt_name=prompt_name,
            version=1,
            content=content,
            prompt_type=prompt_type,
            is_active=True,
            approved_by="system",
        )
        logger.info(
            "Промпт %s (тип %s) импортирован в prompt_history как версия 1 из текста",
            prompt_name,
            prompt_type,
        )
        return self._meta().get_active_prompt(prompt_name, prompt_type=prompt_type)

    def is_processed(self, key: str) -> bool:
        return self._meta().is_processed(key)

    def mark_processed_key(self, key: str) -> None:
        self._meta().mark_processed_key(key)

    def add_source(
        self,
        source_id: str,
        source_type: str,
        channel: str,
        enabled: bool = True,
        conn: sqlite3.Connection | None = None,
    ) -> int | None:
        return self._meta().add_source(
            source_id,
            source_type,
            channel,
            enabled,
            conn,
        )

    def get_source(self, source_id: str) -> dict | None:
        return self._meta().get_source(source_id)

    def list_sources(self, enabled_only: bool = False) -> list[dict]:
        return self._meta().list_sources(enabled_only)

    def set_source_enabled(
        self, source_id: str, enabled: bool, conn: sqlite3.Connection | None = None
    ) -> bool:
        return self._meta().set_source_enabled(source_id, enabled, conn)

    def remove_source(self, source_id: str, conn: sqlite3.Connection | None = None) -> bool:
        return self._meta().remove_source(source_id, conn)

    def save_proposal(
        self,
        proposal_id: str,
        target: str,
        target_name: str,
        current_version: int | None,
        proposed_version: int | None,
        diff: str,
        reason: str,
        eval_set_id: str | None = None,
        conn: sqlite3.Connection | None = None,
    ) -> None:
        self._meta().save_proposal(
            proposal_id,
            target,
            target_name,
            current_version,
            proposed_version,
            diff,
            reason,
            eval_set_id,
            conn,
        )

    def get_proposal(self, proposal_id: str) -> dict | None:
        return self._meta().get_proposal(proposal_id)

    def list_proposals(self, status: str = "proposed") -> list[dict]:
        return self._meta().list_proposals(status)

    def update_proposal(
        self,
        proposal_id: str,
        conn: sqlite3.Connection | None = None,
        **fields: object,
    ) -> bool:
        return self._meta().update_proposal(proposal_id, conn, **fields)

    def activate_prompt_version(
        self,
        prompt_name: str,
        version: int,
        confirmed_by: str = "user",
        conn: sqlite3.Connection | None = None,
    ) -> bool:
        return self._meta().activate_prompt_version(
            prompt_name,
            version,
            confirmed_by,
            conn,
        )

    def stats(self) -> dict:
        return self._meta().stats()

    # =========================================================================
    # Делегирование в EmbeddingRepository
    # =========================================================================
    def save_embedding(
        self,
        note_id: str,
        embedding: list[float],
        model: str,
        dimension: int,
    ) -> None:
        self._embeddings().save_embedding(note_id, embedding, model, dimension)

    def get_embedding(self, note_id: str) -> list[float] | None:
        return self._embeddings().get_embedding(note_id)

    def list_embeddings(
        self,
        limit: int = 1000,
        offset: int = 0,
    ) -> list[dict]:
        return self._embeddings().list_embeddings(limit, offset)

    def delete_embedding(self, note_id: str) -> bool:
        return self._embeddings().delete_embedding(note_id)

    def semantic_search(
        self,
        query_embedding: list[float],
        limit: int = 10,
        min_similarity: float = 0.0,
        include_archived: bool = False,
        include_private: bool = True,
    ) -> list[dict]:
        return self._embeddings().semantic_search(
            query_embedding,
            limit,
            min_similarity,
            include_archived,
            include_private,
        )

    def save_note_chunks(
        self,
        note_id: str,
        chunks: list[tuple[int, str, bytes, str, int, int, int]],
    ) -> None:
        self._embeddings().save_note_chunks(note_id, chunks)

    def get_note_chunks(self, note_id: str, limit: int = 100) -> list[dict]:
        return self._embeddings().get_note_chunks(note_id, limit)

    def delete_note_chunks(self, note_id: str) -> int:
        return self._embeddings().delete_note_chunks(note_id)

    # =========================================================================
    # Вспомогательные аксессоры репозиториев
    # =========================================================================
    def _queue(self) -> QueueRepository:
        if self.queue is None:
            raise RuntimeError("StateManager not connected. Call connect() first.")
        return self.queue

    def _notes(self) -> NotesRepository:
        if self.notes is None:
            raise RuntimeError("StateManager not connected. Call connect() first.")
        return self.notes

    def _embeddings(self) -> EmbeddingRepository:
        if self.embeddings is None:
            raise RuntimeError("StateManager not connected. Call connect() first.")
        return self.embeddings

    def _graph(self) -> GraphRepository:
        if self.graph is None:
            raise RuntimeError("StateManager not connected. Call connect() first.")
        return self.graph

    def _memory(self) -> MemoryRepository:
        if self.memory is None:
            raise RuntimeError("StateManager not connected. Call connect() first.")
        return self.memory

    def _meta(self) -> MetaRepository:
        if self.meta is None:
            raise RuntimeError("StateManager not connected. Call connect() first.")
        return self.meta
