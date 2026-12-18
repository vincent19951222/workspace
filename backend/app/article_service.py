"""稿件、恢复点、图组与卡片核心领域服务（保证修订号锁与事务一致性）。"""

from __future__ import annotations

import json
import re
import shutil
import sqlite3
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from fastapi import HTTPException, status

from .assets_service import store_validated_image
from .config import IP_ASSET_WHITELIST, Settings
from .db import Database, utc_now
from .image_gen_service import format_generation_record
from .importers.parser import ImportResult, make_bilingual_pair
from .serializer.document import (
    SerializedArticle,
    has_meaningful_body_content,
    inline_nodes_to_plain,
    serialize_article,
)
from .wechat_config_service import resolve_effective_wechat_config


def _slugify(title: str) -> str:
    ascii_part = re.sub(r"[^a-zA-Z0-9]+", "-", title).strip("-").lower()
    if len(ascii_part) >= 4:
        return ascii_part[:40]
    return f"hit-{uuid.uuid4().hex[:8]}"


def _default_cover_prompt(title: str, title_en: str) -> str:
    en_part = f" / {title_en}" if title_en else ""
    return (
        f"生成一张 16:9 横版公众号封面母图（所有人物面部与文字严格落在纵向 15%～85% 的 2.35:1 安全区内）。"
        f"参考图 1 为老师傅，参考图 2 为小机器人（保持 40% 桌面身高比例），参考图 3 锁定暖色手绘线稿与柔和阴影。"
        f"中央留白区用清晰粗体逐字写标题「{title}{en_part}」，背景为医院信息科工作台，不添加水印或多余文字。"
    )


def _default_card_prompt(card_type: str, plain_text: str, note: str) -> str:
    excerpt = plain_text.strip()[:260]
    if card_type == "comic":
        return (
            "生成一张 1024×2320 单列四格竖排漫画（四个等宽 16:9 横格、三条细缝，不要做成 2×2）。"
            "参考图 1 老师傅，参考图 2 小机器人（同场保持 40% 身高比例），暖色手绘风格。"
            f"逐格拆解核心现场问题并写精简双语对白，避免气泡遮脸。依据内容：{excerpt}"
            + (f"\n补充要求：{note}" if note else "")
        )
    return (
        "生成一张 2:3 竖版双语知识卡。暖白底、细线、柔和阴影，手机端无需放大即可清晰阅读。"
        "顶部给出中英主结论，中部用结构化图示与标签逐项中英就近配对，保留精确技术符号与限定条件，不添加水印。"
        f"依据内容：{excerpt}"
        + (f"\n补充要求：{note}" if note else "")
    )


def _card_row_to_dict(row: sqlite3.Row) -> dict[str, Any]:
    row_keys = set(row.keys())
    return {
        "id": row["id"],
        "article_id": row["article_id"],
        "group_id": row["group_id"],
        "is_cover": bool(row["is_cover"]),
        "card_number": int(row["card_number"]),
        "card_type": row["card_type"],
        "visual_mode": row["visual_mode"] if "visual_mode" in row_keys else None,
        "name": row["name"],
        "summary": row["summary"],
        "caption_zh": row["caption_zh"],
        "caption_en": row["caption_en"],
        "copy_items": json.loads(row["copy_json"] or "[]"),
        "ref_ids": json.loads(row["ref_ids_json"] or "[]"),
        "ratio": row["ratio"],
        "prompt": row["prompt"],
        "asset_id": row["asset_id"],
        "state": row["state"],
        "source_revision": int(row["source_revision"]),
        "plan_version": int(row["plan_version"]),
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
    }


def _group_row_to_dict(row: sqlite3.Row) -> dict[str, Any]:
    return {
        "id": row["id"],
        "article_id": row["article_id"],
        "source_pair_ids": json.loads(row["source_pair_ids_json"] or "[]"),
        "source_nodes": json.loads(row["source_nodes_json"] or "[]"),
        "after_zh": row["after_zh"],
        "after_en": row["after_en"],
        "card_ids": json.loads(row["card_ids_json"] or "[]"),
        "restored": bool(row["restored"]),
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
    }


def _asset_row_to_dict(row: sqlite3.Row) -> dict[str, Any]:
    return {
        "id": row["id"],
        "article_id": row["article_id"],
        "card_id": row["card_id"],
        "plan_version": int(row["plan_version"]),
        "kind": row["kind"],
        "mime_type": row["mime_type"],
        "width": int(row["width"]),
        "height": int(row["height"]),
        "orig_size": int(row["orig_size"]),
        "compressed_size": int(row["compressed_size"]),
        "sha256": row["sha256"],
        "orig_rel_path": row["orig_rel_path"],
        "compressed_rel_path": row["compressed_rel_path"],
        "url": f"/api/assets/{row['id']}?variant=compressed",
        "orig_url": f"/api/assets/{row['id']}?variant=orig",
        "created_at": row["created_at"],
    }


def load_article_bundle(conn: sqlite3.Connection, article_id: str) -> dict[str, Any]:
    row = conn.execute("SELECT * FROM articles WHERE id = ?", (article_id,)).fetchone()
    if not row:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail={"code": "ARTICLE_NOT_FOUND", "message": "稿件不存在"})

    raw_row = conn.execute("SELECT * FROM raw_inputs WHERE article_id = ?", (article_id,)).fetchone()
    group_rows = conn.execute("SELECT * FROM figure_groups WHERE article_id = ? ORDER BY created_at ASC", (article_id,)).fetchall()
    card_rows = conn.execute("SELECT * FROM cards WHERE article_id = ? ORDER BY is_cover DESC, card_number ASC", (article_id,)).fetchall()
    asset_rows = conn.execute("SELECT * FROM assets WHERE article_id = ?", (article_id,)).fetchall()
    snap_count = conn.execute(
        "SELECT COUNT(*) FROM recovery_snapshots WHERE article_id = ?", (article_id,)
    ).fetchone()[0]
    latest_push = conn.execute(
        "SELECT * FROM pushes WHERE article_id = ? ORDER BY created_at DESC LIMIT 1", (article_id,)
    ).fetchone()
    active_job = conn.execute(
        "SELECT * FROM jobs WHERE article_id = ? AND invalidated = 0 AND status IN ('queued','running','partial_failed') ORDER BY created_at DESC LIMIT 1",
        (article_id,),
    ).fetchone()
    latest_completed_job = conn.execute(
        "SELECT id, progress_json, updated_at FROM jobs WHERE article_id = ? AND invalidated = 0 AND status = 'completed' ORDER BY created_at DESC LIMIT 1",
        (article_id,),
    ).fetchone()
    latest_layout_summary: dict[str, Any] | None = None
    if latest_completed_job:
        try:
            comp_prog = json.loads(latest_completed_job["progress_json"] or "{}")
            latest_layout_summary = {
                "jobId": str(latest_completed_job["id"]),
                "layoutRevision": comp_prog.get("layoutRevision"),
                "pacingIssues": comp_prog.get("pacingIssues") or [],
                "review": comp_prog.get("review") or {"attempted": False, "result": "not_needed"},
                "diagnostics": comp_prog.get("diagnostics") or {},
                "steps": [
                    {
                        "id": str(s.get("id") or ""),
                        "state": str(s.get("state") or "pending"),
                        "durationMs": s.get("durationMs"),
                        "resultText": str(s.get("resultText") or ""),
                    }
                    for s in (comp_prog.get("steps") or [])
                    if isinstance(s, dict)
                ],
                "completedAt": str(latest_completed_job["updated_at"]),
            }
        except ValueError:
            latest_layout_summary = None
    gen_rows = conn.execute(
        """
        SELECT g.*
        FROM image_generations g
        INNER JOIN (
            SELECT card_id, MAX(created_at) AS max_created
            FROM image_generations
            WHERE article_id = ?
            GROUP BY card_id
        ) latest
        ON g.card_id = latest.card_id AND g.created_at = latest.max_created
        WHERE g.article_id = ?
        ORDER BY g.created_at DESC
        """,
        (article_id, article_id),
    ).fetchall()
    latest_generations: dict[str, sqlite3.Row] = {}
    for grow in gen_rows:
        cid = str(grow["card_id"])
        if cid not in latest_generations:
            latest_generations[cid] = grow

    article = {
        "id": row["id"],
        "slug": row["slug"],
        "revision": int(row["revision"]),
        "title": row["title"],
        "title_en": row["title_en"],
        "author": row["author"],
        "digest": row["digest"],
        "document": json.loads(row["document_json"]),
        "cover_card_id": row["cover_card_id"],
        "status": row["status"],
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
    }
    groups = {g["id"]: _group_row_to_dict(g) for g in group_rows}
    cards = {c["id"]: _card_row_to_dict(c) for c in card_rows}
    assets = {a["id"]: _asset_row_to_dict(a) for a in asset_rows}

    return {
        "article": article,
        "groups": groups,
        "cards": cards,
        "assets": assets,
        "warnings": json.loads(raw_row["warnings_json"]) if raw_row else [],
        "missing_images": json.loads(raw_row["missing_images_json"]) if raw_row else [],
        "snapshot_count": int(snap_count),
        "latest_push": dict(latest_push) if latest_push else None,
        "active_job": dict(active_job) if active_job else None,
        "latest_layout_summary": latest_layout_summary,
        "latest_generations": latest_generations,
    }


