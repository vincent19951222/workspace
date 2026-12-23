"""无人值守 4 阶段 AI 图文排版流水线（支持乱序章节保序写回、用户改稿保护、中文文风一次修正与单单元重试）。"""

from __future__ import annotations

import copy
import inspect
import json
import queue
import re
import sqlite3
import time
import uuid
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from typing import Any, Callable

from fastapi import HTTPException, status

from ..ai.client import AIError, AITruncatedError, OpenAIResponsesClient
from ..ai.pacing import inspect_live_pacing, inspect_pacing
from ..ai_config_service import resolve_active_text_profile
from ..ai.prompts_loader import (
    available_ip_refs,
    compose_instructions,
    load_ip_rules_summary,
    load_split_prompt_instructions,
)
from ..ai.split_service import (
    call_and_validate_card_prompt_split,
    commit_single_card_split_prompt_in_tx,
    inspect_card_split_prepare_plan,
    translate_blocks_core,
)
from ..ai.split_spec import (
    SplitValidationError,
    compute_list_source_hash,
    compute_table_source_hash,
    ensure_document_block_ids,
    inspect_list_shape,
    is_valid_list_en_items,
)
from ..ai.validators import (
    AIValidationError,
    CARD_PROMPT_SCHEMA,
    CARD_REVISE_SCHEMA,
    FULL_PLAN_SCHEMA,
    PLAN_REVIEW_SCHEMA,
    PROSE_FIX_SCHEMA,
    SECTION_REFINE_SCHEMA,
    compute_plan_budget,
    max_splits_for_cjk,
    validate_card_prompt,
    validate_card_revise,
    validate_full_plan,
    validate_plan_review,
    validate_section_refine,
)
from .pipeline_logger import PipelineLogger
from ..article_service import load_article_bundle, save_recovery_snapshot
from ..config import IP_ASSET_WHITELIST, Settings
from ..db import Database, utc_now
from ..importers.parser import make_bilingual_heading, parse_inline_to_tiptap, recover_single_paragraph_breaks
from ..prompt_service import detect_prompt_override_conflicts
from ..prose.checker import ProseCheckError, check_chinese_nodes, diff_prose_nodes
from ..renderer import hs
from ..serializer.document import inline_nodes_to_markdown, inline_nodes_to_plain

CHUNK_TARGET_CJK = 1200
MAX_SPLIT_RETRIES = 2
_CJK_RE = re.compile(r"[\u4e00-\u9fff]")
SPLIT_PLAN_CAPACITY_ADDENDUM = (
    "\n\n【先中后英分区版式补充要求】\n"
    "同一逻辑卡分别成两张单语图。按较长一侧在 350px 的可读性判断容量，不累计两种文字。仅单语仍放不下时考虑拆卡。"
)


def _is_valid_table_en_complete(headers: list[str], rows: list[list[str]], headers_en: Any, rows_en: Any) -> bool:
    if not isinstance(headers_en, list) or len(headers_en) != len(headers):
        return False
    if not isinstance(rows_en, list) or len(rows_en) != len(rows):
        return False
    for zh_h, en_h in zip(headers, headers_en):
        if not isinstance(en_h, str):
            return False
        if zh_h.strip() and not en_h.strip():
            return False
    for zh_r, en_r in zip(rows, rows_en):
        if not isinstance(en_r, list) or len(en_r) != len(zh_r):
            return False
        for zh_c, en_c in zip(zh_r, en_r):
            if not isinstance(en_c, str):
                return False
            if zh_c.strip() and not en_c.strip():
                return False
    return True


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


def _extract_surrounding_paragraphs(
    content: list[dict[str, Any]],
    lo: int,
    hi: int,
    *,
    replaced_ids: set[str] | None = None,
) -> tuple[dict[str, str] | None, dict[str, str] | None]:
    """提取目标范围前后最近的一组保留双语正文（供 inline 卡片只读上下文参考）。"""
    excluded = replaced_ids or set()
    prev_para: dict[str, str] | None = None
    for idx in range(lo - 1, -1, -1):
        node = content[idx]
        if node.get("type") != "bilingualPair":
            continue
        nid = _node_stable_id(node, idx)
        if nid in excluded:
            continue
        zh, en = _extract_node_zh_en(node)
        if zh or en:
            prev_para = {"zh": zh[:240], "en": en[:320]}
            break

    next_para: dict[str, str] | None = None
    for idx in range(hi + 1, len(content)):
        node = content[idx]
        if node.get("type") != "bilingualPair":
            continue
        nid = _node_stable_id(node, idx)
        if nid in excluded:
            continue
        zh, en = _extract_node_zh_en(node)
        if zh or en:
            next_para = {"zh": zh[:240], "en": en[:320]}
            break
    return prev_para, next_para


def _group_canonical_signature(grp: dict[str, Any]) -> tuple[Any, ...]:
    """生成图组的规范内容签名，用于校验复审未越界改动范围外的原有图组。"""
    sids = tuple(str(s) for s in (grp.get("sourceIds") or []))
    after_raw = grp.get("after") or []
    after = (
        str(after_raw[0]).strip() if len(after_raw) >= 1 else "",
        str(after_raw[1]).strip() if len(after_raw) >= 2 else "",
    )
    cards_sig = tuple(
        (
            str(c.get("type") or ""),
            str(c.get("mode") or "inline"),
            str(c.get("name") or "").strip(),
            str(c.get("goal") or "").strip(),
            tuple(str(r) for r in (c.get("roles") or [])),
            tuple(
                (str(p[0]).strip(), str(p[1]).strip())
                for p in (c.get("copy") or [])
                if isinstance(p, list) and len(p) >= 2
            ),
        )
        for c in (grp.get("cards") or [])
        if isinstance(c, dict)
    )
    return (sids, after, cards_sig)


def _compute_editable_group_indices(
    groups: list[dict[str, Any]],
    structure: list[dict[str, Any]],
    trigger_issues: list[dict[str, Any]],
) -> set[int]:
    """计算允许复审修改的原有图组索引集合（异常所在图组及其直接相邻图组）。"""
    editable: set[int] = set()
    n_groups = len(groups)
    pos_map = {str(b.get("id")): idx for idx, b in enumerate(structure) if isinstance(b, dict)}
    group_spans: list[tuple[int, int, int]] = []
    for g_idx, grp in enumerate(groups):
        positions = [pos_map[str(s)] for s in (grp.get("sourceIds") or []) if str(s) in pos_map]
        if positions:
            group_spans.append((g_idx, min(positions), max(positions)))

    for issue in trigger_issues:
        code = issue.get("code")
        for g_idx in issue.get("groupIndices") or []:
            if 0 <= g_idx < n_groups:
                editable.add(g_idx)
                if g_idx - 1 >= 0:
                    editable.add(g_idx - 1)
                if g_idx + 1 < n_groups:
                    editable.add(g_idx + 1)
        if code == "TEXT_RUN":
            span_positions = [pos_map[str(s)] for s in (issue.get("spanIds") or []) if str(s) in pos_map]
            if span_positions:
                lo, hi = min(span_positions), max(span_positions)
                prev_g = [g_idx for g_idx, _glo, ghi in group_spans if ghi < lo]
                next_g = [g_idx for g_idx, glo, _ghi in group_spans if glo > hi]
                if prev_g:
                    editable.add(max(prev_g))
                if next_g:
                    editable.add(min(next_g))
    return editable


def _verify_review_scope(
    orig_groups: list[dict[str, Any]],
    new_groups: list[dict[str, Any]],
    editable_indices: set[int],
    trigger_issues: list[dict[str, Any]],
) -> bool:
    """校验复审修订未越界改动范围外的原有图组。"""
    new_by_sids: dict[tuple[str, ...], dict[str, Any]] = {}
    for ng in new_groups:
        sids = tuple(str(s) for s in (ng.get("sourceIds") or []))
        new_by_sids[sids] = ng

    out_of_scope_sids: set[tuple[str, ...]] = set()
    for g_idx, og in enumerate(orig_groups):
        if g_idx in editable_indices:
            continue
        sids = tuple(str(s) for s in (og.get("sourceIds") or []))
        out_of_scope_sids.add(sids)
        matched = new_by_sids.get(sids)
        if matched is None:
            return False
        if _group_canonical_signature(matched) != _group_canonical_signature(og):
            return False

    trigger_codes = {str(i.get("code") or "") for i in trigger_issues}
    if "LOW_RATIO" not in trigger_codes:
        allowed_sids: set[str] = set()
        for g_idx in editable_indices:
            if 0 <= g_idx < len(orig_groups):
                allowed_sids.update(str(s) for s in (orig_groups[g_idx].get("sourceIds") or []))
        for issue in trigger_issues:
            allowed_sids.update(str(s) for s in (issue.get("spanIds") or []))
        for ng in new_groups:
            sids_tuple = tuple(str(s) for s in (ng.get("sourceIds") or []))
            if sids_tuple in out_of_scope_sids:
                continue
            if not set(sids_tuple).issubset(allowed_sids):
                return False
    return True


def _is_review_improvement(orig_pacing: dict[str, Any], new_pacing: dict[str, Any]) -> bool:
    """仅当异常数量严格减少、不引入新异常类型且不把已达标卡数降到下限以下时采纳复审。"""
    old_triggers = list(orig_pacing.get("triggerIssues") or [])
    new_triggers = list(new_pacing.get("triggerIssues") or [])
    if len(new_triggers) >= len(old_triggers):
        return False
    old_codes = {str(i.get("code") or "") for i in old_triggers}
    new_codes = {str(i.get("code") or "") for i in new_triggers}
    if not new_codes.issubset(old_codes):
        return False
    old_min = int(orig_pacing.get("minBodyCards") or 0)
    if int(orig_pacing.get("totalBodyCards") or 0) >= old_min:
        if int(new_pacing.get("totalBodyCards") or 0) < old_min:
            return False
    return True


def _format_public_pacing_issues(
    issues: list[dict[str, Any]],
    sid_to_group_id: dict[str, str] | None = None,
) -> list[dict[str, Any]]:
    lookup = sid_to_group_id or {}
    out: list[dict[str, Any]] = []
    for it in issues:
        anchor = str(it.get("anchorId") or "")
        gid = it.get("groupId") or (lookup.get(anchor) if anchor else None)
        out.append(
            {
                "code": str(it.get("code") or ""),
                "anchorId": anchor,
                "groupId": gid,
                "position": str(it.get("position") or "middle"),
                "message": str(it.get("message") or ""),
            }
        )
    return out


