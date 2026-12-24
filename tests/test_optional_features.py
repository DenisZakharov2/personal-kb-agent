"""Тесты optional-roadmap: pending merge, stemming, relevance embeddings, rerank,
EN-промпты, email/x, local_files reimport, Web UI, metrics, logger, telethon fallback."""

from __future__ import annotations

import json
from email.message import EmailMessage
from types import SimpleNamespace

import httpx
import pytest

from kb_agent.core.metrics import get_metrics
from kb_agent.core.relevance import RelevanceGate
from kb_agent.core.reranker import rerank_hits
from kb_agent.core.search import SearchEngine, SearchResult
from kb_agent.sources.email import collect_email_source
from kb_agent.sources.local_files import collect_local_files_source, watch_local_files_source
from kb_agent.sources.registry import normalize_source
from kb_agent.sources.x import collect_x_source
from kb_agent.storage.pending import PendingManager
from kb_agent.utils.language import detect_language
from kb_agent.utils.logger import JsonFormatter
from kb_agent.utils.stemmer import stem_word


def _index_note(state, note_id, title, topic, content, tags="", is_private=0):
    state.index_note(
        note_id=note_id,
        title=title,
        tags=tags,
        topic=topic,
        content=content,
        is_private=is_private,
    )


class TestPendingMerge:
    def test_create_and_confirm_merge(self, config, state):
        _index_note(state, "keep1", "Купить квартиру", "Недвижимость", "текст 1")
        _index_note(state, "drop1", "Купить квартиру выгодно", "Недвижимость", "текст 2")
        pm = PendingManager(state, config)
        change_id = pm.create_change(
            action="merge_notes",
            entity_type="note",
            entity_id="drop1",
            parameters={"keep_note_id": "keep1", "drop_note_id": "drop1"},
            diff="дубли",
            created_by="test",
        )
        change = pm.get_change(change_id)
        assert change["action"] == "merge_notes"
        assert pm.confirm_change(change_id, revision=change["revision"]) is True
        assert state.get_note("drop1")["is_archived"] == 1
        assert state.get_note("keep1")["is_archived"] == 0
        applied = pm.get_change(change_id)
        assert applied["status"] == "applied"


class TestStemming:
    def test_stem_word_ru_en(self):
        assert stem_word("нейросети") == stem_word("нейросеть") or stem_word(
            "нейросети"
        ).startswith("нейросе")
        assert stem_word("машины") == stem_word("машина")
        assert stem_word("networks") == "network"

    def test_search_matches_word_forms(self, state):
        _index_note(state, "n1", "Про ИИ", "ИИ", "нейросети обучают модели")
        results = state.search("нейросеть")
        assert [r["note_id"] for r in results] == ["n1"]


class TestRelevanceEmbeddingBoost:
    def test_embedding_rescues_paraphrase(self):
        profile = {"topics": ["квантовые вычисления"], "goal": "квантовый компьютер"}

        class _FakeEngine:
            def is_available(self):
                return True

            def embed(self, text):
                return SimpleNamespace(embedding=[1.0, 0.0])

        text = "устройства на кубитах решают задачи факторизации быстрее классики"
        plain = RelevanceGate(profile)
        boosted = RelevanceGate(profile, embedding_engine=_FakeEngine())
        assert plain.check(text).relevant is False
        boosted_result = boosted.check(text)
        assert boosted_result.relevant is True
        assert "embedding" in boosted_result.reason


class TestRerankerFake:
    def test_search_engine_rerank_reorders(self, config, state):
        results = [
            SearchResult(note_id="a", title="A", tags="", topic="", content="текст a"),
            SearchResult(note_id="b", title="B", tags="", topic="", content="текст b"),
        ]
        fake = SimpleNamespace(score=lambda q, texts: [0.1, 0.9])
        engine = SearchEngine(
            config,
            state,
            SimpleNamespace(
                is_source_excluded=lambda s: False,
                complete=lambda m, **kw: SimpleNamespace(text="", error=None),
            ),
        )
        reranked = engine.rerank("q", results, reranker=fake)
        assert reranked[0].note_id == "b"
        assert reranked[0].rerank_score == 0.9

    def test_rerank_hits_fake(self):
        fake = SimpleNamespace(score=lambda q, texts: [0.2, 0.8])
        hits = [
            {"note_id": "a", "title": "A", "content": "x"},
            {"note_id": "b", "title": "B", "content": "y"},
        ]
        assert rerank_hits("q", hits, fake)[0]["note_id"] == "b"


class TestEnglishPrompts:
    def test_en_prompt_files_sync_and_loadable(self, config):
        from kb_agent.config import get_prompt_text

        for name in ("summarize_prompt_en.md", "answer_prompt_en.md", "digest_prompt_en.md"):
            text = get_prompt_text(name, config)
            assert text and len(text) > 100
        assert detect_language("This English text is about neural networks and learning") == "en"


class TestEmailSource:
    def test_collect_with_fake_imap(self, config, state):
        message = EmailMessage()
        message["Subject"] = "Привет из почты"
        message["From"] = "sender@example.com"
        message.set_content("Тело письма про нейросети")
        raw = message.as_bytes()

        class _FakeImap:
            def login(self, user, password):
                return ("OK", [])

            def select(self, folder, readonly=False):
                return ("OK", [b"1"])

            def search(self, charset, query):
                return ("OK", [b"1"])

            def fetch(self, uid, spec):
                return ("OK", [(b"1 (RFC822)", raw)])

            def logout(self):
                return ("BYE", [])

        email_config = config.model_copy(
            update={
                "email_imap_host": "imap.example.com",
                "email_imap_user": "user@example.com",
                "email_imap_password": "secret",
            }
        )
        result = collect_email_source(
            state,
            "email_test",
            "INBOX",
            limit=10,
            config=email_config,
            imap_factory=lambda host: _FakeImap(),
        )
        assert result["new"] == 1
        row = (
            state.connect()
            .execute("SELECT title, raw_text FROM raw_queue WHERE source_id = 'email_test'")
            .fetchone()
        )
        assert row["title"] == "Привет из почты"
        assert "Тело письма" in row["raw_text"]

    def test_email_without_config_errors(self, config, state):
        result = collect_email_source(state, "email_test", config=config)
        assert "error" in result


