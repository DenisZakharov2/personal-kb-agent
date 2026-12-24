"""In-memory векторный индекс для ``note_chunks`` (v0.7.6).

Кэширует нормализованные BLOB-векторы чанков и их метаданные в памяти, чтобы
не читать и не распаковывать все BLOB-эмбеддинги из SQLite на каждый запрос.
Ранее ``semantic_search_chunks`` делал full-scan таблицы ``note_chunks`` на
каждый вызов; теперь полный скан выполняется только при инвалидации кэша.

Инвалидация — по отпечатку состояния БД:
- ``PRAGMA data_version`` + ``id(conn)`` — изменения из других соединений;
- ``conn.total_changes`` — изменения в этом соединении;
- mtime/size файла БД и WAL — изменения из других процессов.

При наличии ``numpy`` для каждой размерности хранится готовая матрица
``float32 (N, dim)`` и сходство считается одним ``matmul``; без ``numpy``
используется существующий fallback ``cosine_scores_matrix`` (``array("f")``).
Поиск остаётся точным (kNN), без приближения ANN.
"""

from __future__ import annotations

import math
import sqlite3
import threading
from collections.abc import Sequence
from dataclasses import dataclass, field
from importlib import import_module
from importlib.util import find_spec
from pathlib import Path
from typing import TYPE_CHECKING, Any

from kb_agent.utils.logger import setup_logger
from kb_agent.utils.vector_math import cosine_scores_matrix

if TYPE_CHECKING:
    from kb_agent.storage.state import StateManager

logger = setup_logger("kb_agent.core.vector_index")

_HAS_NUMPY = find_spec("numpy") is not None


@dataclass(frozen=True)
class ChunkVectorEntry:
    """Метаданные одного чанка, нужные для выдачи и фильтрации приватности."""

    chunk_id: str
    note_id: str
    chunk_index: int
    text: str
    model: str
    is_private: bool
    is_archived: bool


@dataclass
class _DimBucket:
    """Векторы и метаданные чанков одной размерности."""

    dim: int
    entries: list[ChunkVectorEntry]
    blobs: list[bytes] = field(default_factory=list)
    joined: bytes | None = None
    matrix: Any = None


@dataclass
class ChunkVectorSnapshot:
    """Снимок всех чанков с эмбеддингами на момент отпечатка БД."""

    signature: tuple[object, ...]
    total_chunks: int
    invalid_blobs: int
    buckets: dict[int, _DimBucket]

    def search(
        self,
        query_vec: Sequence[float],
        *,
        top_k: int,
        min_similarity: float,
        include_private: bool,
    ) -> list[tuple[float, ChunkVectorEntry]]:
        """Возвращает top_k (score, entry) по косинусному сходству."""
        dim = len(query_vec)
        bucket = self.buckets.get(dim)
        if bucket is None or not bucket.entries:
            return []

        entries = bucket.entries
        visible = [
            index
            for index, entry in enumerate(entries)
            if not entry.is_archived and (include_private or not entry.is_private)
        ]
        if not visible:
            return []

        if _HAS_NUMPY and bucket.matrix is not None:
            np = import_module("numpy")
            q_norm = math.sqrt(sum(float(x) * float(x) for x in query_vec))
            if q_norm == 0.0:
                q_norm = 1.0
            q = np.asarray([float(x) / q_norm for x in query_vec], dtype=np.float32)
            matrix = bucket.matrix if len(visible) == len(entries) else bucket.matrix[visible]
            scores = (matrix @ q).tolist()
        else:
            blobs = [bucket.blobs[index] for index in visible]
            scores = cosine_scores_matrix(blobs, query_vec, dim)

        scored: list[tuple[float, ChunkVectorEntry]] = []
        for score, index in zip(scores, visible, strict=True):
            if float(score) >= min_similarity:
                scored.append((float(score), entries[index]))
        scored.sort(key=lambda item: item[0], reverse=True)
        return scored[:top_k]