def _parse_iso_utc(ts: str | None) -> datetime | None:
    if not ts:
        return None
    try:
        dt = datetime.fromisoformat(str(ts).replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt
    except ValueError:
        return None


STEP_IDS: tuple[str, ...] = ("import", "translate", "plan", "check", "review", "layout", "cards", "finish")


def _init_steps(initial_cjk: int, initial_pair_count: int) -> list[dict[str, Any]]:
    return [
        {
            "id": "import",
            "state": "done",
            "startedAt": None,
            "finishedAt": None,
            "durationMs": None,
            "resultText": f"已载入 {initial_cjk:,} 个汉字、{initial_pair_count} 个正文段落",
        },
        {"id": "translate", "state": "pending", "startedAt": None, "finishedAt": None, "durationMs": None, "resultText": ""},
        {"id": "plan", "state": "pending", "startedAt": None, "finishedAt": None, "durationMs": None, "resultText": ""},
        {"id": "check", "state": "pending", "startedAt": None, "finishedAt": None, "durationMs": None, "resultText": ""},
        {"id": "review", "state": "pending", "startedAt": None, "finishedAt": None, "durationMs": None, "resultText": ""},
        {"id": "layout", "state": "pending", "startedAt": None, "finishedAt": None, "durationMs": None, "resultText": ""},
        {"id": "cards", "state": "pending", "startedAt": None, "finishedAt": None, "durationMs": None, "resultText": ""},
        {"id": "finish", "state": "pending", "startedAt": None, "finishedAt": None, "durationMs": None, "resultText": ""},
    ]


def _set_step(
    progress: dict[str, Any],
    step_id: str,
    *,
    state: str | None = None,
    result_text: str | None = None,
    duration_ms: int | None = None,
    mark_start: bool = False,
    mark_finish: bool = False,
) -> None:
    steps = progress.get("steps")
    if not isinstance(steps, list):
        return
    step = next((s for s in steps if isinstance(s, dict) and s.get("id") == step_id), None)
    if not step:
        return
    now_iso = utc_now()
    if mark_start:
        step["startedAt"] = now_iso
        step["finishedAt"] = None
        step["durationMs"] = None
    if state is not None:
        step["state"] = state
    if result_text is not None:
        step["resultText"] = result_text
    if mark_finish:
        step["finishedAt"] = now_iso
        if duration_ms is not None:
            step["durationMs"] = max(0, int(duration_ms))
        elif step.get("startedAt"):
            st_dt = _parse_iso_utc(step.get("startedAt"))
            fin_dt = _parse_iso_utc(now_iso)
            if st_dt and fin_dt:
                step["durationMs"] = max(0, int((fin_dt - st_dt).total_seconds() * 1000))
    elif duration_ms is not None:
        step["durationMs"] = max(0, int(duration_ms))


def _compute_job_timing(row: sqlite3.Row, progress: dict[str, Any]) -> tuple[int, int]:
    """基于任务创建时间与当前运行步骤计算服务端 elapsedMs 与 stepElapsedMs。"""
    created_dt = _parse_iso_utc(row["created_at"])
    status_val = str(row["status"] or "")
    end_dt = _parse_iso_utc(row["updated_at"]) if status_val in {"completed", "partial_failed", "cancelled"} else datetime.now(timezone.utc)
    if created_dt and end_dt:
        elapsed_ms = max(0, int((end_dt - created_dt).total_seconds() * 1000))
    else:
        elapsed_ms = 0

    step_elapsed_ms = 0
    steps = progress.get("steps")
    if isinstance(steps, list) and status_val in {"queued", "running"}:
        now_dt = datetime.now(timezone.utc)
        running_step = next((s for s in steps if isinstance(s, dict) and s.get("state") == "running"), None)
        if running_step and running_step.get("startedAt"):
            st_dt = _parse_iso_utc(running_step.get("startedAt"))
            if st_dt:
                step_elapsed_ms = max(0, int((now_dt - st_dt).total_seconds() * 1000))
    return elapsed_ms, step_elapsed_ms


def _count_doc_initial_stats(doc: dict[str, Any]) -> tuple[int, int]:
    """统计初始文档的正文汉字数与双语正文段数（用于解析原稿步骤成果展示）。"""
    total_cjk = 0
    pair_count = 0
    for node in doc.get("content") or []:
        if node.get("type") == "bilingualPair":
            pair_count += 1
            zh_md, _ = _extract_node_zh_en(node)
            total_cjk += _count_cjk(zh_md)
    return total_cjk, pair_count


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
        self._review_skip_after_seconds: float = 55.0
        self._review_deadline_seconds: float = 58.0
        self._review_max_timeout_seconds: float = 10.0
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

    def _save_progress_in_tx(
        self,
        conn: sqlite3.Connection,
        job_id: str,
        progress: dict[str, Any],
        *,
        status_val: str | None = None,
        error_code: str = "",
        error_message: str = "",
    ) -> bool:
        """在已有数据库事务连接内持久化任务进度，禁止嵌套开启新写事务。"""
        row = conn.execute("SELECT invalidated, status FROM jobs WHERE id = ?", (job_id,)).fetchone()
        if not row or row["invalidated"]:
            return False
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
        return True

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
            self._save_progress_in_tx(
                conn,
                job_id,
                progress,
                status_val=status_val,
                error_code=error_code,
                error_message=error_message,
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
            # 分批、译文写回与全文规划必须引用同一组段落 ID。
            if recover_single_paragraph_breaks(art["document"], art["title"]):
                save_recovery_snapshot(conn, self.settings, article_id, reason="恢复原文换行前")
                art["revision"] += 1
                conn.execute(
                    "UPDATE articles SET document_json = ?, revision = ?, updated_at = ? WHERE id = ?",
                    (json.dumps(art["document"], ensure_ascii=False), art["revision"], utc_now(), article_id),
                )
            chunks, baseline_zh, outline = _build_chunks(art["document"])

            # 使旧的进行中或部分失败任务失效
            now = utc_now()
            conn.execute(
                "UPDATE jobs SET invalidated = 1, status = 'cancelled', updated_at = ? WHERE article_id = ? AND status IN ('queued','running','partial_failed')",
                (now, article_id),
            )

            override_conflicts = detect_prompt_override_conflicts(self.db)
            initial_warnings = [
                f"检测到管理员自定义提示词冲突（{c['promptKey']}）：{c['reason']}。已保留你的自定义模板未覆盖，请按需在提示词管理中核对。"
                for c in override_conflicts
            ]
            initial_cjk, initial_pair_count = _count_doc_initial_stats(art["document"])

            job_id = f"job_{uuid.uuid4().hex[:10]}"
            art_reading_layout = str(art.get("reading_layout") or "paired")
            progress = {
                "stage": "translate",
                "stageNotice": "",
                "readingLayout": art_reading_layout,
                "blocksTranslated": art_reading_layout != "zh_then_en",
                "textProfileId": client.profile.id,
                "textModel": client.profile.model,
                "outline": outline,
                "baselineTitle": art["title"],
                "baselineZh": baseline_zh,
                "initialCjk": initial_cjk,
                "initialPairCount": initial_pair_count,
                "steps": _init_steps(initial_cjk, initial_pair_count),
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
                "layoutRevision": None,
                "cards": {},
                "groupSplits": {},
                "review": {"attempted": False, "result": "not_needed"},
                "pacingIssues": [],
                "planRatioReason": "",
                "diagnostics": {},
                "fullProseWarnings": [],
                "warnings": initial_warnings,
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
            active_card_entries = [c for c in cards_map.values() if c.get("status") != "removed"]
            prompts_done = sum(1 for c in active_card_entries if c.get("status") == "done")
            prompts_total = len(active_card_entries)

            art_row = conn.execute("SELECT reading_layout FROM articles WHERE id = ?", (row["article_id"],)).fetchone()
            art_layout = (
                str(art_row["reading_layout"])
                if art_row and "reading_layout" in set(art_row.keys()) and art_row["reading_layout"]
                else "paired"
            )
            art_cards = conn.execute(
                """
                SELECT c.id, c.is_cover, c.state, c.asset_id, c.shared_plan_version FROM cards c
                LEFT JOIN figure_groups g ON c.group_id = g.id
                WHERE c.article_id = ? AND (c.is_cover = 1 OR g.id IS NULL OR g.restored = 0)
                """,
                (row["article_id"],),
            ).fetchall()
            body_cards = [c for c in art_cards if not c["is_cover"]]
            cover_ready = sum(1 for c in art_cards if c["is_cover"] and c["state"] == "adopted" and c["asset_id"])
            if art_layout == "zh_then_en":
                vrows = conn.execute(
                    "SELECT card_id, image_language, state, asset_id, shared_plan_version FROM card_variants WHERE article_id = ?",
                    (row["article_id"],),
                ).fetchall()
                v_map = {(str(v["card_id"]), str(v["image_language"])): v for v in vrows}
                body_adopted = 0
                for bc in body_cards:
                    cid_b = str(bc["id"])
                    spv_b = int(bc["shared_plan_version"] or 1)
                    for lang in ("zh", "en"):
                        vr = v_map.get((cid_b, lang))
                        if vr and vr["state"] == "adopted" and vr["asset_id"] and int(vr["shared_plan_version"] or 1) >= spv_b:
                            body_adopted += 1
                body_total = len(body_cards) * 2
            else:
                body_adopted = sum(1 for c in body_cards if c["state"] == "adopted" and c["asset_id"])
                body_total = len(body_cards)

            elapsed_ms, step_elapsed_ms = _compute_job_timing(row, progress)
            raw_steps = progress.get("steps")
            steps_out = [
                {
                    "id": str(s.get("id") or ""),
                    "state": str(s.get("state") or "pending"),
                    "durationMs": s.get("durationMs"),
                    "resultText": str(s.get("resultText") or ""),
                    "startedAt": s.get("startedAt"),
                    "finishedAt": s.get("finishedAt"),
                }
                for s in (raw_steps or [])
                if isinstance(s, dict)
            ]

            return {
                "id": row["id"],
                "articleId": row["article_id"],
                "baseRevision": int(row["base_revision"]),
                "jobType": row["job_type"],
                "status": row["status"],
                "invalidated": bool(row["invalidated"]),
                "stage": progress.get("stage", "translate"),
                "stageNotice": progress.get("stageNotice", ""),
                "planDone": bool(progress.get("planDone")),
                "layoutRevision": progress.get("layoutRevision"),
                "textProfileId": progress.get("textProfileId", ""),
                "textModel": progress.get("textModel", ""),
                "sectionsDone": sections_done,
                "sectionsTotal": len(chunks),
                "promptsDone": prompts_done,
                "promptsTotal": prompts_total,
                "bodyAdopted": body_adopted,
                "bodyTotal": body_total,
                "coverReady": cover_ready,
                "steps": steps_out,
                "elapsedMs": elapsed_ms,
                "stepElapsedMs": step_elapsed_ms,
                "chunks": [
                    {
                        "chunkId": c["chunkId"],
                        "label": c["label"],
                        "status": c["status"],
                        "error": c.get("error", ""),
                    }
                    for c in chunks
                ],
                "cards": {
                    cid: {
                        "cardId": str(c.get("cardId") or cid),
                        "groupId": c.get("groupId"),
                        "isCover": bool(c.get("isCover")),
                        "cardType": c.get("cardType"),
                        "visualMode": c.get("visualMode"),
                        "name": str(c.get("name") or ""),
                        "status": str(c.get("status") or "pending"),
                        "error": str(c.get("error") or ""),
                        "startedAt": c.get("startedAt"),
                    }
                    for cid, c in cards_map.items()
                    if isinstance(c, dict)
                },
                "review": progress.get("review") or {"attempted": False, "result": "not_needed"},
                "pacingIssues": progress.get("pacingIssues") or [],
                "diagnostics": progress.get("diagnostics") or {},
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
                    if cmeta and cmeta.get("status") not in ("done", "removed"):
                        cmeta["status"] = "pending"
                        cmeta["error"] = ""
                        cmeta["startedAt"] = None
                        cmeta["attemptSeq"] = int(cmeta.get("attemptSeq") or 0) + 1
                        crow_r = conn.execute(
                            "SELECT plan_version, shared_plan_version FROM cards WHERE id = ?",
                            (target_id,),
                        ).fetchone()
                        if crow_r:
                            cmeta["expectedPlanVersion"] = int(crow_r["plan_version"])
                            cmeta["expectedSharedPlanVersion"] = int(crow_r["shared_plan_version"] or 1)
                        vrows_r = conn.execute(
                            "SELECT image_language, plan_version FROM card_variants WHERE card_id = ?",
                            (target_id,),
                        ).fetchall()
                        vpv_map: dict[str, int | None] = {"zh": None, "en": None}
                        for vr in vrows_r:
                            if vr["image_language"] in vpv_map:
                                vpv_map[str(vr["image_language"])] = int(vr["plan_version"])
                        cmeta["expectedVariantPlanVersions"] = vpv_map
                        reset_any = True
                else:
                    for ch in progress.get("chunks") or []:
                        if ch["status"] != "done":
                            ch["status"] = "pending"
                            ch["error"] = ""
                            reset_any = True
                    for cid_k, cmeta in (progress.get("cards") or {}).items():
                        if cmeta.get("status") not in ("done", "removed"):
                            cmeta["status"] = "pending"
                            cmeta["error"] = ""
                            cmeta["startedAt"] = None
                            cmeta["attemptSeq"] = int(cmeta.get("attemptSeq") or 0) + 1
                            crow_r = conn.execute(
                                "SELECT plan_version, shared_plan_version FROM cards WHERE id = ?",
                                (cid_k,),
                            ).fetchone()
                            if crow_r:
                                cmeta["expectedPlanVersion"] = int(crow_r["plan_version"])
                                cmeta["expectedSharedPlanVersion"] = int(crow_r["shared_plan_version"] or 1)
                            vrows_r = conn.execute(
                                "SELECT image_language, plan_version FROM card_variants WHERE card_id = ?",
                                (cid_k,),
                            ).fetchall()
                            vpv_map_k: dict[str, int | None] = {"zh": None, "en": None}
                            for vr in vrows_r:
                                if vr["image_language"] in vpv_map_k:
                                    vpv_map_k[str(vr["image_language"])] = int(vr["plan_version"])
                            cmeta["expectedVariantPlanVersions"] = vpv_map_k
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
        reasoning_effort: str | None = None,
        retry_on_truncate: bool = False,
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
                reasoning_effort=reasoning_effort,
                retry_on_truncate=retry_on_truncate,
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

        seen_preexisting_msgs: set[str] = set()
        for nid, msgs in preexisting.items():
            if nid != "_global":
                unique_msgs: list[str] = []
                for m in msgs:
                    if m not in seen_preexisting_msgs:
                        seen_preexisting_msgs.add(m)
                        unique_msgs.append(m)
                if unique_msgs:
                    prose_notes[nid] = {
                        "level": "warn",
                        "msg": f"中文文风检查（原稿提醒）：{'；'.join(unique_msgs[:2])}",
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
                    max_output_tokens=3072,
                    retry_on_truncate=True,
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
        job_created_dt: datetime | None = None,
    ) -> list[dict[str, Any]]:
        """全部章节就绪后，统一规划、程序检查、条件单次复审，并仅将最终方案在单次短事务内落库。"""
        avail_refs = available_ip_refs()
        avail_role_ids = {r["id"] for r in avail_refs if r["id"] in {"elder", "robot"}}

        def _job_elapsed_seconds() -> float:
            if job_created_dt is None:
                return 0.0
            return max(0.0, (datetime.now(timezone.utc) - job_created_dt).total_seconds())

        def _still_current(expected_rev: int) -> bool:
            conn_chk = self.db.connect()
            try:
                jrow_chk = conn_chk.execute("SELECT invalidated FROM jobs WHERE id = ?", (job_id,)).fetchone()
                if not jrow_chk or jrow_chk["invalidated"]:
                    return False
                arow_chk = conn_chk.execute("SELECT revision FROM articles WHERE id = ?", (article_id,)).fetchone()
                return bool(arow_chk and int(arow_chk["revision"]) == expected_rev)
            finally:
                conn_chk.close()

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
            budget_spec = compute_plan_budget(total_cjk)

            plan_payload = {
                "signatureOptions": hs.SIGNATURES,
                "titleZh": art["title"],
                "titleEn": art["title_en"],
                "outline": [b["zh"] for b in structure if b["kind"] == "bilingualHeading"],
                "structure": structure,
                "budget": {
                    "totalCjk": budget_spec["totalCjk"],
                    "minBodyCards": budget_spec["minBodyCards"],
                    "recommendedBodyCards": budget_spec["recommendedBodyCards"],
                    "ratioWarnThreshold": budget_spec["ratioWarnThreshold"],
                    "note": "按篇幅给出最少正文配图数与建议张数（无强制上限）；35%～50% 为选完后的编辑参考不设 50% 上限，低于 35% 请复查是否漏选，可简述理由。",
                },
                "paragraphs": pair_summaries,
                "protectedIds": sorted(protected_ids),
                "availableRoles": sorted(avail_role_ids),
            }

            def _on_plan_validation_retry(_exc: AIValidationError, _next_attempt: int) -> None:
                progress["stageNotice"] = "结构校验未通过，正在重试（2/2）"
                self._save_progress(job_id, progress, status_val="running")

            plan_max_tokens = max(8192, min(16384, 6144 + len(pair_summaries) * 64))
            job_reading_layout = str(progress.get("readingLayout") or art.get("reading_layout") or "paired")
            plan_instructions = compose_instructions("full_plan.txt", db=self.db)
            if job_reading_layout == "zh_then_en":
                plan_instructions = plan_instructions + SPLIT_PLAN_CAPACITY_ADDENDUM
            plan_validator = lambda d: validate_full_plan(
                d,
                ordered_pair_ids=ordered_pair_ids,
                protected_ids=protected_ids,
                available_roles=avail_role_ids,
                doc_node_order=doc_node_order,
                structure=structure,
                pair_cjk_map=pair_cjk_map,
            )

            progress["stageNotice"] = ""
            try:
                candidate = self._call_with_validation_retry(
                    client=client,
                    instructions=plan_instructions,
                    payload=plan_payload,
                    schema_name="full_plan",
                    json_schema=FULL_PLAN_SCHEMA,
                    validator=plan_validator,
                    max_output_tokens=plan_max_tokens,
                    retry_on_truncate=True,
                    job_id=job_id,
                    article_id=article_id,
                    stage="plan",
                    on_validation_retry=_on_plan_validation_retry,
                )
            except AITruncatedError:
                progress["stageNotice"] = "全文规划输出较长，正在精简结构并重试（2/2）"
                self._save_progress(job_id, progress, status_val="running")
                compact_payload = dict(plan_payload)
                compact_payload["outputBudgetHint"] = (
                    "前次规划输出因过长被截断。请严格保持 JSON 精炼：每张卡保留 mode(inline|standalone)、"
                    "goal 控制在 40 字以内、copy 控制在 2～4 条必须保真的双语短语草案（完整构图留给逐卡阶段）、"
                    "after 无需补充时填 [\"\",\"\"]，优先保留核心知识卡以防再次截断。"
                )
                candidate = self._call_with_validation_retry(
                    client=client,
                    instructions=plan_instructions,
                    payload=compact_payload,
                    schema_name="full_plan",
                    json_schema=FULL_PLAN_SCHEMA,
                    validator=plan_validator,
                    max_output_tokens=max(plan_max_tokens, 16384),
                    reasoning_effort="none" if client.profile.supports_reasoning_effort else None,
                    retry_on_truncate=True,
                    job_id=job_id,
                    article_id=article_id,
                    stage="plan",
                    on_validation_retry=_on_plan_validation_retry,
                )
            progress["stageNotice"] = ""

            compat_events = candidate.pop("_compatEvents", None) or []
            if compat_events:
                self.pipeline_logger.log(
                    "compat_fallback",
                    job_id=job_id,
                    article_id=article_id,
                    stage="plan",
                    model=client.profile.model,
                    status="ok",
                    error_type="mode_defaulted_inline",
                )

            # ---------------- Programmatic Pacing Check & Conditional Single-Shot Review ----------------
            check_started = time.perf_counter()
            orig_pacing = inspect_pacing(structure, pair_summaries, candidate)
            check_ms = int((time.perf_counter() - check_started) * 1000)
            chosen = candidate
            final_pacing = orig_pacing
            review_state: dict[str, Any] = dict(progress.get("review") or {"attempted": False, "result": "not_needed"})
            extra_review_warnings: list[str] = []

            existing_headings_cnt = sum(1 for b in structure if b["kind"] == "bilingualHeading")
            cand_sections = existing_headings_cnt + len(candidate.get("headings") or [])
            cand_body_cards = sum(len(g.get("cards") or []) for g in (candidate.get("groups") or []))
            has_cover_flag = 1 if art.get("cover_card_id") else 0
            _set_step(
                progress,
                "plan",
                state="done",
                result_text=(
                    f"规划 {cand_sections} 节、{cand_body_cards} 张正文图和 {has_cover_flag} 张封面"
                    if cand_sections > 0
                    else f"规划 {cand_body_cards} 张正文图和 {has_cover_flag} 张封面"
                ),
                mark_finish=True,
            )
            _set_step(
                progress,
                "check",
                state="done",
                duration_ms=check_ms,
                result_text=(
                    f"发现 {len(orig_pacing['triggerIssues'])} 处节奏异常"
                    if orig_pacing["needsReview"]
                    else "检查完成，无需复审"
                ),
                mark_finish=True,
            )

            if not _still_current(plan_base_rev):
                if self._is_invalidated(job_id):
                    return []
                if plan_attempt == 0:
                    progress["warnings"].append("规划期间检测到稿件已更新，已基于最新版本重新规划配图。")
                    continue
                raise AIValidationError("全文规划期间稿件持续变更，请停止编辑后重试规划。", field="revision")

            if not orig_pacing["needsReview"]:
                if not review_state.get("attempted"):
                    review_state = {"attempted": False, "result": "not_needed"}
                _set_step(progress, "review", state="skipped", result_text="无需复审")
            elif review_state.get("attempted"):
                # 本任务复审额度已使用，不再重复触发
                pass
            elif _job_elapsed_seconds() >= self._review_skip_after_seconds:
                review_state = {
                    "attempted": False,
                    "result": "skipped_budget",
                    "triggers": [i["code"] for i in orig_pacing["triggerIssues"]],
                    "reason": "已接近正文解锁时限，保留当前合法候选方案。",
                }
                _set_step(progress, "review", state="skipped", result_text="超预算跳过复审，已保留原方案")
                extra_review_warnings.append("已接近正文解锁时限，跳过配图节奏复审并保留原合法规划方案。")
            else:
                # 锁定单次复审额度并先落库（在事务外发起网络调用）
                trigger_issues = orig_pacing["triggerIssues"]
                editable_indices = _compute_editable_group_indices(
                    candidate.get("groups") or [], structure, trigger_issues
                )
                review_state = {
                    "attempted": True,
                    "result": "running",
                    "triggers": [i["code"] for i in trigger_issues],
                    "startedAt": utc_now(),
                }
                progress["review"] = review_state
                progress["stageNotice"] = "检测到配图节奏异常，正在执行单次复审"
                _set_step(progress, "review", state="running", mark_start=True)
                self._save_progress(job_id, progress, status_val="running")

                elapsed_now = _job_elapsed_seconds()
                timeout_s = min(
                    self._review_max_timeout_seconds,
                    max(1.0, self._review_deadline_seconds - elapsed_now),
                )
                wall_deadline = time.perf_counter() + timeout_s + 0.5
                review_payload = {
                    "titleZh": art["title"],
                    "titleEn": art["title_en"],
                    "structure": structure,
                    "paragraphs": pair_summaries,
                    "protectedIds": sorted(protected_ids),
                    "budget": plan_payload["budget"],
                    "availableRoles": sorted(avail_role_ids),
                    "frozenHeadings": candidate.get("headings") or [],
                    "frozenDividerBeforeIds": candidate.get("dividerBeforeIds") or [],
                    "candidateGroups": candidate.get("groups") or [],
                    "candidateRatioReason": candidate.get("ratioReason") or "",
                    "editableGroupIndices": sorted(editable_indices),
                    "issues": [
                        {
                            "code": it["code"],
                            "anchorId": it.get("anchorId") or "",
                            "spanIds": it.get("spanIds") or [],
                            "groupIndices": it.get("groupIndices") or [],
                            "position": it.get("position") or "middle",
                            "message": it["message"],
                        }
                        for it in trigger_issues
                    ],
                }

                try:
                    review_instructions = compose_instructions("plan_review.txt", db=self.db)
                    if job_reading_layout == "zh_then_en":
                        review_instructions = review_instructions + SPLIT_PLAN_CAPACITY_ADDENDUM
                    raw_review = client.call_json(
                        instructions=review_instructions,
                        payload=review_payload,
                        schema_name="plan_review",
                        json_schema=PLAN_REVIEW_SCHEMA,
                        max_output_tokens=min(8192, plan_max_tokens),
                        max_retries=0,
                        reasoning_effort="none" if client.profile.supports_reasoning_effort else None,
                        retry_on_truncate=False,
                        max_http_calls=1,
                        timeout_override=timeout_s,
                        on_event=self._make_call_logger(
                            job_id=job_id,
                            article_id=article_id,
                            stage="plan_review",
                        ),
                    )
                    if self._is_invalidated(job_id):
                        return []
                    if time.perf_counter() > wall_deadline:
                        raise AITruncatedError("复审响应超过截止时间，已丢弃迟到结果。")
                    if not _still_current(plan_base_rev):
                        if plan_attempt == 0:
                            progress["warnings"].append("复审期间检测到稿件已更新，已基于最新版本重新规划配图。")
                            continue
                        raise AIValidationError("全文规划期间稿件持续变更，请停止编辑后重试规划。", field="revision")

                    rev = validate_plan_review(raw_review)
                    if rev["action"] == "keep":
                        chosen = copy.deepcopy(candidate)
                        if rev["ratioReason"]:
                            chosen["ratioReason"] = rev["ratioReason"]
                        final_pacing = inspect_pacing(structure, pair_summaries, chosen)
                        review_state["result"] = "kept"
                        review_state["reason"] = rev["ratioReason"] or "复审认为原方案更适合保留作者定稿。"
                        if rev["ratioReason"]:
                            extra_review_warnings.append(f"节奏复审保留原方案：{rev['ratioReason']}")
                    else:
                        if not _verify_review_scope(
                            candidate.get("groups") or [],
                            rev["groups"],
                            editable_indices,
                            trigger_issues,
                        ):
                            raise AIValidationError("复审改动了异常范围外的原有图组，已放弃修订。", field="groups")

                        revised_candidate = copy.deepcopy(candidate)
                        revised_candidate["groups"] = copy.deepcopy(rev["groups"])
                        revised_candidate["ratioReason"] = rev["ratioReason"]
                        # 清空原候选的旧警告，避免保留已被修复的旧提醒
                        revised_candidate["warnings"] = list(rev.get("warnings") or [])
                        validated_revised = plan_validator(revised_candidate)
                        validated_revised.pop("_compatEvents", None)
                        revised_pacing = inspect_pacing(structure, pair_summaries, validated_revised)

                        if not _is_review_improvement(orig_pacing, revised_pacing):
                            raise AIValidationError("复审未减少节奏异常或引入了新的异常，已保留原合法候选。", field="groups")

                        chosen = validated_revised
                        final_pacing = revised_pacing
                        review_state["result"] = "applied"
                        review_state["reason"] = rev["ratioReason"] or "复审已修正局部节奏异常。"
                except (AIError, AIValidationError, ValueError, KeyError, TypeError) as exc:
                    if self._is_invalidated(job_id):
                        return []
                    review_state["result"] = "failed_fallback"
                    review_state["reason"] = f"已保留原方案（复审未采纳：{type(exc).__name__}）"
                    extra_review_warnings.append("节奏复审未能采纳，已保留原合法方案，建议检查下方节奏建议。")
                finally:
                    review_state["finishedAt"] = utc_now()
                    progress["stageNotice"] = ""
                    progress["review"] = review_state
                    rev_res = review_state.get("result")
                    rem_issue_cnt = len(final_pacing.get("issues") or [])
                    if rev_res == "applied":
                        changed_groups = abs(len(chosen.get("groups") or []) - len(candidate.get("groups") or []))
                        rev_text = (
                            f"已采纳复审调整（调整 {max(1, changed_groups)} 处图组"
                            + (f"，仍有 {rem_issue_cnt} 条建议）" if rem_issue_cnt else "）")
                        )
                        _set_step(progress, "review", state="done", result_text=rev_text, mark_finish=True)
                    elif rev_res == "kept":
                        _set_step(progress, "review", state="done", result_text="复审保留原方案", mark_finish=True)
                    else:
                        _set_step(progress, "review", state="done", result_text="复审未采纳，已保留原方案", mark_finish=True)

            # 若复审改变了最终卡数，同步更新 plan 步骤的真实结果数字
            final_sections = existing_headings_cnt + len(chosen.get("headings") or [])
            final_body_cnt = sum(len(g.get("cards") or []) for g in (chosen.get("groups") or []))
            _set_step(
                progress,
                "plan",
                result_text=(
                    f"规划 {final_sections} 节、{final_body_cnt} 张正文图和 {has_cover_flag} 张封面"
                    if final_sections > 0
                    else f"规划 {final_body_cnt} 张正文图和 {has_cover_flag} 张封面"
                ),
            )

            # ---------------- Atomic Short Transaction Commit ----------------
            layout_started = time.perf_counter()
            planned_cards: list[dict[str, Any]] = []
            stale_plan = False
            with self.db.transaction() as conn:
                jrow = conn.execute("SELECT invalidated FROM jobs WHERE id = ?", (job_id,)).fetchone()
                if not jrow or jrow["invalidated"]:
                    return []

                bundle = load_article_bundle(conn, article_id)
                art = bundle["article"]
                if str(art.get("reading_layout") or "paired") != job_reading_layout:
                    return []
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
                    new_layout_rev = int(art["revision"]) + 1

                    content = _apply_structure(content, chosen)
                    outline = [_extract_node_zh_en(n)[0] for n in content if n["type"] == "bilingualHeading"]
                    # 1. 更新独立封面计划（封面强制至少带 IP 角色）
                    cover_id = art["cover_card_id"]
                    cover_plan = chosen["cover"]
                    if cover_id:
                        cover_roles = list(dict.fromkeys([r for r in cover_plan.get("roles", []) if r in IP_ASSET_WHITELIST]))
                        if not cover_roles and avail_role_ids:
                            cover_roles = [r for r in ("elder", "robot") if r in avail_role_ids]
                        if "sheet" in {r["id"] for r in avail_refs} and len(cover_roles) == 2:
                            cover_roles.append("sheet")
                        cover_row = conn.execute("SELECT plan_version FROM cards WHERE id = ?", (cover_id,)).fetchone()
                        cover_pv = int(cover_row["plan_version"]) if cover_row else 1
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
                                "visualMode": None,
                                "name": "公众号封面",
                                "goal": cover_plan.get("goal") or art["title"],
                                "roles": cover_roles,
                                "copy": cover_plan.get("copy") or [[art["title"], art["title_en"]]],
                                "sourceText": f"标题：{art['title']} / {art['title_en']}\n大纲：{'；'.join(outline)}",
                                "chapter": None,
                                "after": [],
                                "prevParagraph": None,
                                "nextParagraph": None,
                                "siblingCards": [],
                                "expectedPlanVersion": cover_pv,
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

                    all_replaced_sids = {
                        sid
                        for g in (chosen.get("groups") or [])
                        for sid in (g.get("sourceIds") or [])
                    }
                    sid_to_group_id: dict[str, str] = {}
                    group_ops: list[tuple[int, int, str, list[dict[str, Any]]]] = []
                    for grp in chosen.get("groups") or []:
                        sids = grp["sourceIds"]
                        if not all(s in id_to_idx for s in sids):
                            raise AIValidationError("章节调整后找不到配图原段。", field="groups.sourceIds")
                        indices = [id_to_idx[s] for s in sids]
                        lo, hi = min(indices), max(indices)
                        if hi - lo + 1 != len(indices):
                            raise AIValidationError("配图跨越章节边界。", field="groups.sourceIds")
                        chapter = next((_extract_node_zh_en(content[i]) for i in range(lo - 1, -1, -1)
                                        if content[i]["type"] == "bilingualHeading"), None)
                        prev_para, next_para = _extract_surrounding_paragraphs(
                            content, lo, hi, replaced_ids=all_replaced_sids
                        )
                        src_nodes = [content[i] for i in range(lo, hi + 1)]
                        src_text = "\n".join(
                            f"ZH: {_extract_node_zh_en(n)[0]}\nEN: {_extract_node_zh_en(n)[1]}" for n in src_nodes
                        )
                        group_id = f"grp_{uuid.uuid4().hex[:10]}"
                        for sid in sids:
                            sid_to_group_id[sid] = group_id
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
                        grp_cards = grp["cards"]
                        for c_idx, c_spec in enumerate(grp_cards):
                            cid = f"card_{uuid.uuid4().hex[:10]}"
                            cnum = next_num
                            next_num += 1
                            ctype = c_spec["type"]
                            vmode = c_spec.get("mode") if c_spec.get("mode") in {"inline", "standalone"} else "inline"
                            cname = (c_spec.get("name") or "").strip() or f"配图 {cnum:02d}"
                            ratio = "1024x2320" if ctype == "comic" else ("3:2" if ctype in {"scene", "compare"} else "2:3")
                            roles = list(dict.fromkeys([r for r in (c_spec.get("roles") or []) if r in IP_ASSET_WHITELIST]))
                            if job_reading_layout == "zh_then_en":
                                roles = [r for r in roles if r in avail_role_ids]
                            if not roles and avail_role_ids:
                                fallback_order = ("robot", "elder") if cnum % 2 == 1 else ("elder", "robot")
                                chosen_fb = next((r for r in fallback_order if r in avail_role_ids), "")
                                if chosen_fb:
                                    roles = [chosen_fb]
                            if (
                                job_reading_layout != "zh_then_en"
                                and "sheet" in {r["id"] for r in avail_refs}
                                and "elder" in roles
                                and "robot" in roles
                                and "sheet" not in roles
                            ):
                                roles.append("sheet")
                            copy_items = c_spec.get("copy") or []
                            if job_reading_layout == "zh_then_en":
                                cap_zh = ""
                                cap_en = ""
                            else:
                                cap_zh = str(copy_items[0][0]) if copy_items and len(copy_items[0]) >= 1 else cname
                                cap_en = str(copy_items[0][1]) if copy_items and len(copy_items[0]) >= 2 else ""
                            siblings = [
                                {
                                    "name": (other.get("name") or "").strip(),
                                    "type": other.get("type"),
                                    "mode": other.get("mode") or "inline",
                                    "goal": (other.get("goal") or "")[:120],
                                }
                                for o_idx, other in enumerate(grp_cards)
                                if o_idx != c_idx
                            ]
                            conn.execute(
                                """
                                INSERT INTO cards (
                                    id, article_id, group_id, is_cover, card_number, card_type, visual_mode,
                                    name, summary, caption_zh, caption_en, copy_json, ref_ids_json,
                                    ratio, prompt, asset_id, state, source_revision, plan_version,
                                    created_at, updated_at
                                ) VALUES (?, ?, ?, 0, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, '', NULL, 'pending', ?, 1, ?, ?)
                                """,
                                (
                                    cid,
                                    article_id,
                                    group_id,
                                    cnum,
                                    ctype,
                                    vmode,
                                    cname,
                                    c_spec.get("goal") or "",
                                    cap_zh,
                                    cap_en,
                                    json.dumps(copy_items, ensure_ascii=False),
                                    json.dumps(roles, ensure_ascii=False),
                                    ratio,
                                    new_layout_rev,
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
                                    "visualMode": vmode,
                                    "name": cname,
                                    "goal": c_spec.get("goal") or "",
                                    "roles": roles,
                                    "copy": copy_items,
                                    "sourceText": src_text,
                                    "chapter": chapter,
                                    "after": after,
                                    "prevParagraph": prev_para,
                                    "nextParagraph": next_para,
                                    "siblingCards": siblings,
                                    "expectedPlanVersion": 1,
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

                    doc["signatureId"] = chosen["signatureId"]
                    doc["content"] = content
                    conn.execute(
                        "UPDATE articles SET revision = ?, document_json = ?, updated_at = ? WHERE id = ?",
                        (new_layout_rev, json.dumps(doc, ensure_ascii=False), now, article_id),
                    )

                    # 在同一短事务中原子写入 planDone、layoutRevision、卡片任务列表、诊断、复审状态与 stage=cards
                    progress["warnings"].extend(chosen.get("warnings") or [])
                    progress["warnings"].extend(extra_review_warnings)
                    progress["planRatioReason"] = str(chosen.get("ratioReason") or "").strip()
                    progress["review"] = review_state
                    progress["pacingIssues"] = _format_public_pacing_issues(
                        final_pacing.get("issues") or [], sid_to_group_id=sid_to_group_id
                    )
                    planned_body_cards_diag = sum(len(grp.get("cards") or []) for grp in (chosen.get("groups") or []))
                    progress["diagnostics"] = {
                        "totalCjk": final_pacing["totalCjk"],
                        "convertedCjk": final_pacing["convertedCjk"],
                        "convertedRatio": final_pacing["convertedRatio"],
                        "groupCount": final_pacing["groupCount"],
                        "plannedBodyCards": planned_body_cards_diag,
                        "finalBodyCards": planned_body_cards_diag,
                        "splitCount": 0,
                    }
                    progress["planDone"] = True
                    progress["layoutRevision"] = new_layout_rev
                    progress["stage"] = "cards"
                    progress["stageNotice"] = ""
                    _set_step(
                        progress,
                        "layout",
                        state="done",
                        duration_ms=int((time.perf_counter() - layout_started) * 1000),
                        result_text=f"正文可编辑，已同步 {final_pacing['groupCount']} 个图位",
                        mark_finish=True,
                    )
                    _set_step(progress, "cards", state="running", mark_start=True)
                    progress["cards"] = {
                        ct["cardId"]: {
                            "cardId": ct["cardId"],
                            "groupId": ct["groupId"],
                            "isCover": ct["isCover"],
                            "cardType": ct["cardType"],
                            "visualMode": ct.get("visualMode"),
                            "name": ct.get("name") or "",
                            "goal": ct["goal"],
                            "roles": ct["roles"],
                            "copy": ct["copy"],
                            "sourceText": ct["sourceText"],
                            "chapter": ct.get("chapter"),
                            "after": ct.get("after", []),
                            "prevParagraph": ct.get("prevParagraph"),
                            "nextParagraph": ct.get("nextParagraph"),
                            "siblingCards": ct.get("siblingCards") or [],
                            "expectedPlanVersion": ct.get("expectedPlanVersion", 1),
                            "expectedSharedPlanVersion": 1,
                            "expectedVariantPlanVersions": {"zh": None, "en": None},
                            "attemptSeq": 1,
                            "startedAt": None,
                            "status": "pending",
                            "error": "",
                        }
                        for ct in planned_cards
                    }
                    self._save_progress_in_tx(conn, job_id, progress, status_val="running")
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
                "mode": None if card_task.get("isCover") else (card_task.get("visualMode") or "inline"),
                "name": card_task.get("name") or "",
                "goal": card_task["goal"],
                "roles": card_task["roles"],
                "copy": card_task["copy"],
            },
            "source": card_task["sourceText"],
            "context": {
                "articleTitle": article_title,
                "chapter": card_task.get("chapter"),
                "after": card_task.get("after", []),
                "prevParagraph": card_task.get("prevParagraph"),
                "nextParagraph": card_task.get("nextParagraph"),
                "siblingCards": card_task.get("siblingCards") or [],
            },
            "ipRules": ip_rules,
            "refIds": [r for r in avail_refs if r["id"] in set(card_task["roles"]) or r["id"] == "sheet"],
        }
        return self._call_with_validation_retry(
            client=client,
            instructions=compose_instructions("card_prompt.txt", card_type=card_task["cardType"], db=self.db),
            payload=payload,
            schema_name="card_prompt",
            json_schema=CARD_PROMPT_SCHEMA,
            validator=lambda d: validate_card_prompt(
                d,
                available_refs=avail_ref_ids,
                card_type="cover" if card_task.get("isCover") else card_task["cardType"],
            ),
            max_output_tokens=4096,
            retry_on_truncate=True,
            job_id=job_id,
            article_id=article_id,
            stage="cards",
            unit_id=card_task["cardId"],
        )

    def _split_card_in_group(
        self,
        job_id: str,
        article_id: str,
        group_id: str,
        orig_card_id: str,
        split_reason: str,
        *,
        orig_meta: dict[str, Any] | None = None,
    ) -> list[dict[str, Any]]:
        """当单卡提示词生成返回 splitNeeded=true 时，在核对任务、活跃组与版本后拆为两张可区分的子卡。"""
        with self.db.transaction() as conn:
            jrow = conn.execute("SELECT invalidated FROM jobs WHERE id = ?", (job_id,)).fetchone()
            if not jrow or jrow["invalidated"]:
                return []
            grow = conn.execute("SELECT * FROM figure_groups WHERE id = ? AND article_id = ?", (group_id, article_id)).fetchone()
            crow = conn.execute("SELECT * FROM cards WHERE id = ? AND article_id = ?", (orig_card_id, article_id)).fetchone()
            if not grow or not crow or bool(grow["restored"]) or bool(crow["is_cover"]):
                return []
            expected_pv = int((orig_meta or {}).get("expectedPlanVersion", 1))
            if int(crow["plan_version"]) != expected_pv:
                return []
            card_ids: list[str] = json.loads(grow["card_ids_json"] or "[]")
            if orig_card_id not in card_ids:
                return []

            src_nodes = json.loads(grow["source_nodes_json"] or "[]")
            copy_items = json.loads(crow["copy_json"] or "[]")
            if len(copy_items) < 2 and len(src_nodes) < 2:
                # 既无多条文案也无多段原文，无法拆分出可区分的子任务
                return []

            max_num = conn.execute(
                "SELECT COALESCE(MAX(card_number), 0) FROM cards WHERE article_id = ? AND is_cover = 0",
                (article_id,),
            ).fetchone()[0]
            new_cid = f"card_{uuid.uuid4().hex[:10]}"
            new_num = int(max_num) + 1
            now = utc_now()
            if len(copy_items) >= 2:
                mid = max(1, len(copy_items) // 2)
                first_copy = copy_items[:mid]
                second_copy = copy_items[mid:]
            else:
                first_copy = list(copy_items)
                second_copy = []

            vmode = crow["visual_mode"] if "visual_mode" in crow.keys() else None
            if vmode not in {"inline", "standalone"}:
                vmode = (orig_meta or {}).get("visualMode") or "inline"
            base_name = str(crow["name"] or "").strip() or f"配图 {int(crow['card_number']):02d}"
            first_name = f"{base_name}（上）"
            second_name = f"{base_name}（下）"
            first_goal = f"{crow['summary']}（前半核心知识点）"
            second_goal = f"{crow['summary']}（后半核心知识点）"

            # 更新原卡为前半部分，新增第二张子卡承载后半部分
            conn.execute(
                "UPDATE cards SET name = ?, summary = ?, copy_json = ?, prompt = '', state = 'pending', updated_at = ? WHERE id = ?",
                (
                    first_name,
                    f"{crow['summary']}（拆分前半部分）",
                    json.dumps(first_copy, ensure_ascii=False),
                    now,
                    orig_card_id,
                ),
            )
            conn.execute(
                """
                INSERT INTO cards (
                    id, article_id, group_id, is_cover, card_number, card_type, visual_mode,
                    name, summary, caption_zh, caption_en, copy_json, ref_ids_json,
                    ratio, prompt, asset_id, state, source_revision, plan_version,
                    created_at, updated_at
                ) VALUES (?, ?, ?, 0, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, '', NULL, 'pending', ?, 1, ?, ?)
                """,
                (
                    new_cid,
                    article_id,
                    group_id,
                    new_num,
                    crow["card_type"],
                    vmode,
                    second_name,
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
            src_text = "\n".join(
                f"ZH: {_extract_node_zh_en(n)[0]}\nEN: {_extract_node_zh_en(n)[1]}" for n in src_nodes
            )
            roles = json.loads(crow["ref_ids_json"] or "[]")
            inherited_chapter = (orig_meta or {}).get("chapter")
            inherited_prev = (orig_meta or {}).get("prevParagraph")
            inherited_next = (orig_meta or {}).get("nextParagraph")
            base_siblings = list((orig_meta or {}).get("siblingCards") or [])
            return [
                {
                    "cardId": orig_card_id,
                    "groupId": group_id,
                    "isCover": False,
                    "cardType": crow["card_type"],
                    "visualMode": vmode,
                    "name": first_name,
                    "goal": first_goal,
                    "roles": roles,
                    "copy": first_copy,
                    "sourceText": src_text,
                    "chapter": inherited_chapter,
                    "after": [grow["after_zh"], grow["after_en"]],
                    "prevParagraph": inherited_prev,
                    "nextParagraph": inherited_next,
                    "siblingCards": base_siblings
                    + [{"name": second_name, "type": crow["card_type"], "mode": vmode, "goal": second_goal[:120]}],
                    "expectedPlanVersion": expected_pv,
                },
                {
                    "cardId": new_cid,
                    "groupId": group_id,
                    "isCover": False,
                    "cardType": crow["card_type"],
                    "visualMode": vmode,
                    "name": second_name,
                    "goal": second_goal,
                    "roles": roles,
                    "copy": second_copy,
                    "sourceText": src_text,
                    "chapter": inherited_chapter,
                    "after": [grow["after_zh"], grow["after_en"]],
                    "prevParagraph": inherited_prev,
                    "nextParagraph": inherited_next,
                    "siblingCards": base_siblings
                    + [{"name": first_name, "type": crow["card_type"], "mode": vmode, "goal": first_goal[:120]}],
                    "expectedPlanVersion": 1,
                },
            ]

    def _translate_split_blocks_if_needed(
        self,
        *,
        client: OpenAIResponsesClient,
        job_id: str,
        article_id: str,
        progress: dict[str, Any],
    ) -> None:
        """分区稿章节译文就绪后、全文规划前：按块隔离自动补译表格/列表英文，保留有效人工译文，复杂列表记 warning 不阻断排版。"""
        conn = self.db.connect()
        try:
            jrow = conn.execute("SELECT invalidated FROM jobs WHERE id = ?", (job_id,)).fetchone()
            if not jrow or jrow["invalidated"]:
                return
            arow = conn.execute("SELECT revision, reading_layout, document_json FROM articles WHERE id = ?", (article_id,)).fetchone()
            if not arow or str(arow["reading_layout"] or "paired") != "zh_then_en":
                return
            doc = json.loads(arow["document_json"] or "{}")
            ids_changed = ensure_document_block_ids(doc)
        finally:
            conn.close()

        eligible: list[tuple[dict[str, Any], str, Any]] = []  # (node, source_hash, prev_en_snapshot)
        for node in (doc.get("content") or []):
            if not isinstance(node, dict):
                continue
            ntype = node.get("type")
            if ntype not in {"protectedTable", "bulletList", "orderedList"}:
                continue
            attrs = node.get("attrs") or {}
            nid = str(attrs.get("id") or "").strip()
            if not nid:
                continue
            if ntype == "protectedTable":
                headers = [str(h) for h in (attrs.get("headers") or [])]
                rows = [[str(c) for c in r] for r in (attrs.get("rows") or [])]
                cur_hash = compute_table_source_hash(node)
                stored_hash = str(attrs.get("enSourceHash") or "").strip() or None
                needs_review = bool(attrs.get("enNeedsReview"))
                has_trans = attrs.get("headersEn") is not None or attrs.get("rowsEn") is not None
                valid_trans = has_trans and _is_valid_table_en_complete(
                    headers, rows, attrs.get("headersEn"), attrs.get("rowsEn")
                )
                if valid_trans and not needs_review and (not stored_hash or stored_hash == cur_hash):
                    continue
                if has_trans and (needs_review or (stored_hash and stored_hash != cur_hash)):
                    progress["warnings"].append(f"表格 {nid} 已有待核对人工英文译文，已保留未覆盖，请核对确认。")
                    continue
                eligible.append((copy.deepcopy(node), cur_hash, (attrs.get("headersEn"), attrs.get("rowsEn"))))
            else:
                ok_shape, reason = inspect_list_shape(node)
                if not ok_shape:
                    progress["warnings"].append(
                        f"列表 {nid} 包含多段或嵌套结构，已跳过自动补译并保留原文（送稿前需拆平补译）：{reason}"
                    )
                    continue
                cur_hash = compute_list_source_hash(node)
                stored_hash = str(attrs.get("enSourceHash") or "").strip() or None
                needs_review = bool(attrs.get("enNeedsReview"))
                has_trans = attrs.get("enItems") is not None
                valid_trans = has_trans and is_valid_list_en_items(node, attrs.get("enItems"))[0]
                if valid_trans and not needs_review and (not stored_hash or stored_hash == cur_hash):
                    continue
                if has_trans and (needs_review or (stored_hash and stored_hash != cur_hash)):
                    progress["warnings"].append(f"列表 {nid} 已有待核对人工英文译文，已保留未覆盖，请核对确认。")
                    continue
                eligible.append((copy.deepcopy(node), cur_hash, copy.deepcopy(attrs.get("enItems"))))

        translated_by_id: dict[str, tuple[dict[str, Any], Any]] = {}
        for node_snap, _src_hash, prev_en_snap in eligible:
            if self._is_invalidated(job_id):
                return
            nid = str((node_snap.get("attrs") or {}).get("id") or "")
            try:
                res_list = translate_blocks_core(
                    [node_snap],
                    client=client,
                    on_event=self._make_call_logger(
                        job_id=job_id,
                        article_id=article_id,
                        stage="translate_blocks",
                        unit_id=nid,
                    ),
                )
                if res_list:
                    translated_by_id[nid] = (res_list[0], prev_en_snap)
            except (AIError, SplitValidationError, Exception) as exc:
                progress["warnings"].append(f"受保护块 {nid} 自动补译英文失败，已保留原文供人工补译：{exc}")

        if translated_by_id or ids_changed:
            with self.db.transaction() as tx:
                jrow_w = tx.execute("SELECT invalidated FROM jobs WHERE id = ?", (job_id,)).fetchone()
                if not jrow_w or jrow_w["invalidated"]:
                    return
                arow_w = tx.execute("SELECT reading_layout, document_json FROM articles WHERE id = ?", (article_id,)).fetchone()
                if not arow_w or str(arow_w["reading_layout"] or "paired") != "zh_then_en":
                    return
                doc_now = json.loads(arow_w["document_json"] or "{}")
                persisted_ids_now = ensure_document_block_ids(doc_now)
                changed_any = persisted_ids_now

                for node_now in (doc_now.get("content") or []):
                    if not isinstance(node_now, dict):
                        continue
                    ntype = node_now.get("type")
                    if ntype not in {"protectedTable", "bulletList", "orderedList"}:
                        continue
                    attrs_now = node_now.get("attrs") or {}
                    nid = str(attrs_now.get("id") or "").strip()
                    if nid not in translated_by_id:
                        continue
                    res_blk, prev_en_snap = translated_by_id[nid]
                    if ntype == "protectedTable":
                        fresh_hash = compute_table_source_hash(node_now)
                        if fresh_hash != res_blk["sourceHash"]:
                            progress["warnings"].append(f"表格 {nid} 在补译期间已修改，已跳过自动回写。")
                            continue
                        if (attrs_now.get("headersEn"), attrs_now.get("rowsEn")) != prev_en_snap:
                            progress["warnings"].append(f"表格 {nid} 在补译期间已有人工英文编辑，已保留人工内容。")
                            continue
                        attrs_now["headersEn"] = res_blk["headersEn"]
                        attrs_now["rowsEn"] = res_blk["rowsEn"]
                        attrs_now["enSourceHash"] = res_blk["sourceHash"]
                        attrs_now["enNeedsReview"] = False
                        node_now["attrs"] = attrs_now
                        changed_any = True
                    else:
                        ok_shape_now, _ = inspect_list_shape(node_now)
                        if not ok_shape_now:
                            continue
                        fresh_hash = compute_list_source_hash(node_now)
                        if fresh_hash != res_blk["sourceHash"]:
                            progress["warnings"].append(f"列表 {nid} 在补译期间已修改，已跳过自动回写。")
                            continue
                        if attrs_now.get("enItems") != prev_en_snap:
                            progress["warnings"].append(f"列表 {nid} 在补译期间已有人工英文编辑，已保留人工内容。")
                            continue
                        attrs_now["enItems"] = res_blk["enItems"]
                        attrs_now["enSourceHash"] = res_blk["sourceHash"]
                        attrs_now["enNeedsReview"] = False
                        node_now["attrs"] = attrs_now
                        changed_any = True

                if changed_any:
                    tx.execute(
                        "UPDATE articles SET revision = revision + 1, document_json = ?, updated_at = ? WHERE id = ?",
                        (json.dumps(doc_now, ensure_ascii=False), utc_now(), article_id),
                    )

        progress["blocksTranslated"] = True
        self._save_progress(job_id, progress, status_val="running")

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
                job_created_dt = _parse_iso_utc(row["created_at"])
                progress = json.loads(row["progress_json"] or "{}")
                arow_init = conn.execute("SELECT reading_layout FROM articles WHERE id = ?", (article_id,)).fetchone()
                cur_article_layout = (
                    str(arow_init["reading_layout"])
                    if arow_init and "reading_layout" in set(arow_init.keys()) and arow_init["reading_layout"]
                    else "paired"
                )
            finally:
                conn.close()

            job_reading_layout = str(progress.get("readingLayout") or cur_article_layout)
            if cur_article_layout != job_reading_layout:
                return
            progress.setdefault("readingLayout", job_reading_layout)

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
                _set_step(progress, "translate", state="running", mark_start=True)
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
                    _set_step(
                        progress,
                        "translate",
                        state="failed",
                        duration_ms=int((time.perf_counter() - stage_started) * 1000),
                        mark_finish=True,
                    )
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

                # 全部章节就绪后，执行全文中文文风复检（捕获跨段重复与句长信号，非阻断）并统计实际双语段数
                bilingual_ready_pairs = 0
                conn = self.db.connect()
                try:
                    bundle = load_article_bundle(conn, article_id)
                    doc_nodes = bundle["article"]["document"].get("content") or []
                    all_zh = []
                    for idx, n in enumerate(doc_nodes):
                        if n.get("type") in {"bilingualHeading", "bilingualPair"}:
                            zh_md, en_md = _extract_node_zh_en(n)
                            if n.get("type") == "bilingualPair" and zh_md and en_md:
                                bilingual_ready_pairs += 1
                            if zh_md:
                                all_zh.append((_node_stable_id(n, idx), zh_md))
                    full_report = check_chinese_nodes(all_zh)
                    progress["fullProseWarnings"] = [w.message for w in full_report.soft_issues[:8]]
                except ProseCheckError as exc:
                    progress["warnings"].append(f"全文文风复检异常：{exc}")
                finally:
                    conn.close()

                done_chunks_cnt = sum(1 for ch in progress["chunks"] if ch["status"] == "done")
                total_chunks_cnt = len(progress["chunks"])
                _set_step(
                    progress,
                    "translate",
                    state="done",
                    duration_ms=int((time.perf_counter() - stage_started) * 1000),
                    result_text=f"已完成 {done_chunks_cnt}/{total_chunks_cnt} 批，{bilingual_ready_pairs} 段已有中英对照",
                    mark_finish=True,
                )
                self._save_progress(job_id, progress, status_val="running")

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

            # 分区稿章节整理完成后、全文规划前：自动补译受保护表格与列表英文（按块隔离失败，不阻断排版）
            if (
                job_reading_layout == "zh_then_en"
                and not progress.get("planDone")
                and not progress.get("blocksTranslated")
            ):
                self._translate_split_blocks_if_needed(
                    client=client,
                    job_id=job_id,
                    article_id=article_id,
                    progress=progress,
                )
                if self._is_invalidated(job_id):
                    return

            # ---------------- Stage 2: Full-Article Planning ----------------
            if not progress.get("planDone"):
                current_stage = "plan"
                progress["stage"] = "plan"
                progress["stageNotice"] = ""
                _set_step(progress, "plan", state="running", mark_start=True)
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
                    self._run_full_plan_and_attach_groups(
                        client=client,
                        job_id=job_id,
                        article_id=article_id,
                        progress=progress,
                        job_created_dt=job_created_dt,
                    )
                except (AIError, AIValidationError) as exc:
                    progress["stageNotice"] = ""
                    _set_step(
                        progress,
                        "plan",
                        state="failed",
                        duration_ms=int((time.perf_counter() - stage_started) * 1000),
                        mark_finish=True,
                    )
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

                if self._is_invalidated(job_id) or not progress.get("planDone"):
                    return

                diag = progress.get("diagnostics") or {}
                review_res = (progress.get("review") or {}).get("result", "not_needed")
                self.pipeline_logger.log(
                    "stage_end",
                    job_id=job_id,
                    article_id=article_id,
                    stage="plan",
                    model=model_name,
                    status="ok",
                    total_cjk=diag.get("totalCjk"),
                    converted_ratio=diag.get("convertedRatio"),
                    group_count=diag.get("groupCount"),
                    planned_card_count=diag.get("plannedBodyCards"),
                    review_result=review_res,
                    pacing_issue_count=len(progress.get("pacingIssues") or []),
                    layout_revision=progress.get("layoutRevision"),
                    duration_ms=int((time.perf_counter() - stage_started) * 1000),
                )

            if self._is_invalidated(job_id):
                return

            # ---------------- Stage 3: Parallel Per-Card Prompt Generation ----------------
            current_stage = "cards"
            progress["stage"] = "cards"
            progress["stageNotice"] = ""
            _set_step(progress, "cards", state="running", mark_start=True)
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
            split_instructions = (
                load_split_prompt_instructions("card_prompt_split", db=self.db)
                if job_reading_layout == "zh_then_en"
                else ""
            )

            conn = self.db.connect()
            try:
                arow = conn.execute("SELECT title, reading_layout FROM articles WHERE id = ?", (article_id,)).fetchone()
                article_title = arow["title"] if arow else ""
                if arow and str(arow["reading_layout"] or "paired") != job_reading_layout:
                    return
            finally:
                conn.close()

            # 循环处理待生成卡片：仅派发 status == "pending" 的可执行卡，拆卡循环绝不顺带重试其他失败卡
            while True:
                pending_cards = [c for c in (progress.get("cards") or {}).values() if c.get("status") == "pending"]
                if not pending_cards or self._is_invalidated(job_id):
                    break

                newly_split_any = False
                ev_queue: queue.Queue[tuple[Any, ...]] = queue.Queue()

                def gen_card_worker(ct_snapshot: dict[str, Any], attempt_seq: int) -> None:
                    cid_w = ct_snapshot["cardId"]
                    if self._is_invalidated(job_id):
                        ev_queue.put(("finished", cid_w, attempt_seq, None, "任务已失效"))
                        return
                    # 实际进入工作线程时立即上报 startedAt（由主调度线程即时持久化，不等首卡完成）
                    ev_queue.put(("started", cid_w, attempt_seq, utc_now()))
                    try:
                        if job_reading_layout == "zh_then_en" and not ct_snapshot.get("isCover"):
                            # 分区正文卡：直接走 card_prompt_split 单卡投影/调用/校验（严禁调用旧 card_prompt 或整批 prepare_split_prompts）
                            conn_w = self.db.connect()
                            try:
                                arow_w = conn_w.execute(
                                    "SELECT reading_layout, document_json FROM articles WHERE id = ?",
                                    (article_id,),
                                ).fetchone()
                                if not arow_w or str(arow_w["reading_layout"] or "paired") != "zh_then_en":
                                    ev_queue.put(("finished", cid_w, attempt_seq, {"_split": True, "outcome": "removed"}, ""))
                                    return
                                crow_w = conn_w.execute(
                                    "SELECT * FROM cards WHERE id = ? AND article_id = ?",
                                    (cid_w, article_id),
                                ).fetchone()
                                grow_w = (
                                    conn_w.execute("SELECT * FROM figure_groups WHERE id = ?", (crow_w["group_id"],)).fetchone()
                                    if (crow_w and crow_w["group_id"])
                                    else None
                                )
                                if not crow_w or bool(crow_w["is_cover"]) or not grow_w or bool(grow_w["restored"]):
                                    ev_queue.put(("finished", cid_w, attempt_seq, {"_split": True, "outcome": "removed"}, ""))
                                    return
                                doc_nodes_w = (json.loads(arow_w["document_json"] or "{}")).get("content") or []
                                plan_w = inspect_card_split_prepare_plan(conn_w, crow_w, grow_w, doc_nodes_w)
                            finally:
                                conn_w.close()

                            if plan_w["action"] == "unchanged":
                                ev_queue.put(("finished", cid_w, attempt_seq, {"_split": True, "outcome": "unchanged"}, ""))
                                return
                            if plan_w["action"] == "manual_conflict":
                                ev_queue.put(
                                    (
                                        "finished",
                                        cid_w,
                                        attempt_seq,
                                        {"_split": True, "outcome": "manual_conflict", "conflictLang": plan_w["conflictLang"]},
                                        "",
                                    )
                                )
                                return

                            split_res = call_and_validate_card_prompt_split(
                                db=self.db,
                                client=client,
                                proj=plan_w["proj"],
                                locked_blueprint=plan_w["lockedBlueprint"],
                                instructions=split_instructions,
                                ip_rules=ip_rules,
                                on_event=self._make_call_logger(
                                    job_id=job_id,
                                    article_id=article_id,
                                    stage="cards",
                                    unit_id=cid_w,
                                ),
                            )
                            ev_queue.put(
                                (
                                    "finished",
                                    cid_w,
                                    attempt_seq,
                                    {
                                        "_split": True,
                                        "outcome": "prepared",
                                        "proj": plan_w["proj"],
                                        "validated": split_res["validated"],
                                        "manifest": split_res["manifest"],
                                        "missingLangs": plan_w["missingLangs"],
                                    },
                                    "",
                                )
                            )
                            return

                        res_w = self._generate_single_card_prompt(
                            client=client,
                            card_task=ct_snapshot,
                            article_title=article_title,
                            ip_rules=ip_rules,
                            avail_refs=avail_refs,
                            job_id=job_id,
                            article_id=article_id,
                        )
                        ev_queue.put(("finished", cid_w, attempt_seq, res_w, ""))
                    except (AIError, AIValidationError, SplitValidationError) as exc:
                        self.pipeline_logger.log(
                            "unit_failed",
                            job_id=job_id,
                            article_id=article_id,
                            stage="cards",
                            unit_id=cid_w,
                            model=model_name,
                            error_code=getattr(exc, "code", "AI_VALIDATION_ERROR"),
                            error_type=type(exc).__name__,
                            validation_field=getattr(exc, "field", getattr(exc, "field_path", "")),
                        )
                        ev_queue.put(("finished", cid_w, attempt_seq, None, str(exc)))
                    except HTTPException as exc:
                        detail_msg = exc.detail.get("message") if isinstance(exc.detail, dict) else str(exc.detail)
                        self.pipeline_logger.log(
                            "unit_failed",
                            job_id=job_id,
                            article_id=article_id,
                            stage="cards",
                            unit_id=cid_w,
                            model=model_name,
                            error_code=(exc.detail.get("code") if isinstance(exc.detail, dict) else "HTTP_ERROR"),
                            error_type=type(exc).__name__,
                        )
                        ev_queue.put(("finished", cid_w, attempt_seq, None, str(detail_msg)))
                    except Exception as exc:
                        self.pipeline_logger.log(
                            "unit_unexpected_error",
                            job_id=job_id,
                            article_id=article_id,
                            stage="cards",
                            unit_id=cid_w,
                            model=model_name,
                            error_code="UNEXPECTED_ERROR",
                            error_type=type(exc).__name__,
                        )
                        ev_queue.put(("finished", cid_w, attempt_seq, None, f"卡片提示词生成出现意外异常，请重试（任务号 {job_id}）。"))

                with ThreadPoolExecutor(max_workers=3) as pool:
                    remaining_workers = len(pending_cards)
                    for ct in pending_cards:
                        att_seq = int(ct.get("attemptSeq") or 1)
                        ct["attemptSeq"] = att_seq
                        ct["startedAt"] = None
                        pool.submit(gen_card_worker, copy.deepcopy(ct), att_seq)

                    while remaining_workers > 0:
                        ev = ev_queue.get()
                        if ev[0] == "started":
                            _, cid, att_seq, started_ts = ev
                            cmeta = (progress.get("cards") or {}).get(cid)
                            # 仅 pending 且同次尝试才写入 startedAt，完成/失败优先并忽略过期事件
                            if (
                                cmeta
                                and cmeta.get("status") == "pending"
                                and int(cmeta.get("attemptSeq") or 0) == att_seq
                                and not cmeta.get("startedAt")
                            ):
                                cmeta["startedAt"] = started_ts
                                self._save_progress(job_id, progress, status_val="running")
                            continue

                        _, cid, att_seq, res, err = ev
                        remaining_workers -= 1
                        if self._is_invalidated(job_id):
                            return
                        cmeta = (progress.get("cards") or {}).get(cid)
                        if not cmeta or int(cmeta.get("attemptSeq") or 0) != att_seq:
                            continue

                        # 分区正文卡分支：在旧拆卡与 UPDATE cards.prompt 之前独立处理并结束本分支
                        if job_reading_layout == "zh_then_en" and not cmeta.get("isCover"):
                            if res is None:
                                cmeta["status"] = "failed"
                                cmeta["error"] = err
                                self._save_progress(job_id, progress, status_val="running")
                                continue
                            split_outcome = res.get("outcome")
                            if split_outcome == "removed":
                                cmeta["status"] = "removed"
                                cmeta["error"] = ""
                            elif split_outcome == "unchanged":
                                cmeta["status"] = "done"
                                cmeta["error"] = ""
                            elif split_outcome == "manual_conflict":
                                cmeta["status"] = "done"
                                cmeta["error"] = ""
                                progress["warnings"].append(
                                    f"卡片「{cmeta.get('name') or cid[-4:]}」已存在人工单语图片或提示词，已保留未覆盖。"
                                )
                            else:
                                # 对中文单语文案执行非阻断 check_prose 提醒
                                zh_copy_items = [
                                    (f"{cid}:zh_{i}", str(ln["text"]))
                                    for i, ln in enumerate(res["validated"].get("copyZh") or [])
                                    if isinstance(ln, dict) and str(ln.get("text") or "").strip()
                                ]
                                if zh_copy_items:
                                    try:
                                        c_prose = check_chinese_nodes(zh_copy_items)
                                        for hi in c_prose.hard_issues:
                                            progress["warnings"].append(f"卡片 {cid[-4:]} 中文图文案文风提醒：{hi.message}")
                                    except ProseCheckError as exc:
                                        progress["warnings"].append(f"卡片 {cid[-4:]} 文风检查异常：{exc}")

                                commit_outcome = "updated"
                                recheck_action = ""
                                with self.db.transaction() as tx:
                                    jrow_w = tx.execute("SELECT invalidated FROM jobs WHERE id = ?", (job_id,)).fetchone()
                                    if not jrow_w or jrow_w["invalidated"]:
                                        return
                                    arow_w = tx.execute(
                                        "SELECT reading_layout, document_json FROM articles WHERE id = ?",
                                        (article_id,),
                                    ).fetchone()
                                    if not arow_w or str(arow_w["reading_layout"] or "paired") != "zh_then_en":
                                        return
                                    doc_nodes_now = (json.loads(arow_w["document_json"] or "{}")).get("content") or []
                                    now_ts = utc_now()
                                    commit_outcome, _info = commit_single_card_split_prompt_in_tx(
                                        tx,
                                        article_id=article_id,
                                        doc_nodes_now=doc_nodes_now,
                                        proj=res["proj"],
                                        validated=res["validated"],
                                        manifest=res["manifest"],
                                        missing_langs=res["missingLangs"],
                                        now=now_ts,
                                        check_manual_conflict=True,
                                        expected_shared_plan_version=cmeta.get("expectedSharedPlanVersion"),
                                        expected_variant_plan_versions=cmeta.get("expectedVariantPlanVersions"),
                                    )
                                    if commit_outcome == "updated":
                                        tx.execute(
                                            "UPDATE articles SET updated_at = ? WHERE id = ?",
                                            (now_ts, article_id),
                                        )
                                    elif commit_outcome in {"user_modified", "source_changed"}:
                                        # P2-2: 丢弃旧结果后在同一短事务内重检活跃卡真实就绪度，严禁盲标 done
                                        crow_chk = tx.execute(
                                            "SELECT * FROM cards WHERE id = ? AND article_id = ?",
                                            (cid, article_id),
                                        ).fetchone()
                                        grow_chk = (
                                            tx.execute(
                                                "SELECT * FROM figure_groups WHERE id = ?",
                                                (crow_chk["group_id"],),
                                            ).fetchone()
                                            if (crow_chk and crow_chk["group_id"])
                                            else None
                                        )
                                        if not crow_chk or bool(crow_chk["is_cover"]) or not grow_chk or bool(grow_chk["restored"]):
                                            recheck_action = "removed"
                                        else:
                                            plan_chk = inspect_card_split_prepare_plan(tx, crow_chk, grow_chk, doc_nodes_now)
                                            recheck_action = str(plan_chk.get("action") or "prepare")

                                if commit_outcome == "removed" or recheck_action == "removed":
                                    cmeta["status"] = "removed"
                                    cmeta["error"] = ""
                                elif commit_outcome in {"user_modified", "source_changed"}:
                                    if recheck_action == "unchanged":
                                        cmeta["status"] = "done"
                                        cmeta["error"] = ""
                                    elif recheck_action == "manual_conflict":
                                        cmeta["status"] = "done"
                                        cmeta["error"] = ""
                                        progress["warnings"].append(
                                            f"卡片「{cmeta.get('name') or cid[-4:]}」已存在人工单语变体，已保留未覆盖，请核对。"
                                        )
                                    else:
                                        cmeta["status"] = "failed"
                                        cmeta["error"] = "设计已变更，旧结果未采用，请按最新设计重试"
                                elif commit_outcome == "manual_conflict":
                                    cmeta["status"] = "done"
                                    cmeta["error"] = ""
                                    progress["warnings"].append(
                                        f"卡片「{cmeta.get('name') or cid[-4:]}」已存在人工单语变体，已保留未覆盖。"
                                    )
                                else:
                                    cmeta["status"] = "done"
                                    cmeta["error"] = ""

                            active_vals = [v for v in (progress.get("cards") or {}).values() if v.get("status") != "removed"]
                            done_cnt_now = sum(1 for v in active_vals if v.get("status") == "done")
                            _set_step(
                                progress,
                                "cards",
                                result_text=f"提示词已就绪 {done_cnt_now}/{len(active_vals)}（含封面）",
                            )
                            self._save_progress(job_id, progress, status_val="running")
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

                        # 检查是否因双语容量超限请求拆图（封面禁止拆分；超限/无可区分拆分子任务/空提示词不得标为成功）
                        gid = cmeta.get("groupId")
                        if res.get("splitNeeded"):
                            if cmeta.get("isCover") or not gid:
                                err_msg = "封面卡不支持拆图，请精简标题文案后重试。"
                                cmeta["status"] = "failed"
                                cmeta["error"] = err_msg
                                with self.db.transaction() as conn:
                                    conn.execute(
                                        "UPDATE cards SET state = 'failed', updated_at = ? WHERE id = ?",
                                        (utc_now(), cid),
                                    )
                                self._save_progress(job_id, progress, status_val="running")
                                continue

                            splits_map = progress.setdefault("groupSplits", {})
                            used_splits = int(splits_map.get(gid, 0))
                            if used_splits < MAX_SPLIT_RETRIES:
                                split_tasks = self._split_card_in_group(
                                    job_id,
                                    article_id,
                                    gid,
                                    cid,
                                    str(res.get("splitReason") or "双语文案超量"),
                                    orig_meta=cmeta,
                                )
                                if split_tasks:
                                    splits_map[gid] = used_splits + 1
                                    for st in split_tasks:
                                        prev_seq = int((progress["cards"].get(st["cardId"]) or {}).get("attemptSeq") or 0)
                                        progress["cards"][st["cardId"]] = {
                                            **st,
                                            "attemptSeq": prev_seq + 1,
                                            "startedAt": None,
                                            "status": "pending",
                                            "error": "",
                                        }
                                    newly_split_any = True
                                    self._save_progress(job_id, progress, status_val="running")
                                    continue
                                err_msg = "该卡已无可区分的拆分子任务，请手工精简文案或点击「恢复本组原文」。"
                            else:
                                err_msg = f"图组已达拆图上限（{MAX_SPLIT_RETRIES} 次）仍需拆分，请精简文案或点击「恢复本组原文」。"
                                progress["warnings"].append(
                                    f"图组 {gid} 拆图次数已达上限（{MAX_SPLIT_RETRIES} 次），该卡已标记失败供精简或恢复原文。"
                                )

                            cmeta["status"] = "failed"
                            cmeta["error"] = err_msg
                            with self.db.transaction() as conn:
                                conn.execute(
                                    "UPDATE cards SET state = 'failed', updated_at = ? WHERE id = ?",
                                    (utc_now(), cid),
                                )
                            self._save_progress(job_id, progress, status_val="running")
                            continue

                        prompt_text = str(res.get("prompt") or "").strip()
                        if not prompt_text:
                            cmeta["status"] = "failed"
                            cmeta["error"] = "模型返回空提示词，未标记为就绪，请重试此卡或手动编辑。"
                            with self.db.transaction() as conn:
                                conn.execute(
                                    "UPDATE cards SET state = 'failed', updated_at = ? WHERE id = ?",
                                    (utc_now(), cid),
                                )
                            self._save_progress(job_id, progress, status_val="running")
                            continue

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

                        # 写回卡片完整提示词（事务内核对 job 未失效、活跃组未恢复、plan_version 未被作者修改）
                        card_write_outcome = "updated"
                        with self.db.transaction() as conn:
                            jrow_w = conn.execute("SELECT invalidated FROM jobs WHERE id = ?", (job_id,)).fetchone()
                            if not jrow_w or jrow_w["invalidated"]:
                                return
                            crow_w = conn.execute(
                                "SELECT id, group_id, is_cover, plan_version, name FROM cards WHERE id = ? AND article_id = ?",
                                (cid, article_id),
                            ).fetchone()
                            if not crow_w:
                                card_write_outcome = "removed"
                            elif not crow_w["is_cover"] and crow_w["group_id"]:
                                grow_w = conn.execute(
                                    "SELECT restored FROM figure_groups WHERE id = ? AND article_id = ?",
                                    (crow_w["group_id"], article_id),
                                ).fetchone()
                                if not grow_w or grow_w["restored"]:
                                    card_write_outcome = "removed"
                            if card_write_outcome == "updated":
                                expected_pv = int(cmeta.get("expectedPlanVersion", 1))
                                if int(crow_w["plan_version"]) != expected_pv:
                                    card_write_outcome = "user_modified"
                                else:
                                    final_ref_ids = [r for r in (res.get("refIds") or []) if r in IP_ASSET_WHITELIST]
                                    if not final_ref_ids and cmeta.get("roles"):
                                        final_ref_ids = [r for r in cmeta["roles"] if r in IP_ASSET_WHITELIST]
                                    final_ratio = (
                                        "2.35:1"
                                        if cmeta.get("isCover")
                                        else ("1024x2320" if cmeta.get("cardType") == "comic" else (res.get("ratio") or "2:3"))
                                    )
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
                                            prompt_text,
                                            utc_now(),
                                            cid,
                                        ),
                                    )
                                    conn.execute(
                                        "UPDATE articles SET updated_at = ? WHERE id = ?",
                                        (utc_now(), article_id),
                                    )
                        if card_write_outcome == "removed":
                            cmeta["status"] = "removed"
                            cmeta["error"] = ""
                        elif card_write_outcome == "user_modified":
                            cmeta["status"] = "done"
                            cmeta["error"] = ""
                            progress["warnings"].append(
                                f"卡片「{cmeta.get('name') or cid[-4:]}」在后台生成期间已由你手动修改，已保留你的方案未覆盖。"
                            )
                        else:
                            cmeta["status"] = "done"
                            cmeta["error"] = ""
                            progress["warnings"].extend(res.get("warnings") or [])
                        active_vals = [v for v in (progress.get("cards") or {}).values() if v.get("status") != "removed"]
                        done_cnt_now = sum(1 for v in active_vals if v.get("status") == "done")
                        _set_step(
                            progress,
                            "cards",
                            result_text=f"提示词已就绪 {done_cnt_now}/{len(active_vals)}（含封面）",
                        )
                        self._save_progress(job_id, progress, status_val="running")

                if not newly_split_any:
                    break

            if self._is_invalidated(job_id):
                return

            # 最终检查：按真实活跃图组与拆卡后的 card_ids_json 复查节奏与诊断（绝不再调用全文模型）
            finish_started = time.perf_counter()
            split_count = sum(int(v) for v in (progress.get("groupSplits") or {}).values())
            conn_fin = self.db.connect()
            try:
                live_bundle = load_article_bundle(conn_fin, article_id)
                live_doc_content = (live_bundle["article"]["document"] or {}).get("content") or []
                live_pacing = inspect_live_pacing(
                    live_doc_content,
                    live_bundle["groups"],
                    live_bundle["cards"],
                    ratio_reason=str(progress.get("planRatioReason") or ""),
                )
            finally:
                conn_fin.close()

            progress["pacingIssues"] = live_pacing["issues"]
            final_body_cards = live_pacing["finalBodyCards"]
            diag = progress.setdefault("diagnostics", {})
            diag["totalCjk"] = live_pacing["totalCjk"]
            diag["convertedCjk"] = live_pacing["convertedCjk"]
            diag["convertedRatio"] = live_pacing["convertedRatio"]
            diag["groupCount"] = live_pacing["groupCount"]
            diag["finalBodyCards"] = final_body_cards
            diag["splitCount"] = split_count

            active_card_list = [c for c in (progress.get("cards") or {}).values() if c.get("status") != "removed"]
            done_card_cnt = sum(1 for c in active_card_list if c.get("status") == "done")
            any_card_failed = any(c.get("status") != "done" for c in active_card_list)
            if any_card_failed:
                _set_step(
                    progress,
                    "cards",
                    state="failed",
                    duration_ms=int((time.perf_counter() - stage_started) * 1000),
                    result_text=f"提示词已就绪 {done_card_cnt}/{len(active_card_list)}，部分失败可单项重试",
                    mark_finish=True,
                )
                _set_step(
                    progress,
                    "finish",
                    state="failed",
                    duration_ms=int((time.perf_counter() - finish_started) * 1000),
                    result_text=f"已完成 {done_card_cnt}/{len(active_card_list)} 张，可重试失败卡片",
                    mark_finish=True,
                )
                self.pipeline_logger.log(
                    "stage_end",
                    job_id=job_id,
                    article_id=article_id,
                    stage="cards",
                    model=model_name,
                    status="partial_failed",
                    error_code="CARD_PROMPT_FAILED",
                    final_card_count=final_body_cards,
                    split_count=split_count,
                    pacing_issue_count=len(live_pacing["issues"]),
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
                _set_step(
                    progress,
                    "cards",
                    state="done",
                    duration_ms=int((time.perf_counter() - stage_started) * 1000),
                    result_text=f"提示词已就绪 {done_card_cnt}/{len(active_card_list)}（含封面）",
                    mark_finish=True,
                )
                _set_step(
                    progress,
                    "finish",
                    state="done",
                    duration_ms=int((time.perf_counter() - finish_started) * 1000),
                    result_text=f"正文和 {done_card_cnt} 张卡的提示词已就绪",
                    mark_finish=True,
                )
                self.pipeline_logger.log(
                    "stage_end",
                    job_id=job_id,
                    article_id=article_id,
                    stage="cards",
                    model=model_name,
                    status="ok",
                    final_card_count=final_body_cards,
                    split_count=split_count,
                    pacing_issue_count=len(live_pacing["issues"]),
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
            arow = conn.execute("SELECT title, title_en, document_json FROM articles WHERE id = ?", (crow["article_id"],)).fetchone()
            grow = (
                conn.execute("SELECT * FROM figure_groups WHERE id = ?", (crow["group_id"],)).fetchone()
                if crow["group_id"]
                else None
            )
            sibling_rows = (
                conn.execute(
                    "SELECT id, name, card_type, visual_mode, summary FROM cards WHERE group_id = ? AND id != ? ORDER BY card_number ASC",
                    (crow["group_id"], card_id),
                ).fetchall()
                if crow["group_id"]
                else []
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

        chapter = None
        prev_para = None
        next_para = None
        if arow and grow:
            try:
                doc_nodes = (json.loads(arow["document_json"] or "{}")).get("content") or []
            except Exception:
                doc_nodes = []
            slot_idx = next(
                (
                    i
                    for i, n in enumerate(doc_nodes)
                    if n.get("type") == "figureGroupSlot" and (n.get("attrs") or {}).get("groupId") == grow["id"]
                ),
                -1,
            )
            if slot_idx >= 0:
                chapter = next(
                    (_extract_node_zh_en(doc_nodes[i]) for i in range(slot_idx - 1, -1, -1) if doc_nodes[i].get("type") == "bilingualHeading"),
                    None,
                )
                prev_para, next_para = _extract_surrounding_paragraphs(doc_nodes, slot_idx, slot_idx)

        sibling_cards = [
            {
                "name": s["name"],
                "type": s["card_type"],
                "mode": s["visual_mode"] if "visual_mode" in s.keys() else None,
                "goal": (s["summary"] or "")[:120],
            }
            for s in sibling_rows
        ]
        cur_visual_mode = crow["visual_mode"] if "visual_mode" in crow.keys() else None

        payload = {
            "targetId": card_id,
            "target": {
                "cardType": crow["card_type"],
                "visualMode": None if crow["is_cover"] else cur_visual_mode,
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
                "chapter": chapter,
                "after": [grow["after_zh"], grow["after_en"]] if grow else [],
                "prevParagraph": prev_para,
                "nextParagraph": next_para,
                "siblingCards": sibling_cards,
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
                    d,
                    expected_target_id=card_id,
                    available_refs=avail_ref_ids,
                    expected_card_type="cover" if crow["is_cover"] else effective_card_type,
                ),
                max_output_tokens=4096,
                retry_on_truncate=True,
            )
        except (AIError, AIValidationError) as exc:
            raise HTTPException(
                status_code=status.HTTP_502_BAD_GATEWAY,
                detail={"code": "AI_SUGGEST_FAILED", "message": f"单卡改图建议生成失败：{exc}"},
            ) from None

        rep = res.get("replacement")
        warnings = list(res.get("warnings") or [])
        change_summary = str(res.get("changeSummary") or "").strip()
        if rep is not None and (bool(rep.get("splitNeeded")) or not str(rep.get("prompt") or "").strip()):
            # 单卡修改建议拆图或返回空提示词时，强制置 replacement=null，绝不覆盖已有卡片
            if not change_summary:
                change_summary = "当前卡片信息过载，建议拆分成多张图或精简后再修改；已保留原方案未覆盖。"
            split_tip = "单卡局部修改不会自动拆图或覆盖原卡，请先精简文案、调整选段范围或恢复本组原文后重新规划。"
            if split_tip not in warnings:
                warnings.append(split_tip)
            return {
                "targetId": card_id,
                "changeSummary": change_summary,
                "replacement": None,
                "warnings": warnings,
            }

        return {
            "targetId": card_id,
            "changeSummary": change_summary,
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
            "warnings": warnings,
        }