def format_bundle_latest_generations(bundle: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """将 load_article_bundle 中的 latest_generations 格式化为按 cardId 索引的字典。"""
    assets = bundle["assets"]
    cards = bundle["cards"]
    latest_gens = bundle.get("latest_generations") or {}
    out: dict[str, dict[str, Any]] = {}
    for cid, grow in latest_gens.items():
        card = cards.get(cid)
        if not card:
            continue
        out[cid] = format_generation_record(
            grow,
            asset_row=assets.get(grow["asset_id"]) if grow["asset_id"] else None,
            card_asset_id=card["asset_id"],
            card_plan_version=card["plan_version"],
        )
    return out


def evaluate_preflight(
    bundle: dict[str, Any],
    assets_dir: Path,
) -> tuple[SerializedArticle, list[dict[str, Any]]]:
    """统一送稿预检评估（/preflight 与实际微信送稿共用，保持口径严格一致）。"""
    art = bundle["article"]
    latest_gens = format_bundle_latest_generations(bundle)
    preview_ser = serialize_article(
        article=art,
        groups=bundle["groups"],
        cards=bundle["cards"],
        assets=bundle["assets"],
        assets_dir=assets_dir,
        mode="preview",
        latest_generations=latest_gens,
    )
    issues: list[dict[str, Any]] = []
    if not art["title"].strip():
        issues.append({"kind": "meta", "field": "title", "message": "文章标题为空"})
    if not art["author"].strip():
        issues.append({"kind": "meta", "field": "author", "message": "文章署名为空"})
    if not art["digest"].strip():
        issues.append({"kind": "meta", "field": "digest", "message": "文章摘要为空"})
    if not has_meaningful_body_content(preview_ser):
        issues.append({"kind": "meta", "field": "body", "message": "正文为空"})
    active_job = bundle.get("active_job")
    if active_job and active_job.get("status") in ("queued", "running"):
        issues.append({"kind": "job", "jobId": active_job["id"], "message": "仍有后台排版任务执行中"})
    issues.extend(preview_ser.unresolved)
    return preview_ser, issues


def format_article_api_response(bundle: dict[str, Any]) -> dict[str, Any]:
    art = bundle["article"]
    assets = bundle["assets"]
    latest_gens = bundle.get("latest_generations") or {}
    cards_out = []
    for c in bundle["cards"].values():
        a = assets.get(c["asset_id"]) if c.get("asset_id") else None
        grow = latest_gens.get(c["id"])
        latest_gen_dict = (
            format_generation_record(
                grow,
                asset_row=assets.get(grow["asset_id"]) if grow["asset_id"] else None,
                card_asset_id=c["asset_id"],
                card_plan_version=c["plan_version"],
            )
            if grow is not None
            else None
        )
        cards_out.append(
            {
                "id": c["id"],
                "articleId": c["article_id"],
                "groupId": c["group_id"],
                "isCover": c["is_cover"],
                "cardNumber": c["card_number"],
                "cardType": c["card_type"],
                "visualMode": c.get("visual_mode"),
                "name": c["name"],
                "summary": c["summary"],
                "captionZh": c["caption_zh"],
                "captionEn": c["caption_en"],
                "copyItems": c["copy_items"],
                "refIds": c["ref_ids"],
                "ratio": c["ratio"],
                "prompt": c["prompt"],
                "assetId": c["asset_id"],
                "imageUrl": a["url"] if a else None,
                "origImageUrl": a["orig_url"] if a else None,
                "state": c["state"],
                "sourceRevision": c["source_revision"],
                "planVersion": c["plan_version"],
                "updatedAt": c["updated_at"],
                "latestGeneration": latest_gen_dict,
            }
        )
    groups_out = [
        {
            "id": g["id"],
            "articleId": g["article_id"],
            "sourcePairIds": g["source_pair_ids"],
            "sourceNodes": g["source_nodes"],
            "afterZh": g["after_zh"],
            "afterEn": g["after_en"],
            "cardIds": g["card_ids"],
            "restored": g["restored"],
        }
        for g in bundle["groups"].values()
        if not g["restored"]
    ]
    latest_push_dict = None
    if bundle["latest_push"]:
        lp = bundle["latest_push"]
        latest_push_dict = {
            "id": lp["id"],
            "operationId": lp["operation_id"],
            "articleId": lp["article_id"],
            "articleRevision": int(lp["article_revision"]),
            "stage": lp["stage"],
            "status": lp["status"],
            "wechatMediaId": lp["wechat_media_id"],
            "readbackStatus": lp["readback_status"],
            "errorMessage": lp["error_message"],
            "createdAt": lp["created_at"],
            "updatedAt": lp["updated_at"],
        }
    return {
        "id": art["id"],
        "slug": art["slug"],
        "revision": art["revision"],
        "title": art["title"],
        "titleEn": art["title_en"],
        "author": art["author"],
        "digest": art["digest"],
        "document": art["document"],
        "coverCardId": art["cover_card_id"],
        "status": art["status"],
        "createdAt": art["created_at"],
        "updatedAt": art["updated_at"],
        "groups": groups_out,
        "cards": cards_out,
        "warnings": bundle["warnings"],
        "missingImages": bundle["missing_images"],
        "snapshotCount": bundle["snapshot_count"],
        "latestPush": latest_push_dict,
        "activeJob": bundle["active_job"],
        "latestLayoutSummary": bundle.get("latest_layout_summary"),
    }


def _check_revision(conn: sqlite3.Connection, article_id: str, expected_revision: int) -> sqlite3.Row:
    row = conn.execute("SELECT * FROM articles WHERE id = ?", (article_id,)).fetchone()
    if not row:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail={"code": "ARTICLE_NOT_FOUND", "message": "稿件不存在"})
    current = int(row["revision"])
    if current != expected_revision:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={
                "code": "REVISION_CONFLICT",
                "message": f"稿件已在其他窗口更新（当前版本 v{current}，你提交的是 v{expected_revision}）。已保留你的本地内容，请刷新核对后再保存。",
                "currentRevision": current,
                "expectedRevision": expected_revision,
                "updatedAt": row["updated_at"],
            },
        )
    return row


