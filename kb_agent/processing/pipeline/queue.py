"""Обработка очереди raw_queue и пост-индексация заметок (v0.8.0)."""

from __future__ import annotations

import hashlib

from kb_agent.config import get_prompt_text
from kb_agent.core.prompts import (
    SUMMARIZE_PROMPT_NAME,
    get_active_system_prompt,
)
from kb_agent.core.relevance import RelevanceGate
from kb_agent.processing.pipeline.base import FAILURE_THRESHOLD, PipelineBase
from kb_agent.utils.logger import setup_logger

logger = setup_logger("kb_agent.processing.pipeline")


class PipelineQueueMixin(PipelineBase):
    """_process_queue, авто-подсказки слияний и связи по тегам."""

    def _process_queue(self) -> dict:
        """Обрабатывает элементы из raw_queue с lease-захватом и повторами.

        Использует claim_next для атомарного захвата заданий.
        Повторяет failed элементы после истечения next_retry_at.
        Освобождает зависшие processing элементы после истечения lease.
        """
        created = 0
        updated = 0
        skipped = 0
        failed = 0
        processed_total = 0
        relevance_skipped = 0
        merge_suggestions = 0
        if self.relevance is None:
            # run() выставляет relevance до _process_queue; запасной путь для
            # прямых вызовов (тесты/скрипты) — профиль с диска.
            self.relevance = RelevanceGate(self._load_profile())
        lease_seconds = 300  # 5 минут на обработку одного элемента
        consecutive_failures = 0
        breaker_open = False

        while True:
            item = self.state.claim_next(lease_seconds=lease_seconds)
            if item is None:
                break

            queue_id = item["id"]
            processed_total += 1

            try:
                # Relevance Gate — проверка перед суммаризацией
                relevance = self.relevance.check(
                    raw_text=item["raw_text"] or "",
                    title=item["title"] or "",
                )
                if not relevance.relevant:
                    self.state.mark_skipped(queue_id, relevance.reason)
                    skipped += 1
                    relevance_skipped += 1
                    logger.info(
                        "Пропуск (relevance) элемент %s: %s",
                        queue_id,
                        relevance.reason,
                    )
                    consecutive_failures = 0
                    continue

                # Определяем тип источника через реестр источников с нормализацией префиксов.
                source_type = item["source_id"].split("_")[0]  # tg, yt, local, …
                src = self.state.get_source(item["source_id"])
                if src is not None:
                    source_type = src.get("source_type", source_type)
                source_type = {
                    "tg": "telegram",
                    "yt": "youtube",
                    "local": "local_files",
                }.get(source_type, source_type)

                # Политика redaction (6.2): контент исключённых источников
                # не отправляется внешнему LLM вообще — элемент пропускается.
                if self.llm.is_source_excluded(item["source_id"]):
                    self.state.mark_skipped(
                        queue_id,
                        f"источник исключён политикой redaction (KB_REDACT_SOURCES): "
                        f"{item['source_id']}",
                    )
                    skipped += 1
                    logger.info(
                        "Пропуск (redaction) элемент %s: источник %s",
                        queue_id,
                        item["source_id"],
                    )
                    consecutive_failures = 0
                    continue

                # Идемпотентно: при повторном сборе того же источника
                # обновляем существующую заметку (revision + 1), а не создаём новую.
                existing = self.state.get_note_by_external(item["source_id"], item["external_id"])
                if existing:
                    note_id = existing["note_id"]
                    revision = int(existing["revision"] or 1) + 1
                    is_update = True
                else:
                    # Проверяем, есть ли уже сохранённый note_id в очереди
                    # (идемпотентность при повторе после частичного сбоя).
                    queue_item = self.state.get_queue_item(queue_id)
                    stored_note_id = queue_item.get("note_id") if queue_item else None
                    if stored_note_id:
                        note_id = stored_note_id
                        revision = 1
                        is_update = False
                    else:
                        note_id = self._make_note_id(item["received_at"])
                        revision = 1
                        is_update = False

                # Структурированная суммаризация через LLM (P2-10: JSON-схема,
                # валидация темы против профиля, повтор при невалидной схеме)
                # Активная версия промпта берётся из prompt_history (её можно
                # редактировать и откатывать через self-improve).
                summarize_prompt = get_active_system_prompt(self.state, SUMMARIZE_PROMPT_NAME)
                # P4 multilingual: для англоязычных источников — EN-промпт.
                from kb_agent.utils.language import detect_language

                if detect_language(item["raw_text"] or "") == "en":
                    en_prompt = get_prompt_text("summarize_prompt_en.md", self.config)
                    if en_prompt:
                        summarize_prompt = en_prompt
                summary = self.llm.summarize_structured(
                    raw_text=item["raw_text"] or "",
                    source_type=source_type,
                    source_name=item["source_id"],
                    topics=list(self.relevance.topics) if self.relevance else None,
                    system_prompt=summarize_prompt,
                )

                if not summary.content.strip():
                    # Circuit breaker LLM открыт: элемент возвращаем в 'new'
                    # (данные не теряются, backoff не растёт), прогон останавливаем.
                    if self.llm.circuit_open:
                        self.state.release_lease(queue_id)
                        breaker_open = True
                        logger.error(
                            "Circuit breaker LLM открыт — элемент %s возвращён в 'new', "
                            "оставшиеся элементы очереди не обрабатываются.",
                            queue_id,
                        )
                        break
                    self.state.mark_failed(queue_id, "пустой ответ от LLM")
                    failed += 1
                    consecutive_failures += 1
                    if consecutive_failures >= FAILURE_THRESHOLD:
                        breaker_open = True
                        logger.error(
                            "Предохранитель сработал: %s подряд неудачных обработок — "
                            "оставшиеся элементы очереди остаются в 'new'.",
                            consecutive_failures,
                        )
                        break
                    continue

                tags = summary.tags
                topic = summary.topic
                content = summary.content
                final_title = summary.title or item["title"] or "Без названия"

                # Запись в vault: существующий файл с таким note_id
                # перезаписывается на месте (без дублей файлов).
                file_path = self.vault.write_note(
                    note_id=note_id,
                    source_id=item["source_id"],
                    source_type=source_type,
                    external_id=item["external_id"],
                    canonical_url=item["canonical_url"] or "",
                    published_at=item["published_at"] if item["published_at"] else None,
                    received_at=item["received_at"],
                    title=final_title,
                    tags=",".join(tags),
                    topic=topic,
                    content=content,
                    entities=list(summary.entities),
                    key_claims=list(summary.key_claims),
                    confidence=summary.confidence,
                )

                # Сохраняем note_id в очереди для идемпотентного повтора
                # после частичного сбоя (файл записан, но индекс ещё нет).
                self.state.set_queue_item_note_id(queue_id, note_id)

                # Метаданные генерации (модель, версия промпта, токены, задержка, стоимость).
                llm_response = self.llm.last_response
                active_prompt = self.state.get_active_prompt(
                    SUMMARIZE_PROMPT_NAME, prompt_type="summarize"
                )
                self.state.save_generation_log(
                    note_id=note_id,
                    operation="summarize",
                    model=self.llm.model,
                    prompt_name=SUMMARIZE_PROMPT_NAME,
                    prompt_version=active_prompt["version"] if active_prompt else None,
                    prompt_tokens=llm_response.prompt_tokens if llm_response else 0,
                    completion_tokens=llm_response.completion_tokens if llm_response else 0,
                    latency_ms=llm_response.latency_ms if llm_response else 0.0,
                    cost_usd=0.0,
                )

                # Индексируем в FTS5 (при дубле note_id обновляется запись, revision + 1).
                content_hash = hashlib.sha256(content.encode("utf-8")).hexdigest()
                self.state.index_note(
                    note_id=note_id,
                    title=final_title,
                    tags=",".join(tags),
                    topic=topic,
                    content=content,
                    source_id=item["source_id"],
                    external_id=item["external_id"],
                    canonical_url=item["canonical_url"] or "",
                    file_path=str(file_path),
                    content_hash=content_hash,
                    revision=revision,
                )
                # Структурированные факты (P2-D/P3): сущности в граф, claims
                # и confidence — в notes для поиска и MCP.
                self.state.save_note_facts(
                    note_id,
                    entities=list(summary.entities),
                    key_claims=list(summary.key_claims),
                    confidence=summary.confidence,
                )
                # Авто-эмбеддинг для семантического поиска (недоступен — тихо пропускаем).
                self._embed_note(note_id, content)

                # Исходное содержимое хранится отдельно от суммаризации,
                # чтобы заметку можно было пересобрать другой моделью/промптом.
                self.state.save_raw_content(
                    note_id=note_id,
                    raw_content=item["raw_text"] or "",
                    source_id=item["source_id"],
                    external_id=item["external_id"],
                    canonical_url=item["canonical_url"] or "",
                    raw_hash=item["raw_hash"],
                )

                # Связываем с уже накопленными заметками по общим тегам
                self._link_related_notes(note_id, tags)

                # Авто-подсказки слияний: новая заметка могла оказаться
                # дублем существующей — создаём pending merge_notes
                # (применяется только через kb-agent confirm). Ошибки
                # подсказок не роняют обработку: метод глотает исключения.
                merge_suggestions += self._suggest_merge_pending(note_id)

                self.state.mark_processed(queue_id)
                # Помечаем external_id как обработанный для дедупликации YouTube
                self.state.mark_processed_key(item["external_id"])
                if is_update:
                    updated += 1
                else:
                    created += 1
                consecutive_failures = 0

            except Exception as exc:
                logger.exception("Ошибка при обработке элемента %s", queue_id)
                # Circuit breaker LLM открыт — элемент возвращаем в 'new':
                # очередь не должна «сгорать» целиком из-за недоступного LLM.
                if self.llm.circuit_open:
                    self.state.release_lease(queue_id)
                    breaker_open = True
                    logger.error(
                        "Circuit breaker LLM открыт — элемент %s возвращён в 'new', "
                        "оставшиеся элементы очереди не обрабатываются.",
                        queue_id,
                    )
                    break
                self.state.mark_failed(queue_id, str(exc))
                failed += 1
                consecutive_failures += 1
                if consecutive_failures >= FAILURE_THRESHOLD:
                    breaker_open = True
                    logger.error(
                        "Предохранитель сработал: %s подряд неудачных обработок — "
                        "оставшиеся элементы очереди остаются в 'new'.",
                        consecutive_failures,
                    )
                    break

        return {
            "processed": processed_total,
            "created": created,
            "updated": updated,
            "skipped": skipped,
            "relevance_skipped": relevance_skipped,
            "failed": failed,
            "breaker_open": breaker_open,
            "merge_suggestions": merge_suggestions,
        }

    def _suggest_merge_pending(self, note_id: str, *, limit: int = 3) -> int:
        """Создаёт pending-подсказки слияния для только что проиндексированной заметки.

        Ищет похожие существующие заметки логикой
        ``KnowledgeUpdater.suggest_merges_for_note`` (заголовок/теги/тема) и
        для каждой пары создаёт pending-запрос ``merge_notes``. Существующая
        заметка — основная (keep), новая — дубль (drop); применяется всё
        только через ``kb-agent confirm <change_id>``. Пары, для которых
        уже есть pending-запрос (в любом порядке keep/drop), не дублируются.

        Возвращает число созданных запросов. Любые ошибки логируются и
        превращаются в 0: подсказка не должна ронять обработку очереди.
        """
        try:
            from kb_agent.core.update import KnowledgeUpdater
            from kb_agent.storage.pending import PendingManager

            suggestions = KnowledgeUpdater(self.config, self.state).suggest_merges_for_note(
                note_id, limit=limit
            )
            if not suggestions:
                return 0
            pending_manager = PendingManager(self.state, self.config)
            created = 0
            for suggestion in suggestions:
                keep_id = str(suggestion.get("note_id_1") or "")
                drop_id = str(suggestion.get("note_id_2") or "")
                if not keep_id or not drop_id or keep_id == drop_id:
                    continue
                if pending_manager.has_pending_merge(keep_id, drop_id):
                    logger.info(
                        "Авто-слияние %s/%s: pending уже существует — пропуск",
                        keep_id,
                        drop_id,
                    )
                    continue
                change_id = pending_manager.create_change(
                    action="merge_notes",
                    entity_type="note",
                    entity_id=drop_id,
                    parameters={"keep_note_id": keep_id, "drop_note_id": drop_id},
                    diff=(
                        f"Авто-подсказка pipeline после индексации {note_id}: "
                        f"{suggestion.get('reason', '')}"
                    ),
                    created_by="pipeline:auto-merge-suggest",
                )
                created += 1
                logger.info(
                    "Создана авто-подсказка слияния %s (keep=%s, drop=%s): %s",
                    change_id,
                    keep_id,
                    drop_id,
                    suggestion.get("reason", ""),
                )
            return created
        except Exception as exc:  # noqa: BLE001
            logger.warning("Авто-подсказки слияний для заметки %s не созданы: %s", note_id, exc)
            return 0

    def _link_related_notes(self, note_id: str, tags: list[str]) -> None:
        """Создаёт связи `references` с заметками по общим тегам (топ-3)."""
        my_tags = {tag.strip().lower() for tag in tags if isinstance(tag, str) and tag.strip()}
        if not my_tags:
            return
        conn = self.state.connect()
        rows = conn.execute(
            "SELECT note_id, tags FROM notes_fts WHERE note_id != ?", (note_id,)
        ).fetchall()
        scored: list[tuple[int, str]] = []
        for row in rows:
            other_tags = {
                tag.strip().lower() for tag in (row["tags"] or "").split(",") if tag.strip()
            }
            common = my_tags & other_tags
            if common:
                scored.append((len(common), row["note_id"]))
        for _, other_note_id in sorted(scored, reverse=True)[:3]:
            self.state.add_link(note_id, other_note_id, "references")
