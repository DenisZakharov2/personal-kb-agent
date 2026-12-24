"""Тесты P3 (quality/UX): факты, противоречия, граф, web, плагины, шаблоны."""

from __future__ import annotations

import json
from types import SimpleNamespace

import httpx
import pytest

from kb_agent.core.contradictions import ContradictionDetector
from kb_agent.core.graph import build_graph, graph_neighbors, write_graph_export
from kb_agent.core.insights import InsightsEngine
from kb_agent.core.search import SearchEngine, format_search_response
from kb_agent.core.update import KnowledgeUpdater
from kb_agent.processing.llm_client import LLMClient
from kb_agent.sources.registry import (
    PLUGIN_COLLECTORS,
    SourceConfig,
    SourceRegistry,
    normalize_source,
    register_source_plugin,
)
from kb_agent.sources.web import collect_web_source, extract_web_page
from kb_agent.storage.vault import VaultManager
from kb_agent.utils.language import detect_language


def _index_note(state, note_id, title, topic, content, tags=""):
    state.index_note(note_id=note_id, title=title, tags=tags, topic=topic, content=content)


def _fake_llm(text=""):
    return SimpleNamespace(
        complete=lambda messages: SimpleNamespace(text=text, error=None),
        is_source_excluded=lambda _sid: False,
    )


class TestStateFactsAndSourcesMigration:
    def test_sources_accept_rss_web_and_plugin_types(self, state):
        conn = state.connect()
        conn.execute(
            "INSERT INTO sources (source_id, source_type, channel) VALUES ('r1','rss','https://ex.com/f.xml')"
        )
        conn.execute(
            "INSERT INTO sources (source_id, source_type, channel) VALUES ('w1','web','https://ex.com/a')"
        )
        conn.execute(
            "INSERT INTO sources (source_id, source_type, channel) VALUES ('p1','myplugin','x://y')"
        )
        conn.commit()
        types = {r["source_type"] for r in conn.execute("SELECT source_type FROM sources")}
        assert {"rss", "web", "myplugin"} <= types

    def test_save_and_get_note_facts(self, state):
        _index_note(state, "n1", "GPT", "ИИ", "текст")
        state.save_note_facts(
            "n1",
            entities=["OpenAI", " openai ", "GPT-4"],
            key_claims=["GPT-4 умеет код"],
            confidence=1.7,
        )
        facts = state.get_note_facts("n1")
        assert facts["key_claims"] == ["GPT-4 умеет код"]
        assert facts["confidence"] == 1.0  # clamp
        assert {e["name"] for e in facts["entities"]} == {"OpenAI", "GPT-4"}
        assert all(e["type"] == "concept" for e in facts["entities"])

        notes = state.get_notes_by_entity("openai")
        assert [n["note_id"] for n in notes] == ["n1"]
        # Повторное сохранение не плодит дубли сущностей.
        state.save_note_facts("n1", entities=["OpenAI"])
        assert len(state.list_entities()) == 2


class TestFeedbackWeightedSearch:
    def test_feedback_boosts_score_and_order(self, config, state):
        _index_note(
            state,
            "n1",
            "Нейросети обучение",
            "ИИ",
            "нейросети обучение и ещё много разных слов про всё остальное в мире",
        )
        _index_note(
            state,
            "n2",
            "Нейросети обучение",
            "ИИ",
            "нейросети обучение нейросети обучение нейросети обучение нейросети",
        )
        state.add_feedback("n2", 5, "отлично")
        engine = SearchEngine(config, state, _fake_llm())
        response = engine.search("нейросети обучение", generate_answer=False)
        scores = {r.note_id: r.score for r in response.results}
        assert scores["n2"] > scores["n1"]
        assert response.results[0].note_id == "n2"


class TestContradictions:
    def test_detect_saves_valid_links_only(self, config, state):
        _index_note(state, "n1", "Рост цен", "Экономика", "цены выросли на 10%")
        _index_note(state, "n2", "Падение цен", "Экономика", "цены упали на 5%")
        state.save_note_facts("n1", key_claims=["Цены выросли на 10%"])
        state.save_note_facts("n2", key_claims=["Цены упали на 5%"])
        payload = json.dumps(
            [
                {"note_id_1": "n2", "note_id_2": "n1", "reason": "рост против падения"},
                {"note_id_1": "n1", "note_id_2": "ghost", "reason": "нет такой"},
            ]
        )
        detector = ContradictionDetector(state, _fake_llm(payload))
        report = detector.detect(topic="Экономика")

        assert len(report["contradictions"]) == 1
        links = state.get_note_links("n1")
        assert any(l["link_type"] == "contradicts" for l in links)
        # Insights подхватывают противоречие из note_links.
        insights = InsightsEngine(config, state).get_insights(limit=10).insights
        assert any(i.link_type == "contradiction" for i in insights)