def save_recovery_snapshot(
    conn: sqlite3.Connection,
    settings: Settings,
    article_id: str,
    *,
    reason: str,
    trigger_kind: str = "milestone",
    merge_auto_seconds: int = 120,
) -> str | None:
    """在当前稿件状态上记录恢复点。

    - 不复制图片文件，只保存当前文档、图组与卡片元数据引用；
    - 连续普通自动保存按时间窗口合并；
    - 与最近一个恢复点内容完全相同时跳过；
    - 每篇严格最多保留 max_recovery_snapshots (5) 个，超出淘汰最早。
    """
    bundle = load_article_bundle(conn, article_id)
    art = bundle["article"]
    doc_json = json.dumps(art["document"], ensure_ascii=False, sort_keys=True)
    groups_json = json.dumps(list(bundle["groups"].values()), ensure_ascii=False, sort_keys=True)
    cards_json = json.dumps(list(bundle["cards"].values()), ensure_ascii=False, sort_keys=True)
    now = utc_now()

    latest = conn.execute(
        "SELECT * FROM recovery_snapshots WHERE article_id = ? ORDER BY created_at DESC LIMIT 1",
        (article_id,),
    ).fetchone()
    if latest:
        same_content = (
            latest["title"] == art["title"]
            and latest["title_en"] == art["title_en"]
            and latest["document_json"] == doc_json
            and latest["groups_json"] == groups_json
            and latest["cards_json"] == cards_json
        )
        if same_content:
            return None

        if trigger_kind == "auto" and latest["trigger_kind"] == "auto":
            try:
                prev_dt = datetime.fromisoformat(latest["created_at"])
                cur_dt = datetime.now(timezone.utc)
                if (cur_dt - prev_dt).total_seconds() < merge_auto_seconds:
                    conn.execute(
                        """
                        UPDATE recovery_snapshots
                        SET revision = ?, reason = ?, title = ?, title_en = ?, author = ?, digest = ?,
                            document_json = ?, groups_json = ?, cards_json = ?, created_at = ?
                        WHERE id = ?
                        """,
                        (
                            art["revision"],
                            reason,
                            art["title"],
                            art["title_en"],
                            art["author"],
                            art["digest"],
                            doc_json,
                            groups_json,
                            cards_json,
                            now,
                            latest["id"],
                        ),
                    )
                    return str(latest["id"])
            except ValueError:
                pass

    snap_id = f"snap_{uuid.uuid4().hex[:10]}"
    conn.execute(
        """
        INSERT INTO recovery_snapshots (
            id, article_id, revision, reason, trigger_kind, title, title_en, author, digest,
            document_json, groups_json, cards_json, created_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            snap_id,
            article_id,
            art["revision"],
            reason,
            trigger_kind,
            art["title"],
            art["title_en"],
            art["author"],
            art["digest"],
            doc_json,
            groups_json,
            cards_json,
            now,
        ),
    )

    # 严格裁剪至最多 5 个恢复点（按时间倒序保留最新 5 个）
    stale_rows = conn.execute(
        """
        SELECT id FROM recovery_snapshots
        WHERE article_id = ?
        ORDER BY created_at DESC, rowid DESC
        LIMIT -1 OFFSET ?
        """,
        (article_id, settings.max_recovery_snapshots),
    ).fetchall()
    for srow in stale_rows:
        conn.execute("DELETE FROM recovery_snapshots WHERE id = ?", (srow["id"],))
    return snap_id


def create_article_from_import(
    db: Database,
    settings: Settings,
    imp: ImportResult,
    *,
    source_type: str,
    filename: str = "",
    author: str | None = None,
) -> dict[str, Any]:
    article_id = f"art_{uuid.uuid4().hex[:10]}"
    cover_card_id = f"card_{uuid.uuid4().hex[:10]}"
    slug = _slugify(imp.title)
    now = utc_now()
    final_author = (author or "").strip() or resolve_effective_wechat_config(db, settings).default_author
    doc_copy = json.loads(json.dumps(imp.document, ensure_ascii=False))

    with db.transaction() as conn:
        # 1. 先创建文章主记录与默认封面卡
        conn.execute(
            """
            INSERT INTO articles (
                id, slug, revision, title, title_en, author, digest,
                document_json, cover_card_id, status, created_at, updated_at
            ) VALUES (?, ?, 1, ?, ?, ?, ?, ?, ?, 'editing', ?, ?)
            """,
            (
                article_id,
                slug,
                imp.title,
                imp.title_en,
                final_author,
                imp.snippet[:80],
                json.dumps(doc_copy, ensure_ascii=False),
                cover_card_id,
                now,
                now,
            ),
        )

        # 2. 若 Word 文档内嵌图片，校验并入库资产，回填对应 originalImage 节点的 assetId
        if imp.embedded_images:
            node_to_asset: dict[str, str] = {}
            for emb in imp.embedded_images:
                try:
                    stored = store_validated_image(
                        conn,
                        settings,
                        article_id=article_id,
                        raw_bytes=emb.data,
                        kind="original_image",
                    )
                    node_to_asset[emb.node_id] = stored["id"]
                except Exception as exc:
                    imp.warnings.append(f"Word 内嵌图片 {emb.filename} 无法入库（{exc}），已标记为待补图。")
            for node in doc_copy.get("content") or []:
                if node.get("type") == "originalImage":
                    nid = (node.get("attrs") or {}).get("id")
                    if nid in node_to_asset:
                        node["attrs"]["assetId"] = node_to_asset[nid]
                        node["attrs"]["missing"] = False
                    elif not node["attrs"].get("assetId"):
                        node["attrs"]["missing"] = True
            conn.execute(
                "UPDATE articles SET document_json = ? WHERE id = ?",
                (json.dumps(doc_copy, ensure_ascii=False), article_id),
            )

        # 3. 写入永不覆写的只读 raw_input
        conn.execute(
            """
            INSERT INTO raw_inputs (
                article_id, source_type, filename, raw_text,
                warnings_json, missing_images_json, document_json, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                article_id,
                source_type,
                filename,
                imp.raw_text,
                json.dumps(imp.warnings, ensure_ascii=False),
                json.dumps(imp.missing_images, ensure_ascii=False),
                json.dumps(doc_copy, ensure_ascii=False),
                now,
            ),
        )

        # 4. 创建默认独立封面卡片（card_number = 0）
        conn.execute(
            """
            INSERT INTO cards (
                id, article_id, group_id, is_cover, card_number, card_type,
                name, summary, caption_zh, caption_en, copy_json, ref_ids_json,
                ratio, prompt, asset_id, state, source_revision, plan_version,
                created_at, updated_at
            ) VALUES (?, ?, NULL, 1, 0, 'cover', '公众号封面', ?, ?, ?, ?, ?, '2.35:1', ?, NULL, 'pending', 1, 1, ?, ?)
            """,
            (
                cover_card_id,
                article_id,
                imp.title,
                imp.title,
                imp.title_en,
                json.dumps([[imp.title, imp.title_en]], ensure_ascii=False),
                json.dumps(["elder", "robot", "sheet"], ensure_ascii=False),
                _default_cover_prompt(imp.title, imp.title_en),
                now,
                now,
            ),
        )

        bundle = load_article_bundle(conn, article_id)
        return format_article_api_response(bundle)


