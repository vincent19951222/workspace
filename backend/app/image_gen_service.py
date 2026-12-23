"""异步 AI 一键生图任务服务（自动附带服务端 IP 参考图、防超时轮询、成图走微信压缩资产管线）。"""

from __future__ import annotations

import base64
import inspect
import io
import json
import sqlite3
import uuid
from concurrent.futures import ThreadPoolExecutor
from functools import lru_cache
from typing import Any

from fastapi import HTTPException, status
from PIL import Image

from .ai.client import AIError, OpenAIResponsesClient
from .ai.split_spec import (
    SplitValidationError,
    canonical_hash,
    compute_card_source_hash,
    extract_source_pairs_projection,
    is_valid_stored_fact_manifest,
    resolve_locked_refs,
)
from .ai_config_service import collect_runtime_secrets, resolve_effective_image_config
from .assets_service import AssetValidationError, store_validated_image
from .config import IP_ASSET_WHITELIST, IP_ROOT, Settings
from .db import Database, utc_now

MAX_REF_SIDE_PX = 1024


@lru_cache(maxsize=16)
def _encode_ip_ref_cached(ref_id: str, mtime_ns: int, size_bytes: int) -> str:
    """将白名单 IP 参考图在内存中缩放至长边 ≤1024px 并缓存为 PNG data URL。"""
    del mtime_ns, size_bytes  # 仅作为缓存失活键
    meta = IP_ASSET_WHITELIST[ref_id]
    path = (IP_ROOT / meta["filename"]).resolve()
    with Image.open(path) as img:
        img.load()
        if max(img.size) > MAX_REF_SIDE_PX:
            resized = img.copy()
            resized.thumbnail((MAX_REF_SIDE_PX, MAX_REF_SIDE_PX), Image.Resampling.LANCZOS)
        else:
            resized = img
        buf = io.BytesIO()
        resized.save(buf, format="PNG", optimize=True)
        b64 = base64.b64encode(buf.getvalue()).decode("ascii")
        return f"data:image/png;base64,{b64}"


def load_reference_images(ref_ids: list[str]) -> list[dict[str, str]]:
    """按卡片 refIds 顺序从 media/ip/ 白名单加载存在的参考图 data URL。"""
    result: list[dict[str, str]] = []
    seen: set[str] = set()
    for ref_id in ref_ids:
        if ref_id in seen or ref_id not in IP_ASSET_WHITELIST:
            continue
        meta = IP_ASSET_WHITELIST[ref_id]
        path = (IP_ROOT / meta["filename"]).resolve()
        if not path.is_file() or not path.is_relative_to(IP_ROOT.resolve()):
            continue
        st = path.stat()
        result.append(
            {
                "id": ref_id,
                "label": meta["label"],
                "dataUrl": _encode_ip_ref_cached(ref_id, st.st_mtime_ns, st.st_size),
            }
        )
        seen.add(ref_id)
    return result


def resolve_generation_size(card_type: str, ratio: str, is_cover: bool) -> str:
    """根据卡片图型与画幅比例映射最优 GPT Image 目标尺寸。"""
    norm_ratio = (ratio or "").strip().lower().replace("×", "x").replace(" ", "")
    if is_cover or card_type == "cover" or norm_ratio in {"16:9", "2.35:1", "3:2", "1536x1024"}:
        return "1536x1024"
    if card_type == "comic" or "1024x2320" in norm_ratio:
        return "1024x2320"
    if norm_ratio in {"1:1", "1024x1024"}:
        return "1024x1024"
    return "1024x1536"