class TestGraph:
    def test_neighbors_and_export(self, config, state, temp_dir):
        _index_note(state, "n1", "GPT релиз", "ИИ", "текст", tags="llm")
        _index_note(state, "n2", "OpenAI новости", "ИИ", "текст", tags="llm")
        _index_note(state, "n3", "Кошки", "Животные", "мяу")
        state.save_note_facts("n1", entities=["OpenAI"])
        state.save_note_facts("n2", entities=["OpenAI"])
        state.add_link("n1", "n3", "references")

        neighbors = graph_neighbors(state, "n1", depth=1)
        by_id = {n["note_id"]: n for n in neighbors}
        assert by_id["n2"]["relation"].startswith("shared_entity:OpenAI")
        assert by_id["n3"]["relation"] == "references"

        graph = build_graph(state)
        assert any(n["type"] == "entity" and n["name"] == "OpenAI" for n in graph["nodes"])

        json_path = write_graph_export(state, temp_dir / "vault", "json")
        data = json.loads(json_path.read_text(encoding="utf-8"))
        assert data["nodes"] and data["edges"]

        md_path = write_graph_export(state, temp_dir / "vault", "obsidian")
        md_text = md_path.read_text(encoding="utf-8")
        assert "[[n2|" in md_text


class TestWebSource:
    HTML = """
    <html><head><title>Заголовок страницы</title>
    <meta property="og:title" content="OG Заголовок">
    <meta name="author" content="Иван Автор">
    <meta property="article:published_time" content="2026-12-01T10:00:00Z">
    </head><body><nav>Меню</nav><article>
    <h2>Введение</h2><p>Основной текст статьи про нейросети.</p>
    <p>Второй абзац с деталями.</p><script>evil()</script>
    </article></body></html>
    """

    def test_extract_web_page(self):
        page = extract_web_page(self.HTML, "https://example.com/a")
        assert page["title"] == "OG Заголовок"
        assert page["author"] == "Иван Автор"
        assert "Основной текст статьи" in page["text"]
        assert "Меню" not in page["text"]
        assert "evil" not in page["text"]

    def test_collect_web_source_enqueues(self, state):
        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(200, text=self.HTML)

        result = collect_web_source(
            state,
            "web_test",
            "https://example.com/a",
            transport=httpx.MockTransport(handler),
        )
        assert result["new"] == 1
        row = (
            state.connect()
            .execute("SELECT title, raw_text FROM raw_queue WHERE source_id = 'web_test'")
            .fetchone()
        )
        assert row["title"] == "OG Заголовок"
        assert "Автор: Иван Автор" in row["raw_text"]

    def test_normalize_web_source(self):
        source_id, url, stype = normalize_source("web", "https://example.com/a")
        assert stype == "web"
        assert source_id.startswith("web_")
        assert url == "https://example.com/a"
        with pytest.raises(ValueError):
            normalize_source("web", "ftp://example.com/a")


class TestPlugins:
    def test_register_and_collect_plugin_source(self, config, state):
        def collect(state_, source_id, url, limit):
            state_.enqueue(
                source_id=source_id,
                external_id=f"{url}/1",
                canonical_url=url,
                title="Плагинная заметка",
                raw_text="текст из плагина",
                raw_hash="plugin-hash-1",
                published_at=None,
            )
            return {"source": "myplugin", "new": 1, "skipped": 0}

        register_source_plugin("myplugin", collect)
        try:
            source_id, _, _ = normalize_source("myplugin", "myplugin://feed")
            assert source_id.startswith("myplugin_")

            registry = SourceRegistry(sources_path=config.sources_file, state=state)
            assert registry.add(
                SourceConfig(id=source_id, type="myplugin", url="myplugin://feed", enabled=True)
            )
            from kb_agent.sources.manager import SourceManager

            stats = SourceManager(config, state).collect_one(source_id)
            assert stats["new"] == 1
        finally:
            PLUGIN_COLLECTORS.pop("myplugin", None)


