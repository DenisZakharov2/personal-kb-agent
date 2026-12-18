"""Тесты RSS-источника (P1-SRC): нормализация и сборщик."""

from __future__ import annotations

import pytest

from kb_agent.sources.registry import normalize_source
from kb_agent.sources.rss import _parse_published, collect_rss_source


class _FakeParsed:
    def __init__(self, entries, feed=None, bozo=False):
        self.entries = entries
        self.feed = feed or {"title": "Test feed"}
        self.bozo = bozo


def _entry(eid, title, link, summary, published_parsed=None):
    e = {
        "id": eid,
        "title": title,
        "link": link,
        "summary": summary,
    }
    if published_parsed:
        e["published_parsed"] = published_parsed
    return e


def _fake_rss_feed(entries):
    """Создаёт фиктивные байты RSS-фида для тестов."""
    # Создаём минимальный RSS XML
    items = []
    for e in entries:
        items.append(f"""
        <item>
            <title>{e['title']}</title>
            <link>{e['link']}</link>
            <guid>{e['id']}</guid>
            <description>{e['summary']}</description>
        </item>""")
    rss = f"""<?xml version="1.0" encoding="UTF-8"?>
    <rss version="2.0">
        <channel>
            <title>Test feed</title>
            <link>https://example.com/</link>
            {''.join(items)}
        </channel>
    </rss>"""
    return rss.encode("utf-8")


class TestRssNormalize:
    def test_rss_url_generates_source_id(self):
        sid, url, stype = normalize_source("rss", "https://example.com/feed.xml")
        assert stype == "rss"
        assert sid.startswith("rss_")
        assert url == "https://example.com/feed.xml"

    def test_rss_invalid_url_raises(self):
        with pytest.raises(ValueError, match="RSS"):
            normalize_source("rss", "not-a-url")

    def test_rss_explicit_source_id_kept(self):
        sid, _, _ = normalize_source("rss", "https://example.com/feed", source_id="my_feed")
        assert sid == "my_feed"


class TestRssCollect:
    def test_collect_writes_entries_to_queue(self, state, monkeypatch):
        entries = [
            _entry("e1", "Новость 1", "https://example.com/1", "Текст 1"),
            _entry("e2", "Новость 2", "https://example.com/2", "Текст 2"),
        ]

        fake_feed = _fake_rss_feed(entries)
        monkeypatch.setattr(
            "kb_agent.sources.rss.safe_fetch_bytes",
            lambda url, timeout=30.0, headers=None: (fake_feed, url, "utf-8"),
        )

        result = collect_rss_source(state, "rss_test", "https://example.com/feed", limit=10)
        assert result["new"] == 2
        assert result["skipped"] == 0

    def test_collect_dedups_on_second_run(self, state, monkeypatch):
        entries = [_entry("e1", "Новость", "https://example.com/1", "Текст")]
        fake_feed = _fake_rss_feed(entries)
        monkeypatch.setattr(
            "kb_agent.sources.rss.safe_fetch_bytes",
            lambda url, timeout=30.0, headers=None: (fake_feed, url, "utf-8"),
        )

        first = collect_rss_source(state, "rss_test", "https://example.com/feed", limit=10)
        assert first["new"] == 1
        second = collect_rss_source(state, "rss_test", "https://example.com/feed", limit=10)
        assert second["new"] == 0
        assert second["skipped"] == 1

    def test_collect_respects_limit(self, state, monkeypatch):
        entries = [_entry(f"e{i}", f"T{i}", f"https://example.com/{i}", "x") for i in range(5)]
        fake_feed = _fake_rss_feed(entries)
        monkeypatch.setattr(
            "kb_agent.sources.rss.safe_fetch_bytes",
            lambda url, timeout=30.0, headers=None: (fake_feed, url, "utf-8"),
        )
        result = collect_rss_source(state, "rss_test", "https://example.com/feed", limit=2)
        assert result["new"] == 2

    def test_collect_unrecognized_feed(self, state, monkeypatch):
        monkeypatch.setattr(
            "kb_agent.sources.rss.feedparser.parse",
            lambda url: _FakeParsed([], bozo=True),
        )
        result = collect_rss_source(state, "rss_test", "https://example.com/feed", limit=10)
        assert result["new"] == 0
        assert "error" in result


class TestParsePublished:
    def test_published_parsed_to_iso(self):
        entry = {"published_parsed": (2026, 1, 2, 3, 4, 5, 0, 0, 0)}
        iso = _parse_published(entry)
        assert iso is not None
        assert iso.startswith("2026-01-02")

    def test_no_date_returns_none(self):
        assert _parse_published({}) is None

    def test_fallback_to_string(self):
        assert _parse_published({"published": "2026-01-01"}) == "2026-01-01"