def _file_sig(path: Path) -> tuple[int, int]:
    try:
        stat = path.stat()
        return (stat.st_mtime_ns, stat.st_size)
    except OSError:
        return (0, 0)


def _connection_signature(state: StateManager, conn: sqlite3.Connection) -> tuple[object, ...]:
    """Отпечаток состояния ``note_chunks``/``notes`` в БД."""
    db_path = Path(state.db_path).resolve()
    wal_path = db_path.with_name(db_path.name + "-wal")
    try:
        data_version = int(conn.execute("PRAGMA data_version").fetchone()[0])
    except sqlite3.Error:
        data_version = 0
    try:
        total_changes = int(conn.total_changes)
    except sqlite3.Error:
        total_changes = 0
    return (
        str(db_path),
        id(conn),
        data_version,
        total_changes,
        _file_sig(db_path),
        _file_sig(wal_path),
    )


def _load_snapshot(conn: sqlite3.Connection, signature: tuple[object, ...]) -> ChunkVectorSnapshot:
    rows = conn.execute(
        """
        SELECT c.chunk_id, c.note_id, c.chunk_index, c.text, c.embedding_blob, c.model,
               COALESCE(n.is_private, 0) AS is_private,
               COALESCE(n.is_archived, 0) AS is_archived
        FROM note_chunks c
        JOIN notes n ON n.note_id = c.note_id
        """
    ).fetchall()

    grouped: dict[int, tuple[list[ChunkVectorEntry], list[bytes]]] = {}
    invalid_blobs = 0
    total_chunks = 0
    for row in rows:
        blob = row["embedding_blob"]
        if blob is None:
            continue
        raw = bytes(blob)
        if len(raw) == 0 or len(raw) % 4 != 0:
            invalid_blobs += 1
            continue
        dim = len(raw) // 4
        entries, blobs = grouped.setdefault(dim, ([], []))
        entries.append(
            ChunkVectorEntry(
                chunk_id=str(row["chunk_id"]),
                note_id=str(row["note_id"]),
                chunk_index=int(row["chunk_index"]),
                text=str(row["text"] or ""),
                model=str(row["model"] or ""),
                is_private=bool(row["is_private"]),
                is_archived=bool(row["is_archived"]),
            )
        )
        blobs.append(raw)
        total_chunks += 1

    buckets: dict[int, _DimBucket] = {}
    for dim, (entries, blobs) in grouped.items():
        bucket = _DimBucket(dim=dim, entries=entries)
        if _HAS_NUMPY:
            np = import_module("numpy")
            joined = b"".join(blobs)
            bucket.joined = joined
            bucket.matrix = np.frombuffer(joined, dtype=np.float32).reshape(len(entries), dim)
        else:
            bucket.blobs = blobs
        buckets[dim] = bucket

    if invalid_blobs:
        logger.warning("Пропущено %d чанков с некорректной длиной embedding_blob", invalid_blobs)
    return ChunkVectorSnapshot(
        signature=signature,
        total_chunks=total_chunks,
        invalid_blobs=invalid_blobs,
        buckets=buckets,
    )


class ChunkVectorIndex:
    """Кэш снимка векторов чанков с инвалидацией по отпечатку БД."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._signature: tuple[object, ...] | None = None
        self._snapshot: ChunkVectorSnapshot | None = None

    def get_snapshot(self, state: StateManager) -> ChunkVectorSnapshot:
        with self._lock:
            conn = state.db.connect()
            signature = _connection_signature(state, conn)
            if self._snapshot is not None and self._signature == signature:
                return self._snapshot
            snapshot = _load_snapshot(conn, signature)
            self._signature = signature
            self._snapshot = snapshot
            return snapshot

    def invalidate(self) -> None:
        """Сбрасывает кэш (например, после ручной переиндексации)."""
        with self._lock:
            self._signature = None
            self._snapshot = None