class TestXSource:
    def test_collect_tweet(self, state):
        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(
                200,
                json={
                    "text": "Анонс нейросетей сегодня",
                    "user": {"screen_name": "someuser"},
                    "created_at": "Wed Dec 09 10:00:00 +0000 2026",
                },
            )

        result = collect_x_source(
            state,
            "x_test",
            "https://x.com/someuser/status/123456",
            transport=httpx.MockTransport(handler),
        )
        assert result["new"] == 1
        row = (
            state.connect()
            .execute(
                "SELECT title, raw_text, published_at FROM raw_queue WHERE source_id = 'x_test'"
            )
            .fetchone()
        )
        assert row["title"] == "Твит @someuser"
        assert "2026-12-09" in row["published_at"]

    def test_normalize_x_and_twitter_alias(self):
        sid, _url, stype = normalize_source("twitter", "https://twitter.com/u/status/999")
        assert stype == "x"
        assert sid.startswith("x_")
        with pytest.raises(ValueError):
            normalize_source("x", "https://x.com/u/profile")


class TestLocalFilesReimport:
    def test_changed_file_reimported(self, state, temp_dir):
        root = temp_dir / "notes"
        root.mkdir()
        (root / "a.md").write_text("версия один", encoding="utf-8")
        first = collect_local_files_source(state, "local_test", str(root), limit=10)
        assert first["new"] == 1

        (root / "a.md").write_text("версия два с новым текстом", encoding="utf-8")
        second = collect_local_files_source(state, "local_test", str(root), limit=10)
        assert second["new"] == 1
        row = (
            state.connect()
            .execute("SELECT raw_text, state FROM raw_queue WHERE external_id LIKE '%a.md'")
            .fetchone()
        )
        assert "версия два" in row["raw_text"]
        assert row["state"] == "new"

    def test_custom_extensions(self, state, temp_dir):
        root = temp_dir / "notes"
        root.mkdir()
        (root / "doc.rst").write_text("rst текст", encoding="utf-8")
        (root / "skip.md").write_text("md не нужен", encoding="utf-8")
        result = collect_local_files_source(
            state, "local_test", str(root), limit=10, extensions={".rst"}
        )
        assert result["new"] == 1

    def test_watch_max_iterations(self, state, temp_dir):
        root = temp_dir / "notes"
        root.mkdir()
        (root / "a.md").write_text("текст", encoding="utf-8")
        runs = watch_local_files_source(
            state, "local_watch", str(root), interval=0, limit=10, max_iterations=1
        )
        assert runs == 1


class TestWebUiMetricsLogger:
    def test_metrics(self, state):
        _index_note(state, "n1", "Заметка", "Тема", "текст")
        metrics = get_metrics(state)
        assert metrics["notes_total"] == 1
        assert "queue_by_state" in metrics
        assert "embeddings_coverage" in metrics

    def test_json_formatter(self):
        import logging

        record = logging.LogRecord(
            name="test.logger",
            level=logging.INFO,
            pathname="x",
            lineno=1,
            msg="привет %s",
            args=("мир",),
            exc_info=None,
        )
        parsed = json.loads(JsonFormatter().format(record))
        assert parsed["message"] == "привет мир"
        assert parsed["level"] == "INFO"

    def test_webui_endpoints(self, config, state):
        fastapi = pytest.importorskip("fastapi")
        _ = fastapi
        _index_note(state, "pub1", "Публичная заметка", "Тема", "нейросети текст")
        _index_note(state, "priv1", "Приватная", "Тема", "секрет", is_private=1)

        from fastapi.testclient import TestClient

        from kb_agent.webui.app import create_app

        client = TestClient(
            create_app(config=config, state=state, allowed_hosts=["testserver"])
        )
        health = client.get("/api/health")
        assert health.status_code == 200
        assert health.json()["notes_total"] >= 1

        search = client.get("/api/search", params={"q": "нейросети"})
        assert search.status_code == 200
        assert any(r["note_id"] == "pub1" for r in search.json()["results"])

        assert client.get("/api/notes/priv1").status_code == 404
        assert client.get("/").status_code == 200


class TestTelegramFallback:
    def test_fallback_used_on_scrape_failure(self, monkeypatch):
        import kb_agent.sources.telegram as tg

        def _raise(url, channel, attempts=3):
            raise RuntimeError("blocked")

        posts = [
            {
                "channel": "chan",
                "message_id": "1",
                "date": "",
                "link": "https://t.me/chan/1",
                "text": "привет",
                "spam_reason": None,
            }
        ]
        monkeypatch.setattr(tg, "_fetch_channel_html", _raise)
        monkeypatch.setattr(tg, "_fetch_via_telethon_sync", lambda ch, lim: posts)
        assert tg.fetch_channel_posts("chan", 10) == posts

    def test_no_fallback_reraises(self, monkeypatch):
        import kb_agent.sources.telegram as tg

        def _raise(url, channel, attempts=3):
            raise RuntimeError("blocked")

        monkeypatch.setattr(tg, "_fetch_channel_html", _raise)
        monkeypatch.setattr(tg, "_fetch_via_telethon_sync", lambda ch, lim: None)
        with pytest.raises(RuntimeError, match="blocked"):
            tg.fetch_channel_posts("chan", 10)
