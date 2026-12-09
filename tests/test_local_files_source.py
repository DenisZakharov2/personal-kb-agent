"""Тесты локальных файлов как источника (P1-SRC)."""

from __future__ import annotations

import fitz
import pytest
from docx import Document as DocxDocument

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
        result = collect_local_files_source(state, "local_test", str(temp_dir / "nope"), limit=10)
        assert result["new"] == 0
        assert "error" in result

    def test_limit_applied(self, state, temp_dir):
        root = temp_dir / "notes"
        root.mkdir()
        for i in range(5):
            (root / f"n{i}.md").write_text(f"файл {i}", encoding="utf-8")
        result = collect_local_files_source(state, "local_test", str(root), limit=2)
        assert result["new"] == 2


class TestLocalFilesPdfDocx:
    def test_collect_pdf(self, state, temp_dir):
        root = temp_dir / "notes"
        root.mkdir()
        pdf_path = root / "doc.pdf"
        doc = fitz.open()
        page = doc.new_page()
        page.insert_text((50, 50), "Текст из PDF документа")
        doc.save(str(pdf_path))
        doc.close()

        result = collect_local_files_source(state, "local_test", str(root), limit=10)
        assert result["new"] == 1

    def test_collect_docx(self, state, temp_dir):
        root = temp_dir / "notes"
        root.mkdir()
        docx_path = root / "doc.docx"
        doc = DocxDocument()
        doc.add_paragraph("Текст из DOCX документа")
        doc.save(str(docx_path))

        result = collect_local_files_source(state, "local_test", str(root), limit=10)
        assert result["new"] == 1

    def test_ignored_dirs_and_hidden(self, state, temp_dir):
        root = temp_dir / "notes"
        root.mkdir()

        # Нормальный файл
        (root / "visible.md").write_text("видимый", encoding="utf-8")

        # Скрытый файл
        (root / ".hidden.md").write_text("скрытый", encoding="utf-8")

        # .obsidian директория
        obsidian = root / ".obsidian"
        obsidian.mkdir()
        (obsidian / "config.json").write_text("{}", encoding="utf-8")

        # .git директория
        git_dir = root / ".git"
        git_dir.mkdir()
        (git_dir / "config").write_text("core", encoding="utf-8")

        # node_modules
        node_modules = root / "node_modules"
        node_modules.mkdir()
        (node_modules / "index.js").write_text("code", encoding="utf-8")

        result = collect_local_files_source(state, "local_test", str(root), limit=10)
        assert result["new"] == 1  # только visible.md

    def test_unsupported_extension_skipped(self, state, temp_dir):
        root = temp_dir / "notes"
        root.mkdir()
        (root / "data.csv").write_text("a,b\n1,2", encoding="utf-8")
        (root / "image.png").write_bytes(b"\x89PNG")

        result = collect_local_files_source(state, "local_test", str(root), limit=10)
        assert result["new"] == 0


class TestLocalFilesWatch:
    def test_watch_function_exists(self):
        from kb_agent.sources.local_files import watch_local_files_source

        assert callable(watch_local_files_source)


class TestLocalFilesDocxImport:
    def test_docx_import_available(self):
        from docx import Document as DocxDocument

        doc = DocxDocument()
        doc.add_paragraph("проверка")
        assert len(doc.paragraphs) >= 1


class TestLocalFilesFitzImport:
    def test_fitz_import_available(self):
        import fitz

        doc = fitz.open()
        page = doc.new_page()
        page.insert_text((50, 50), "тест")
        assert doc.page_count == 1
        doc.close()
