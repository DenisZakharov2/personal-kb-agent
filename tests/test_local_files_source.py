"""Тесты локальных файлов как источника (P1-SRC)."""

from __future__ import annotations

import pytest

from kb_agent.sources.local_files import collect_local_files_source
from kb_agent.sources.registry import normalize_source


class TestLocalFilesNormalize:
    def test_local_path_generates_id(self):
        sid, path, stype = normalize_source("local_files", "/tmp/notes", source_id=None)
        assert stype == "local_files"
        assert sid.startswith("local_")
        assert path == "/tmp/notes"

    def test_empty_path_raises(self):
        with pytest.raises(ValueError):
            normalize_source("local_files", "   ")

    def test_explicit_id_kept(self):
        sid, _, _ = normalize_source("local_files", "/tmp/x", source_id="my_locals")
        assert sid == "my_locals"


class TestLocalFilesCollect:
    def test_collect_md_and_txt(self, state, temp_dir):
        root = temp_dir / "notes"
        root.mkdir()
        (root / "a.md").write_text("# Заметка A\nтекст", encoding="utf-8")
        (root / "b.txt").write_text("текст B", encoding="utf-8")
        (root / "ignore.pdf").write_bytes(b"%PDF-1.4")

        result = collect_local_files_source(state, "local_test", str(root), limit=10)
        assert result["new"] == 2
        assert result["skipped"] == 0

    def test_recursive_scan(self, state, temp_dir):
        root = temp_dir / "notes"
        sub = root / "sub"
        sub.mkdir(parents=True)
        (sub / "deep.md").write_text("вложенный", encoding="utf-8")

        result = collect_local_files_source(state, "local_test", str(root), limit=10)
        assert result["new"] == 1

    def test_dedup_second_run(self, state, temp_dir):
        root = temp_dir / "notes"
        root.mkdir()
        (root / "a.md").write_text("текст", encoding="utf-8")

        first = collect_local_files_source(state, "local_test", str(root), limit=10)
        assert first["new"] == 1
        second = collect_local_files_source(state, "local_test", str(root), limit=10)
        assert second["new"] == 0
        assert second["skipped"] == 1

    def test_missing_dir_returns_error(self, state, temp_dir):
        result = collect_local_files_source(
            state, "local_test", str(temp_dir / "nope"), limit=10
        )
        assert result["new"] == 0
        assert "error" in result

    def test_limit_applied(self, state, temp_dir):
        root = temp_dir / "notes"
        root.mkdir()
        for i in range(5):
            (root / f"n{i}.md").write_text(f"файл {i}", encoding="utf-8")
        result = collect_local_files_source(state, "local_test", str(root), limit=2)
        assert result["new"] == 2
