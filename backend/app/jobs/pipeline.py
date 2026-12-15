"""无人值守 4 阶段 AI 图文排版流水线（支持乱序章节保序写回、用户改稿保护、中文文风一次修正与单单元重试）。"""

from __future__ import annotations

import inspect
import json
import re
import sqlite3
import time
import uuid
from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import Any, Callable

from fastapi import HTTPException, status

from ..ai.client import AIError, AITruncatedError, OpenAIResponsesClient
from ..ai_config_service import resolve_active_text_profile
from ..ai.prompts_loader import available_ip_refs, compose_instructions, load_ip_rules_summary
from ..ai.validators import (
    AIValidationError,
    CARD_PROMPT_SCHEMA,
    CARD_REVISE_SCHEMA,
    FULL_PLAN_SCHEMA,
    PROSE_FIX_SCHEMA,
    SECTION_REFINE_SCHEMA,
    max_splits_for_cjk,
    validate_card_prompt,
    validate_card_revise,
    validate_full_plan,
    validate_section_refine,
)
from .pipeline_logger import PipelineLogger
from ..article_service import load_article_bundle, save_recovery_snapshot
from ..config import IP_ASSET_WHITELIST, Settings
from ..db import Database, utc_now
from ..importers.parser import make_bilingual_heading, parse_inline_to_tiptap
from ..prose.checker import ProseCheckError, check_chinese_nodes, diff_prose_nodes
from ..renderer import hs
from ..serializer.document import inline_nodes_to_markdown, inline_nodes_to_plain

CHUNK_TARGET_CJK = 1200
MAX_SPLIT_RETRIES = 2
_CJK_RE = re.compile(r"[\u4e00-\u9fff]")


def _count_cjk(text: str) -> int:
    return len(_CJK_RE.findall(text))


def _assign_refined_keys(refined_blocks: list[dict[str, Any]]) -> list[tuple[str, dict[str, Any]]]:
    """为阶段 1 输出的非受保护块分配确定性内部键：未拆段用原 sid，拆段用 sid__part0/1/...。"""
    counts: dict[str, int] = {}
    for blk in refined_blocks:
        if blk.get("kind") == "protected":
            continue
        sid = blk["sourceIds"][0]
        counts[sid] = counts.get(sid, 0) + 1
    seen: dict[str, int] = {}
    result: list[tuple[str, dict[str, Any]]] = []
    for blk in refined_blocks:
        if blk.get("kind") == "protected":
            continue
        sid = blk["sourceIds"][0]
        idx = seen.get(sid, 0)
        seen[sid] = idx + 1
        key = sid if counts[sid] == 1 else f"{sid}__part{idx}"
        result.append((key, blk))
    return result


def _node_stable_id(node: dict[str, Any], fallback_idx: int) -> str:
    attrs = node.get("attrs") or {}
    return str(attrs.get("pairId") or attrs.get("id") or f"blk_{fallback_idx}")


def _extract_node_zh_en(node: dict[str, Any]) -> tuple[str, str]:
    ntype = node.get("type")
    children = node.get("content") or []
    if ntype == "bilingualHeading":
        zh = next((c for c in children if c.get("type") == "zhHeading"), None)
        en = next((c for c in children if c.get("type") == "enHeading"), None)
        return (
            inline_nodes_to_markdown(zh.get("content") if zh else []).strip(),
            inline_nodes_to_markdown(en.get("content") if en else []).strip(),
        )
    if ntype == "bilingualPair":
        zh = next((c for c in children if c.get("type") == "zhParagraph"), None)
        en = next((c for c in children if c.get("type") == "enParagraph"), None)
        return (
            inline_nodes_to_markdown(zh.get("content") if zh else []).strip(),
            inline_nodes_to_markdown(en.get("content") if en else []).strip(),
        )
    return "", ""


def _apply_structure(content: list[dict[str, Any]], plan: dict[str, Any]) -> list[dict[str, Any]]:
    """先插入章节，再按正文 ID 定位图组，确保图组恢复时不会吞掉章节。"""
    headings = {h["beforeId"]: h for h in plan.get("headings", [])}
    dividers = set(plan.get("dividerBeforeIds", []))
    result = []
    for idx, node in enumerate(content):
        sid = _node_stable_id(node, idx)
        if sid in headings:
            h = headings[sid]
            result.append(make_bilingual_heading(
                [{"type": "text", "text": h["zh"]}], [{"type": "text", "text": h["en"]}]
            ))
        elif sid in dividers:
            result.append({"type": "horizontalRule"})
        result.append(node)
    return result


def _build_chunks(doc: dict[str, Any]) -> tuple[list[dict[str, Any]], dict[str, str], list[str]]:
    """按语义章节和字数预算切分文档；保留受保护块完整，返回 (chunks, baseline_zh_map, outline)。"""
    content = doc.get("content") or []
    outline: list[str] = []
    baseline_zh: dict[str, str] = {}
    items: list[dict[str, Any]] = []

    for idx, node in enumerate(content):
        ntype = node.get("type")
        nid = _node_stable_id(node, idx)
        if ntype in {"bilingualHeading", "bilingualPair"}:
            zh_md, en_md = _extract_node_zh_en(node)
            baseline_zh[nid] = zh_md
            if ntype == "bilingualHeading" and zh_md:
                outline.append(zh_md)
            kind = "heading" if ntype == "bilingualHeading" else (
                "blockquote" if (node.get("attrs") or {}).get("tag") == "blockquote" else "paragraph"
            )
            items.append(
                {
                    "id": nid,
                    "kind": kind,
                    "zh": zh_md,
                    "en": en_md,
                    "protected": False,
                    "cjk": _count_cjk(zh_md),
                }
            )
        else:
            items.append(
                {
                    "id": nid,
                    "kind": "protected",
                    "zh": "",
                    "en": "",
                    "protected": True,
                    "cjk": 0,
                }
            )

    total_cjk = sum(it["cjk"] for it in items)
    if total_cjk <= CHUNK_TARGET_CJK and len(outline) <= 1:
        return (
            [{"chunkId": "sec_1", "label": "全文", "items": items, "isFirstChunk": True}],
            baseline_zh,
            outline,
        )

    # 先按标题分节，再对超长节按段落边界切分
    raw_sections: list[list[dict[str, Any]]] = []
    current: list[dict[str, Any]] = []
    for it in items:
        if it["kind"] == "heading" and current:
            raw_sections.append(current)
            current = [it]
        else:
            current.append(it)
    if current:
        raw_sections.append(current)

    chunks: list[dict[str, Any]] = []
    for sec in raw_sections:
        sec_cjk = sum(it["cjk"] for it in sec)
        if sec_cjk <= CHUNK_TARGET_CJK or len(sec) <= 2:
            chunks.append(
                {
                    "chunkId": f"sec_{len(chunks) + 1}",
                    "label": f"第 {len(chunks) + 1} 节",
                    "items": sec,
                    "isFirstChunk": len(chunks) == 0,
                }
            )
        else:
            buf: list[dict[str, Any]] = []
            buf_cjk = 0
            for it in sec:
                if buf and buf_cjk + it["cjk"] > CHUNK_TARGET_CJK:
                    chunks.append(
                        {
                            "chunkId": f"sec_{len(chunks) + 1}",
                            "label": f"第 {len(chunks) + 1} 节",
                            "items": buf,
                            "isFirstChunk": len(chunks) == 0,
                        }
                    )
                    buf = [it]
                    buf_cjk = it["cjk"]
                else:
                    buf.append(it)
                    buf_cjk += it["cjk"]
            if buf:
                chunks.append(
                    {
                        "chunkId": f"sec_{len(chunks) + 1}",
                        "label": f"第 {len(chunks) + 1} 节",
                        "items": buf,
                        "isFirstChunk": len(chunks) == 0,
                    }
                )
    return chunks, baseline_zh, outline


