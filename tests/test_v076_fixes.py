"""Регрессионные тесты v0.7.6: RuntimeServices, контракт ошибок, векторный индекс."""

from __future__ import annotations

import asyncio
import json
import threading
from types import SimpleNamespace

from typer.testing import CliRunner

from kb_agent.cli.main import app
from kb_agent.cli.output import error_payload
from kb_agent.core.runtime_services import RuntimeServices
from kb_agent.core.search import SearchEngine, SearchResult
from kb_agent.utils.errors import error_contract


class TestRuntimeServices:
    """Единый кэш EmbeddingEngine / Reranker / LLMClient (RuntimeServices)."""

    def test_llm_client_cached_and_replaced_on_config_change(self, config, monkeypatch) -> None:
        import kb_agent.processing.llm_client as llm_mod

        created: list[object] = []

        class FakeLLM:
            def __init__(self, cfg) -> None:
                self.cfg = cfg
                self.closed = False
                created.append(self)

            def close(self) -> None:
                self.closed = True

        monkeypatch.setattr(llm_mod, "LLMClient", FakeLLM)
        services = RuntimeServices()

        first = services.get_llm_client(config)
        second = services.get_llm_client(config)
        assert first is second
        assert len(created) == 1

        changed = config.model_copy(update={"openai_model": "other-model"})
        third = services.get_llm_client(changed)
        assert third is not first
        assert len(created) == 2
        assert first.closed is True  # type: ignore[attr-defined]

        services.close()
        assert third.closed is True  # type: ignore[attr-defined]

    def test_embedding_engine_cached_by_key_and_closed_on_replace(
        self, config, monkeypatch
    ) -> None:
        import kb_agent.core.embeddings as emb_mod

        created: list[object] = []

        class FakeEngine:
            def __init__(self, *args, **kwargs) -> None:
                self.kwargs = kwargs
                self.closed = False
                created.append(self)

            def close(self) -> None:
                self.closed = True

        monkeypatch.setattr(emb_mod, "EmbeddingEngine", FakeEngine)
        services = RuntimeServices()

        first = services.get_embedding_engine(config)
        assert services.get_embedding_engine(config) is first
        assert len(created) == 1

        changed = config.model_copy(update={"embedding_model": "other-embed"})
        second = services.get_embedding_engine(changed)
        assert second is not first
        assert len(created) == 2
        assert first.closed is True  # type: ignore[attr-defined]

        services.close()
        assert second.closed is True  # type: ignore[attr-defined]

    def test_reranker_cached_and_replaced_on_model_change(self, config, monkeypatch) -> None:
        import kb_agent.core.reranker as rerank_mod

        created: list[object] = []

        class FakeReranker:
            def __init__(self, *args, **kwargs) -> None:
                self.kwargs = kwargs
                created.append(self)

        monkeypatch.setattr(rerank_mod, "Reranker", FakeReranker)
        services = RuntimeServices()

        first = services.get_reranker(config)
        assert services.get_reranker(config) is first
        assert len(created) == 1

        second = services.get_reranker(config, model_name="other-reranker")
        assert second is not first

    def test_services_thread_safe_single_instance(self, config, monkeypatch) -> None:
        import kb_agent.processing.llm_client as llm_mod

        created: list[object] = []

        class FakeLLM:
            def __init__(self, cfg) -> None:
                created.append(self)

            def close(self) -> None:
                pass

        monkeypatch.setattr(llm_mod, "LLMClient", FakeLLM)
        services = RuntimeServices()
        results: list[object] = []
        lock = threading.Lock()

        def worker() -> None:
            client = services.get_llm_client(config)
            with lock:
                results.append(client)

        threads = [threading.Thread(target=worker) for _ in range(8)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()

        assert len(created) == 1
        assert all(item is results[0] for item in results)

    def test_mcp_runtime_delegates_to_runtime_services(self, config, monkeypatch) -> None:
        import kb_agent.agents.mcp.runtime as rt_mod
        import kb_agent.core.embeddings as emb_mod

        class FakeEngine:
            def __init__(self, *args, **kwargs) -> None:
                self.closed = False

            def close(self) -> None:
                self.closed = True

        monkeypatch.setattr(emb_mod, "EmbeddingEngine", FakeEngine)
        runtime = rt_mod._Runtime()
        first = runtime.get_embedding_engine(config)
        second = rt_mod._runtime.get_embedding_engine(config)
        assert first is second
        assert first is rt_mod.runtime_services.get_embedding_engine(config)
        runtime.close()

    def test_search_engine_reuses_cached_engines_across_instances(self, config, state, monkeypatch):
        import kb_agent.core.embeddings as emb_mod
        import kb_agent.core.reranker as rerank_mod

        engine_creations: list[object] = []

        class FakeEngine:
            def __init__(self, *args, **kwargs) -> None:
                engine_creations.append(self)

            def is_available(self) -> bool:
                return False

            def close(self) -> None:
                pass

        reranker_creations: list[object] = []

        class FakeReranker:
            def __init__(self, *args, **kwargs) -> None:
                reranker_creations.append(self)

            def score(self, query: str, texts: list[str]):
                return None

        monkeypatch.setattr(emb_mod, "EmbeddingEngine", FakeEngine)
        monkeypatch.setattr(rerank_mod, "Reranker", FakeReranker)
        llm = SimpleNamespace()
        results = [
            SearchResult(note_id="n1", title="T", tags="", topic="", content="text"),
        ]

        SearchEngine(config, state, llm).ask_with_sources("q", include_private=False)
        SearchEngine(config, state, llm).ask_with_sources("q", include_private=False)
        SearchEngine(config, state, llm).rerank("q", results)
        SearchEngine(config, state, llm).rerank("q", results)

        assert len(engine_creations) == 1
        assert len(reranker_creations) == 1


class TestUnifiedErrorContract:
    """Единый контракт ошибок error_code/retryable/hint в MCP и CLI."""

    def test_contract_defaults_and_overrides(self) -> None:
        retryable = error_contract("rate_limited", "slow down")
        assert retryable == {
            "error_code": "rate_limited",
            "message": "slow down",
            "retryable": True,
            "hint": retryable["hint"],
        }
        assert retryable["hint"]

        fixed = error_contract("invalid_argument", "bad arg")
        assert fixed["retryable"] is False
        assert fixed["hint"]

        custom = error_contract("invalid_argument", "bad arg", retryable=True, hint="custom hint")
        assert custom["retryable"] is True
        assert custom["hint"] == "custom hint"

    def test_mcp_error_result_contains_contract_and_legacy_code(self) -> None:
        from kb_agent.agents.mcp.helpers import _error_result

        result = _error_result("invalid_argument", "bad")
        payload = result.structuredContent
        assert result.isError is True
        assert payload["code"] == "invalid_argument"
        assert payload["error_code"] == "invalid_argument"
        assert payload["message"] == "bad"
        assert payload["retryable"] is False
        assert payload["hint"]

        limited = _error_result("rate_limited", "wait")
        assert limited.structuredContent["error_code"] == "rate_limited"
        assert limited.structuredContent["retryable"] is True

    def test_mcp_call_tool_error_has_full_contract(self) -> None:
        from kb_agent.agents.mcp.server import handle_call_tool

        result = asyncio.run(handle_call_tool("nonexistent_tool_v076", {}))
        payload = result.structuredContent
        assert result.isError is True
        assert payload["code"] == "unknown_tool"
        assert payload["error_code"] == "unknown_tool"
        assert payload["retryable"] is False
        assert payload["hint"]

    def test_cli_error_payload_keeps_legacy_error_field(self) -> None:
        payload = error_payload("not_found", "нет объекта", source_id="s1")
        assert payload["error"] == "нет объекта"
        assert payload["error_code"] == "not_found"
        assert payload["message"] == "нет объекта"
        assert payload["retryable"] is False
        assert payload["hint"]
        assert payload["source_id"] == "s1"

    def test_cli_json_error_includes_contract(self) -> None:
        runner = CliRunner()
        result = runner.invoke(
            app,
            ["self-improve", "list", "--status", "bogus", "--json"],
            prog_name="kb-agent",
        )
        assert result.exit_code == 1, result.output
        data = json.loads(result.output)
        assert data["error_code"] == "invalid_argument"
        assert data["retryable"] is False
        assert data["hint"]
        assert data["error"] == data["message"]


def _add_chunk(state, note_id: str, vector: list[float], *, text: str = "") -> None:
    from kb_agent.utils.vector_math import pack_vector

    dim = len(vector)
    state.index_note(
        note_id=note_id,
        title=f"Заметка {note_id}",
        tags="",
        topic="Общее",
        content=text or f"контент {note_id}",
    )
    state.save_note_chunks(
        note_id,
        [(0, text or f"чанк {note_id}", pack_vector(vector), "m", dim, 0, 10)],
    )


def _chunk_engine(config, vector: list[float]):
    from unittest.mock import MagicMock

    from kb_agent.core.embeddings import EmbeddingEngine, EmbeddingResult

    engine = EmbeddingEngine(config=config)
    engine.embed = MagicMock(  # type: ignore[method-assign]
        return_value=EmbeddingResult(text="q", embedding=vector, model="m", dimension=len(vector))
    )
    return engine


class TestChunkVectorIndex:
    """In-memory векторный индекс semantic_search_chunks (v0.7.6)."""

    def test_snapshot_reused_without_repeated_full_scan(self, config, state) -> None:
        _add_chunk(state, "n1", [1.0, 0.0])
        _add_chunk(state, "n2", [0.0, 1.0])
        engine = _chunk_engine(config, [1.0, 0.0])

        conn = state.connect()
        captured: list[str] = []
        conn.set_trace_callback(captured.append)
        try:
            first = engine.semantic_search_chunks(state, "q", limit=2, min_similarity=0.0)
            second = engine.semantic_search_chunks(state, "q", limit=2, min_similarity=0.0)
        finally:
            conn.set_trace_callback(None)

        assert [item["note_id"] for item in first] == ["n1", "n2"]
        assert [item["note_id"] for item in second] == ["n1", "n2"]
        chunk_scans = [sql for sql in captured if "FROM note_chunks" in sql]
        assert len(chunk_scans) == 1

    def test_invalidated_after_new_chunks_written(self, config, state) -> None:
        _add_chunk(state, "n1", [1.0, 0.0])
        engine = _chunk_engine(config, [1.0, 0.0])
        first = engine.semantic_search_chunks(state, "q", limit=5, min_similarity=0.0)
        assert [item["note_id"] for item in first] == ["n1"]

        _add_chunk(state, "n2", [1.0, 0.0])
        second = engine.semantic_search_chunks(state, "q", limit=5, min_similarity=0.0)
        assert {item["note_id"] for item in second} == {"n1", "n2"}

    def test_privacy_change_invalidates_snapshot(self, config, state) -> None:
        _add_chunk(state, "pub", [1.0, 0.0])
        engine = _chunk_engine(config, [1.0, 0.0])
        first = engine.semantic_search_chunks(
            state, "q", limit=5, min_similarity=0.0, include_private=False
        )
        assert [item["note_id"] for item in first] == ["pub"]

        conn = state.connect()
        conn.execute("UPDATE notes SET is_private = 1 WHERE note_id = 'pub'")
        conn.commit()
        second = engine.semantic_search_chunks(
            state, "q", limit=5, min_similarity=0.0, include_private=False
        )
        assert second == []
        # При include_private=True приватная заметка по-прежнему доступна.
        third = engine.semantic_search_chunks(
            state, "q", limit=5, min_similarity=0.0, include_private=True
        )
        assert [item["note_id"] for item in third] == ["pub"]

    def test_mixed_dimensions_are_filtered_by_query_dimension(self, config, state) -> None:
        _add_chunk(state, "n2", [1.0, 0.0])
        _add_chunk(state, "n3", [1.0, 0.0, 0.0])

        engine2 = _chunk_engine(config, [1.0, 0.0])
        result2 = engine2.semantic_search_chunks(state, "q", limit=5, min_similarity=0.0)
        assert [item["note_id"] for item in result2] == ["n2"]

        engine3 = _chunk_engine(config, [1.0, 0.0, 0.0])
        result3 = engine3.semantic_search_chunks(state, "q", limit=5, min_similarity=0.0)
        assert [item["note_id"] for item in result3] == ["n3"]

    def test_fallback_without_numpy(self, config, state, monkeypatch) -> None:
        import kb_agent.core.vector_index as vi_mod

        _add_chunk(state, "n1", [1.0, 0.0])
        _add_chunk(state, "n2", [0.0, 1.0])
        monkeypatch.setattr(vi_mod, "_HAS_NUMPY", False)
        engine = _chunk_engine(config, [1.0, 0.0])
        results = engine.semantic_search_chunks(state, "q", limit=2, min_similarity=0.0)
        assert [item["note_id"] for item in results] == ["n1", "n2"]
