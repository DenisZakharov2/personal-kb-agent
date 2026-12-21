"""Регрессионные тесты для исправлений стратегии v0.4.1."""

from __future__ import annotations

import re
from pathlib import Path

import httpx

from kb_agent.core.embeddings import EmbeddingResult
from kb_agent.core.memory import MemoryEngine
from kb_agent.sources.x import collect_x_source
from kb_agent.storage.state import StateManager

REPO_ROOT = Path(__file__).resolve().parent.parent


def test_x_source_blocks_ssrf_redirect(state: StateManager) -> None:
    """collect_x_source должен отклонять редирект на приватный IP через safe_fetch_bytes."""

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(302, headers={"location": "http://127.0.0.1:8080/secret"})

    result = collect_x_source(
        state,
        "x_ssrf",
        "https://x.com/user/status/999888",
        transport=httpx.MockTransport(handler),
    )
    assert result["new"] == 0
    assert result.get("error")


def test_semantic_search_two_phase_respects_filters(state: StateManager) -> None:
    """Двухфазный semantic_search корректно ранжирует top-K и фильтрует приватные/архивные."""
    state.index_note(
        note_id="n_pub_hi",
        title="Public High",
        tags="ai",
        topic="AI",
        content="Full public content high",
        file_path="AI/pub_hi.md",
        is_private=0,
    )
    state.index_note(
        note_id="n_pub_lo",
        title="Public Low",
        tags="ai",
        topic="AI",
        content="Full public content low",
        file_path="AI/pub_lo.md",
        is_private=0,
    )
    state.index_note(
        note_id="n_priv",
        title="Private Secret",
        tags="secret",
        topic="AI",
        content="Secret content",
        file_path="AI/priv.md",
        is_private=1,
    )
    state.save_embedding("n_pub_hi", [1.0, 0.0], "test-model", 2)
    state.save_embedding("n_pub_lo", [0.2, 0.98], "test-model", 2)
    state.save_embedding("n_priv", [1.0, 0.0], "test-model", 2)

    results = state.semantic_search(
        [1.0, 0.0], limit=1, include_private=False, include_archived=False
    )
    assert len(results) == 1
    assert results[0]["note_id"] == "n_pub_hi"
    assert results[0]["content"] == "Full public content high"


def test_memory_rerank_uses_e5_query_and_passage_flags(state: StateManager) -> None:
    """MemoryEngine._rerank передаёт is_query=True для запроса и False для фактов."""
    calls: list[tuple[str, bool]] = []

    class _FakeEmbeddings:
        def is_available(self) -> bool:
            return True

        def embed(self, text: str, *, is_query: bool = False) -> EmbeddingResult:
            calls.append((text, is_query))
            vec = [1.0, 0.0] if "python" in text.lower() else [0.0, 1.0]
            return EmbeddingResult(text=text, embedding=vec, model="e5-fake", dimension=2)

    state.add_memory("Пользователь предпочитает Python", tags="lang", importance=4)
    state.add_memory("Пользователь любит кофе", tags="misc", importance=2)

    engine = MemoryEngine(state, embedding_engine=_FakeEmbeddings())  # type: ignore[arg-type]
    out = engine.recall("Python", limit=2, include_kb=False)
    assert out["memories"]
    assert calls[0] == ("Python", True)
    assert all(flag is False for _, flag in calls[1:])


def test_agents_md_paths_exist() -> None:
    """Все пути kb_agent/... в AGENTS.md должны соответствовать реальным файлам/каталогам."""
    text = (REPO_ROOT / "AGENTS.md").read_text(encoding="utf-8")
    paths = re.findall(r"`(kb_agent/[A-Za-z0-9_./-]+)`", text)
    assert paths, "Ожидались пути kb_agent/... в AGENTS.md"
    missing = [p for p in paths if not (REPO_ROOT / p).exists()]
    assert not missing, f"В AGENTS.md указаны несуществующие пути: {missing}"


def test_no_stage_jargon_in_prompts_and_cli_help() -> None:
    """В пользовательских промптах и CLI help не должно быть внутренних меток (Этап N / Stage N)."""
    for md in (REPO_ROOT / "config/prompts").glob("*.md"):
        content = md.read_text(encoding="utf-8")
        assert not re.search(r"\((?:Этап|Stage)\s+\d", content), f"Метка этапа в {md}"
    for py in (REPO_ROOT / "kb_agent/cli").rglob("*.py"):
        for line in py.read_text(encoding="utf-8").splitlines():
            if "help=" in line:
                assert not re.search(r"\(Этап\s+\d", line), f"Метка этапа в {py}: {line}"