def _classify_card_summary_state(
    card_row: sqlite3.Row,
    gen_row: sqlite3.Row | None,
    valid_asset_ids: set[str],
) -> tuple[str, bool, bool, bool, bool]:
    """返回 (card_state_key, is_pending_adopt, is_generating, is_failed, is_stale)。"""
    gen_status = str(gen_row["status"]) if gen_row is not None else ""
    gen_asset_id = gen_row["asset_id"] if gen_row is not None else None
    gen_plan_ver = int(gen_row["plan_version"]) if gen_row is not None else None
    card_asset_id = card_row["asset_id"]
    card_plan_ver = int(card_row["plan_version"])

    is_generating = gen_status in ("queued", "running")
    is_pending_adopt = bool(
        gen_row is not None
        and gen_status == "completed"
        and gen_asset_id
        and str(gen_asset_id) in valid_asset_ids
        and gen_asset_id != card_asset_id
        and gen_plan_ver == card_plan_ver
    )
    is_failed = bool(card_row["state"] == "failed" or (gen_status == "failed" and not is_pending_adopt))
    is_stale = bool(
        card_row["state"] == "stale"
        and not is_generating
        and not is_pending_adopt
        and not is_failed
    )
    is_adopted = bool(
        card_row["state"] == "adopted"
        and card_asset_id
        and str(card_asset_id) in valid_asset_ids
    )

    if is_generating:
        key = "generating"
    elif is_pending_adopt:
        key = "pending-adopt"
    elif is_failed:
        key = "failed"
    elif is_stale:
        key = "stale"
    elif is_adopted:
        key = "adopted"
    else:
        key = "pending"
    return key, is_pending_adopt, is_generating, is_failed, is_stale


def list_articles(db: Database, *, q: str = "") -> list[dict[str, Any]]:
    conn = db.connect()
    try:
        rows = conn.execute("SELECT * FROM articles ORDER BY updated_at DESC").fetchall()
        q_low = q.strip().lower()
        filtered_rows = [
            row
            for row in rows
            if not q_low or q_low in row["title"].lower() or q_low in row["author"].lower()
        ]
        if not filtered_rows:
            return []

        article_ids = [str(r["id"]) for r in filtered_rows]
        placeholders = ",".join("?" for _ in article_ids)

        # 1. 批量拉取有效资产 ID 集合
        assets_by_article: dict[str, set[str]] = {aid: set() for aid in article_ids}
        for arow in conn.execute(
            f"SELECT id, article_id FROM assets WHERE article_id IN ({placeholders})",
            article_ids,
        ).fetchall():
            assets_by_article[str(arow["article_id"])].add(str(arow["id"]))

        # 2. 批量拉取活动卡片（封面 + 未恢复图组的正文卡）
        cards_by_article: dict[str, list[sqlite3.Row]] = {aid: [] for aid in article_ids}
        for crow in conn.execute(
            f"""
            SELECT c.* FROM cards c
            LEFT JOIN figure_groups g ON c.group_id = g.id
            WHERE c.article_id IN ({placeholders})
              AND (c.is_cover = 1 OR g.id IS NULL OR g.restored = 0)
            ORDER BY c.is_cover DESC, c.card_number ASC
            """,
            article_ids,
        ).fetchall():
            cards_by_article[str(crow["article_id"])].append(crow)

        # 3. 批量拉取每张卡的最新生图记录
        latest_gen_by_card: dict[str, sqlite3.Row] = {}
        for grow in conn.execute(
            f"""
            SELECT g.*
            FROM image_generations g
            INNER JOIN (
                SELECT card_id, MAX(created_at) AS max_created
                FROM image_generations
                WHERE article_id IN ({placeholders})
                GROUP BY card_id
            ) latest
            ON g.card_id = latest.card_id AND g.created_at = latest.max_created
            WHERE g.article_id IN ({placeholders})
            ORDER BY g.created_at DESC
            """,
            article_ids + article_ids,
        ).fetchall():
            cid = str(grow["card_id"])
            if cid not in latest_gen_by_card:
                latest_gen_by_card[cid] = grow

        # 4. 批量拉取最近推送与最近已验证推送
        latest_push_by_article: dict[str, sqlite3.Row] = {}
        verified_push_by_article: dict[str, sqlite3.Row] = {}
        for prow in conn.execute(
            f"""
            SELECT article_id, status, article_revision, updated_at, created_at
            FROM pushes
            WHERE article_id IN ({placeholders})
            ORDER BY created_at DESC
            """,
            article_ids,
        ).fetchall():
            aid = str(prow["article_id"])
            if aid not in latest_push_by_article:
                latest_push_by_article[aid] = prow
            if prow["status"] == "verified" and aid not in verified_push_by_article:
                verified_push_by_article[aid] = prow

        # 5. 批量拉取未失效的活跃/已完成排版任务
        active_job_by_article: dict[str, sqlite3.Row] = {}
        completed_job_articles: set[str] = set()
        for jrow in conn.execute(
            f"""
            SELECT article_id, status, progress_json
            FROM jobs
            WHERE article_id IN ({placeholders})
              AND invalidated = 0
              AND status IN ('queued', 'running', 'partial_failed', 'completed')
            ORDER BY created_at DESC
            """,
            article_ids,
        ).fetchall():
            aid = str(jrow["article_id"])
            if jrow["status"] == "completed":
                completed_job_articles.add(aid)
            elif aid not in active_job_by_article:
                active_job_by_article[aid] = jrow

        results: list[dict[str, Any]] = []
        for row in filtered_rows:
            aid = str(row["id"])
            valid_assets = assets_by_article[aid]
            cards = cards_by_article[aid]
            cover = next((c for c in cards if c["is_cover"]), None)
            body_cards = [c for c in cards if not c["is_cover"]]

            body_ready = 0
            body_pending_adopt = 0
            cover_ready = 0
            cover_pending_adopt = 0
            cover_state = "pending"
            pending_adopt_count = 0
            generating_count = 0
            failed_count = 0
            stale_count = 0
            missing_card_count = 0

            if cover is not None:
                c_key, c_pend, c_gen, c_fail, c_stale = _classify_card_summary_state(
                    cover, latest_gen_by_card.get(str(cover["id"])), valid_assets
                )
                cover_state = c_key
                if cover["state"] == "adopted" and cover["asset_id"] and str(cover["asset_id"]) in valid_assets:
                    cover_ready = 1
                if c_pend:
                    cover_pending_adopt = 1
                    pending_adopt_count += 1
                if c_gen:
                    generating_count += 1
                if c_fail:
                    failed_count += 1
                if c_stale:
                    stale_count += 1
                if c_key == "pending":
                    missing_card_count += 1

            for c in body_cards:
                b_key, b_pend, b_gen, b_fail, b_stale = _classify_card_summary_state(
                    c, latest_gen_by_card.get(str(c["id"])), valid_assets
                )
                if c["state"] == "adopted" and c["asset_id"] and str(c["asset_id"]) in valid_assets:
                    body_ready += 1
                if b_pend:
                    body_pending_adopt += 1
                    pending_adopt_count += 1
                if b_gen:
                    generating_count += 1
                if b_fail:
                    failed_count += 1
                if b_stale:
                    stale_count += 1
                if b_key == "pending":
                    missing_card_count += 1

            cover_url = None
            if cover is not None:
                c_gen_row = latest_gen_by_card.get(str(cover["id"]))
                if cover_pending_adopt and c_gen_row is not None and c_gen_row["asset_id"]:
                    cover_url = f"/api/assets/{c_gen_row['asset_id']}?variant=compressed"
                elif cover["asset_id"] and str(cover["asset_id"]) in valid_assets:
                    cover_url = f"/api/assets/{cover['asset_id']}?variant=compressed"

            # 解析文档以统一判断「是否已排版」与「原稿缺图数」（与 WorkbenchView.hasAiLayout 口径一致）
            doc_has_bilingual = False
            missing_original_count = 0
            try:
                doc = json.loads(row["document_json"] or "{}")
                for node in doc.get("content") or []:
                    ntype = node.get("type")
                    attrs = node.get("attrs") or {}
                    if ntype in ("bilingualPair", "bilingualHeading") and attrs.get("enReady"):
                        doc_has_bilingual = True
                    elif ntype == "originalImage":
                        orig_aid = attrs.get("assetId")
                        if not orig_aid or str(orig_aid) not in valid_assets:
                            missing_original_count += 1
            except ValueError:
                pass

            active_job = active_job_by_article.get(aid)
            active_job_status = str(active_job["status"]) if active_job is not None else None
            active_job_stage: str | None = None
            active_job_locked = False
            if active_job is not None:
                try:
                    prog = json.loads(active_job["progress_json"] or "{}")
                    raw_stage = prog.get("stage")
                    active_job_stage = str(raw_stage) if raw_stage else None
                    if active_job_status in ("queued", "running"):
                        if "planDone" in prog:
                            active_job_locked = not bool(prog.get("planDone"))
                        else:
                            active_job_locked = active_job_stage not in ("cards", "done")
                except ValueError:
                    if active_job_status in ("queued", "running"):
                        active_job_locked = True

            has_layout = bool(
                (active_job_status in ("queued", "running"))
                or len(body_cards) > 0
                or doc_has_bilingual
                or (aid in completed_job_articles and (len(body_cards) > 0 or doc_has_bilingual))
            )

            latest_push = latest_push_by_article.get(aid)
            verified_push = verified_push_by_article.get(aid)
            latest_push_status = str(latest_push["status"]) if latest_push is not None else None
            latest_push_at = str(latest_push["updated_at"]) if latest_push is not None else None
            latest_push_rev = int(latest_push["article_revision"]) if latest_push is not None else None
            last_verified_push_at = str(verified_push["updated_at"]) if verified_push is not None else None

            all_visuals_ready = (
                cover_ready == 1
                and body_ready == len(body_cards)
                and pending_adopt_count == 0
                and generating_count == 0
                and failed_count == 0
                and stale_count == 0
                and missing_original_count == 0
            )

            if latest_push_status in ("unknown", "created_readback_failed", "created_pending_readback"):
                st = "待核对"
            elif active_job_status in ("queued", "running"):
                st = "排版中"
            elif pending_adopt_count > 0 or stale_count > 0:
                st = "待核对"
            elif generating_count > 0:
                st = "生图中"
            elif failed_count > 0:
                st = "有失败"
            elif all_visuals_ready:
                st = "已推草稿" if latest_push_status == "verified" else "待推送"
            elif not has_layout and len(body_cards) == 0 and cover_ready == 0:
                st = "待整理"
            else:
                st = "待配图"

            results.append(
                {
                    "id": aid,
                    "slug": row["slug"],
                    "revision": int(row["revision"]),
                    "title": row["title"],
                    "titleEn": row["title_en"],
                    "author": row["author"],
                    "status": st,
                    "coverUrl": cover_url,
                    "coverReady": cover_ready,
                    "coverState": cover_state,
                    "coverPendingAdopt": cover_pending_adopt,
                    "bodyReady": body_ready,
                    "bodyTotal": len(body_cards),
                    "bodyPendingAdopt": body_pending_adopt,
                    "pendingAdoptCount": pending_adopt_count,
                    "generatingCount": generating_count,
                    "failedCount": failed_count,
                    "staleCount": stale_count,
                    "missingCardCount": missing_card_count,
                    "missingOriginalCount": missing_original_count,
                    "hasLayout": has_layout,
                    "activeJobStatus": active_job_status,
                    "activeJobStage": active_job_stage,
                    "activeJobLocked": active_job_locked,
                    "latestPushStatus": latest_push_status,
                    "latestPushAt": latest_push_at,
                    "latestPushRevision": latest_push_rev,
                    "lastVerifiedPushAt": last_verified_push_at,
                    "updatedAt": row["updated_at"],
                }
            )
        return results
    finally:
        conn.close()