class TestSmartTemplates:
    def test_custom_template_by_source_type(self, config, state, temp_dir):
        templates = temp_dir / "templates"
        templates.mkdir()
        (templates / "telegram.md").write_text(
            "# Шаблон: {title}\n\nИсточник: {source_type} ({source_id})\n\n{content}\n",
            encoding="utf-8",
        )
        config.templates_dir = templates
        vault = VaultManager(config, state)
        path = vault.write_note(
            note_id="n1",
            source_id="tg_chan",
            source_type="telegram",
            external_id="1",
            canonical_url="https://t.me/s/chan/1",
            published_at=None,
            received_at="2026-12-09 10:00:00",
            title="Пост",
            tags="a",
            topic="Тема",
            content="текст поста",
        )
        text = path.read_text(encoding="utf-8")
        assert "# Шаблон: Пост" in text
        assert "Источник: telegram (tg_chan)" in text

    def test_default_template_for_unknown_type(self, config, state, temp_dir):
        config.templates_dir = temp_dir / "no-templates"
        vault = VaultManager(config, state)
        path = vault.write_note(
            note_id="n9",
            source_id="x",
            source_type="unknown_type",
            external_id="9",
            canonical_url="",
            published_at=None,
            received_at="2026-12-09 10:00:00",
            title="Заголовок",
            tags="",
            topic="Тема",
            content="содержимое",
        )
        assert "# Заголовок\n\nсодержимое" in path.read_text(encoding="utf-8")


class TestLanguageDetect:
    def test_detect_ru_en_unknown(self):
        assert detect_language("Это текст на русском языке про нейросети и обучение") == "ru"
        assert detect_language("This is an English text about neural networks") == "en"
        assert detect_language("коротко") == "unknown"
        assert detect_language("") == "unknown"


class TestImprovedAsk:
    def test_format_adds_citations(self):
        response = SimpleNamespace(
            answer="Нейросети меняют мир.",
            enough_data=True,
            sources=["Заметка (ID: n1)"],
            results=[SimpleNamespace(note_id="n1", title="Про ИИ")],
        )
        formatted = format_search_response("что про ИИ?", response)
        assert "[[n1|Про ИИ]]" in formatted

    def test_format_no_sources_flag(self):
        response = SimpleNamespace(
            answer="Ответ с цитатой [[n1|Про ИИ]].",
            enough_data=True,
            sources=["Заметка (ID: n1)"],
            results=[SimpleNamespace(note_id="n1", title="Про ИИ")],
        )
        formatted = format_search_response("вопрос", response, include_sources=False)
        assert "## Источники:" not in formatted

    def test_stream_answer_adds_citations(self, config, state):
        _index_note(state, "n1", "Про ИИ", "ИИ", "нейросети меняют мир сегодня")

        def fake_stream(messages):
            yield "Нейросети "
            yield "меняют мир."

        llm = SimpleNamespace(
            complete_stream=fake_stream,
            is_source_excluded=lambda _sid: False,
        )
        engine = SearchEngine(config, state, llm)
        text = "".join(engine.stream_answer("что про нейросети?"))
        assert "Нейросети меняют мир." in text
        assert "[[n1|Про ИИ]]" in text


class TestLocalOllamaFallback:
    def test_switches_to_local_ollama_without_key(self, config, monkeypatch):
        import kb_agent.processing.llm_client as llm_mod

        monkeypatch.setattr(
            llm_mod,
            "_probe_local_ollama_model",
            lambda: ("llama3.1:test", "http://localhost:11434"),
        )
        no_key = config.model_copy(update={"llm_provider": "openai", "openai_api_key": None})
        client = LLMClient(no_key)
        assert client.provider == "ollama"
        assert client.base_url == "http://localhost:11434/v1"
        assert client.model == "llama3.1:test"
        assert client.is_local is True

    def test_keeps_provider_when_ollama_unavailable(self, config, monkeypatch):
        import kb_agent.processing.llm_client as llm_mod

        monkeypatch.setattr(llm_mod, "_probe_local_ollama_model", lambda: (None, None))
        no_key = config.model_copy(update={"llm_provider": "openai", "openai_api_key": None})
        client = LLMClient(no_key)
        assert client.provider == "openai"


class TestSuggestMerges:
    def test_suggest_merges_similar_notes(self, config, state):
        _index_note(state, "n1", "Как купить квартиру", "Недвижимость", "текст", tags="жильё")
        _index_note(state, "n2", "Купить квартиру выгодно", "Недвижимость", "текст", tags="жильё")
        _index_note(state, "n3", "Про кошек", "Животные", "мяу", tags="питомцы")
        suggestions = KnowledgeUpdater(config, state).suggest_merges()
        pairs = {(s["note_id_1"], s["note_id_2"]) for s in suggestions}
        assert ("n1", "n2") in pairs
