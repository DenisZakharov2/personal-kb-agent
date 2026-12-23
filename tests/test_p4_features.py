"""Тесты P4: alpha-hybrid, провайдеры embeddings, ask_with_sources, Digest/MOC, память 2.0."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import MagicMock

import httpx
import pytest

import kb_agent.agents.mcp_server as mcp_server_mod
import kb_agent.core.embeddings as embeddings_mod
from kb_agent.agents.mcp_server import handle_call_tool, handle_list_tools
from kb_agent.core.digest import build_digest, build_moc, send_telegram_message
from kb_agent.core.embeddings import EmbeddingEngine
from kb_agent.core.memory import MemoryEngine
from kb_agent.core.search import SearchEngine
from kb_agent.processing.pipeline import Pipeline


def _index_note(state, note_id, title, topic, content, tags="", embedding=None):
    state.index_note(note_id=note_id, title=title, tags=tags, topic=topic, content=content)
    if embedding is not None:
        state.save_embedding(note_id, embedding, "test-model", len(embedding))


def _fake_llm(text="", error=None):
    return SimpleNamespace(
        complete=lambda messages, **kw: SimpleNamespace(text=text, error=error),
        is_source_excluded=lambda _sid: False,
    )


class TestAlphaHybrid:
    def _engine(self, monkeypatch):
        engine = EmbeddingEngine()
        monkeypatch.setattr(engine, "_load", lambda: True)
        monkeypatch.setattr(
            engine,
            "embed",
            lambda text, **kwargs: MagicMock(
                embedding=[1.0, 0.0, 0.0], model="test-model", dimension=3
            ),
        )
        return engine

    def test_alpha_controls_source_weight(self, state, monkeypatch):
        engine = self._engine(monkeypatch)
        _index_note(
            state, "fts", "Python код", "Код", "Python код для изучения", embedding=[0.0, 1.0, 0.0]
        )
        _index_note(state, "sem", "Прочее", "Код", "совсем другой текст", embedding=[1.0, 0.0, 0.0])

        fts_only = engine.hybrid_search(state, "Python", limit=10, min_similarity=0.0, alpha=1.0)
        assert fts_only[0]["note_id"] == "fts"

        sem_only = engine.hybrid_search(state, "Python", limit=10, min_similarity=0.0, alpha=0.0)
        by_id = {h["note_id"]: h for h in sem_only}
        assert sem_only[0]["note_id"] == "sem"
        assert by_id["sem"]["score"] == 1.0
        assert by_id["fts"]["search_type"] == "hybrid"  # найден обоими путями

        mixed = engine.hybrid_search(state, "Python", limit=10, min_similarity=0.0, alpha=0.6)
        assert all("score" in h and "fts_score" in h for h in mixed)


class TestRemoteEmbeddingProvider:
    def test_ollama_provider_resolution_and_embed(self, config, monkeypatch):
        ollama_config = config.model_copy(
            update={
                "embedding_provider": "ollama",
                "embedding_model": "nomic-embed-text",
                "embedding_base_url": "http://localhost:11434/v1",
                "local_processing_mode": False,
            }
        )
        captured = {}

        class _FakeResponse:
            status_code = 200

            def raise_for_status(self):
                pass

            def json(self):
                return {"data": [{"embedding": [0.1, 0.2]}]}

        class _FakeClient:
            def __init__(self, *args, **kwargs):
                pass

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def post(self, url, json=None, headers=None):
                captured["url"] = url
                captured["json"] = json
                return _FakeResponse()

        monkeypatch.setattr(embeddings_mod.httpx, "Client", _FakeClient)
        engine = EmbeddingEngine(config=ollama_config)
        assert engine.provider == "ollama"
        assert engine.model_name == "nomic-embed-text"
        assert engine.is_available() is True

        result = engine.embed("текст")
        assert result is not None
        assert result.embedding == [0.1, 0.2]
        assert captured["url"].endswith("/embeddings")
        assert captured["json"]["model"] == "nomic-embed-text"

    def test_local_mode_blocks_remote_provider(self, config):
        blocked = config.model_copy(
            update={
                "embedding_provider": "openai",
                "local_processing_mode": True,
                "openai_base_url": "https://api.openai.com/v1",
                "embedding_base_url": "",
            }
        )
        engine = EmbeddingEngine(config=blocked)
        assert engine.is_available() is False

    def test_unknown_provider_raises(self):
        with pytest.raises(ValueError):
            EmbeddingEngine(provider="magic")


class TestAskWithSources:
    def test_fallback_fts_and_citations(self, config, state):
        _index_note(state, "n1", "Про нейросети", "ИИ", "нейросети меняют мир")
        unavailable = SimpleNamespace(is_available=lambda: False)
        engine = SearchEngine(config, state, _fake_llm(text="Нейросети меняют мир."))
        result = engine.ask_with_sources(
            "нейросети", embedding_engine=unavailable, include_private=False
        )
        assert result["enough_data"] is True
        assert "[[n1|Про нейросети]]" in result["answer"]
        assert result["sources"][0]["note_id"] == "n1"

    def test_mcp_tool_listed_and_roundtrip(self, config, state, monkeypatch):
        monkeypatch.setattr(mcp_server_mod, "load_config", lambda: config)
        _index_note(state, "n1", "Про нейросети", "ИИ", "нейросети меняют мир")
        tools = asyncio.run(handle_list_tools())
        assert "kb_ask_with_sources" in [t.name for t in tools]

        # LLM в MCP runtime берётся из _runtime (load_config) — без сети он вернёт ошибку
        # только при реальном запросе; проверяем структуру через прямой движок выше,
        # здесь — только валидацию аргументов.
        r = asyncio.run(handle_call_tool("kb_ask_with_sources", {}))
        assert r.isError is True
        assert r.structuredContent["code"] == "invalid_argument"


class TestPipelineAutoEmbed:
    def test_embed_note_saves_embedding(self, config, state, monkeypatch):
        class _FakeEngine:
            def __init__(self, *args, **kwargs):
                pass

            def is_available(self):
                return True

            def embed(self, text):
                return SimpleNamespace(embedding=[0.5, 0.5], model="fake-model", dimension=2)

        monkeypatch.setattr(embeddings_mod, "EmbeddingEngine", _FakeEngine)
        _index_note(state, "n1", "Заметка", "Тема", "текст заметки")
        pipeline = Pipeline(config)
        pipeline._embed_note("n1", "текст заметки")
        # Pipeline создаёт свой StateManager на тот же db_path — читаем через него же
        vector = pipeline.state.get_embedding("n1")
        assert vector == [0.5, 0.5]
        pipeline.state.close()


class TestDigestP4:
    def test_digest_recorded_in_history(self, config, state):
        _index_note(state, "n1", "Заметка", "ИИ", "текст про ИИ")
        path = build_digest(state, _fake_llm(text="# Дайджест\n- [[n1]]"), config, period="all")
        assert path is not None
        digests = state.list_digests()
        assert len(digests) == 1
        assert digests[0]["file_path"] == path
        assert digests[0]["content_hash"]

    def test_digest_stdout_output(self, config, state, capsys):
        _index_note(state, "n1", "Заметка", "ИИ", "текст про ИИ")
        result = build_digest(
            state, _fake_llm(text="# Дайджест\nтекст"), config, period="all", output="stdout"
        )
        assert result is None
        assert "# Дайджест" in capsys.readouterr().out
        assert len(state.list_digests()) == 1

    def test_digest_llm_error_fallback_lists_notes(self, config, state):
        _index_note(state, "n1", "Заметка", "ИИ", "текст про ИИ")
        path = build_digest(state, _fake_llm(text="", error="down"), config, period="all")
        assert path is not None
        from pathlib import Path

        text = Path(path).read_text(encoding="utf-8")
        assert "[[n1]]" in text
        assert "Ошибка формирования" not in text

    def test_telegram_requires_config_and_sends(self, config, monkeypatch):
        with pytest.raises(ValueError):
            send_telegram_message("текст", config)
        configured = config.model_copy(
            update={"telegram_bot_token": "tok123", "telegram_chat_id": "42"}
        )
        seen = {}

        def handler(request: httpx.Request) -> httpx.Response:
            seen["url"] = str(request.url)
            return httpx.Response(200, json={"ok": True})

        send_telegram_message("привет", configured, transport=httpx.MockTransport(handler))
        assert "bottok123/sendMessage" in seen["url"]


class TestMocP4:
    def test_per_topic_and_all_topics(self, config, state):
        _index_note(state, "n1", "Про ИИ", "ИИ", "текст")
        _index_note(state, "n2", "Про кошек", "Животные", "мяу")
        llm = _fake_llm(text="# MOC\n- [[n1]]")

        single = build_moc(state, llm, config, topic="ИИ")
        assert single.endswith("MOC/ii.md") or "MOC" in single
        from pathlib import Path

        assert "MOC" in Path(single).parent.name

        paths = build_moc(state, llm, config, all_topics=True)
        assert isinstance(paths, list) and len(paths) == 2
        assert all(Path(p).exists() for p in paths)

    def test_moc_fallback_without_llm(self, config, state):
        _index_note(state, "n1", "Про ИИ", "ИИ", "текст")
        path = build_moc(state, _fake_llm(text="", error="down"), config)
        from pathlib import Path

        text = Path(path).read_text(encoding="utf-8")
        assert "[[n1]]" in text
        assert "Ошибка формирования" not in text


class TestMemory2:
    def test_session_touch_and_summary(self, config, state):
        engine = MemoryEngine(state, llm=_fake_llm(text="Пользователь интересуется ИИ."))
        mid = engine.remember("Любит нейросети", session_id="sess-1", importance=4)
        assert mid
        session = state.get_session("sess-1")
        assert session is not None
        assert session["message_count"] == 1

        summary = engine.summarize_session("sess-1")
        assert summary == "Пользователь интересуется ИИ."
        assert state.get_session("sess-1")["summary"] == summary

    def test_current_session_priority(self, state):
        engine = MemoryEngine(state)
        engine.remember("факт про тесты один", session_id="sess-b", importance=3)
        engine.remember("факт про тесты два", session_id="sess-a", importance=3)
        result = engine.recall("факт тесты", current_session_id="sess-a", include_kb=False)
        assert result["memories"][0]["session_id"] == "sess-a"

    def test_cleanup_expired(self, state):
        engine = MemoryEngine(state)
        conn = state.connect()
        conn.execute(
            "INSERT INTO agent_memories (memory_id, content, expires_at) "
            "VALUES ('old0000000', 'Старое', '2000-01-01T00:00:00+00:00')"
        )
        conn.commit()
        assert engine.cleanup_expired() == 1