def update_article(
    db: Database,
    settings: Settings,
    article_id: str,
    *,
    expected_revision: int,
    title: str | None = None,
    title_en: str | None = None,
    author: str | None = None,
    digest: str | None = None,
    document: dict[str, Any] | None = None,
    snapshot_reason: str | None = None,
    force_snapshot: bool = False,
) -> dict[str, Any]:
    with db.transaction() as conn:
        row = _check_revision(conn, article_id, expected_revision)

        if force_snapshot or snapshot_reason:
            save_recovery_snapshot(
                conn,
                settings,
                article_id,
                reason=snapshot_reason or "编辑留点",
                trigger_kind="milestone" if force_snapshot else "auto",
            )
        elif document is not None:
            # 普通连续编辑按 120 秒时间窗口自动合并留点（内容未变化自动跳过）
            save_recovery_snapshot(
                conn,
                settings,
                article_id,
                reason="自动保存留点",
                trigger_kind="auto",
                merge_auto_seconds=120,
            )

        new_title = title.strip() if title is not None else row["title"]
        new_title_en = title_en.strip() if title_en is not None else row["title_en"]
        new_author = author.strip() if author is not None else row["author"]
        new_digest = digest if digest is not None else row["digest"]
        # 落款归全文规划管理，编辑器重建 Tiptap 文档时会丢弃根节点上的额外字段。
        if document is not None:
            document = document.copy()
            document.pop("signatureId", None)
            previous = json.loads(row["document_json"])
            if "signatureId" in previous:
                document["signatureId"] = previous["signatureId"]
        new_doc_json = (
            json.dumps(document, ensure_ascii=False)
            if document is not None
            else row["document_json"]
        )
        new_rev = expected_revision + 1
        now = utc_now()

        conn.execute(
            """
            UPDATE articles
            SET revision = ?, title = ?, title_en = ?, author = ?, digest = ?,
                document_json = ?, updated_at = ?
            WHERE id = ?
            """,
            (new_rev, new_title, new_title_en, new_author, new_digest, new_doc_json, now, article_id),
        )
        bundle = load_article_bundle(conn, article_id)
        return format_article_api_response(bundle)


def delete_article(
    db: Database,
    settings: Settings,
    article_id: str,
) -> dict[str, Any]:
    """安全删除稿件及其关联数据与磁盘图片目录；存在运行中后台任务时拦截。"""
    with db.transaction() as conn:
        row = conn.execute("SELECT id, title FROM articles WHERE id = ?", (article_id,)).fetchone()
        if not row:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail={"code": "ARTICLE_NOT_FOUND", "message": "稿件不存在或已被删除"},
            )

        active_job = conn.execute(
            """
            SELECT id FROM jobs
            WHERE article_id = ? AND invalidated = 0 AND status IN ('queued', 'running')
            LIMIT 1
            """,
            (article_id,),
        ).fetchone()
        if active_job:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail={"code": "ARTICLE_BUSY", "message": "该稿件正在执行 AI 排版任务，请等待任务结束后再删除。"},
            )

        active_img = conn.execute(
            """
            SELECT id FROM image_generations
            WHERE article_id = ? AND status IN ('queued', 'running')
            LIMIT 1
            """,
            (article_id,),
        ).fetchone()
        if active_img:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail={"code": "ARTICLE_BUSY", "message": "该稿件仍有 AI 生图任务进行中，请稍候完成后再删除。"},
            )

        active_push = conn.execute(
            """
            SELECT id FROM pushes
            WHERE article_id = ? AND status = 'running'
            LIMIT 1
            """,
            (article_id,),
        ).fetchone()
        if active_push:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail={"code": "ARTICLE_BUSY", "message": "该稿件正在推送微信草稿箱，请稍候完成后再删除。"},
            )

        title = str(row["title"] or "")
        # ON DELETE CASCADE 自动清理 raw_inputs / recovery_snapshots / figure_groups / cards / assets / jobs / pushes / image_generations
        conn.execute("DELETE FROM articles WHERE id = ?", (article_id,))

    # 数据库事务提交后再清理该稿件专属受控图片目录
    assets_root = settings.assets_dir.resolve()
    article_dir = (assets_root / article_id).resolve()
    if article_dir.is_dir() and article_dir != assets_root and article_dir.is_relative_to(assets_root):
        shutil.rmtree(article_dir, ignore_errors=True)

    return {"ok": True, "deletedId": article_id, "title": title}