class AIJobRunner:
    """管理有界后台工作线程与 SQLite 任务状态机。"""

    def __init__(
        self,
        db: Database,
        settings: Settings,
        client_factory: Any = None,
    ) -> None:
        self.db = db
        self.settings = settings
        self._custom_client_factory = client_factory
        self.pipeline_logger = PipelineLogger(settings.logs_dir)
        self._executor = ThreadPoolExecutor(max_workers=2, thread_name_prefix="hit-ai-job")
        self._recover_interrupted_jobs()

    def _make_call_logger(
        self,
        *,
        job_id: str,
        article_id: str,
        stage: str,
        unit_id: str = "",
    ) -> Callable[[str, dict[str, Any]], None] | None:
        if not job_id:
            return None

        def _on_event(event: str, fields: dict[str, Any]) -> None:
            self.pipeline_logger.log(
                event,
                job_id=job_id,
                article_id=article_id,
                stage=stage,
                unit_id=unit_id,
                **fields,
            )

        return _on_event

    def _mark_unexpected_failure(
        self,
        job_id: str,
        *,
        article_id: str = "",
        stage: str = "",
        model: str = "",
        exc: Exception,
    ) -> None:
        """兜底处理后台任务未预期异常：写安全日志，并仅把仍有效且排队/运行中的任务置为 partial_failed。"""
        self.pipeline_logger.log(
            "job_unexpected_error",
            job_id=job_id,
            article_id=article_id,
            stage=stage,
            model=model,
            status="partial_failed",
            error_code="UNEXPECTED_ERROR",
            error_type=type(exc).__name__,
        )
        short_msg = f"后台排版遇到意外异常，已完成进度已保留，可稍后重试（任务号 {job_id}）。"
        try:
            with self.db.transaction() as conn:
                conn.execute(
                    """
                    UPDATE jobs
                    SET status = 'partial_failed',
                        error_code = 'UNEXPECTED_ERROR',
                        error_message = ?,
                        updated_at = ?
                    WHERE id = ? AND invalidated = 0 AND status IN ('queued', 'running')
                    """,
                    (short_msg, utc_now(), job_id),
                )
        except Exception:
            return

    def get_client(self, *, profile_id: str | None = None) -> OpenAIResponsesClient:
        profile = resolve_active_text_profile(self.db, self.settings, profile_id_override=profile_id)
        if self._custom_client_factory is not None:
            sig = inspect.signature(self._custom_client_factory)
            if len(sig.parameters) >= 1:
                return self._custom_client_factory(profile)
            return self._custom_client_factory()
        return OpenAIResponsesClient(self.settings, profile=profile)

    def _recover_interrupted_jobs(self) -> None:
        """重启后把上次进程中断的 running 任务标记为 partial_failed，供安全重试，绝不自动重放过期任务。"""
        with self.db.transaction() as conn:
            conn.execute(
                """
                UPDATE jobs
                SET status = 'partial_failed',
                    error_code = 'SERVER_RESTARTED',
                    error_message = '服务重启中断了后台任务，已完成单元已保留，可点击重试继续。',
                    updated_at = ?
                WHERE status IN ('queued', 'running') AND invalidated = 0
                """,
                (utc_now(),),
            )

    def _load_job(self, conn: sqlite3.Connection, job_id: str) -> sqlite3.Row:
        row = conn.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail={"code": "JOB_NOT_FOUND", "message": "任务不存在"})
        return row

    def _is_invalidated(self, job_id: str) -> bool:
        conn = self.db.connect()
        try:
            row = conn.execute("SELECT invalidated FROM jobs WHERE id = ?", (job_id,)).fetchone()
            return (not row) or bool(row["invalidated"])
        finally:
            conn.close()

    def _save_progress(
        self,
        job_id: str,
        progress: dict[str, Any],
        *,
        status_val: str | None = None,
        error_code: str = "",
        error_message: str = "",
    ) -> None:
        with self.db.transaction() as conn:
            row = conn.execute("SELECT invalidated, status FROM jobs WHERE id = ?", (job_id,)).fetchone()
            if not row or row["invalidated"]:
                return
            next_status = status_val or row["status"]
            conn.execute(
                """
                UPDATE jobs
                SET status = ?, progress_json = ?, error_code = ?, error_message = ?, updated_at = ?
                WHERE id = ?
                """,
                (
                    next_status,
                    json.dumps(progress, ensure_ascii=False),
                    error_code,
                    error_message,
                    utc_now(),
                    job_id,
                ),
            )

    def start_auto_layout(self, article_id: str, *, run_async: bool = True) -> dict[str, Any]:
        """立即建立后台排版任务并返回任务号，无需等待首次模型响应。"""
        client = self.get_client()
        if not client.is_configured:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail={"code": "AI_NOT_CONFIGURED", "message": "服务端尚未配置 AI_API_KEY 或 AI_MODEL，暂不可启动自动排版。"},
            )

        with self.db.transaction() as conn:
            bundle = load_article_bundle(conn, article_id)
            art = bundle["article"]
            chunks, baseline_zh, outline = _build_chunks(art["document"])

            # 使旧的进行中或部分失败任务失效
            now = utc_now()
            conn.execute(
                "UPDATE jobs SET invalidated = 1, status = 'cancelled', updated_at = ? WHERE article_id = ? AND status IN ('queued','running','partial_failed')",
                (now, article_id),
            )

            job_id = f"job_{uuid.uuid4().hex[:10]}"
            progress = {
                "stage": "translate",
                "stageNotice": "",
                "textProfileId": client.profile.id,
                "textModel": client.profile.model,
                "outline": outline,
                "baselineTitle": art["title"],
                "baselineZh": baseline_zh,
                "chunks": [
                    {
                        "chunkId": ch["chunkId"],
                        "label": ch["label"],
                        "isFirstChunk": ch["isFirstChunk"],
                        "items": ch["items"],
                        "status": "pending",
                        "error": "",
                    }
                    for ch in chunks
                ],
                "planDone": False,
                "cards": {},
                "groupSplits": {},
                "fullProseWarnings": [],
                "warnings": [],
            }
            conn.execute(
                """
                INSERT INTO jobs (
                    id, article_id, base_revision, job_type, status, progress_json,
                    error_code, error_message, invalidated, created_at, updated_at
                ) VALUES (?, ?, ?, 'auto_layout', 'queued', ?, '', '', 0, ?, ?)
                """,
                (
                    job_id,
                    article_id,
                    art["revision"],
                    json.dumps(progress, ensure_ascii=False),
                    now,
                    now,
                ),
            )

        if run_async:
            self._executor.submit(self.run_job_sync, job_id)
        else:
            self.run_job_sync(job_id)

        return self.get_job_status(job_id)

    def get_job_status(self, job_id: str) -> dict[str, Any]:
        conn = self.db.connect()
        try:
            row = self._load_job(conn, job_id)
            progress = json.loads(row["progress_json"] or "{}")
            chunks = progress.get("chunks") or []
            cards_map = progress.get("cards") or {}
            sections_done = sum(1 for c in chunks if c.get("status") == "done")
            prompts_done = sum(1 for c in cards_map.values() if c.get("status") == "done")
            prompts_total = len(cards_map)

            art_cards = conn.execute(
                """
                SELECT c.is_cover, c.state, c.asset_id FROM cards c
                LEFT JOIN figure_groups g ON c.group_id = g.id
                WHERE c.article_id = ? AND (c.is_cover = 1 OR g.id IS NULL OR g.restored = 0)
                """,
                (row["article_id"],),
            ).fetchall()
            body_cards = [c for c in art_cards if not c["is_cover"]]
            cover_ready = sum(1 for c in art_cards if c["is_cover"] and c["state"] == "adopted" and c["asset_id"])
            body_adopted = sum(1 for c in body_cards if c["state"] == "adopted" and c["asset_id"])

            return {
                "id": row["id"],
                "articleId": row["article_id"],
                "baseRevision": int(row["base_revision"]),
                "jobType": row["job_type"],
                "status": row["status"],
                "invalidated": bool(row["invalidated"]),
                "stage": progress.get("stage", "translate"),
                "stageNotice": progress.get("stageNotice", ""),
                "textProfileId": progress.get("textProfileId", ""),
                "textModel": progress.get("textModel", ""),
                "sectionsDone": sections_done,
                "sectionsTotal": len(chunks),
                "promptsDone": prompts_done,
                "promptsTotal": prompts_total,
                "bodyAdopted": body_adopted,
                "bodyTotal": len(body_cards),
                "coverReady": cover_ready,
                "chunks": [
                    {
                        "chunkId": c["chunkId"],
                        "label": c["label"],
                        "status": c["status"],
                        "error": c.get("error", ""),
                    }
                    for c in chunks
                ],
                "cards": cards_map,
                "fullProseWarnings": progress.get("fullProseWarnings", []),
                "warnings": progress.get("warnings", []),
                "errorCode": row["error_code"],
                "errorMessage": row["error_message"],
                "updatedAt": row["updated_at"],
            }
        finally:
            conn.close()

    def retry_job(
        self,
        job_id: str,
        *,
        target_type: str | None = None,
        target_id: str | None = None,
        run_async: bool = True,
    ) -> dict[str, Any]:
        """仅重试失败的章节或卡片，不重放已成功单元，禁止重放已失效任务。"""
        with self.db.transaction() as conn:
            row = self._load_job(conn, job_id)
            if row["invalidated"]:
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail={"code": "JOB_INVALIDATED", "message": "该任务已因稿件恢复或新任务启动而失效，请重新发起排版。"},
                )
            # 防重入：任务已在排队或执行中时直接返回当前状态，禁止并发启动重复线程
            if row["status"] in ("queued", "running"):
                already_running = True
            else:
                already_running = False
                progress = json.loads(row["progress_json"] or "{}")
                active_client = self.get_client()
                progress["textProfileId"] = active_client.profile.id
                progress["textModel"] = active_client.profile.model
                progress["stageNotice"] = ""
                reset_any = False

                if target_type == "chunk" and target_id:
                    for ch in progress.get("chunks") or []:
                        if ch["chunkId"] == target_id and ch["status"] != "done":
                            ch["status"] = "pending"
                            ch["error"] = ""
                            reset_any = True
                elif target_type == "card" and target_id:
                    cmeta = (progress.get("cards") or {}).get(target_id)
                    if cmeta and cmeta.get("status") != "done":
                        cmeta["status"] = "pending"
                        cmeta["error"] = ""
                        reset_any = True
                else:
                    for ch in progress.get("chunks") or []:
                        if ch["status"] != "done":
                            ch["status"] = "pending"
                            ch["error"] = ""
                            reset_any = True
                    for cmeta in (progress.get("cards") or {}).values():
                        if cmeta.get("status") != "done":
                            cmeta["status"] = "pending"
                            cmeta["error"] = ""
                            reset_any = True

                if not reset_any and progress.get("planDone"):
                    return self.get_job_status(job_id)

                conn.execute(
                    "UPDATE jobs SET status = 'queued', progress_json = ?, error_code = '', error_message = ?, updated_at = ? WHERE id = ?",
                    (json.dumps(progress, ensure_ascii=False), "", utc_now(), job_id),
                )

        if already_running:
            return self.get_job_status(job_id)

        if run_async:
            self._executor.submit(self.run_job_sync, job_id)
        else:
            self.run_job_sync(job_id)
        return self.get_job_status(job_id)

    # ------------------------------------------------------------------
    # Internal Stage Execution
    # ------------------------------------------------------------------

    def _call_with_validation_retry(
        self,
        *,
        client: OpenAIResponsesClient,
        instructions: str,
        payload: dict[str, Any],
        schema_name: str,
        json_schema: dict[str, Any],
        validator: Any,
        max_output_tokens: int = 4096,
        job_id: str = "",
        article_id: str = "",
        stage: str = "",
        unit_id: str = "",
        on_validation_retry: Callable[[AIValidationError, int], None] | None = None,
    ) -> dict[str, Any]:
        """调用模型并执行语义校验；若语义校验失败，携精确字段原因做一次定向修正。"""
        current_payload = dict(payload)
        on_event = self._make_call_logger(
            job_id=job_id,
            article_id=article_id,
            stage=stage,
            unit_id=unit_id,
        )
        for attempt in range(2):
            raw = client.call_json(
                instructions=instructions,
                payload=current_payload,
                schema_name=schema_name,
                json_schema=json_schema,
                max_output_tokens=max_output_tokens,
                on_event=on_event,
            )
            try:
                return validator(raw)
            except AIValidationError as exc:
                if job_id:
                    self.pipeline_logger.log(
                        "validation_failed",
                        job_id=job_id,
                        article_id=article_id,
                        stage=stage,
                        unit_id=unit_id,
                        schema=schema_name,
                        profile_id=client.profile.id,
                        model=client.profile.model,
                        attempt=attempt + 1,
                        validation_field=exc.field or "unknown",
                        error_type=type(exc).__name__,
                    )
                if attempt == 0:
                    if on_validation_retry is not None:
                        on_validation_retry(exc, attempt + 2)
                    current_payload["validationErrorToFix"] = {
                        "field": exc.field,
                        "reason": exc.message,
                        "instruction": "请仅修复上述字段校验错误，保持其余字段和事实不变，返回完整合法 JSON。",
                    }
                    continue
                raise
        raise AIValidationError("模型返回连续校验失败")

    def _refine_items_recursive(
        self,
        *,
        client: OpenAIResponsesClient,
        chunk_id: str,
        items: list[dict[str, Any]],
        is_first_chunk: bool,
        outline: list[str],
        title_zh: str,
        job_id: str = "",
        article_id: str = "",
    ) -> dict[str, Any]:
        """整理与补译单个批次；如遇输出截断，按段缩小批次且不切开中英配对。"""
        instructions = compose_instructions("section_refine.txt", db=self.db)
        expected_ids = [it["id"] for it in items]
        protected_ids = {it["id"] for it in items if it["protected"]}
        max_splits_by_id = {
            it["id"]: max_splits_for_cjk(it["cjk"])
            for it in items
            if not it["protected"] and it["kind"] != "heading"
        }
        payload = {
            "chunkId": chunk_id,
            "isFirstChunk": is_first_chunk,
            "titleZh": title_zh,
            "outline": outline,
            "blocks": [
                {
                    "id": it["id"],
                    "kind": it["kind"],
                    "zh": "" if it["protected"] else it["zh"],
                    "en": "" if it["protected"] else it["en"],
                    "cjk": 0 if it["protected"] else it["cjk"],
                    "protected": it["protected"],
                    "maxSplits": 1 if (it["protected"] or it["kind"] == "heading") else max_splits_by_id[it["id"]],
                }
                for it in items
            ],
        }
        try:
            return self._call_with_validation_retry(
                client=client,
                instructions=instructions,
                payload=payload,
                schema_name="section_refine",
                json_schema=SECTION_REFINE_SCHEMA,
                validator=lambda d: validate_section_refine(
                    d,
                    expected_ids=expected_ids,
                    protected_ids=protected_ids,
                    heading_ids={it["id"] for it in items if it["kind"] == "heading"},
                    max_splits_by_id=max_splits_by_id,
                ),
                job_id=job_id,
                article_id=article_id,
                stage="translate",
                unit_id=chunk_id,
            )
        except AITruncatedError:
            if len(items) <= 1:
                # 不可再拆的超长单块：保留原文并提示人工处理
                return {
                    "titleZh": "",
                    "titleEn": "",
                    "blocks": [
                        {
                            "sourceIds": [it["id"]],
                            "kind": "protected" if it["protected"] else it["kind"],
                            "zh": it["zh"],
                            "en": it["en"],
                            "translated": False,
                        }
                        for it in items
                    ],
                    "warnings": [f"段落 {items[0]['id']} 过长触发模型输出截断，已保留原文供人工拆分处理。"],
                }
            mid = len(items) // 2
            left = self._refine_items_recursive(
                client=client,
                chunk_id=f"{chunk_id}_a",
                items=items[:mid],
                is_first_chunk=is_first_chunk,
                outline=outline,
                title_zh=title_zh,
                job_id=job_id,
                article_id=article_id,
            )
            right = self._refine_items_recursive(
                client=client,
                chunk_id=f"{chunk_id}_b",
                items=items[mid:],
                is_first_chunk=False,
                outline=outline,
                title_zh=title_zh,
                job_id=job_id,
                article_id=article_id,
            )
            return {
                "titleZh": left.get("titleZh", ""),
                "titleEn": left.get("titleEn", ""),
                "blocks": list(left.get("blocks", [])) + list(right.get("blocks", [])),
                "warnings": list(left.get("warnings", [])) + list(right.get("warnings", [])),
            }

    def _run_prose_check_and_single_fix(
        self,
        *,
        client: OpenAIResponsesClient,
        orig_items: list[dict[str, Any]],
        refined_blocks: list[dict[str, Any]],
        job_id: str = "",
        article_id: str = "",
        chunk_id: str = "",
    ) -> tuple[list[dict[str, Any]], dict[str, dict[str, Any]], list[str]]:
        """执行原稿 vs AI 改写后的中文文风增量检查；对 AI 新增硬违规限一次局部修正并复检。"""
        prose_notes: dict[str, dict[str, Any]] = {}
        warnings: list[str] = []

        before_nodes = [(it["id"], it["zh"]) for it in orig_items if not it["protected"] and it["zh"]]
        block_by_id: dict[str, dict[str, Any]] = {}
        after_nodes: list[tuple[str, str]] = []
        for blk_key, blk in _assign_refined_keys(refined_blocks):
            block_by_id[blk_key] = blk
            if blk.get("zh"):
                after_nodes.append((blk_key, blk["zh"]))

        try:
            diff = diff_prose_nodes(before_nodes, after_nodes)
        except ProseCheckError as exc:
            warnings.append(f"中文文风检查异常，未自动放行：{exc}")
            return refined_blocks, prose_notes, warnings

        ai_new_hard: dict[str, list[str]] = diff["aiNewHard"]  # type: ignore[assignment]
        preexisting: dict[str, list[str]] = diff["preexistingHard"]  # type: ignore[assignment]

        for nid, msgs in preexisting.items():
            if nid != "_global":
                prose_notes[nid] = {
                    "level": "warn",
                    "msg": f"中文文风检查（原稿提醒）：{'；'.join(msgs[:2])}",
                }

        # 对 AI 新增硬违规执行限一次定向修正
        offending_ids = [nid for nid in ai_new_hard.keys() if nid in block_by_id]
        if offending_ids:
            fix_payload = {
                "items": [
                    {
                        "id": nid,
                        "zh": block_by_id[nid]["zh"],
                        "en": block_by_id[nid]["en"],
                        "violations": ai_new_hard[nid],
                    }
                    for nid in offending_ids
                ]
            }
            before_fix_zh = {nid: block_by_id[nid]["zh"] for nid in offending_ids}
            try:
                fixed_resp = client.call_json(
                    instructions=compose_instructions("prose_fix.txt", db=self.db),
                    payload=fix_payload,
                    schema_name="prose_fix",
                    json_schema=PROSE_FIX_SCHEMA,
                    max_output_tokens=2048,
                    on_event=self._make_call_logger(
                        job_id=job_id,
                        article_id=article_id,
                        stage="translate",
                        unit_id=chunk_id,
                    ),
                )
                fixed_items = fixed_resp.get("items")
                if isinstance(fixed_items, list):
                    for item in fixed_items:
                        if not isinstance(item, dict):
                            continue
                        nid = item.get("id")
                        if isinstance(nid, str) and nid in block_by_id and isinstance(item.get("zh"), str) and item["zh"].strip():
                            block_by_id[nid]["zh"] = item["zh"].strip()
                            if isinstance(item.get("en"), str) and item["en"].strip():
                                block_by_id[nid]["en"] = item["en"].strip()

                # 复检一次
                recheck_nodes = [(sid, blk["zh"]) for sid, blk in block_by_id.items() if blk.get("zh")]
                recheck = diff_prose_nodes(before_nodes, recheck_nodes)
                remaining_hard: dict[str, list[str]] = recheck["aiNewHard"]  # type: ignore[assignment]
                for nid in offending_ids:
                    if nid in remaining_hard:
                        prose_notes[nid] = {
                            "level": "error",
                            "msg": f"中文文风检查（修正一次后仍有硬违规，请手动核对）：{'；'.join(remaining_hard[nid][:2])}",
                            "before": before_fix_zh[nid],
                        }
                    else:
                        prose_notes[nid] = {
                            "level": "fixed",
                            "msg": f"中文文风检查：AI 新增 {len(ai_new_hard[nid])} 处硬违规，已自动局部修正一次。",
                            "before": before_fix_zh[nid],
                        }
            except (AIError, ProseCheckError) as exc:
                for nid in offending_ids:
                    prose_notes[nid] = {
                        "level": "error",
                        "msg": f"中文文风检查（AI 新增硬违规，自动修正失败，请手动处理）：{'；'.join(ai_new_hard[nid][:2])}",
                    }
                warnings.append(f"中文文风局部修正异常：{exc}")

        return refined_blocks, prose_notes, warnings

    def _write_back_chunk(
        self,
        *,
        job_id: str,
        article_id: str,
        chunk: dict[str, Any],
        refined: dict[str, Any],
        prose_notes: dict[str, dict[str, Any]],
        baseline_zh: dict[str, str],
        baseline_title: str,
    ) -> bool:
        """事务写回单章结果：校验任务有效性与目标段是否被作者手动编辑，绝不覆盖人工改稿。"""
        with self.db.transaction() as conn:
            jrow = conn.execute("SELECT invalidated FROM jobs WHERE id = ?", (job_id,)).fetchone()
            if not jrow or jrow["invalidated"]:
                return False

            arow = conn.execute("SELECT * FROM articles WHERE id = ?", (article_id,)).fetchone()
            if not arow:
                return False
            doc = json.loads(arow["document_json"])
            content: list[dict[str, Any]] = doc.get("content") or []

            # 建立 sourceId -> [(blk_key, refined block), ...] 映射（支持单段拆为多短段）
            refined_groups: dict[str, list[tuple[str, dict[str, Any]]]] = {}
            for blk_key, blk in _assign_refined_keys(refined.get("blocks") or []):
                sid = blk["sourceIds"][0]
                refined_groups.setdefault(sid, []).append((blk_key, blk))

            new_content: list[dict[str, Any]] = []
            for idx, node in enumerate(content):
                nid = _node_stable_id(node, idx)
                if nid not in refined_groups:
                    new_content.append(node)
                    continue
                ntype = node.get("type")
                if ntype not in {"bilingualPair", "bilingualHeading"}:
                    new_content.append(node)
                    continue
                grp = refined_groups[nid]
                cur_zh, _cur_en = _extract_node_zh_en(node)
                orig_zh = baseline_zh.get(nid, "")
                attrs = node.get("attrs") or {}

                # 检查作者是否在后台补译期间抢先修改了该段（绝不覆盖或擅自拆段）
                if cur_zh != orig_zh or attrs.get("userEdited"):
                    attrs["userEdited"] = True
                    attrs["proseNote"] = {
                        "level": "conflict",
                        "msg": "本段已修改，已保留你的手动内容（可查看 AI 建议或手动调整）。",
                        "suggestedZh": "\n\n".join((b.get("zh") or "").strip() for _, b in grp if (b.get("zh") or "").strip()),
                        "suggestedEn": "\n\n".join((b.get("en") or "").strip() for _, b in grp if (b.get("en") or "").strip()),
                    }
                    node["attrs"] = attrs
                    new_content.append(node)
                    continue

                if ntype == "bilingualHeading":
                    _blk_key, blk = grp[0]
                    # 已有章节保留原文和格式，只补缺失译文。
                    new_en = (blk.get("en") or "").strip()
                    if not _cur_en and new_en:
                        node["content"][1]["content"] = parse_inline_to_tiptap(new_en)
                        attrs["enReady"] = True
                    node["attrs"] = attrs
                    new_content.append(node)
                elif len(grp) == 1:
                    blk_key, blk = grp[0]
                    if attrs.get("tag", "p") == "p" and blk.get("kind") in ("elder", "robot"):
                        attrs["tag"] = blk["kind"]
                    new_zh = (blk.get("zh") or "").strip()
                    new_en = (blk.get("en") or "").strip()
                    if new_zh:
                        node["content"][0]["content"] = parse_inline_to_tiptap(new_zh)
                    if new_en:
                        node["content"][1]["content"] = parse_inline_to_tiptap(new_en)
                        attrs["enReady"] = True
                    if blk_key in prose_notes:
                        attrs["proseNote"] = prose_notes[blk_key]
                    node["attrs"] = attrs
                    new_content.append(node)
                else:
                    # 长段自动拆分为多个短段：首段沿用原 pairId，其余拆出段分配新 pairId 并记录 originPairId
                    tag = attrs.get("tag") or "p"
                    for part_idx, (blk_key, blk) in enumerate(grp):
                        new_zh = (blk.get("zh") or "").strip()
                        new_en = (blk.get("en") or "").strip()
                        if not new_zh and not new_en:
                            continue
                        part_pair_id = nid if part_idx == 0 else f"p_{uuid.uuid4().hex[:8]}"
                        part_attrs: dict[str, Any] = {
                            "pairId": part_pair_id,
                            "originPairId": nid,
                            "tag": blk["kind"] if tag == "p" and blk.get("kind") in ("robot", "elder") else tag,
                            "enReady": bool(new_en),
                            "userEdited": False,
                            "proseNote": prose_notes.get(blk_key),
                        }
                        new_content.append(
                            {
                                "type": "bilingualPair",
                                "attrs": part_attrs,
                                "content": [
                                    {"type": "zhParagraph", "content": parse_inline_to_tiptap(new_zh)},
                                    {"type": "enParagraph", "content": parse_inline_to_tiptap(new_en)},
                                ],
                            }
                        )

            doc["content"] = new_content

            new_title = arow["title"]
            new_title_en = arow["title_en"]
            if chunk.get("isFirstChunk"):
                if arow["title"] == baseline_title and (refined.get("titleZh") or "").strip():
                    new_title = refined["titleZh"].strip()
                if not new_title_en and (refined.get("titleEn") or "").strip():
                    new_title_en = refined["titleEn"].strip()

            conn.execute(
                """
                UPDATE articles
                SET revision = revision + 1, title = ?, title_en = ?, document_json = ?, updated_at = ?
                WHERE id = ?
                """,
                (new_title, new_title_en, json.dumps(doc, ensure_ascii=False), utc_now(), article_id),
            )
            return True

    def _run_full_plan_and_attach_groups(
        self,
        *,
        client: OpenAIResponsesClient,
        job_id: str,
        article_id: str,
        progress: dict[str, Any],
    ) -> list[dict[str, Any]]:
        """全部章节就绪后，基于最新稿统一规划封面与配图组；若规划期间正文发生变更，基于最新稿重规划一次再挂卡。"""
        avail_refs = available_ip_refs()
        avail_role_ids = {r["id"] for r in avail_refs if r["id"] in {"elder", "robot"}}

        for plan_attempt in range(2):
            conn = self.db.connect()
            try:
                bundle = load_article_bundle(conn, article_id)
                art = bundle["article"]
            finally:
                conn.close()

            plan_base_rev = int(art["revision"])
            doc = art["document"]
            content = doc.get("content") or []
            doc_node_order: list[str] = []
            structure: list[dict[str, Any]] = []
            ordered_pair_ids: list[str] = []
            protected_ids: set[str] = set()
            pair_summaries: list[dict[str, Any]] = []
            pair_cjk_map: dict[str, int] = {}

            for idx, node in enumerate(content):
                nid = _node_stable_id(node, idx)
                doc_node_order.append(nid)
                kind = node.get("type")
                if kind == "bilingualPair":
                    kind = (node.get("attrs") or {}).get("tag") or "p"
                entry = {"id": nid, "kind": kind}
                if kind in ("bilingualHeading", "elder", "robot"):
                    entry["zh"], entry["en"] = _extract_node_zh_en(node)
                structure.append(entry)
                if node.get("type") == "bilingualPair" and (node.get("attrs") or {}).get("tag") not in ("elder", "robot"):
                    ordered_pair_ids.append(nid)
                    zh_md, en_md = _extract_node_zh_en(node)
                    cjk = _count_cjk(zh_md)
                    pair_cjk_map[nid] = cjk
                    pair_summaries.append({"id": nid, "cjk": cjk, "zh": zh_md, "en": en_md})
                else:
                    protected_ids.add(nid)

            total_cjk = sum(pair_cjk_map.values())
            target_half = total_cjk * 0.5
            rec_min = max(2, round(target_half / 280)) if total_cjk >= 400 else 1
            rec_max = min(8, max(rec_min + 1, round(target_half / 140))) if total_cjk >= 400 else 3

            plan_payload = {
                "signatureOptions": hs.SIGNATURES,
                "titleZh": art["title"],
                "titleEn": art["title_en"],
                "outline": [b["zh"] for b in structure if b["kind"] == "bilingualHeading"],
                "structure": structure,
                "budget": {
                    "totalCjk": total_cjk,
                    "targetConvertedRatio": "45%~55%（尽量接近五五开）",
                    "targetConvertedCjk": [round(total_cjk * 0.45), round(total_cjk * 0.55)],
                    "suggestedRatioBounds": [0.35, 0.65],
                    "recommendedBodyCards": [rec_min, rec_max],
                },
                "paragraphs": pair_summaries,
                "protectedIds": sorted(protected_ids),
                "availableRoles": sorted(avail_role_ids),
            }

            def _on_plan_validation_retry(_exc: AIValidationError, _next_attempt: int) -> None:
                progress["stageNotice"] = "结构校验未通过，正在重试（2/2）"
                self._save_progress(job_id, progress, status_val="running")

            progress["stageNotice"] = ""
            plan = self._call_with_validation_retry(
                client=client,
                instructions=compose_instructions("full_plan.txt", db=self.db),
                payload=plan_payload,
                schema_name="full_plan",
                json_schema=FULL_PLAN_SCHEMA,
                validator=lambda d: validate_full_plan(
                    d,
                    ordered_pair_ids=ordered_pair_ids,
                    protected_ids=protected_ids,
                    available_roles=avail_role_ids,
                    doc_node_order=doc_node_order,
                    structure=structure,
                    pair_cjk_map=pair_cjk_map,
                ),
                job_id=job_id,
                article_id=article_id,
                stage="plan",
                on_validation_retry=_on_plan_validation_retry,
            )
            progress["stageNotice"] = ""

            progress["warnings"].extend(plan.get("warnings") or [])
            # 将规划结果事务挂入最新稿（校验任务未失效 & 校验规划基准 revision 未过时）
            planned_cards: list[dict[str, Any]] = []
            stale_plan = False
            with self.db.transaction() as conn:
                jrow = conn.execute("SELECT invalidated FROM jobs WHERE id = ?", (job_id,)).fetchone()
                if not jrow or jrow["invalidated"]:
                    return []

                bundle = load_article_bundle(conn, article_id)
                art = bundle["article"]
                if int(art["revision"]) != plan_base_rev:
                    if plan_attempt == 0:
                        stale_plan = True
                    else:
                        raise AIValidationError("全文规划期间稿件持续变更，请停止编辑后重试规划。", field="revision")
                if not stale_plan:
                    save_recovery_snapshot(conn, self.settings, article_id, reason="全文结构规划前", trigger_kind="milestone")
                    doc = art["document"]
                    content = doc.get("content") or []
                    now = utc_now()

                    content = _apply_structure(content, plan)
                    outline = [_extract_node_zh_en(n)[0] for n in content if n["type"] == "bilingualHeading"]
                    # 1. 更新独立封面计划（封面强制至少带 IP 角色）
                    cover_id = art["cover_card_id"]
                    cover_plan = plan["cover"]
                    if cover_id:
                        cover_roles = list(dict.fromkeys([r for r in cover_plan.get("roles", []) if r in IP_ASSET_WHITELIST]))
                        if not cover_roles and avail_role_ids:
                            cover_roles = [r for r in ("elder", "robot") if r in avail_role_ids]
                        if "sheet" in {r["id"] for r in avail_refs} and len(cover_roles) == 2:
                            cover_roles.append("sheet")
                        conn.execute(
                            """
                            UPDATE cards
                            SET summary = ?, copy_json = ?, ref_ids_json = ?, updated_at = ?
                            WHERE id = ?
                            """,
                            (
                                cover_plan.get("goal") or art["title"],
                                json.dumps(cover_plan.get("copy") or [], ensure_ascii=False),
                                json.dumps(cover_roles, ensure_ascii=False),
                                now,
                                cover_id,
                            ),
                        )
                        planned_cards.append(
                            {
                                "cardId": cover_id,
                                "groupId": None,
                                "isCover": True,
                                "cardType": "cover",
                                "goal": cover_plan.get("goal") or art["title"],
                                "roles": cover_roles,
                                "copy": cover_plan.get("copy") or [[art["title"], art["title_en"]]],
                                "sourceText": f"标题：{art['title']} / {art['title_en']}\n大纲：{'；'.join(outline)}",
                            }
                        )

                    # 2. 按原文顺序挂载图组（从后往前替换，保持索引不偏移）
                    id_to_idx = {_node_stable_id(n, i): i for i, n in enumerate(content) if n.get("type") == "bilingualPair"}
                    max_num = conn.execute(
                        """
                        SELECT COALESCE(MAX(c.card_number), 0)
                        FROM cards c
                        LEFT JOIN figure_groups g ON c.group_id = g.id
                        WHERE c.article_id = ? AND c.is_cover = 0 AND (g.id IS NULL OR g.restored = 0)
                        """,
                        (article_id,),
                    ).fetchone()[0]
                    next_num = int(max_num) + 1

                    # 先正序分配卡号，再倒序替换文档中的段落切片
                    group_ops: list[tuple[int, int, str, list[dict[str, Any]]]] = []
                    for grp in plan.get("groups") or []:
                        sids = grp["sourceIds"]
                        if not all(s in id_to_idx for s in sids):
                            raise AIValidationError("章节调整后找不到配图原段。", field="groups.sourceIds")
                        indices = [id_to_idx[s] for s in sids]
                        lo, hi = min(indices), max(indices)
                        if hi - lo + 1 != len(indices):
                            raise AIValidationError("配图跨越章节边界。", field="groups.sourceIds")
                        chapter = next((_extract_node_zh_en(content[i]) for i in range(lo - 1, -1, -1)
                                        if content[i]["type"] == "bilingualHeading"), None)
                        src_nodes = [content[i] for i in range(lo, hi + 1)]
                        src_text = "\n".join(
                            f"ZH: {_extract_node_zh_en(n)[0]}\nEN: {_extract_node_zh_en(n)[1]}" for n in src_nodes
                        )
                        group_id = f"grp_{uuid.uuid4().hex[:10]}"
                        after = grp.get("after") or []
                        after_zh = str(after[0]) if len(after) >= 1 else ""
                        after_en = str(after[1]) if len(after) >= 2 else ""

                        conn.execute(
                            """
                            INSERT INTO figure_groups (
                                id, article_id, source_pair_ids_json, source_nodes_json,
                                after_zh, after_en, card_ids_json, restored, created_at, updated_at
                            ) VALUES (?, ?, ?, ?, ?, ?, '[]', 0, ?, ?)
                            """,
                            (
                                group_id,
                                article_id,
                                json.dumps(sids, ensure_ascii=False),
                                json.dumps(src_nodes, ensure_ascii=False),
                                after_zh,
                                after_en,
                                now,
                                now,
                            ),
                        )

                        card_ids: list[str] = []
                        for c_spec in grp["cards"]:
                            cid = f"card_{uuid.uuid4().hex[:10]}"
                            cnum = next_num
                            next_num += 1
                            ctype = c_spec["type"]
                            ratio = "1024x2320" if ctype == "comic" else "2:3"
                            roles = list(dict.fromkeys([r for r in (c_spec.get("roles") or []) if r in IP_ASSET_WHITELIST]))
                            if not roles and avail_role_ids:
                                fallback_order = ("robot", "elder") if cnum % 2 == 1 else ("elder", "robot")
                                chosen_fb = next((r for r in fallback_order if r in avail_role_ids), "")
                                if chosen_fb:
                                    roles = [chosen_fb]
                            if "sheet" in {r["id"] for r in avail_refs} and "elder" in roles and "robot" in roles and "sheet" not in roles:
                                roles.append("sheet")
                            copy_items = c_spec.get("copy") or []
                            cap_zh = str(copy_items[0][0]) if copy_items and len(copy_items[0]) >= 1 else c_spec.get("name", "")
                            cap_en = str(copy_items[0][1]) if copy_items and len(copy_items[0]) >= 2 else ""
                            conn.execute(
                                """
                                INSERT INTO cards (
                                    id, article_id, group_id, is_cover, card_number, card_type,
                                    name, summary, caption_zh, caption_en, copy_json, ref_ids_json,
                                    ratio, prompt, asset_id, state, source_revision, plan_version,
                                    created_at, updated_at
                                ) VALUES (?, ?, ?, 0, ?, ?, ?, ?, ?, ?, ?, ?, ?, '', NULL, 'pending', ?, 1, ?, ?)
                                """,
                                (
                                    cid,
                                    article_id,
                                    group_id,
                                    cnum,
                                    ctype,
                                    c_spec.get("name") or f"配图 {cnum:02d}",
                                    c_spec.get("goal") or "",
                                    cap_zh,
                                    cap_en,
                                    json.dumps(copy_items, ensure_ascii=False),
                                    json.dumps(roles, ensure_ascii=False),
                                    ratio,
                                    art["revision"] + 1,
                                    now,
                                    now,
                                ),
                            )
                            card_ids.append(cid)
                            planned_cards.append(
                                {
                                    "cardId": cid,
                                    "groupId": group_id,
                                    "isCover": False,
                                    "cardType": ctype,
                                    "goal": c_spec.get("goal") or "",
                                    "roles": roles,
                                    "copy": copy_items,
                                    "sourceText": src_text,
                                    "chapter": chapter,
                                    "after": after,
                                }
                            )

                        conn.execute(
                            "UPDATE figure_groups SET card_ids_json = ? WHERE id = ?",
                            (json.dumps(card_ids, ensure_ascii=False), group_id),
                        )
                        group_ops.append((lo, hi, group_id, src_nodes))

                    for lo, hi, group_id, _ in sorted(group_ops, key=lambda x: x[0], reverse=True):
                        slot_node = {"type": "figureGroupSlot", "attrs": {"id": f"slot_{group_id}", "groupId": group_id}}
                        content = content[:lo] + [slot_node] + content[hi + 1 :]

                    doc["signatureId"] = plan["signatureId"]
                    doc["content"] = content
                    conn.execute(
                        "UPDATE articles SET revision = revision + 1, document_json = ?, updated_at = ? WHERE id = ?",
                        (json.dumps(doc, ensure_ascii=False), now, article_id),
                    )
                    return planned_cards

            if stale_plan:
                progress["warnings"].append("规划期间检测到稿件已更新，已基于最新版本重新规划配图。")
                continue

        return []

    def _generate_single_card_prompt(
        self,
        *,
        client: OpenAIResponsesClient,
        card_task: dict[str, Any],
        article_title: str,
        ip_rules: str,
        avail_refs: list[dict[str, str]],
        job_id: str = "",
        article_id: str = "",
    ) -> dict[str, Any]:
        avail_ref_ids = {r["id"] for r in avail_refs}
        payload = {
            "card": {
                "cardId": card_task["cardId"],
                "type": card_task["cardType"],
                "goal": card_task["goal"],
                "roles": card_task["roles"],
                "copy": card_task["copy"],
            },
            "source": card_task["sourceText"],
            "context": {"articleTitle": article_title, "chapter": card_task.get("chapter"),
                        "after": card_task.get("after", [])},
            "ipRules": ip_rules,
            "refIds": [r for r in avail_refs if r["id"] in set(card_task["roles"]) or r["id"] == "sheet"],
        }
        return self._call_with_validation_retry(
            client=client,
            instructions=compose_instructions("card_prompt.txt", card_type=card_task["cardType"], db=self.db),
            payload=payload,
            schema_name="card_prompt",
            json_schema=CARD_PROMPT_SCHEMA,
            validator=lambda d: validate_card_prompt(d, available_refs=avail_ref_ids),
            job_id=job_id,
            article_id=article_id,
            stage="cards",
            unit_id=card_task["cardId"],
        )

    def _split_card_in_group(self, article_id: str, group_id: str, orig_card_id: str, split_reason: str) -> list[dict[str, Any]]:
        """当单卡提示词生成返回 splitNeeded=true 时，将该卡拆为两张子卡并保持组关联。"""
        with self.db.transaction() as conn:
            grow = conn.execute("SELECT * FROM figure_groups WHERE id = ?", (group_id,)).fetchone()
            crow = conn.execute("SELECT * FROM cards WHERE id = ?", (orig_card_id,)).fetchone()
            if not grow or not crow:
                return []
            card_ids: list[str] = json.loads(grow["card_ids_json"] or "[]")
            if orig_card_id not in card_ids:
                return []

            max_num = conn.execute(
                "SELECT COALESCE(MAX(card_number), 0) FROM cards WHERE article_id = ? AND is_cover = 0",
                (article_id,),
            ).fetchone()[0]
            new_cid = f"card_{uuid.uuid4().hex[:10]}"
            new_num = int(max_num) + 1
            now = utc_now()
            copy_items = json.loads(crow["copy_json"] or "[]")
            mid = max(1, len(copy_items) // 2)
            first_copy = copy_items[:mid]
            second_copy = copy_items[mid:] or copy_items

            # 更新原卡为前半部分，新增第二张子卡承载后半部分
            conn.execute(
                "UPDATE cards SET name = ?, summary = ?, copy_json = ?, state = 'pending', updated_at = ? WHERE id = ?",
                (
                    f"{crow['name']}（上）",
                    f"{crow['summary']}（拆分前半部分）",
                    json.dumps(first_copy, ensure_ascii=False),
                    now,
                    orig_card_id,
                ),
            )
            conn.execute(
                """
                INSERT INTO cards (
                    id, article_id, group_id, is_cover, card_number, card_type,
                    name, summary, caption_zh, caption_en, copy_json, ref_ids_json,
                    ratio, prompt, asset_id, state, source_revision, plan_version,
                    created_at, updated_at
                ) VALUES (?, ?, ?, 0, ?, ?, ?, ?, ?, ?, ?, ?, ?, '', NULL, 'pending', ?, 1, ?, ?)
                """,
                (
                    new_cid,
                    article_id,
                    group_id,
                    new_num,
                    crow["card_type"],
                    f"{crow['name']}（下）",
                    f"{crow['summary']}（因双语容量拆分后半部分：{split_reason[:40]}）",
                    crow["caption_zh"],
                    crow["caption_en"],
                    json.dumps(second_copy, ensure_ascii=False),
                    crow["ref_ids_json"],
                    crow["ratio"],
                    int(crow["source_revision"]),
                    now,
                    now,
                ),
            )
            idx = card_ids.index(orig_card_id)
            card_ids.insert(idx + 1, new_cid)
            conn.execute(
                "UPDATE figure_groups SET card_ids_json = ?, updated_at = ? WHERE id = ?",
                (json.dumps(card_ids, ensure_ascii=False), now, group_id),
            )
            src_nodes = json.loads(grow["source_nodes_json"] or "[]")
            src_text = "\n".join(
                f"ZH: {_extract_node_zh_en(n)[0]}\nEN: {_extract_node_zh_en(n)[1]}" for n in src_nodes
            )
            roles = json.loads(crow["ref_ids_json"] or "[]")
            return [
                {
                    "cardId": orig_card_id,
                    "groupId": group_id,
                    "isCover": False,
                    "cardType": crow["card_type"],
                    "goal": f"{crow['summary']}（前半核心知识点）",
                    "roles": roles,
                    "copy": first_copy,
                    "sourceText": src_text,
                    "after": [grow["after_zh"], grow["after_en"]],
                },
                {
                    "cardId": new_cid,
                    "groupId": group_id,
                    "isCover": False,
                    "cardType": crow["card_type"],
                    "goal": f"{crow['summary']}（后半核心知识点）",
                    "roles": roles,
                    "copy": second_copy,
                    "sourceText": src_text,
                    "after": [grow["after_zh"], grow["after_en"]],
                },
            ]

    def run_job_sync(self, job_id: str) -> None:
        """同步执行任务状态机（供后台线程和 pytest 调用）。"""
        article_id = ""
        current_stage = "init"
        model_name = ""
        job_started = time.perf_counter()
        try:
            conn = self.db.connect()
            try:
                row = conn.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()
                if not row or row["invalidated"]:
                    return
                article_id = row["article_id"]
                progress = json.loads(row["progress_json"] or "{}")
            finally:
                conn.close()

            locked_profile_id = str(progress.get("textProfileId") or "").strip() or None
            client = self.get_client(profile_id=locked_profile_id)
            model_name = client.profile.model
            current_stage = str(progress.get("stage") or "translate")

            self.pipeline_logger.log(
                "job_start",
                job_id=job_id,
                article_id=article_id,
                stage=current_stage,
                profile_id=client.profile.id,
                model=model_name,
                json_mode=client.profile.json_mode,
                status="running",
            )
            progress["stageNotice"] = ""
            self._save_progress(job_id, progress, status_val="running")

            # ---------------- Stage 1: Concurrent Section Refine & Translate ----------------
            pending_chunks = [ch for ch in (progress.get("chunks") or []) if ch["status"] != "done"]
            if pending_chunks:
                current_stage = "translate"
                progress["stage"] = "translate"
                progress["stageNotice"] = ""
                self._save_progress(job_id, progress, status_val="running")
                stage_started = time.perf_counter()
                self.pipeline_logger.log(
                    "stage_start",
                    job_id=job_id,
                    article_id=article_id,
                    stage="translate",
                    profile_id=client.profile.id,
                    model=model_name,
                )

                def process_one_chunk(ch: dict[str, Any]) -> tuple[str, bool, str, list[str]]:
                    if self._is_invalidated(job_id):
                        return ch["chunkId"], False, "任务已失效", []
                    try:
                        refined = self._refine_items_recursive(
                            client=client,
                            chunk_id=ch["chunkId"],
                            items=ch["items"],
                            is_first_chunk=bool(ch.get("isFirstChunk")),
                            outline=progress.get("outline") or [],
                            title_zh=progress.get("baselineTitle") or "",
                            job_id=job_id,
                            article_id=article_id,
                        )
                        refined_blocks, prose_notes, prose_warns = self._run_prose_check_and_single_fix(
                            client=client,
                            orig_items=ch["items"],
                            refined_blocks=refined.get("blocks") or [],
                            job_id=job_id,
                            article_id=article_id,
                            chunk_id=ch["chunkId"],
                        )
                        refined["blocks"] = refined_blocks
                        ok = self._write_back_chunk(
                            job_id=job_id,
                            article_id=article_id,
                            chunk=ch,
                            refined=refined,
                            prose_notes=prose_notes,
                            baseline_zh=progress.get("baselineZh") or {},
                            baseline_title=progress.get("baselineTitle") or "",
                        )
                        if not ok:
                            return ch["chunkId"], False, "任务已失效", []
                        return ch["chunkId"], True, "", list(refined.get("warnings") or []) + prose_warns
                    except (AIError, AIValidationError) as exc:
                        self.pipeline_logger.log(
                            "unit_failed",
                            job_id=job_id,
                            article_id=article_id,
                            stage="translate",
                            unit_id=ch["chunkId"],
                            model=model_name,
                            error_code=getattr(exc, "code", "AI_VALIDATION_ERROR"),
                            error_type=type(exc).__name__,
                            validation_field=getattr(exc, "field", ""),
                        )
                        return ch["chunkId"], False, str(exc), []
                    except Exception as exc:
                        self.pipeline_logger.log(
                            "unit_unexpected_error",
                            job_id=job_id,
                            article_id=article_id,
                            stage="translate",
                            unit_id=ch["chunkId"],
                            model=model_name,
                            error_code="UNEXPECTED_ERROR",
                            error_type=type(exc).__name__,
                        )
                        return ch["chunkId"], False, f"章节处理出现意外异常，请重试（任务号 {job_id}）。", []

                with ThreadPoolExecutor(max_workers=3) as pool:
                    futures = [pool.submit(process_one_chunk, ch) for ch in pending_chunks]
                    for fut in as_completed(futures):
                        cid, ok, err, warns = fut.result()
                        for ch in progress["chunks"]:
                            if ch["chunkId"] == cid:
                                ch["status"] = "done" if ok else "failed"
                                ch["error"] = "" if ok else err
                        progress["warnings"].extend(warns)
                        self._save_progress(job_id, progress, status_val="running")

                if self._is_invalidated(job_id):
                    self.pipeline_logger.log(
                        "job_end",
                        job_id=job_id,
                        article_id=article_id,
                        stage="translate",
                        model=model_name,
                        status="invalidated",
                        duration_ms=int((time.perf_counter() - job_started) * 1000),
                    )
                    return
                if any(ch["status"] != "done" for ch in progress["chunks"]):
                    self.pipeline_logger.log(
                        "stage_end",
                        job_id=job_id,
                        article_id=article_id,
                        stage="translate",
                        model=model_name,
                        status="partial_failed",
                        error_code="SECTION_FAILED",
                        duration_ms=int((time.perf_counter() - stage_started) * 1000),
                    )
                    self._save_progress(
                        job_id,
                        progress,
                        status_val="partial_failed",
                        error_code="SECTION_FAILED",
                        error_message="部分章节整理或补译失败，已完成章节已保留，请仅重试问题章节。",
                    )
                    return

                # 全部章节就绪后，执行全文中文文风复检（捕获跨段重复与句长信号，非阻断）
                conn = self.db.connect()
                try:
                    bundle = load_article_bundle(conn, article_id)
                    doc_nodes = bundle["article"]["document"].get("content") or []
                    all_zh = []
                    for idx, n in enumerate(doc_nodes):
                        if n.get("type") in {"bilingualHeading", "bilingualPair"}:
                            zh_md, _ = _extract_node_zh_en(n)
                            if zh_md:
                                all_zh.append((_node_stable_id(n, idx), zh_md))
                    full_report = check_chinese_nodes(all_zh)
                    progress["fullProseWarnings"] = [w.message for w in full_report.soft_issues[:8]]
                except ProseCheckError as exc:
                    progress["warnings"].append(f"全文文风复检异常：{exc}")
                finally:
                    conn.close()

                self.pipeline_logger.log(
                    "stage_end",
                    job_id=job_id,
                    article_id=article_id,
                    stage="translate",
                    model=model_name,
                    status="ok",
                    duration_ms=int((time.perf_counter() - stage_started) * 1000),
                )

            if self._is_invalidated(job_id):
                return

            # ---------------- Stage 2: Full-Article Planning ----------------
            if not progress.get("planDone"):
                current_stage = "plan"
                progress["stage"] = "plan"
                progress["stageNotice"] = ""
                self._save_progress(job_id, progress, status_val="running")
                stage_started = time.perf_counter()
                self.pipeline_logger.log(
                    "stage_start",
                    job_id=job_id,
                    article_id=article_id,
                    stage="plan",
                    profile_id=client.profile.id,
                    model=model_name,
                )
                try:
                    planned_cards = self._run_full_plan_and_attach_groups(
                        client=client,
                        job_id=job_id,
                        article_id=article_id,
                        progress=progress,
                    )
                except (AIError, AIValidationError) as exc:
                    progress["stageNotice"] = ""
                    self.pipeline_logger.log(
                        "stage_end",
                        job_id=job_id,
                        article_id=article_id,
                        stage="plan",
                        model=model_name,
                        status="partial_failed",
                        error_code="PLAN_FAILED",
                        error_type=type(exc).__name__,
                        validation_field=getattr(exc, "field", ""),
                        duration_ms=int((time.perf_counter() - stage_started) * 1000),
                    )
                    self._save_progress(
                        job_id,
                        progress,
                        status_val="partial_failed",
                        error_code="PLAN_FAILED",
                        error_message=f"全文结构规划失败：{exc}",
                    )
                    return

                progress["stageNotice"] = ""
                progress["planDone"] = True
                progress["cards"] = {
                    ct["cardId"]: {
                        "cardId": ct["cardId"],
                        "groupId": ct["groupId"],
                        "isCover": ct["isCover"],
                        "cardType": ct["cardType"],
                        "goal": ct["goal"],
                        "roles": ct["roles"],
                        "copy": ct["copy"],
                        "sourceText": ct["sourceText"],
                        "chapter": ct.get("chapter"),
                        "after": ct.get("after", []),
                        "status": "pending",
                        "error": "",
                    }
                    for ct in planned_cards
                }
                self._save_progress(job_id, progress, status_val="running")
                self.pipeline_logger.log(
                    "stage_end",
                    job_id=job_id,
                    article_id=article_id,
                    stage="plan",
                    model=model_name,
                    status="ok",
                    duration_ms=int((time.perf_counter() - stage_started) * 1000),
                )

            if self._is_invalidated(job_id):
                return

            # ---------------- Stage 3: Parallel Per-Card Prompt Generation ----------------
            current_stage = "cards"
            progress["stage"] = "cards"
            progress["stageNotice"] = ""
            self._save_progress(job_id, progress, status_val="running")
            stage_started = time.perf_counter()
            self.pipeline_logger.log(
                "stage_start",
                job_id=job_id,
                article_id=article_id,
                stage="cards",
                profile_id=client.profile.id,
                model=model_name,
            )
            ip_rules = load_ip_rules_summary()
            avail_refs = available_ip_refs()

            conn = self.db.connect()
            try:
                arow = conn.execute("SELECT title FROM articles WHERE id = ?", (article_id,)).fetchone()
                article_title = arow["title"] if arow else ""
            finally:
                conn.close()

            # 循环处理待生成卡片（含受限次数的 splitNeeded 拆卡重生成）
            while True:
                pending_cards = [c for c in (progress.get("cards") or {}).values() if c.get("status") != "done"]
                if not pending_cards or self._is_invalidated(job_id):
                    break

                newly_split_any = False

                def gen_card(ct: dict[str, Any]) -> tuple[str, dict[str, Any] | None, str]:
                    if self._is_invalidated(job_id):
                        return ct["cardId"], None, "任务已失效"
                    try:
                        res = self._generate_single_card_prompt(
                            client=client,
                            card_task=ct,
                            article_title=article_title,
                            ip_rules=ip_rules,
                            avail_refs=avail_refs,
                            job_id=job_id,
                            article_id=article_id,
                        )
                        return ct["cardId"], res, ""
                    except (AIError, AIValidationError) as exc:
                        self.pipeline_logger.log(
                            "unit_failed",
                            job_id=job_id,
                            article_id=article_id,
                            stage="cards",
                            unit_id=ct["cardId"],
                            model=model_name,
                            error_code=getattr(exc, "code", "AI_VALIDATION_ERROR"),
                            error_type=type(exc).__name__,
                            validation_field=getattr(exc, "field", ""),
                        )
                        return ct["cardId"], None, str(exc)
                    except Exception as exc:
                        self.pipeline_logger.log(
                            "unit_unexpected_error",
                            job_id=job_id,
                            article_id=article_id,
                            stage="cards",
                            unit_id=ct["cardId"],
                            model=model_name,
                            error_code="UNEXPECTED_ERROR",
                            error_type=type(exc).__name__,
                        )
                        return ct["cardId"], None, f"卡片提示词生成出现意外异常，请重试（任务号 {job_id}）。"

                with ThreadPoolExecutor(max_workers=3) as pool:
                    futs = [pool.submit(gen_card, ct) for ct in pending_cards]
                    for fut in as_completed(futs):
                        cid, res, err = fut.result()
                        if self._is_invalidated(job_id):
                            return
                        cmeta = progress["cards"].get(cid)
                        if not cmeta:
                            continue
                        if res is None:
                            cmeta["status"] = "failed"
                            cmeta["error"] = err
                            with self.db.transaction() as conn:
                                conn.execute(
                                    "UPDATE cards SET state = 'failed', updated_at = ? WHERE id = ?",
                                    (utc_now(), cid),
                                )
                            self._save_progress(job_id, progress, status_val="running")
                            continue

                        # 检查是否因双语容量超限请求拆图
                        gid = cmeta.get("groupId")
                        if res.get("splitNeeded") and gid and not cmeta.get("isCover"):
                            splits_map = progress.setdefault("groupSplits", {})
                            used_splits = int(splits_map.get(gid, 0))
                            if used_splits < MAX_SPLIT_RETRIES:
                                splits_map[gid] = used_splits + 1
                                split_tasks = self._split_card_in_group(
                                    article_id, gid, cid, str(res.get("splitReason") or "双语文案超量")
                                )
                                for st in split_tasks:
                                    progress["cards"][st["cardId"]] = {
                                        **st,
                                        "chapter": cmeta.get("chapter"),
                                        "status": "pending",
                                        "error": "",
                                    }
                                newly_split_any = True
                                self._save_progress(job_id, progress, status_val="running")
                                continue
                            else:
                                progress["warnings"].append(
                                    f"图组 {gid} 拆图次数已达上限（{MAX_SPLIT_RETRIES} 次），已保留当前提示词供人工精简。"
                                )

                        # 对生成出的中文图注与图中中文文案执行 check_prose 检查（不阻塞落库，违规写入 warnings 提示作者）
                        card_zh_items: list[tuple[str, str]] = []
                        if res.get("captionZh"):
                            card_zh_items.append((f"{cid}:caption", str(res["captionZh"])))
                        for idx_cp, pair in enumerate(res.get("copy") or []):
                            if isinstance(pair, list) and pair and isinstance(pair[0], str) and pair[0].strip():
                                card_zh_items.append((f"{cid}:copy_{idx_cp}", pair[0].strip()))
                        if card_zh_items:
                            try:
                                card_prose = check_chinese_nodes(card_zh_items)
                                for hi in card_prose.hard_issues:
                                    progress["warnings"].append(f"卡片 {cid[-4:]} 中文图注/对白文风提醒：{hi.message}")
                            except ProseCheckError as exc:
                                progress["warnings"].append(f"卡片 {cid[-4:]} 文风检查异常：{exc}")

                        # 写回卡片完整提示词（仅更新 cards 表，不无故递增 articles.revision 以免与作者正在编辑的正文产生假冲突）
                        with self.db.transaction() as conn:
                            if conn.execute("SELECT invalidated FROM jobs WHERE id = ?", (job_id,)).fetchone()["invalidated"]:
                                return
                            final_ref_ids = [r for r in (res.get("refIds") or []) if r in IP_ASSET_WHITELIST]
                            if not final_ref_ids and cmeta.get("roles"):
                                final_ref_ids = [r for r in cmeta["roles"] if r in IP_ASSET_WHITELIST]
                            final_ratio = "2.35:1" if cmeta.get("isCover") else (res.get("ratio") or "2:3")
                            conn.execute(
                                """
                                UPDATE cards
                                SET summary = ?, caption_zh = ?, caption_en = ?, ratio = ?,
                                    ref_ids_json = ?, copy_json = ?, prompt = ?,
                                    state = CASE WHEN state = 'failed' THEN 'pending' ELSE state END,
                                    updated_at = ?
                                WHERE id = ?
                                """,
                                (
                                    res.get("summary") or cmeta.get("goal", ""),
                                    res.get("captionZh") or "",
                                    res.get("captionEn") or "",
                                    final_ratio,
                                    json.dumps(final_ref_ids, ensure_ascii=False),
                                    json.dumps(res.get("copy") or [], ensure_ascii=False),
                                    res.get("prompt") or "",
                                    utc_now(),
                                    cid,
                                ),
                            )
                            conn.execute(
                                "UPDATE articles SET updated_at = ? WHERE id = ?",
                                (utc_now(), article_id),
                            )
                        cmeta["status"] = "done"
                        cmeta["error"] = ""
                        progress["warnings"].extend(res.get("warnings") or [])
                        self._save_progress(job_id, progress, status_val="running")

                if not newly_split_any:
                    break

            if self._is_invalidated(job_id):
                return

            any_card_failed = any(c.get("status") != "done" for c in (progress.get("cards") or {}).values())
            if any_card_failed:
                self.pipeline_logger.log(
                    "stage_end",
                    job_id=job_id,
                    article_id=article_id,
                    stage="cards",
                    model=model_name,
                    status="partial_failed",
                    error_code="CARD_PROMPT_FAILED",
                    duration_ms=int((time.perf_counter() - stage_started) * 1000),
                )
                self._save_progress(
                    job_id,
                    progress,
                    status_val="partial_failed",
                    error_code="CARD_PROMPT_FAILED",
                    error_message="部分卡片提示词生成失败，可单独重试失败卡片。",
                )
            else:
                self.pipeline_logger.log(
                    "stage_end",
                    job_id=job_id,
                    article_id=article_id,
                    stage="cards",
                    model=model_name,
                    status="ok",
                    duration_ms=int((time.perf_counter() - stage_started) * 1000),
                )
                progress["stage"] = "done"
                progress["stageNotice"] = ""
                self._save_progress(job_id, progress, status_val="completed")
                self.pipeline_logger.log(
                    "job_end",
                    job_id=job_id,
                    article_id=article_id,
                    stage="done",
                    model=model_name,
                    status="completed",
                    duration_ms=int((time.perf_counter() - job_started) * 1000),
                )
        except Exception as exc:
            self._mark_unexpected_failure(
                job_id,
                article_id=article_id,
                stage=current_stage,
                model=model_name,
                exc=exc,
            )

    # ------------------------------------------------------------------
    # Real Single-Card Revision (POST /api/cards/{id}/suggest)
    # ------------------------------------------------------------------

    def suggest_card_revision(self, card_id: str, feedback: str) -> dict[str, Any]:
        conn = self.db.connect()
        try:
            crow = conn.execute("SELECT * FROM cards WHERE id = ?", (card_id,)).fetchone()
            if not crow:
                raise HTTPException(status_code=404, detail={"code": "CARD_NOT_FOUND", "message": "配图卡片不存在"})
            arow = conn.execute("SELECT title, title_en FROM articles WHERE id = ?", (crow["article_id"],)).fetchone()
            grow = (
                conn.execute("SELECT * FROM figure_groups WHERE id = ?", (crow["group_id"],)).fetchone()
                if crow["group_id"]
                else None
            )
        finally:
            conn.close()

        client = self.get_client()
        if not client.is_configured:
            # 未配置 AI 时退回明确的本地提示，不阻断离线测试
            fb = feedback.strip()
            is_comic = "漫画" in fb or "四格" in fb
            return {
                "targetId": card_id,
                "changeSummary": f"服务端尚未配置 AI，已按局部意见生成本地占位预览：{fb[:48]}",
                "replacement": {
                    "cardType": "comic" if is_comic else crow["card_type"],
                    "summary": f"{crow['summary']} · {fb[:28]}",
                    "captionZh": crow["caption_zh"],
                    "captionEn": crow["caption_en"],
                    "ratio": "1024x2320" if is_comic else crow["ratio"],
                    "refIds": ["elder", "robot"] if is_comic else json.loads(crow["ref_ids_json"] or "[]"),
                    "copyItems": json.loads(crow["copy_json"] or "[]"),
                    "prompt": f"{crow['prompt'].strip()}\n\n局部调整要求：{fb}",
                    "splitNeeded": False,
                },
                "warnings": ["服务端尚未配置 AI_API_KEY / AI_MODEL，当前为本地占位预览。"],
            }

        src_text = ""
        if grow:
            src_nodes = json.loads(grow["source_nodes_json"] or "[]")
            src_text = "\n".join(
                f"ZH: {_extract_node_zh_en(n)[0]}\nEN: {_extract_node_zh_en(n)[1]}" for n in src_nodes
            )
        avail_refs = available_ip_refs()
        avail_ref_ids = {r["id"] for r in avail_refs}

        fb_text = feedback.strip()
        effective_card_type = str(crow["card_type"] or "info")
        if not crow["is_cover"]:
            fb_lower = fb_text.lower()
            if any(k in fb_lower for k in ("四格", "漫画", "comic")):
                effective_card_type = "comic"
            elif any(k in fb_lower for k in ("对比", "对照", "compare")):
                effective_card_type = "compare"
            elif any(k in fb_lower for k in ("流程", "步骤", "flow")):
                effective_card_type = "flow"
            elif any(k in fb_lower for k in ("清单", "自查", "checklist")):
                effective_card_type = "checklist"
            elif any(k in fb_lower for k in ("场景插画", "场景图", "scene")):
                effective_card_type = "scene"
            elif any(k in fb_lower for k in ("信息图", "信息卡", "info")):
                effective_card_type = "info"

        payload = {
            "targetId": card_id,
            "target": {
                "cardType": crow["card_type"],
                "name": crow["name"],
                "summary": crow["summary"],
                "captionZh": crow["caption_zh"],
                "captionEn": crow["caption_en"],
                "ratio": crow["ratio"],
                "refIds": json.loads(crow["ref_ids_json"] or "[]"),
                "copy": json.loads(crow["copy_json"] or "[]"),
                "prompt": crow["prompt"],
            },
            "selectedSource": src_text,
            "context": {
                "articleTitle": arow["title"] if arow else "",
                "articleTitleEn": arow["title_en"] if arow else "",
                "after": [grow["after_zh"], grow["after_en"]] if grow else [],
            },
            "feedback": fb_text,
            "ipRules": load_ip_rules_summary(),
            "refIds": avail_refs,
        }

        try:
            res = self._call_with_validation_retry(
                client=client,
                instructions=compose_instructions("card_revise.txt", card_type=effective_card_type, db=self.db),
                payload=payload,
                schema_name="card_revise",
                json_schema=CARD_REVISE_SCHEMA,
                validator=lambda d: validate_card_revise(
                    d, expected_target_id=card_id, available_refs=avail_ref_ids
                ),
            )
        except (AIError, AIValidationError) as exc:
            raise HTTPException(
                status_code=status.HTTP_502_BAD_GATEWAY,
                detail={"code": "AI_SUGGEST_FAILED", "message": f"单卡改图建议生成失败：{exc}"},
            ) from None

        rep = res.get("replacement")
        return {
            "targetId": card_id,
            "changeSummary": res.get("changeSummary", ""),
            "replacement": (
                {
                    "cardType": rep["cardType"],
                    "summary": rep["summary"],
                    "captionZh": rep["captionZh"],
                    "captionEn": rep["captionEn"],
                    "ratio": rep["ratio"],
                    "refIds": rep["refIds"],
                    "copyItems": rep["copy"],
                    "prompt": rep["prompt"],
                    "splitNeeded": bool(rep["splitNeeded"]),
                }
                if rep is not None
                else None
            ),
            "warnings": res.get("warnings") or [],
        }
