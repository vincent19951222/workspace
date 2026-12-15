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
) -> dict[str, Any]:
    asset_dict: dict[str, Any] | None = None
    if asset_row is not None:
        if isinstance(asset_row, dict):
            asset_dict = {
                "id": asset_row["id"],
                "articleId": asset_row["article_id"],
                "cardId": asset_row["card_id"],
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
            asset_dict = {
                "id": aid,
                "articleId": str(asset_row["article_id"]),
                "cardId": asset_row["card_id"],
                "planVersion": int(asset_row["plan_version"]),
                "mimeType": str(asset_row["mime_type"]),
                "width": int(asset_row["width"]),
                "height": int(asset_row["height"]),
                "origSize": int(asset_row["orig_size"]),
                "compressedSize": int(asset_row["compressed_size"]),
                "url": f"/api/assets/{aid}?variant=compressed",
                "origUrl": f"/api/assets/{aid}?variant=orig",
            }

    gen_status = str(row["status"])
    gen_asset_id = row["asset_id"]
    gen_plan_version = int(row["plan_version"])
    is_pending_adopt = bool(
        gen_status == "completed"
        and gen_asset_id
        and asset_dict is not None
        and gen_asset_id != card_asset_id
        and (card_plan_version is None or gen_plan_version == card_plan_version)
    )
    return {
        "id": str(row["id"]),
        "articleId": str(row["article_id"]),
        "cardId": str(row["card_id"]),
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
        card_row = conn.execute(
            "SELECT asset_id, plan_version FROM cards WHERE id = ?",
            (row["card_id"],),
        ).fetchone()
        return format_generation_record(
            row,
            asset_row=asset_row,
            card_asset_id=card_row["asset_id"] if card_row else None,
            card_plan_version=int(card_row["plan_version"]) if card_row else None,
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
        """返回某篇文章每张卡片最近一条生图任务记录。"""
        conn = self.db.connect()
        try:
            rows = conn.execute(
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
            seen_cards: set[str] = set()
            items: list[dict[str, Any]] = []
            for row in rows:
                cid = str(row["card_id"])
                if cid in seen_cards:
                    continue
                seen_cards.add(cid)
                items.append(self._format_from_conn(conn, row))
            return items
        finally:
            conn.close()

    def start_card_generation(
        self,
        card_id: str,
        *,
        prompt_override: str | None = None,
    ) -> dict[str, Any]:
        client = self.get_client()
        if not client.is_image_configured:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail={
                    "code": "AI_IMAGE_NOT_CONFIGURED",
                    "message": "服务端尚未配置 AI 生图模型或 API Key，请改用手动生图并上传。",
                },
            )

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
            # 防止同卡重复并发触发：已有排队/生图中任务则直接返回
            active = conn.execute(
                """
                SELECT * FROM image_generations
                WHERE card_id = ? AND status IN ('queued', 'running')
                ORDER BY created_at DESC LIMIT 1
                """,
                (card_id,),
            ).fetchone()
            if active:
                return self._format_from_conn(conn, active)

            effective_prompt = (prompt_override if prompt_override is not None else str(crow["prompt"] or "")).strip()
            if not effective_prompt:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail={"code": "PROMPT_EMPTY", "message": "当前卡片尚无生图提示词，请等待提示词就绪或先填写提示词。"},
                )

            ref_ids = _ensure_ip_ref_ids(
                json.loads(crow["ref_ids_json"] or "[]"),
                is_cover=bool(crow["is_cover"]),
            )
            target_size = resolve_generation_size(
                str(crow["card_type"]),
                str(crow["ratio"]),
                bool(crow["is_cover"]),
            )
            conn.execute(
                """
                INSERT INTO image_generations (
                    id, article_id, card_id, plan_version, status, model, size,
                    prompt, ref_ids_json, created_at, updated_at
                ) VALUES (?, ?, ?, ?, 'queued', ?, ?, ?, ?, ?, ?)
                """,
                (
                    gen_id,
                    crow["article_id"],
                    card_id,
                    int(crow["plan_version"]),
                    client.image_config.image_model,
                    target_size,
                    effective_prompt,
                    json.dumps(ref_ids, ensure_ascii=False),
                    now,
                    now,
                ),
            )
            row = conn.execute("SELECT * FROM image_generations WHERE id = ?", (gen_id,)).fetchone()
            result = self._format_from_conn(conn, row)
            should_submit = True

        if should_submit:
            self._executor.submit(self._run_generation, gen_id)
        return result

    def start_article_batch_generation(self, article_id: str) -> dict[str, Any]:
        """为文章中所有「已有提示词、尚未采用、且当前无待核对/进行中任务」的卡片批量启动 AI 生图。"""
        client = self.get_client()
        if not client.is_image_configured:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail={
                    "code": "AI_IMAGE_NOT_CONFIGURED",
                    "message": "服务端尚未配置 AI 生图模型或 API Key。",
                },
            )

        conn = self.db.connect()
        try:
            arow = conn.execute("SELECT id FROM articles WHERE id = ?", (article_id,)).fetchone()
            if not arow:
                raise HTTPException(
                    status_code=status.HTTP_404_NOT_FOUND,
                    detail={"code": "ARTICLE_NOT_FOUND", "message": "稿件不存在"},
                )
            cards = conn.execute(
                "SELECT * FROM cards WHERE article_id = ? ORDER BY is_cover DESC, card_number ASC",
                (article_id,),
            ).fetchall()
            latest_by_card = {item["cardId"]: item for item in self.list_article_latest_generations(article_id)}
        finally:
            conn.close()

        started: list[dict[str, Any]] = []
        skipped = 0
        for c in cards:
            cid = str(c["id"])
            prompt = str(c["prompt"] or "").strip()
            if not prompt:
                skipped += 1
                continue
            if c["state"] == "adopted" and c["asset_id"]:
                skipped += 1
                continue
            latest = latest_by_card.get(cid)
            if latest and (latest["status"] in {"queued", "running"} or latest["isPendingAdopt"]):
                skipped += 1
                continue
            started.append(self.start_card_generation(cid))

        return {"items": started, "startedCount": len(started), "skippedCount": skipped}

    def _run_generation(self, gen_id: str) -> None:
        conn = self.db.connect()
        try:
            row = conn.execute("SELECT * FROM image_generations WHERE id = ?", (gen_id,)).fetchone()
            if not row:
                return
            crow = conn.execute("SELECT * FROM cards WHERE id = ?", (row["card_id"],)).fetchone()
            if not crow:
                return
            article_id = str(row["article_id"])
            card_id = str(row["card_id"])
            plan_version = int(row["plan_version"])
            prompt = str(row["prompt"])
            ref_ids = json.loads(row["ref_ids_json"] or "[]")
            size = str(row["size"] or "1024x1536")
            is_cover = bool(crow["is_cover"])
        finally:
            conn.close()

        with self.db.transaction() as tx:
            tx.execute(
                "UPDATE image_generations SET status = 'running', updated_at = ? WHERE id = ?",
                (utc_now(), gen_id),
            )

        try:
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
                # 卡片可能在生图期间被恢复为文字而删除，写入前再确认一次卡片存在
                still_exists = tx.execute("SELECT id FROM cards WHERE id = ?", (card_id,)).fetchone()
                if not still_exists:
                    return
                asset = store_validated_image(
                    tx,
                    self.settings,
                    article_id=article_id,
                    raw_bytes=final_bytes,
                    card_id=card_id,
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
