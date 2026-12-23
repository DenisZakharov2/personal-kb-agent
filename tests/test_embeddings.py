"""Тесты семантического поиска (P2-C)."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import MagicMock, patch

from kb_agent.config import AppConfig
from kb_agent.core.embeddings import EmbeddingEngine, _cosine_similarity
from kb_agent.storage.state import StateManager


def _make_config(temp_dir: Path) -> AppConfig:
    return AppConfig(
        vault_path=temp_dir / "vault",
        data_dir=temp_dir / "data",
        db_path=temp_dir / "data" / "state.db",
        sources_path=temp_dir / "data" / "sources.yaml",
        profile_path=temp_dir / "data" / "user_profile.yaml",
        log_path=temp_dir / "data" / "kb_agent.log",
        prompts_dir=temp_dir / "config" / "prompts",
        llm_provider="ollama",
        openai_api_key=None,
        openai_model="test-model",
        openai_temperature=0.0,
        openai_max_tokens=1000,
        telegram_channels="",
        youtube_channels="",
        yt_months=1,
        yt_sub_langs="ru,en",
        limit=10,
    )


def _add_note_with_embedding(
    state: StateManager,
    note_id: str,
    title: str,
    content: str,
    embedding: list[float],
    model: str = "test-model",
    topic: str = "Общее",
    tags: str = "",
    is_private: int = 0,
) -> None:
    """Добавляет заметку с эмбеддингом в БД."""
    conn = state.connect()
    conn.execute(
        """
        INSERT INTO notes (note_id, title, topic, tags, is_private, created_at, updated_at)
        VALUES (?, ?, ?, ?, ?, datetime('now'), datetime('now'))
        """,
        (note_id, title, topic, tags, is_private),
    )
    conn.execute(
        """
        INSERT INTO notes_fts (note_id, title, tags, topic, content)
        VALUES (?, ?, ?, ?, ?)
        """,
        (note_id, title, tags, topic, content),
    )
    state.save_embedding(note_id, embedding, model, len(embedding))


class TestCosineSimilarity:
    def test_identical_vectors(self):
        v = [1.0, 0.0, 0.0]
        assert _cosine_similarity(v, v) == 1.0

    def test_orthogonal_vectors(self):
        assert _cosine_similarity([1.0, 0.0], [0.0, 1.0]) == 0.0

    def test_opposite_vectors(self):
        assert _cosine_similarity([1.0, 0.0], [-1.0, 0.0]) == -1.0

    def test_zero_vector(self):
        assert _cosine_similarity([0.0, 0.0], [1.0, 0.0]) == 0.0


class TestEmbeddingEngineEmbed:
    def test_embed_returns_none_when_unavailable(self):
        engine = EmbeddingEngine(model_name="nonexistent-model")
        with patch.object(engine, "_load", return_value=False):
            result = engine.embed("текст")
            assert result is None


class TestSaveAndGetEmbedding:
    def test_save_and_get_embedding(self, state):
        conn = state.connect()
        conn.execute(
            "INSERT INTO notes (note_id, title, created_at, updated_at) "
            "VALUES ('note-1', 'Заголовок', datetime('now'), datetime('now'))"
        )
        conn.execute(
            "INSERT INTO notes_fts (note_id, title, tags, topic, content) "
            "VALUES ('note-1', 'Заголовок', '', 'Общее', '')"
        )
        conn.commit()
        emb = [0.1, 0.2, 0.3]
        state.save_embedding("note-1", emb, "test-model", 3)
        got = state.get_embedding("note-1")
        assert got == emb

    def test_get_embedding_missing(self, state):
        assert state.get_embedding("nonexistent") is None

    def test_save_embedding_overwrites(self, state):
        conn = state.connect()
        conn.execute(
            "INSERT INTO notes (note_id, title, created_at, updated_at) "
            "VALUES ('note-1', 'Заголовок', datetime('now'), datetime('now'))"
        )
        conn.execute(
            "INSERT INTO notes_fts (note_id, title, tags, topic, content) "
            "VALUES ('note-1', 'Заголовок', '', 'Общее', '')"
        )
        conn.commit()
        state.save_embedding("note-1", [0.1, 0.2], "model-a", 2)
        state.save_embedding("note-1", [0.9, 0.9], "model-b", 2)
        got = state.get_embedding("note-1")
        assert got == [0.9, 0.9]

    def test_delete_embedding(self, state):
        conn = state.connect()
        conn.execute(
            "INSERT INTO notes (note_id, title, created_at, updated_at) "
            "VALUES ('note-1', 'Заголовок', datetime('now'), datetime('now'))"
        )
        conn.execute(
            "INSERT INTO notes_fts (note_id, title, tags, topic, content) "
            "VALUES ('note-1', 'Заголовок', '', 'Общее', '')"
        )
        conn.commit()
        state.save_embedding("note-1", [0.1, 0.2], "model-a", 2)
        assert state.delete_embedding("note-1") is True
        assert state.get_embedding("note-1") is None
        assert state.delete_embedding("note-1") is False


class TestSemanticSearch:
    def test_semantic_search_returns_notes(self, state, temp_dir):
        # Эмбеддинги близкие к запросу [1, 0, 0]
        _add_note_with_embedding(
            state,
            "n1",
            "Заметка о Python",
            "Изучаем Python",
            [1.0, 0.0, 0.0],
        )
        _add_note_with_embedding(
            state,
            "n2",
            "Заметка о готовке",
            "Рецепт борща",
            [0.0, 1.0, 0.0],
        )

        results = state.semantic_search([1.0, 0.0, 0.0], limit=10)
        assert len(results) == 2
        # Первая должна быть n1 (сходство 1.0)
        assert results[0]["note_id"] == "n1"
        assert results[0]["similarity"] == 1.0
        assert results[1]["note_id"] == "n2"
        assert results[1]["similarity"] == 0.0

    def test_semantic_search_min_similarity(self, state):
        _add_note_with_embedding(
            state,
            "n1",
            "Заметка 1",
            "контент 1",
            [1.0, 0.0, 0.0],
        )
        _add_note_with_embedding(
            state,
            "n2",
            "Заметка 2",
            "контент 2",
            [0.0, 1.0, 0.0],
        )

        # Только n1 с similarity >= 0.5
        results = state.semantic_search([1.0, 0.0, 0.0], limit=10, min_similarity=0.5)
        assert len(results) == 1
        assert results[0]["note_id"] == "n1"

    def test_semantic_search_empty(self, state):
        results = state.semantic_search([1.0, 0.0, 0.0], limit=10)
        assert results == []

    def test_list_embeddings(self, state):
        conn = state.connect()
        conn.execute(
            "INSERT INTO notes (note_id, title, created_at, updated_at) "
            "VALUES ('n1', 'Заголовок 1', datetime('now'), datetime('now'))"
        )
        conn.execute(
            "INSERT INTO notes (note_id, title, created_at, updated_at) "
            "VALUES ('n2', 'Заголовок 2', datetime('now'), datetime('now'))"
        )
        conn.execute(
            "INSERT INTO notes_fts (note_id, title, tags, topic, content) "
            "VALUES ('n1', 'Заголовок 1', '', 'Общее', '')"
        )
        conn.execute(
            "INSERT INTO notes_fts (note_id, title, tags, topic, content) "
            "VALUES ('n2', 'Заголовок 2', '', 'Общее', '')"
        )
        conn.commit()
        state.save_embedding("n1", [0.1, 0.2], "model-a", 2)
        state.save_embedding("n2", [0.3, 0.4], "model-b", 2)
        embeddings = state.list_embeddings()
        assert len(embeddings) == 2
        ids = {e["note_id"] for e in embeddings}
        assert ids == {"n1", "n2"}

    def test_stats_includes_embeddings(self, state):
        conn = state.connect()
        conn.execute(
            "INSERT INTO notes (note_id, title, created_at, updated_at) "
            "VALUES ('n1', 'Заголовок', datetime('now'), datetime('now'))"
        )
        conn.execute(
            "INSERT INTO notes_fts (note_id, title, tags, topic, content) "
            "VALUES ('n1', 'Заголовок', '', 'Общее', '')"
        )
        conn.commit()
        state.save_embedding("n1", [0.1, 0.2], "model-a", 2)
        stats = state.stats()
        assert stats["note_embeddings"] == 1


class TestEmbeddingEngineSemanticSearch:
    def test_engine_semantic_search_mocks_model(self, state, temp_dir, monkeypatch):
        engine = EmbeddingEngine()
        # Мокаем _load и embed
        monkeypatch.setattr(engine, "_load", lambda: True)
        monkeypatch.setattr(
            engine,
            "embed",
            lambda text, **kwargs: MagicMock(
                embedding=[1.0, 0.0, 0.0],
                model="test-model",
                dimension=3,
            ),
        )

        _add_note_with_embedding(
            state,
            "n1",
            "Заметка о Python",
            "Изучаем Python",
            [1.0, 0.0, 0.0],
        )

        results = engine.semantic_search(state, "Python", limit=10)
        assert len(results) == 1
        assert results[0]["note_id"] == "n1"

    def test_semantic_search_excludes_private_when_requested(self, state, monkeypatch):
        """include_private=False не выдаёт приватные заметки (6.2, fixes-plan)."""
        engine = EmbeddingEngine()
        monkeypatch.setattr(engine, "_load", lambda: True)
        monkeypatch.setattr(
            engine,
            "embed",
            lambda text, **kwargs: MagicMock(
                embedding=[1.0, 0.0, 0.0], model="test-model", dimension=3
            ),
        )
        _add_note_with_embedding(state, "pub", "Публичная Python", "Python код", [1.0, 0.0, 0.0])
        _add_note_with_embedding(
            state, "priv", "Приватная Python", "Python секрет", [1.0, 0.0, 0.0], is_private=1
        )

        results = engine.semantic_search(state, "Python", limit=10, include_private=False)
        assert [r["note_id"] for r in results] == ["pub"]

    def test_hybrid_search_excludes_private_when_requested(self, state, monkeypatch):
        """Гибридный поиск с include_private=False исключает приватные из обеих частей."""
        engine = EmbeddingEngine()
        monkeypatch.setattr(engine, "_load", lambda: True)
        monkeypatch.setattr(
            engine,
            "embed",
            lambda text, **kwargs: MagicMock(
                embedding=[1.0, 0.0, 0.0], model="test-model", dimension=3
            ),
        )
        _add_note_with_embedding(state, "pub", "Публичная Python", "Python код", [1.0, 0.0, 0.0])
        _add_note_with_embedding(
            state, "priv", "Приватная Python", "Python секрет", [1.0, 0.0, 0.0], is_private=1
        )

        results = engine.hybrid_search(state, "Python", limit=10, include_private=False)
        assert "priv" not in {r["note_id"] for r in results}


class TestEmbeddingEngineHybridSearch:
    def test_engine_hybrid_search_mocks_model(self, state, temp_dir, monkeypatch):
        engine = EmbeddingEngine()
        monkeypatch.setattr(engine, "_load", lambda: True)
        monkeypatch.setattr(
            engine,
            "embed",
            lambda text, **kwargs: MagicMock(
                embedding=[1.0, 0.0, 0.0],
                model="test-model",
                dimension=3,
            ),
        )

        _add_note_with_embedding(
            state,
            "n1",
            "Заметка о Python",
            "Изучаем Python",
            [1.0, 0.0, 0.0],
        )
        # FTS5 найдёт эту заметку по запросу "Python"
        results = engine.hybrid_search(state, "Python", limit=10)
        assert len(results) >= 1
        ids = {r["note_id"] for r in results}
        assert "n1" in ids


class TestMcpSemanticStructuredOutput:
    """Структурированный ответ kb_semantic_search + приватность (fixes-plan 01/04)."""

    def test_semantic_search_returns_structured_and_excludes_private(
        self, config, state, monkeypatch
    ):
        import asyncio

        import kb_agent.agents.mcp_server as mcp_server_mod
        from kb_agent.agents.mcp_server import handle_call_tool

        seen: dict = {}

        class _FakeEngine:
            def __init__(self, *args, **kwargs):
                pass

            def is_available(self) -> bool:
                return True

            def semantic_search(self, _state, _query, **kwargs):
                seen.update(kwargs)
                return [
                    {
                        "note_id": "n1",
                        "title": "Заметка о Python",
                        "tags": "python",
                        "topic": "Код",
                        "content": "Изучаем Python",
                        "similarity": 0.87,
                        "source_id": None,
                        "canonical_url": None,
                        "file_path": None,
                        "model": "test-model",
                    }
                ]

        monkeypatch.setattr(mcp_server_mod, "EmbeddingEngine", _FakeEngine)
        monkeypatch.setattr(mcp_server_mod, "load_config", lambda: config)

        result = asyncio.run(handle_call_tool("kb_semantic_search", {"query": "Python"}))

        assert seen["include_private"] is False
        assert isinstance(result, tuple), "ожидается структурированный ответ (text, structured)"
        structured = result[1]
        assert structured["total"] == 1
        item = structured["items"][0]
        assert item["note_id"] == "n1"
        assert item["is_private"] is False
        assert "similarity=0.8700" in item["relevance_reason"]