def _crop_cover_to_235(raw_bytes: bytes) -> bytes:
    """将 AI 生成的横版封面母图（如 1536×1024）沿纵向居中裁切为微信公众号 2.35:1 比例（如 1536×654）。"""
    with Image.open(io.BytesIO(raw_bytes)) as img:
        img.load()
        w, h = img.size
        if w <= 0 or h <= 0 or (w / h) >= 2.2:
            return raw_bytes
        target_h = max(1, round(w / 2.35))
        if target_h >= h:
            return raw_bytes
        top = max(0, (h - target_h) // 2)
        cropped = img.crop((0, top, w, top + target_h))
        out = io.BytesIO()
        cropped.save(out, format="PNG", optimize=True)
        return out.getvalue()


def _ensure_ip_ref_ids(ref_ids: list[str], *, is_cover: bool) -> list[str]:
    """兜底确保每张生图卡片至少挂载 1 位服务端存在的 IP 参考图（封面优先双人）。"""
    cleaned = [r for r in ref_ids if r in IP_ASSET_WHITELIST and (IP_ROOT / IP_ASSET_WHITELIST[r]["filename"]).is_file()]
    if cleaned:
        return list(dict.fromkeys(cleaned))
    preferred = ["elder", "robot", "sheet"] if is_cover else ["robot", "elder"]
    available = [r for r in preferred if r in IP_ASSET_WHITELIST and (IP_ROOT / IP_ASSET_WHITELIST[r]["filename"]).is_file()]
    if is_cover:
        return available
    return available[:1]


def format_generation_record(
    row: sqlite3.Row,
    *,
    asset_row: sqlite3.Row | dict[str, Any] | None = None,
    card_asset_id: str | None = None,
    card_plan_version: int | None = None,
    card_shared_plan_version: int | None = None,
) -> dict[str, Any]:
    asset_dict: dict[str, Any] | None = None
    if asset_row is not None:
        if isinstance(asset_row, dict):
            asset_dict = {
                "id": asset_row["id"],
                "articleId": asset_row["article_id"],
                "cardId": asset_row["card_id"],
                "imageLanguage": asset_row.get("image_language", "bilingual"),
                "sharedPlanVersion": int(asset_row.get("shared_plan_version", 1)),
                "planVersion": int(asset_row["plan_version"]),
                "mimeType": asset_row["mime_type"],
                "width": int(asset_row["width"]),
                "height": int(asset_row["height"]),
                "origSize": int(asset_row["orig_size"]),
                "compressedSize": int(asset_row["compressed_size"]),
                "url": asset_row["url"],
                "origUrl": asset_row["orig_url"],
            }
        else:
            aid = str(asset_row["id"])
            arow_keys = set(asset_row.keys())
            asset_dict = {
                "id": aid,
                "articleId": str(asset_row["article_id"]),
                "cardId": asset_row["card_id"],
                "imageLanguage": str(asset_row["image_language"]) if "image_language" in arow_keys else "bilingual",
                "sharedPlanVersion": int(asset_row["shared_plan_version"]) if "shared_plan_version" in arow_keys else 1,
                "planVersion": int(asset_row["plan_version"]),
                "mimeType": str(asset_row["mime_type"]),
                "width": int(asset_row["width"]),
                "height": int(asset_row["height"]),
                "origSize": int(asset_row["orig_size"]),
                "compressedSize": int(asset_row["compressed_size"]),
                "url": f"/api/assets/{aid}?variant=compressed",
                "origUrl": f"/api/assets/{aid}?variant=orig",
            }

    row_keys = set(row.keys())
    img_lang = str(row["image_language"]) if "image_language" in row_keys and row["image_language"] else "bilingual"
    shared_pv = int(row["shared_plan_version"]) if "shared_plan_version" in row_keys and row["shared_plan_version"] is not None else 1
    gen_status = str(row["status"])
    gen_asset_id = row["asset_id"]
    gen_plan_version = int(row["plan_version"])
    is_pending_adopt = bool(
        gen_status == "completed"
        and gen_asset_id
        and asset_dict is not None
        and gen_asset_id != card_asset_id
        and (card_plan_version is None or gen_plan_version == card_plan_version)
        and (card_shared_plan_version is None or shared_pv == card_shared_plan_version)
    )
    return {
        "id": str(row["id"]),
        "articleId": str(row["article_id"]),
        "cardId": str(row["card_id"]),
        "imageLanguage": img_lang,
        "sharedPlanVersion": shared_pv,
        "planVersion": gen_plan_version,
        "status": gen_status,
        "model": str(row["model"]),
        "size": str(row["size"]),
        "refIds": json.loads(row["ref_ids_json"] or "[]"),
        "assetId": gen_asset_id,
        "asset": asset_dict,
        "isPendingAdopt": is_pending_adopt,
        "revisedPrompt": str(row["revised_prompt"] or ""),
        "errorCode": str(row["error_code"] or ""),
        "errorMessage": str(row["error_message"] or ""),
        "createdAt": str(row["created_at"]),
        "updatedAt": str(row["updated_at"]),
    }


class ImageGenerationRunner:
    """管理有界异步生图线程池与 SQLite 生图记录状态机。"""

    def __init__(
        self,
        db: Database,
        settings: Settings,
        client_factory: Any = None,
    ) -> None:
        self.db = db
        self.settings = settings
        self._custom_client_factory = client_factory
        self._executor = ThreadPoolExecutor(max_workers=3, thread_name_prefix="hit-img-gen")
        self._recover_interrupted_generations()

    def get_client(self) -> OpenAIResponsesClient:
        img_cfg = resolve_effective_image_config(self.db, self.settings)
        if self._custom_client_factory is not None:
            sig = inspect.signature(self._custom_client_factory)
            if len(sig.parameters) >= 1:
                client = self._custom_client_factory(None)
            else:
                client = self._custom_client_factory()
            client.image_config = img_cfg
            client.image_endpoint = (
                f"{img_cfg.base_url.rstrip('/')}"
                if img_cfg.base_url.rstrip("/").endswith("/responses")
                else f"{img_cfg.base_url.rstrip('/')}/responses"
            )
            return client
        return OpenAIResponsesClient(self.settings, image_config=img_cfg)

    def _redact(self, text: str) -> str:
        out = text
        for secret in collect_runtime_secrets(self.db, self.settings):
            out = out.replace(secret, "<redacted>")
        return out

    def _recover_interrupted_generations(self) -> None:
        with self.db.transaction() as conn:
            conn.execute(
                """
                UPDATE image_generations
                SET status = 'failed',
                    error_code = 'SERVER_RESTARTED',
                    error_message = '服务重启中断了 AI 生图任务，请重新点击「一键生图」或改用手动上传。',
                    updated_at = ?
                WHERE status IN ('queued', 'running')
                """,
                (utc_now(),),
            )

    def _format_from_conn(self, conn: sqlite3.Connection, row: sqlite3.Row) -> dict[str, Any]:
        asset_row = (
            conn.execute("SELECT * FROM assets WHERE id = ?", (row["asset_id"],)).fetchone()
            if row["asset_id"]
            else None
        )
        row_keys = set(row.keys())
        img_lang = str(row["image_language"]) if "image_language" in row_keys and row["image_language"] else "bilingual"
        card_row = conn.execute(
            "SELECT asset_id, plan_version, shared_plan_version FROM cards WHERE id = ?",
            (row["card_id"],),
        ).fetchone()
        card_spv = int(card_row["shared_plan_version"] or 1) if card_row else None
        if img_lang in {"zh", "en"}:
            vrow = conn.execute(
                "SELECT asset_id, plan_version FROM card_variants WHERE card_id = ? AND image_language = ?",
                (row["card_id"], img_lang),
            ).fetchone()
            card_asset_id = vrow["asset_id"] if vrow else None
            card_pv = int(vrow["plan_version"]) if vrow else 1
        else:
            card_asset_id = card_row["asset_id"] if card_row else None
            card_pv = int(card_row["plan_version"]) if card_row else None
        return format_generation_record(
            row,
            asset_row=asset_row,
            card_asset_id=card_asset_id,
            card_plan_version=card_pv,
            card_shared_plan_version=card_spv if img_lang in {"zh", "en"} else None,
        )

    def get_generation(self, generation_id: str) -> dict[str, Any]:
        conn = self.db.connect()
        try:
            row = conn.execute("SELECT * FROM image_generations WHERE id = ?", (generation_id,)).fetchone()
            if not row:
                raise HTTPException(
                    status_code=status.HTTP_404_NOT_FOUND,
                    detail={"code": "IMAGE_GEN_NOT_FOUND", "message": "生图任务不存在"},
                )
            return self._format_from_conn(conn, row)
        finally:
            conn.close()

    def list_article_latest_generations(self, article_id: str) -> list[dict[str, Any]]:
        """返回某篇文章每个 (card_id, image_language) 有效代表记录（在途 > 当前版本待采用候选 > 最新记录，不因较新失败覆盖早先有效候选）。"""
        conn = self.db.connect()
        try:
            rows = conn.execute(
                """
                SELECT * FROM image_generations
                WHERE article_id = ?
                ORDER BY created_at DESC, rowid DESC
                """,
                (article_id,),
            ).fetchall()
            grouped: dict[tuple[str, str], list[sqlite3.Row]] = {}
            for row in rows:
                key = (str(row["card_id"]), str(row["image_language"] or "bilingual"))
                grouped.setdefault(key, []).append(row)

            items: list[dict[str, Any]] = []
            for key, key_rows in grouped.items():
                formatted = [self._format_from_conn(conn, r) for r in key_rows]
                active = next((f for f in formatted if f["status"] in {"queued", "running"}), None)
                if active is not None:
                    items.append(active)
                    continue
                pending = next((f for f in formatted if f["isPendingAdopt"]), None)
                if pending is not None:
                    items.append(pending)
                    continue
                items.append(formatted[0])
            return items
        finally:
            conn.close()

    def start_card_generation(
        self,
        card_id: str,
        *,
        prompt_override: str | None = None,
        image_language: str | None = None,
    ) -> dict[str, Any]:
        now = utc_now()
        gen_id = f"igen_{uuid.uuid4().hex[:12]}"
        should_submit = False

        with self.db.transaction() as conn:
            crow = conn.execute("SELECT * FROM cards WHERE id = ?", (card_id,)).fetchone()
            if not crow:
                raise HTTPException(
                    status_code=status.HTTP_404_NOT_FOUND,
                    detail={"code": "CARD_NOT_FOUND", "message": "配图卡片不存在"},
                )
            arow = conn.execute("SELECT reading_layout FROM articles WHERE id = ?", (crow["article_id"],)).fetchone()
            reading_layout = str(arow["reading_layout"] or "paired") if arow else "paired"
            is_cover = bool(crow["is_cover"])

            if is_cover:
                if image_language not in (None, "bilingual"):
                    raise HTTPException(
                        status_code=status.HTTP_400_BAD_REQUEST,
                        detail={"code": "COVER_IMAGE_LANGUAGE_INVALID", "message": "封面图仅支持单一头图（bilingual），不区分中/英变体。"},
                    )
                target_lang = "bilingual"
            else:
                if image_language is None:
                    if reading_layout == "zh_then_en":
                        raise HTTPException(
                            status_code=status.HTTP_400_BAD_REQUEST,
                            detail={"code": "IMAGE_LANGUAGE_REQUIRED", "message": "先中后英模式下生图必须明确指定 imageLanguage（zh 或 en）。"},
                        )
                    target_lang = "bilingual"
                elif image_language in {"bilingual", "zh", "en"}:
                    if reading_layout == "zh_then_en" and image_language == "bilingual":
                        raise HTTPException(
                            status_code=status.HTTP_400_BAD_REQUEST,
                            detail={
                                "code": "BILINGUAL_NOT_ALLOWED_IN_SPLIT",
                                "message": "先中后英模式下正文配图仅允许操作 zh 或 en 变体，禁止写入 bilingual 主卡。",
                            },
                        )
                    target_lang = image_language
                else:
                    raise HTTPException(
                        status_code=status.HTTP_400_BAD_REQUEST,
                        detail={"code": "INVALID_IMAGE_LANGUAGE", "message": f"不支持的 imageLanguage：{image_language}"},
                    )

            client = self.get_client()
            if not client.is_image_configured:
                raise HTTPException(
                    status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                    detail={
                        "code": "AI_IMAGE_NOT_CONFIGURED",
                        "message": "服务端尚未配置 AI 生图模型或 API Key，请改用手动生图并上传。",
                    },
                )

            # 防止同一 (card_id, image_language) 重复并发触发；不同语言变体允许并行生图
            active = conn.execute(
                """
                SELECT * FROM image_generations
                WHERE card_id = ? AND image_language = ? AND status IN ('queued', 'running')
                ORDER BY created_at DESC LIMIT 1
                """,
                (card_id, target_lang),
            ).fetchone()
            if active:
                return self._format_from_conn(conn, active)

            crow_keys = set(crow.keys())
            shared_pv = int(crow["shared_plan_version"]) if "shared_plan_version" in crow_keys and crow["shared_plan_version"] is not None else 1
            if target_lang in {"zh", "en"}:
                vrow = conn.execute(
                    "SELECT * FROM card_variants WHERE card_id = ? AND image_language = ?",
                    (card_id, target_lang),
                ).fetchone()
                stored_prompt = str(vrow["prompt"] or "") if vrow else ""
                effective_ratio = str(vrow["ratio"] or crow["ratio"]) if vrow else str(crow["ratio"])
                plan_version = int(vrow["plan_version"]) if vrow else 1
            else:
                stored_prompt = str(crow["prompt"] or "")
                effective_ratio = str(crow["ratio"])
                plan_version = int(crow["plan_version"])

            effective_prompt = (prompt_override if prompt_override is not None else stored_prompt).strip()
            if not effective_prompt:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail={"code": "PROMPT_EMPTY", "message": "当前卡片尚无生图提示词，请等待提示词就绪或先填写提示词。"},
                )

            if target_lang in {"zh", "en"}:
                try:
                    ref_ids, _ = resolve_locked_refs(json.loads(crow["ref_ids_json"] or "[]"), card_id=card_id)
                except SplitValidationError as exc:
                    raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=exc.to_detail()) from None
            else:
                ref_ids = _ensure_ip_ref_ids(
                    json.loads(crow["ref_ids_json"] or "[]"),
                    is_cover=is_cover,
                )
            target_size = resolve_generation_size(
                str(crow["card_type"]),
                effective_ratio,
                is_cover,
            )
            try:
                conn.execute(
                    """
                    INSERT INTO image_generations (
                        id, article_id, card_id, image_language, shared_plan_version, plan_version,
                        status, model, size, prompt, ref_ids_json, created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, 'queued', ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        gen_id,
                        crow["article_id"],
                        card_id,
                        target_lang,
                        shared_pv,
                        plan_version,
                        client.image_config.image_model,
                        target_size,
                        effective_prompt,
                        json.dumps(ref_ids, ensure_ascii=False),
                        now,
                        now,
                    ),
                )
            except sqlite3.IntegrityError:
                existing = conn.execute(
                    """
                    SELECT * FROM image_generations
                    WHERE card_id = ? AND image_language = ? AND status IN ('queued', 'running')
                    ORDER BY created_at DESC LIMIT 1
                    """,
                    (card_id, target_lang),
                ).fetchone()
                if existing:
                    return self._format_from_conn(conn, existing)
                raise
            row = conn.execute("SELECT * FROM image_generations WHERE id = ?", (gen_id,)).fetchone()
            result = self._format_from_conn(conn, row)
            should_submit = True

        if should_submit:
            self._executor.submit(self._run_generation, gen_id)
        return result

    def start_split_batch_generation(
        self,
        article_id: str,
        *,
        revision: int,
        operation_id: str,
        image_language: str,
        card_ids: list[str],
    ) -> tuple[int, dict[str, Any]]:
        """POST /api/articles/{article_id}/batch-generate-images（§4.2）：按单轨语言、operationId 持久化幂等与并发锁批量生图。"""
        if image_language not in {"zh", "en"}:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail={
                    "code": "INVALID_IMAGE_LANGUAGE",
                    "imageLanguage": image_language,
                    "message": "分区批量生图单次仅接收 zh 或 en。",
                },
            )
        if not (4 <= len(operation_id) <= 128):
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail={"code": "INVALID_OPERATION_ID", "message": "operationId 长度须在 4～128 字符之间。"},
            )
        if not card_ids or len(set(card_ids)) != len(card_ids):
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail={"code": "INVALID_CARD_IDS", "message": "cardIds 必须为非空且不重复的卡片 ID 列表。"},
            )

        digest = canonical_hash(
            {
                "articleId": article_id,
                "revision": revision,
                "imageLanguage": image_language,
                "cardIds": sorted(card_ids),
            }
        )
        new_gen_ids: list[str] = []
        now = utc_now()

        with self.db.transaction() as conn:
            # 1. 先查持久化批次表（先于 revision 检查！）
            existing_batch = conn.execute(
                "SELECT request_digest, status_code, response_json FROM image_gen_batches WHERE article_id = ? AND operation_id = ?",
                (article_id, operation_id),
            ).fetchone()
            if existing_batch is not None:
                if str(existing_batch["request_digest"]) == digest:
                    return int(existing_batch["status_code"]), json.loads(str(existing_batch["response_json"]))
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail={
                        "code": "OPERATION_CONFLICT",
                        "message": f"operationId「{operation_id}」已用于其他请求载荷，请更换新的 operationId。",
                    },
                )

            # 2. 检查文章存在与 revision
            arow = conn.execute("SELECT id, revision, reading_layout FROM articles WHERE id = ?", (article_id,)).fetchone()
            if not arow:
                raise HTTPException(status_code=404, detail={"code": "ARTICLE_NOT_FOUND", "message": "稿件不存在。"})
            if int(arow["revision"]) != revision:
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail={
                        "code": "REVISION_CONFLICT",
                        "message": "稿件版本已更新，请刷新后再发起批量生图。",
                        "currentRevision": int(arow["revision"]),
                    },
                )

            # 3. 逐卡校验存在、非封面、属于活跃组，并按优先级决定排队或跳过
            queued_out: list[dict[str, str]] = []
            skipped_out: list[dict[str, str]] = []
            to_insert: list[dict[str, Any]] = []

            for cid in card_ids:
                crow = conn.execute("SELECT * FROM cards WHERE id = ? AND article_id = ?", (cid, article_id)).fetchone()
                if not crow:
                    raise HTTPException(
                        status_code=404,
                        detail={"code": "CARD_NOT_FOUND", "cardId": cid, "message": f"卡片 {cid} 不存在或不属于当前稿件。"},
                    )
                if bool(crow["is_cover"]):
                    raise HTTPException(
                        status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                        detail={"code": "COVER_NOT_SUPPORTED", "cardId": cid, "message": "封面图不进入分区批量生图。"},
                    )
                grow = conn.execute("SELECT * FROM figure_groups WHERE id = ?", (crow["group_id"],)).fetchone() if crow["group_id"] else None
                if not grow or bool(grow["restored"]):
                    raise HTTPException(
                        status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                        detail={"code": "GROUP_NOT_ACTIVE", "cardId": cid, "message": f"卡片 {cid} 所属配图组已恢复或不存在。"},
                    )

                crow_keys = set(crow.keys())
                shared_pv = int(crow["shared_plan_version"] or 1) if "shared_plan_version" in crow_keys else 1
                vrow = conn.execute(
                    "SELECT * FROM card_variants WHERE card_id = ? AND image_language = ?",
                    (cid, image_language),
                ).fetchone()
                v_plan_pv = int(vrow["plan_version"]) if vrow else 1
                v_shared_pv = int(vrow["shared_plan_version"]) if vrow else 0
                v_asset_id = vrow["asset_id"] if vrow else None
                v_state = str(vrow["state"]) if vrow else "pending"

                # 优先级 1：adopted（当前有效采用资产，且共享版本匹配）
                if vrow and v_state == "adopted" and v_asset_id and v_shared_pv == shared_pv:
                    arow_asset = conn.execute(
                        "SELECT id, shared_plan_version FROM assets WHERE id = ? AND article_id = ? AND card_id = ?",
                        (v_asset_id, article_id, cid),
                    ).fetchone()
                    if arow_asset and int(arow_asset["shared_plan_version"] or 1) == shared_pv:
                        skipped_out.append({"cardId": cid, "reason": "adopted"})
                        continue

                # 优先级 2：in_flight（同卡同语种已有 queued/running）
                active_row = conn.execute(
                    """
                    SELECT id FROM image_generations
                    WHERE card_id = ? AND image_language = ? AND status IN ('queued', 'running')
                    LIMIT 1
                    """,
                    (cid, image_language),
                ).fetchone()
                if active_row:
                    skipped_out.append({"cardId": cid, "reason": "in_flight"})
                    continue

                # 优先级 3：pending_adopt（当前共享和局部版本已有成功候选未处理，不因较新失败记录覆盖）
                pending_rows = conn.execute(
                    """
                    SELECT asset_id FROM image_generations
                    WHERE card_id = ? AND image_language = ?
                      AND shared_plan_version = ? AND plan_version = ?
                      AND status = 'completed' AND asset_id IS NOT NULL
                    ORDER BY created_at DESC
                    """,
                    (cid, image_language, shared_pv, v_plan_pv),
                ).fetchall()
                if any(pr["asset_id"] and pr["asset_id"] != v_asset_id for pr in pending_rows):
                    skipped_out.append({"cardId": cid, "reason": "pending_adopt"})
                    continue

                # 优先级 4：not_ready（提示词缺失、共享版本不匹配、蓝图缺失/失效或参考图指纹不符）
                prompt_text = str(vrow["prompt"] or "").strip() if vrow else ""
                if not prompt_text or v_shared_pv != shared_pv:
                    skipped_out.append({"cardId": cid, "reason": "not_ready"})
                    continue

                # 验证有效已存蓝图与参考图源哈希
                try:
                    raw_refs = json.loads(crow["ref_ids_json"] or "[]")
                    locked_refs, refs_with_hash = resolve_locked_refs(raw_refs, card_id=cid)
                    pairs = extract_source_pairs_projection(
                        [str(p) for p in json.loads(grow["source_pair_ids_json"] or "[]")],
                        json.loads(grow["source_nodes_json"] or "[]"),
                    )
                    raw_vm = crow["visual_mode"] if "visual_mode" in crow_keys else None
                    visual_mode = str(raw_vm) if raw_vm in {"inline", "standalone"} else None
                    raw_copy = json.loads(crow["copy_json"] or "[]")
                    locked_copy = [[str(x) for x in pair] for pair in raw_copy if isinstance(pair, list)] if isinstance(raw_copy, list) else []
                    expected_sh = compute_card_source_hash(
                        card_id=cid,
                        group_id=str(grow["id"]),
                        pairs=pairs,
                        after_zh=str(grow["after_zh"] or ""),
                        after_en=str(grow["after_en"] or ""),
                        card_type=str(crow["card_type"]),
                        visual_mode=visual_mode,
                        goal=str(crow["summary"] or "").strip(),
                        locks={"ratio": str(crow["ratio"]), "refIds": locked_refs, "copyItems": locked_copy},
                        refs=refs_with_hash,
                    )
                    manifest_ok, manifest_obj, _ = is_valid_stored_fact_manifest(
                        str(crow["fact_manifest_json"] or "{}") if "fact_manifest_json" in crow_keys else "{}",
                        expected_source_hash=expected_sh,
                    )
                except SplitValidationError:
                    manifest_ok, manifest_obj, locked_refs = False, None, []

                if not manifest_ok or manifest_obj is None:
                    skipped_out.append({"cardId": cid, "reason": "not_ready"})
                    continue

                eff_ratio = str((vrow["ratio"] if vrow else None) or manifest_obj["blueprint"]["ratio"] or crow["ratio"])
                target_size = resolve_generation_size(str(crow["card_type"]), eff_ratio, False)
                to_insert.append(
                    {
                        "cardId": cid,
                        "sharedPlanVersion": shared_pv,
                        "planVersion": v_plan_pv,
                        "prompt": prompt_text,
                        "size": target_size,
                        "refIds": locked_refs,
                    }
                )

            # 仅在确实有需要入队的新任务时检查 AI 生图通道配置（全跳过时可返回 200）
            client = self.get_client()
            if to_insert and not client.is_image_configured:
                raise HTTPException(
                    status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                    detail={"code": "AI_IMAGE_NOT_CONFIGURED", "message": "服务端尚未配置 AI 生图模型或 API Key。"},
                )

            for item in to_insert:
                gen_id = f"igen_{uuid.uuid4().hex[:12]}"
                try:
                    conn.execute(
                        """
                        INSERT INTO image_generations (
                            id, article_id, card_id, image_language, shared_plan_version, plan_version,
                            status, model, size, prompt, ref_ids_json, created_at, updated_at
                        ) VALUES (?, ?, ?, ?, ?, ?, 'queued', ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            gen_id,
                            article_id,
                            item["cardId"],
                            image_language,
                            item["sharedPlanVersion"],
                            item["planVersion"],
                            client.image_config.image_model,
                            item["size"],
                            item["prompt"],
                            json.dumps(item["refIds"], ensure_ascii=False),
                            now,
                            now,
                        ),
                    )
                    queued_out.append({"cardId": item["cardId"], "generationId": gen_id})
                    new_gen_ids.append(gen_id)
                except sqlite3.IntegrityError:
                    skipped_out.append({"cardId": item["cardId"], "reason": "in_flight"})

            http_code = status.HTTP_202_ACCEPTED if queued_out else status.HTTP_200_OK
            resp_body = {
                "operationId": operation_id,
                "imageLanguage": image_language,
                "revision": revision,
                "queued": queued_out,
                "skipped": skipped_out,
            }
            conn.execute(
                """
                INSERT INTO image_gen_batches (
                    article_id, operation_id, request_digest, status_code, response_json, created_at
                ) VALUES (?, ?, ?, ?, ?, ?)
                """,
                (
                    article_id,
                    operation_id,
                    digest,
                    http_code,
                    json.dumps(resp_body, ensure_ascii=False),
                    now,
                ),
            )

        # 仅新批次在事务提交后投递任务（重放绝不投递）
        for gid in new_gen_ids:
            self._executor.submit(self._run_generation, gid)
        return http_code, resp_body

    def start_article_batch_generation(
        self,
        article_id: str,
        *,
        image_language: str | None = None,
    ) -> dict[str, Any]:
        """为文章中所有「已有提示词、尚未采用、且当前无待核对/进行中任务」的卡片按语言变体批量启动 AI 生图。"""
        conn = self.db.connect()
        try:
            arow = conn.execute("SELECT id, reading_layout FROM articles WHERE id = ?", (article_id,)).fetchone()
            if not arow:
                raise HTTPException(
                    status_code=status.HTTP_404_NOT_FOUND,
                    detail={"code": "ARTICLE_NOT_FOUND", "message": "稿件不存在"},
                )
            reading_layout = str(arow["reading_layout"] or "paired")
            if reading_layout == "zh_then_en":
                raise HTTPException(
                    status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                    detail={
                        "code": "USE_SPLIT_BATCH_ENDPOINT",
                        "message": "先中后英（zh_then_en）模式下请使用 POST /api/articles/{article_id}/batch-generate-images 并附带 revision、operationId 与 imageLanguage（zh 或 en）。",
                    },
                )
            client = self.get_client()
            if not client.is_image_configured:
                raise HTTPException(
                    status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                    detail={
                        "code": "AI_IMAGE_NOT_CONFIGURED",
                        "message": "服务端尚未配置 AI 生图模型或 API Key。",
                    },
                )
            if image_language is None:
                target_lang = "bilingual"
            elif image_language in {"bilingual", "zh", "en"}:
                target_lang = image_language
            else:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail={"code": "INVALID_IMAGE_LANGUAGE", "message": f"不支持的 imageLanguage：{image_language}"},
                )

            cards = conn.execute(
                """
                SELECT c.* FROM cards c
                LEFT JOIN figure_groups g ON c.group_id = g.id
                WHERE c.article_id = ?
                  AND (c.is_cover = 1 OR g.id IS NULL OR g.restored = 0)
                ORDER BY c.is_cover DESC, c.card_number ASC
                """,
                (article_id,),
            ).fetchall()
            variants_by_card: dict[str, sqlite3.Row] = {}
            if target_lang in {"zh", "en"}:
                for vrow in conn.execute(
                    "SELECT * FROM card_variants WHERE article_id = ? AND image_language = ?",
                    (article_id, target_lang),
                ).fetchall():
                    variants_by_card[str(vrow["card_id"])] = vrow
            latest_by_key = {
                (item["cardId"], item.get("imageLanguage", "bilingual")): item
                for item in self.list_article_latest_generations(article_id)
            }
        finally:
            conn.close()

        started: list[dict[str, Any]] = []
        skipped = 0
        for c in cards:
            cid = str(c["id"])
            is_cover = bool(c["is_cover"])
            if target_lang in {"zh", "en"}:
                if is_cover:
                    continue
                vrow = variants_by_card.get(cid)
                prompt = str(vrow["prompt"] or "").strip() if vrow else ""
                adopted = bool(vrow and vrow["state"] == "adopted" and vrow["asset_id"])
            else:
                if reading_layout == "zh_then_en" and not is_cover:
                    continue
                prompt = str(c["prompt"] or "").strip()
                adopted = bool(c["state"] == "adopted" and c["asset_id"])
            if not prompt or adopted:
                skipped += 1
                continue
            latest = latest_by_key.get((cid, target_lang))
            if latest and (latest["status"] in {"queued", "running"} or latest["isPendingAdopt"]):
                skipped += 1
                continue
            started.append(self.start_card_generation(cid, image_language=target_lang))

        return {"items": started, "startedCount": len(started), "skippedCount": skipped}

    def _run_generation(self, gen_id: str) -> None:
        conn = self.db.connect()
        try:
            row = conn.execute("SELECT * FROM image_generations WHERE id = ?", (gen_id,)).fetchone()
            if not row or str(row["status"]) != "queued":
                return
            crow = conn.execute("SELECT * FROM cards WHERE id = ?", (row["card_id"],)).fetchone()
            if not crow:
                return
            if crow["group_id"]:
                grow = conn.execute("SELECT restored FROM figure_groups WHERE id = ?", (crow["group_id"],)).fetchone()
                if not grow or bool(grow["restored"]):
                    return
            article_id = str(row["article_id"])
            card_id = str(row["card_id"])
            row_keys = set(row.keys())
            image_language = str(row["image_language"]) if "image_language" in row_keys and row["image_language"] else "bilingual"
            shared_plan_version = int(row["shared_plan_version"]) if "shared_plan_version" in row_keys and row["shared_plan_version"] is not None else 1
            plan_version = int(row["plan_version"])
            prompt = str(row["prompt"])
            ref_ids = json.loads(row["ref_ids_json"] or "[]")
            size = str(row["size"] or "1024x1536")
            is_cover = bool(crow["is_cover"])
        finally:
            conn.close()

        with self.db.transaction() as tx:
            cur_st = tx.execute("SELECT status FROM image_generations WHERE id = ?", (gen_id,)).fetchone()
            if not cur_st or str(cur_st["status"]) != "queued":
                return
            tx.execute(
                "UPDATE image_generations SET status = 'running', updated_at = ? WHERE id = ?",
                (utc_now(), gen_id),
            )

        try:
            if image_language in {"zh", "en"}:
                try:
                    ref_ids, _ = resolve_locked_refs(ref_ids, card_id=card_id)
                except SplitValidationError as exc:
                    raise AIError(exc.message, code=exc.code) from None
            ref_images = load_reference_images(ref_ids)
            effective_prompt = prompt
            if is_cover and "2.35:1" not in effective_prompt and "2.35：1" not in effective_prompt:
                effective_prompt = (
                    "【公众号封面硬性画幅要求：2.35:1 超宽横版头图】母图按横版构图生成后将自动居中裁切为 2.35:1，"
                    "请务必将全部标题文字、IP 人物头部与核心主体严格集中在画面纵向中间 20%～80% 安全带内，上下各 20% 仅留自然延伸背景。\n\n"
                    f"{effective_prompt}"
                )
            client = self.get_client()
            gen_res = client.generate_image(
                prompt=effective_prompt,
                reference_images=ref_images,
                size=size,
            )
            final_bytes = _crop_cover_to_235(gen_res["image_bytes"]) if is_cover else gen_res["image_bytes"]

            with self.db.transaction() as tx:
                # 卡片可能在生图期间被恢复/删除，或任务被快照回滚失效；写入前复检状态与组存活
                cur_gen = tx.execute("SELECT status FROM image_generations WHERE id = ?", (gen_id,)).fetchone()
                if not cur_gen or str(cur_gen["status"]) != "running":
                    return
                still_exists = tx.execute(
                    "SELECT id, group_id, plan_version, shared_plan_version FROM cards WHERE id = ?",
                    (card_id,),
                ).fetchone()
                if not still_exists:
                    tx.execute(
                        "UPDATE image_generations SET status = 'failed', error_code = 'CARD_REMOVED', error_message = '卡片已被删除，迟到结果已忽略', updated_at = ? WHERE id = ?",
                        (utc_now(), gen_id),
                    )
                    return
                if still_exists["group_id"]:
                    grow_now = tx.execute("SELECT restored FROM figure_groups WHERE id = ?", (still_exists["group_id"],)).fetchone()
                    if not grow_now or bool(grow_now["restored"]):
                        tx.execute(
                            "UPDATE image_generations SET status = 'failed', error_code = 'GROUP_RESTORED', error_message = '配图组已恢复原文，迟到结果已忽略', updated_at = ? WHERE id = ?",
                            (utc_now(), gen_id),
                        )
                        return
                # 复检 shared_plan_version / plan_version，防止迟到生图写入孤儿资产
                card_keys_now = set(still_exists.keys())
                cur_card_spv = int(still_exists["shared_plan_version"] or 1) if "shared_plan_version" in card_keys_now else 1
                cur_card_pv = int(still_exists["plan_version"] or 1)
                is_stale_gen = False
                if image_language in {"zh", "en"}:
                    vrow_now = tx.execute(
                        "SELECT shared_plan_version, plan_version FROM card_variants WHERE card_id = ? AND image_language = ?",
                        (card_id, image_language),
                    ).fetchone()
                    if shared_plan_version < cur_card_spv:
                        is_stale_gen = True
                    elif vrow_now is not None and (
                        shared_plan_version < int(vrow_now["shared_plan_version"] or 1)
                        or plan_version < int(vrow_now["plan_version"] or 1)
                    ):
                        is_stale_gen = True
                elif plan_version < cur_card_pv:
                    is_stale_gen = True
                if is_stale_gen:
                    tx.execute(
                        "UPDATE image_generations SET status = 'failed', error_code = 'STALE_GENERATION_VERSION', error_message = '卡片方案版本在生图期间已更新，迟到结果已忽略', updated_at = ? WHERE id = ?",
                        (utc_now(), gen_id),
                    )
                    return
                asset = store_validated_image(
                    tx,
                    self.settings,
                    article_id=article_id,
                    raw_bytes=final_bytes,
                    card_id=card_id,
                    image_language=image_language,
                    shared_plan_version=shared_plan_version,
                    plan_version=plan_version,
                    kind="card_image",
                    is_cover=is_cover,
                )
                tx.execute(
                    """
                    UPDATE image_generations
                    SET status = 'completed',
                        model = ?,
                        size = ?,
                        asset_id = ?,
                        revised_prompt = ?,
                        error_code = '',
                        error_message = '',
                        updated_at = ?
                    WHERE id = ?
                    """,
                    (
                        str(gen_res.get("model") or client.image_config.image_model),
                        str(gen_res.get("size") or size),
                        asset["id"],
                        str(gen_res.get("revised_prompt") or "")[:2000],
                        utc_now(),
                        gen_id,
                    ),
                )
        except (AIError, AssetValidationError) as exc:
            err_code = getattr(exc, "code", "IMAGE_VALIDATION_ERROR")
            err_msg = self._redact(str(exc))[:300]
            with self.db.transaction() as tx:
                tx.execute(
                    """
                    UPDATE image_generations
                    SET status = 'failed',
                        error_code = ?,
                        error_message = ?,
                        updated_at = ?
                    WHERE id = ?
                    """,
                    (err_code, err_msg, utc_now(), gen_id),
                )
        except Exception as exc:
            err_msg = self._redact(f"AI 生图异常：{type(exc).__name__}")[:300]
            with self.db.transaction() as tx:
                tx.execute(
                    """
                    UPDATE image_generations
                    SET status = 'failed',
                        error_code = 'UNEXPECTED_ERROR',
                        error_message = ?,
                        updated_at = ?
                    WHERE id = ?
                    """,
                    (err_msg, utc_now(), gen_id),
                )
