"""受控图片资产校验、压缩副本生成与存储服务。"""

from __future__ import annotations

import hashlib
import io
import sqlite3
import uuid
from pathlib import Path
from typing import Any

from PIL import Image, ImageOps

from .config import Settings
from .db import utc_now

BODY_IMAGE_LIMIT = 1_000_000
COVER_IMAGE_LIMIT = 2_000_000
MAX_IMAGE_PIXELS = 40_000_000


class AssetValidationError(ValueError):
    pass


def _compress_for_wechat(raw: bytes, image: Image.Image, limit: int) -> tuple[bytes, str]:
    if len(raw) < limit:
        mime = "image/png" if image.format == "PNG" else "image/jpeg"
        return raw, mime

    oriented = ImageOps.exif_transpose(image)
    if image.format == "PNG":
        out = io.BytesIO()
        oriented.save(out, "PNG", optimize=True)
        if out.tell() < limit:
            return out.getvalue(), "image/png"

    rgba = oriented.convert("RGBA")
    rgb = Image.new("RGB", rgba.size, "white")
    rgb.paste(rgba, mask=rgba.getchannel("A"))
    for max_side in (None, 2400, 1800, 1200, 800):
        if max_side:
            rgb.thumbnail((max_side, max_side), Image.Resampling.LANCZOS)
        for quality in (92, 85, 75):
            out = io.BytesIO()
            rgb.save(out, "JPEG", quality=quality, optimize=True)
            if out.tell() < limit:
                return out.getvalue(), "image/jpeg"
    raise AssetValidationError("图片压缩后仍超过微信公众号大小限制，请裁剪分辨率后重新上传。")


def store_validated_image(
    conn: sqlite3.Connection,
    settings: Settings,
    *,
    article_id: str,
    raw_bytes: bytes,
    card_id: str | None = None,
    image_language: str = "bilingual",
    shared_plan_version: int = 1,
    plan_version: int = 1,
    kind: str = "card_image",
    is_cover: bool = False,
) -> dict[str, Any]:
    if not raw_bytes:
        raise AssetValidationError("图片内容为空。")
    if len(raw_bytes) > settings.max_image_bytes:
        raise AssetValidationError(f"图片超过 {settings.max_image_bytes // (1024 * 1024)} MB 限制。")

    # 魔数快速校验（仅允许 JPG / PNG）
    is_jpg = raw_bytes[:3] == b"\xff\xd8\xff"
    is_png = raw_bytes[:8] == b"\x89PNG\r\n\x1a\n"
    if not (is_jpg or is_png):
        raise AssetValidationError("仅支持有效的 JPG 或 PNG 图片文件。")

    try:
        with Image.open(io.BytesIO(raw_bytes)) as img:
            width, height = img.size
            if width <= 0 or height <= 0 or width * height > MAX_IMAGE_PIXELS:
                raise AssetValidationError("图片尺寸异常或超过允许像素上限。")
            img.load()
            if img.format not in {"JPEG", "PNG"}:
                raise AssetValidationError("仅支持 JPG 或 PNG 格式图片。")
            if getattr(img, "is_animated", False):
                raise AssetValidationError("不支持动态图片，请上传静态 JPG 或 PNG。")
            orig_mime = "image/png" if img.format == "PNG" else "image/jpeg"
            limit = COVER_IMAGE_LIMIT if is_cover else BODY_IMAGE_LIMIT
            comp_bytes, comp_mime = _compress_for_wechat(raw_bytes, img, limit)
    except AssetValidationError:
        raise
    except Exception as exc:
        raise AssetValidationError("无法解码该图片，请确认文件未损坏后重试。") from exc

    asset_id = f"ast_{uuid.uuid4().hex[:12]}"
    orig_ext = ".png" if orig_mime == "image/png" else ".jpg"
    comp_ext = ".png" if comp_mime == "image/png" else ".jpg"
    article_dir = settings.assets_dir / article_id
    article_dir.mkdir(parents=True, exist_ok=True)

    orig_rel = f"{article_id}/{asset_id}_orig{orig_ext}"
    comp_rel = f"{article_id}/{asset_id}_comp{comp_ext}"
    (settings.assets_dir / orig_rel).write_bytes(raw_bytes)
    (settings.assets_dir / comp_rel).write_bytes(comp_bytes)

    digest = hashlib.sha256(raw_bytes).hexdigest()
    now = utc_now()
    conn.execute(
        """
        INSERT INTO assets (
            id, article_id, card_id, image_language, shared_plan_version, plan_version, kind, mime_type,
            width, height, orig_size, compressed_size, sha256,
            orig_rel_path, compressed_rel_path, created_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            asset_id,
            article_id,
            card_id,
            image_language,
            shared_plan_version,
            plan_version,
            kind,
            orig_mime,
            width,
            height,
            len(raw_bytes),
            len(comp_bytes),
            digest,
            orig_rel,
            comp_rel,
            now,
        ),
    )

    return {
        "id": asset_id,
        "articleId": article_id,
        "cardId": card_id,
        "imageLanguage": image_language,
        "sharedPlanVersion": shared_plan_version,
        "planVersion": plan_version,
        "kind": kind,
        "mimeType": orig_mime,
        "compressedMimeType": comp_mime,
        "width": width,
        "height": height,
        "origSize": len(raw_bytes),
        "compressedSize": len(comp_bytes),
        "sha256": digest,
        "url": f"/api/assets/{asset_id}?variant=compressed",
        "origUrl": f"/api/assets/{asset_id}?variant=orig",
        "createdAt": now,
    }