def create_figure_group(
    db: Database,
    settings: Settings,
    article_id: str,
    *,
    expected_revision: int,
    pair_ids: list[str],
    card_type: str = "auto",
    note: str = "",
    explicit_cards: list[dict[str, Any]] | None = None,
    after_zh: str = "",
    after_en: str = "",
) -> dict[str, Any]:
    """整段转图：严格校验有序 pairIds 连续且不跨标题、代码、表格、原图或已有图组。"""
    with db.transaction() as conn:
        row = _check_revision(conn, article_id, expected_revision)
        doc = json.loads(row["document_json"])
        content: list[dict[str, Any]] = doc.get("content") or []

        # 定位 pair_ids 在文档中的索引
        id_to_idx: dict[str, int] = {}
        for idx, node in enumerate(content):
            if node.get("type") == "bilingualPair":
                pid = (node.get("attrs") or {}).get("pairId")
                if pid:
                    id_to_idx[str(pid)] = idx

        indices: list[int] = []
        for pid in pair_ids:
            if pid not in id_to_idx:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail={"code": "INVALID_PAIR_ID", "message": f"找不到正文段落组 {pid}，可能已被修改或转为配图。"},
                )
            indices.append(id_to_idx[pid])

        # 必须有序且严格连续（中间不能夹杂标题、代码块、表格、原图或已有配图卡）
        if len(set(indices)) != len(indices):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail={"code": "DUPLICATE_PAIR_ID", "message": "选区存在重复段落 ID，请重新选择。"},
            )
        start_idx, end_idx = min(indices), max(indices)
        if end_idx - start_idx + 1 != len(indices):
            between = content[start_idx : end_idx + 1]
            for b in between:
                bt = b.get("type")
                if bt == "bilingualHeading":
                    raise HTTPException(
                        status_code=status.HTTP_400_BAD_REQUEST,
                        detail={"code": "CROSS_HEADING", "message": "选区跨过章节标题，请仅选择同一节内的连续正文段落。"},
                    )
                if bt == "protectedCodeBlock":
                    raise HTTPException(
                        status_code=status.HTTP_400_BAD_REQUEST,
                        detail={"code": "CROSS_CODE", "message": "选区包含受保护代码块，代码块不能转为配图，请调整范围。"},
                    )
                if bt == "protectedTable":
                    raise HTTPException(
                        status_code=status.HTTP_400_BAD_REQUEST,
                        detail={"code": "CROSS_TABLE", "message": "选区包含表格，不能直接转为配图，请调整范围。"},
                    )
                if bt == "originalImage":
                    raise HTTPException(
                        status_code=status.HTTP_400_BAD_REQUEST,
                        detail={"code": "CROSS_IMAGE", "message": "选区包含原稿图片，请调整范围。"},
                    )
                if bt == "figureGroupSlot":
                    raise HTTPException(
                        status_code=status.HTTP_400_BAD_REQUEST,
                        detail={"code": "CROSS_GROUP", "message": "选区包含已有配图卡，请先「恢复本组原文」后再重选。"},
                    )
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail={"code": "NON_CONTIGUOUS", "message": "只能选择连续的正文段落组。"},
            )

        selected_nodes = [content[i] for i in range(start_idx, end_idx + 1)]
        ordered_pair_ids = [str(n["attrs"]["pairId"]) for n in selected_nodes]

        # 高危结构变更前自动留恢复点
        save_recovery_snapshot(conn, settings, article_id, reason="整段转为配图前", trigger_kind="milestone")

        # 提取中英文纯文本生成默认卡信息
        zh_texts = []
        for n in selected_nodes:
            zh_child = next((c for c in (n.get("content") or []) if c.get("type") == "zhParagraph"), None)
            if zh_child:
                zh_texts.append(inline_nodes_to_plain(zh_child.get("content")))
        combined_zh = " ".join(t for t in zh_texts if t).strip()

        max_num = conn.execute(
            "SELECT COALESCE(MAX(card_number), 0) FROM cards WHERE article_id = ? AND is_cover = 0",
            (article_id,),
        ).fetchone()[0]
        next_num = int(max_num) + 1

        group_id = f"grp_{uuid.uuid4().hex[:10]}"
        now = utc_now()
        specs = explicit_cards if explicit_cards else [{}]
        created_card_ids: list[str] = []

        # 先插入 figure_group（card_ids 稍后更新）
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
                json.dumps(ordered_pair_ids, ensure_ascii=False),
                json.dumps(selected_nodes, ensure_ascii=False),
                after_zh.strip(),
                after_en.strip(),
                now,
                now,
            ),
        )

        for idx_spec, spec in enumerate(specs):
            cid = f"card_{uuid.uuid4().hex[:10]}"
            cnum = next_num + idx_spec
            resolved_type = spec.get("cardType") or ("info" if card_type == "auto" else card_type)
            if resolved_type not in {"info", "comic", "compare", "flow", "checklist", "scene"}:
                resolved_type = "info"
            ratio = spec.get("ratio") or ("1024x2320" if resolved_type == "comic" else "2:3")
            ref_ids = [r for r in (spec.get("refIds") or (["elder", "robot"] if resolved_type == "comic" else ["robot"])) if r in IP_ASSET_WHITELIST]
            cname = spec.get("name") or (
                "四格漫画" if resolved_type == "comic" else (combined_zh[:16] + ("..." if len(combined_zh) > 16 else "") or f"配图 {cnum:02d}")
            )
            csummary = spec.get("summary") or (combined_zh[:64] or cname)
            cap_zh = spec.get("captionZh") or cname
            cap_en = spec.get("captionEn") or ""
            cprompt = spec.get("prompt") or _default_card_prompt(resolved_type, combined_zh, note)
            copy_items = spec.get("copyItems") or [[cap_zh, cap_en]]
            raw_vmode = spec.get("visualMode") if "visualMode" in spec else spec.get("visual_mode")
            visual_mode = raw_vmode if raw_vmode in {"inline", "standalone"} else None

            conn.execute(
                """
                INSERT INTO cards (
                    id, article_id, group_id, is_cover, card_number, card_type, visual_mode,
                    name, summary, caption_zh, caption_en, copy_json, ref_ids_json,
                    ratio, prompt, asset_id, state, source_revision, plan_version,
                    created_at, updated_at
                ) VALUES (?, ?, ?, 0, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, NULL, 'pending', ?, 1, ?, ?)
                """,
                (
                    cid,
                    article_id,
                    group_id,
                    cnum,
                    resolved_type,
                    visual_mode,
                    cname,
                    csummary,
                    cap_zh,
                    cap_en,
                    json.dumps(copy_items, ensure_ascii=False),
                    json.dumps(ref_ids, ensure_ascii=False),
                    ratio,
                    cprompt,
                    expected_revision + 1,
                    now,
                    now,
                ),
            )
            created_card_ids.append(cid)

        conn.execute(
            "UPDATE figure_groups SET card_ids_json = ? WHERE id = ?",
            (json.dumps(created_card_ids, ensure_ascii=False), group_id),
        )

        # 用单个 figureGroupSlot 一次性替换连续原段落
        slot_node = {
            "type": "figureGroupSlot",
            "attrs": {"id": f"slot_{group_id}", "groupId": group_id},
        }
        new_content = content[:start_idx] + [slot_node] + content[end_idx + 1 :]
        doc["content"] = new_content

        conn.execute(
            "UPDATE articles SET revision = ?, document_json = ?, updated_at = ? WHERE id = ?",
            (expected_revision + 1, json.dumps(doc, ensure_ascii=False), now, article_id),
        )
        bundle = load_article_bundle(conn, article_id)
        return {
            "groupId": group_id,
            "cardIds": created_card_ids,
            "article": format_article_api_response(bundle),
        }


