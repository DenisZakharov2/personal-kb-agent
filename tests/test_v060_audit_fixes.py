"""Регрессионные тесты пост-фикс аудита v0.6.0."""

from __future__ import annotations

import re
from pathlib import Path

from kb_agent.config import AppConfig
from kb_agent.core.entity_resolution import normalize_entity_name
from kb_agent.core.flashcards import export_anki, select_flashcards
from kb_agent.core.vault_sync import VaultSynchronizer
from kb_agent.storage.pending import PendingManager
from kb_agent.storage.state import StateManager

REPO_ROOT = Path(__file__).resolve().parent.parent


def test_v38_migration_allows_append_note_and_extended_link_types(
    state: StateManager, temp_dir: Path
) -> None:
    """Миграция v38 разрешает append_note в pending_changes и manual/supports/related."""
    vault_dir = temp_dir / "vault"
    vault_dir.mkdir(parents=True, exist_ok=True)
    note_file = vault_dir / "note_a.md"
    note_file.write_text(
        "---\nnote_id: note_a\ntitle: Заметка A\n---\n\nИсходный текст.\n",
        encoding="utf-8",
    )
    state.index_note(
        note_id="note_a",
        title="Заметка A",
        tags="ai",
        topic="AI",
        content="Исходный текст.",
        file_path="note_a.md",
        is_private=0,
    )
    state.index_note(
        note_id="note_b",
        title="Заметка B",
        tags="ai",
        topic="AI",
        content="Связанная заметка.",
        file_path="note_b.md",
        is_private=0,
    )

    # Новые типы связей в note_links не должны падать с IntegrityError.
    for lt in ("manual", "supports", "related"):
        state.add_link("note_a", "note_b", lt)
    links = state.get_note_links("note_a")
    found_types = {link["link_type"] for link in links}
    assert {"manual", "supports", "related"}.issubset(found_types)

    # Создание и подтверждение append_note через PendingManager.
    cfg = AppConfig(vault_path=vault_dir, db_file=state.db_path)
    pm = PendingManager(state, config=cfg)
    change_id = pm.create_change(
        action="append_note",
        entity_type="note",
        entity_id="note_a",
        parameters={
            "note_id": "note_a",
            "section_title": "Дополнение агента",
            "content": "Новый проверенный факт.",
        },
        created_by="agent",
    )
    assert pm.confirm_change(change_id, revision=0)
    updated = state.get_note("note_a")
    assert updated is not None
    assert "Дополнение агента" in updated["content"]
    assert "Новый проверенный факт." in note_file.read_text(encoding="utf-8")


def test_vault_sync_stores_manual_wikilinks_and_privacy(
    state: StateManager, temp_dir: Path
) -> None:
    """VaultSynchronizer синхронизирует [[wikilinks]] как manual и флаг is_private."""
    vault_dir = temp_dir / "vault_sync"
    vault_dir.mkdir(parents=True, exist_ok=True)
    (vault_dir / "target.md").write_text(
        "---\nnote_id: target_1\ntitle: Target\ntopic: AI\n---\n\nБазовая заметка.\n",
        encoding="utf-8",
    )
    (vault_dir / "source.md").write_text(
        "---\nnote_id: source_1\ntitle: Source\ntopic: AI\nis_private: true\n---\n\n"
        "Ссылаюсь на [[target_1|Target]].\n",
        encoding="utf-8",
    )
    cfg = AppConfig(vault_path=vault_dir, db_file=state.db_path)
    syncer = VaultSynchronizer(cfg, state, vault_dir=vault_dir)
    stats = syncer.sync()
    assert stats["added"] == 2
    src_note = state.get_note("source_1")
    assert src_note is not None
    assert int(src_note["is_private"]) == 1
    links = state.get_note_links("source_1")
    assert any(
        lk["target_note_id"] == "target_1" and lk["link_type"] == "manual" for lk in links
    )


def test_flashcards_exclude_private_notes(state: StateManager) -> None:
    """Экспорт карточек по умолчанию исключает приватные заметки."""
    state.index_note(
        note_id="fc_pub",
        title="Публичная",
        tags="ai",
        topic="AI",
        content="Факт публичный",
        is_private=0,
    )
    state.index_note(
        note_id="fc_priv",
        title="Приватная",
        tags="sec",
        topic="AI",
        content="Секретный факт",
        is_private=1,
    )
    conn = state.connect()
    conn.execute(
        "UPDATE notes SET key_claims = ?, confidence = 0.95 WHERE note_id IN ('fc_pub','fc_priv')",
        ('[{"claim": "Утверждение для карточки", "confidence": 0.95}]',),
    )
    conn.commit()
    cards = select_flashcards(state, min_confidence=0.8, min_feedback=None, include_private=False)
    exported = export_anki(cards)
    assert {c["note_id"] for c in cards} == {"fc_pub"}
    assert "Публичная" in exported
    assert "Приватная" not in exported


def test_entity_normalization_and_cyrillic_archive_dir() -> None:
    """Проверка нормализации сущностей и чисто кириллического имени 'Архив'."""
    assert normalize_entity_name("  OpenAI  ") == normalize_entity_name("openai")
    lf_text = (REPO_ROOT / "kb_agent/sources/local_files.py").read_text(encoding="utf-8")
    assert '"Архив"' in lf_text
    assert '"Arхив"' not in lf_text


def test_no_foreign_scripts_or_mixed_artifacts_in_code() -> None:
    """В kb_agent/ и docs/archive/ не должно быть CJK/арабских вставок и Arхив/Пydantic."""
    cjk_or_arabic = re.compile(r"[\u0600-\u06ff\u4e00-\u9fff\u3400-\u4dbf]")
    targets = list((REPO_ROOT / "kb_agent").rglob("*.py")) + list(
        (REPO_ROOT / "docs/archive").glob("*.md")
    )
    for path in targets:
        text = path.read_text(encoding="utf-8")
        assert not cjk_or_arabic.search(text), f"Иноязычные символы в {path}"
        assert "Arхив" not in text, f"Смешанный алфавит Arхив в {path}"
        assert "Пydantic" not in text, f"Смешанный алфавит Пydantic в {path}"