def restore_figure_group(
    db: Database,
    settings: Settings,
    group_id: str,
    *,
    expected_revision: int,
) -> dict[str, Any]:
    """整组恢复原文：原位还原原顺序、全部中英节点与行内格式，无需调用 AI。"""
    with db.transaction() as conn:
        grow = conn.execute("SELECT * FROM figure_groups WHERE id = ?", (group_id,)).fetchone()
        if not grow or grow["restored"]:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail={"code": "GROUP_NOT_FOUND", "message": "该配图组不存在或已恢复为原文。"},
            )
        article_id = grow["article_id"]
        row = _check_revision(conn, article_id, expected_revision)
        doc = json.loads(row["document_json"])
        content: list[dict[str, Any]] = doc.get("content") or []

        slot_idx = next(
            (i for i, n in enumerate(content) if n.get("type") == "figureGroupSlot" and (n.get("attrs") or {}).get("groupId") == group_id),
            -1,
        )
        if slot_idx < 0:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail={"code": "SLOT_MISSING", "message": "正文中未找到该配图组占位，请刷新稿件。"},
            )

        save_recovery_snapshot(conn, settings, article_id, reason="恢复配图组原文前", trigger_kind="milestone")

        source_nodes = json.loads(grow["source_nodes_json"])
        doc["content"] = content[:slot_idx] + source_nodes + content[slot_idx + 1 :]
        now = utc_now()

        conn.execute("UPDATE figure_groups SET restored = 1, updated_at = ? WHERE id = ?", (now, group_id))
        conn.execute(
            "UPDATE articles SET revision = ?, document_json = ?, updated_at = ? WHERE id = ?",
            (expected_revision + 1, json.dumps(doc, ensure_ascii=False), now, article_id),
        )
        bundle = load_article_bundle(conn, article_id)
        return format_article_api_response(bundle)


def update_card(
    db: Database,
    card_id: str,
    *,
    expected_revision: int,
    card_type: str | None = None,
    visual_mode: str | None = None,
    name: str | None = None,
    summary: str | None = None,
    caption_zh: str | None = None,
    caption_en: str | None = None,
    copy_items: list[list[str]] | None = None,
    ref_ids: list[str] | None = None,
    ratio: str | None = None,
    prompt: str | None = None,
    adopt_asset_id: str | None = None,
    confirm_stale_image: bool = False,
) -> dict[str, Any]:
    with db.transaction() as conn:
        crow = conn.execute("SELECT * FROM cards WHERE id = ?", (card_id,)).fetchone()
        if not crow:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail={"code": "CARD_NOT_FOUND", "message": "配图卡片不存在。"})
        article_id = crow["article_id"]
        _check_revision(conn, article_id, expected_revision)

        is_cover = bool(crow["is_cover"])
        if card_type is not None:
            if is_cover and card_type != "cover":
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail={"code": "CARD_TYPE_LOCKED", "message": "封面卡片不能改为正文配图类型。"},
                )
            if not is_cover and card_type == "cover":
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail={"code": "CARD_TYPE_LOCKED", "message": "正文配图卡片不能改为封面类型。"},
                )

        cur_visual_mode = crow["visual_mode"] if "visual_mode" in crow.keys() else None
        if visual_mode is not None:
            if is_cover:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail={"code": "VISUAL_MODE_INVALID", "message": "封面卡片不支持设置正文表达模式。"},
                )
            if visual_mode not in {"inline", "standalone"}:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail={"code": "VISUAL_MODE_INVALID", "message": f"不支持的表达模式：{visual_mode}"},
                )
            new_visual_mode: str | None = visual_mode
        else:
            new_visual_mode = cur_visual_mode

        new_type = card_type or crow["card_type"]
        new_name = name if name is not None else crow["name"]
        new_summary = summary if summary is not None else crow["summary"]
        new_cap_zh = caption_zh if caption_zh is not None else crow["caption_zh"]
        new_cap_en = caption_en if caption_en is not None else crow["caption_en"]
        new_copy_json = json.dumps(copy_items, ensure_ascii=False) if copy_items is not None else crow["copy_json"]
        if ref_ids is not None:
            valid_refs = [r for r in ref_ids if r in IP_ASSET_WHITELIST]
            new_ref_json = json.dumps(valid_refs, ensure_ascii=False)
        else:
            new_ref_json = crow["ref_ids_json"]
        new_ratio = ratio or crow["ratio"]
        new_prompt = prompt if prompt is not None else crow["prompt"]

        design_changed = (
            (prompt is not None and prompt != crow["prompt"])
            or (card_type is not None and card_type != crow["card_type"])
            or (summary is not None and summary != crow["summary"])
            or (ratio is not None and ratio != crow["ratio"])
            or (copy_items is not None and new_copy_json != crow["copy_json"])
            or (ref_ids is not None and new_ref_json != crow["ref_ids_json"])
            or (visual_mode is not None and new_visual_mode != cur_visual_mode)
        )

        new_asset_id = crow["asset_id"]
        new_state = crow["state"]
        new_plan_version = int(crow["plan_version"])

        if design_changed:
            new_plan_version += 1
            if new_asset_id:
                new_state = "stale"
            elif new_state == "failed":
                new_state = "pending"

        if adopt_asset_id is not None:
            arow = conn.execute(
                "SELECT * FROM assets WHERE id = ? AND article_id = ? AND card_id = ?",
                (adopt_asset_id, article_id, card_id),
            ).fetchone()
            if not arow:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail={"code": "ASSET_MISMATCH", "message": "该图片资产不属于当前稿件或当前配图卡片。"},
                )
            new_asset_id = adopt_asset_id
            new_state = "adopted"
        elif confirm_stale_image and new_asset_id and new_state == "stale":
            new_state = "adopted"

        now = utc_now()
        conn.execute(
            """
            UPDATE cards
            SET card_type = ?, visual_mode = ?, name = ?, summary = ?, caption_zh = ?, caption_en = ?,
                copy_json = ?, ref_ids_json = ?, ratio = ?, prompt = ?,
                asset_id = ?, state = ?, plan_version = ?, updated_at = ?
            WHERE id = ?
            """,
            (
                new_type,
                new_visual_mode,
                new_name,
                new_summary,
                new_cap_zh,
                new_cap_en,
                new_copy_json,
                new_ref_json,
                new_ratio,
                new_prompt,
                new_asset_id,
                new_state,
                new_plan_version,
                now,
                card_id,
            ),
        )
        conn.execute(
            "UPDATE articles SET revision = ?, updated_at = ? WHERE id = ?",
            (expected_revision + 1, now, article_id),
        )
        bundle = load_article_bundle(conn, article_id)
        return format_article_api_response(bundle)


def get_raw_input(db: Database, article_id: str) -> dict[str, Any]:
    """读取首次导入或粘贴时的只读原始文本记录。"""
    conn = db.connect()
    try:
        art_row = conn.execute("SELECT id, title FROM articles WHERE id = ?", (article_id,)).fetchone()
        if not art_row:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail={"code": "ARTICLE_NOT_FOUND", "message": "稿件不存在或已被删除。"},
            )
        raw_row = conn.execute("SELECT * FROM raw_inputs WHERE article_id = ?", (article_id,)).fetchone()
        if not raw_row:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail={"code": "RAW_NOT_FOUND", "message": "未找到首次导入的原文记录。"},
            )
        raw_text = raw_row["raw_text"] or ""
        return {
            "articleId": article_id,
            "title": art_row["title"],
            "sourceType": raw_row["source_type"] or "text",
            "filename": raw_row["filename"] or "",
            "createdAt": raw_row["created_at"],
            "rawText": raw_text,
            "charCount": len(raw_text),
            "lineCount": len(raw_text.splitlines()) if raw_text else 0,
            "warnings": json.loads(raw_row["warnings_json"] or "[]"),
            "missingImages": json.loads(raw_row["missing_images_json"] or "[]"),
        }
    finally:
        conn.close()


def get_recovery_history(db: Database, article_id: str) -> dict[str, Any]:
    conn = db.connect()
    try:
        bundle = load_article_bundle(conn, article_id)
        raw_row = conn.execute("SELECT * FROM raw_inputs WHERE article_id = ?", (article_id,)).fetchone()
        snap_rows = conn.execute(
            "SELECT * FROM recovery_snapshots WHERE article_id = ? ORDER BY created_at DESC",
            (article_id,),
        ).fetchall()

        raw_doc = json.loads(raw_row["document_json"]) if raw_row else bundle["article"]["document"]
        raw_item = {
            "targetType": "raw_input",
            "id": "raw_input",
            "label": "首次导入的原稿",
            "reason": f"只读原稿（来源：{raw_row['filename'] or raw_row['source_type']}）· 永不覆写" if raw_row else "只读原稿",
            "createdAt": raw_row["created_at"] if raw_row else bundle["article"]["created_at"],
            "revision": 1,
            "title": bundle["article"]["title"],
            "titleEn": "",
            "document": raw_doc,
            "pairCount": sum(1 for n in (raw_doc.get("content") or []) if n.get("type") == "bilingualPair"),
            "cardCount": 0,
            "adoptedCount": 0,
        }

        snapshots = []
        for s in snap_rows:
            sdoc = json.loads(s["document_json"])
            scards = json.loads(s["cards_json"])
            body_cards = [c for c in scards if not c.get("is_cover")]
            snapshots.append(
                {
                    "targetType": "snapshot",
                    "id": s["id"],
                    "label": s["reason"],
                    "reason": "自动恢复点（保留当前图片资产引用）" if s["trigger_kind"] != "manual" else "手动恢复点",
                    "createdAt": s["created_at"],
                    "revision": int(s["revision"]),
                    "title": s["title"],
                    "titleEn": s["title_en"],
                    "document": sdoc,
                    "pairCount": sum(1 for n in (sdoc.get("content") or []) if n.get("type") == "bilingualPair"),
                    "cardCount": sum(1 for n in (sdoc.get("content") or []) if n.get("type") == "figureGroupSlot"),
                    "adoptedCount": sum(1 for c in body_cards if c.get("state") == "adopted" and c.get("asset_id")),
                }
            )
        return {
            "articleId": article_id,
            "currentRevision": bundle["article"]["revision"],
            "rawInput": raw_item,
            "snapshots": snapshots,
        }
    finally:
        conn.close()


def restore_article(
    db: Database,
    settings: Settings,
    article_id: str,
    *,
    expected_revision: int,
    target_type: str,
    snapshot_id: str | None = None,
) -> dict[str, Any]:
    """整稿恢复：校验修订号 -> 保存恢复前状态 -> 事务写回最新稿 -> 递增修订号 -> 使旧任务失效。"""
    with db.transaction() as conn:
        _check_revision(conn, article_id, expected_revision)

        if target_type == "raw_input":
            raw_row = conn.execute("SELECT * FROM raw_inputs WHERE article_id = ?", (article_id,)).fetchone()
            if not raw_row:
                raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail={"code": "RAW_NOT_FOUND", "message": "缺少原始导入记录。"})
            target_doc_json = raw_row["document_json"]
            target_groups: list[dict[str, Any]] = []
            target_cards: list[dict[str, Any]] | None = None
            target_title = None
            target_title_en = ""
        else:
            if not snapshot_id:
                raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail={"code": "SNAPSHOT_ID_REQUIRED", "message": "请指定恢复点 ID。"})
            srow = conn.execute(
                "SELECT * FROM recovery_snapshots WHERE id = ? AND article_id = ?",
                (snapshot_id, article_id),
            ).fetchone()
            if not srow:
                raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail={"code": "SNAPSHOT_NOT_FOUND", "message": "恢复点不存在或已被淘汰。"})
            target_doc_json = srow["document_json"]
            target_groups = json.loads(srow["groups_json"])
            target_cards = json.loads(srow["cards_json"])
            target_title = srow["title"]
            target_title_en = srow["title_en"]

        # 恢复前先保存当前状态，保证可以随时撤回恢复操作
        save_recovery_snapshot(conn, settings, article_id, reason="整稿恢复前备份", trigger_kind="milestone")

        now = utc_now()
        new_rev = expected_revision + 1

        if target_type == "raw_input":
            # 恢复导入原稿：保留封面卡引用，将其余图组标为已恢复，不触发 AI，不修改 raw_inputs
            conn.execute("UPDATE figure_groups SET restored = 1, updated_at = ? WHERE article_id = ?", (now, article_id))
            conn.execute(
                "UPDATE articles SET revision = ?, title_en = ?, document_json = ?, updated_at = ? WHERE id = ?",
                (new_rev, target_title_en, target_doc_json, now, article_id),
            )
        else:
            # 还原目标恢复点的图组与卡片（资产表中的图片保留不动，确保恢复后图片依然可读）
            conn.execute("DELETE FROM cards WHERE article_id = ?", (article_id,))
            conn.execute("DELETE FROM figure_groups WHERE article_id = ?", (article_id,))
            for g in target_groups:
                conn.execute(
                    """
                    INSERT INTO figure_groups (
                        id, article_id, source_pair_ids_json, source_nodes_json,
                        after_zh, after_en, card_ids_json, restored, created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        g["id"],
                        article_id,
                        json.dumps(g.get("source_pair_ids", []), ensure_ascii=False),
                        json.dumps(g.get("source_nodes", []), ensure_ascii=False),
                        g.get("after_zh", ""),
                        g.get("after_en", ""),
                        json.dumps(g.get("card_ids", []), ensure_ascii=False),
                        1 if g.get("restored") else 0,
                        g.get("created_at") or now,
                        now,
                    ),
                )
            for c in (target_cards or []):
                restored_vmode = c.get("visual_mode")
                if restored_vmode not in {"inline", "standalone"}:
                    restored_vmode = None
                conn.execute(
                    """
                    INSERT INTO cards (
                        id, article_id, group_id, is_cover, card_number, card_type, visual_mode,
                        name, summary, caption_zh, caption_en, copy_json, ref_ids_json,
                        ratio, prompt, asset_id, state, source_revision, plan_version,
                        created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        c["id"],
                        article_id,
                        c.get("group_id"),
                        1 if c.get("is_cover") else 0,
                        int(c.get("card_number", 0)),
                        c.get("card_type", "info"),
                        None if c.get("is_cover") else restored_vmode,
                        c.get("name", ""),
                        c.get("summary", ""),
                        c.get("caption_zh", ""),
                        c.get("caption_en", ""),
                        json.dumps(c.get("copy_items", []), ensure_ascii=False),
                        json.dumps(c.get("ref_ids", []), ensure_ascii=False),
                        c.get("ratio", "2:3"),
                        c.get("prompt", ""),
                        c.get("asset_id"),
                        c.get("state", "pending"),
                        int(c.get("source_revision", new_rev)),
                        int(c.get("plan_version", 1)),
                        c.get("created_at") or now,
                        now,
                    ),
                )
            conn.execute(
                "UPDATE articles SET revision = ?, title = ?, title_en = ?, document_json = ?, updated_at = ? WHERE id = ?",
                (new_rev, target_title, target_title_en, target_doc_json, now, article_id),
            )

        # 恢复整稿后立即使所有未完成的旧任务失效，禁止旧任务覆盖恢复结果或被重试
        conn.execute(
            "UPDATE jobs SET invalidated = 1, status = 'cancelled', updated_at = ? WHERE article_id = ? AND status IN ('queued','running','partial_failed')",
            (now, article_id),
        )

        bundle = load_article_bundle(conn, article_id)
        return format_article_api_response(bundle)
