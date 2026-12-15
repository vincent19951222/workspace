"""微信公众号草稿箱分阶段推送状态机。

严格遵循 plan.md §2.4 与 §5.4：
- 复用 .agents/skills/wechat-publish/scripts/{article_images.py, wechat_api.py}
- 按 operationId 幂等：同次连点/重放/重连仅返回原操作状态，绝不重复创建草稿
- 每次主动「再次新建微信草稿」使用新的 operationId，不修改旧草稿、不群发
- 收到 draft/add 返回 media_id 后立即持久化，再执行 draft/get 回读校验
- 发生 WeChatResponseUnknown（创建结果未知）时置为 unknown，严禁自动重试
- 收到 media_id 后仅允许重查该 ID（recheck_readback），绝不重新调用 draft/add
- 严禁读取任意磁盘路径或外部图片 URL；仅允许受控 assets_dir 与指定的排版素材与旧版头像
"""

from __future__ import annotations

import sqlite3
import sys
import uuid
from pathlib import Path
from typing import Any, Callable

from fastapi import HTTPException, status

from ..ai_config_service import collect_runtime_secrets
from ..article_service import load_article_bundle, save_recovery_snapshot
from ..config import MEDIA_ROOT, PUBLISH_VENDOR_ROOT, Settings
from ..db import Database, utc_now
from ..renderer import LAYOUT_IMAGES, render_serialized_hit_style
from ..serializer import SerializationError, serialize_article
from ..wechat_config_service import resolve_effective_wechat_config

if str(PUBLISH_VENDOR_ROOT) not in sys.path:
    sys.path.insert(0, str(PUBLISH_VENDOR_ROOT))

from article_images import ImageTags, prepare_image, wechat_url  # noqa: E402
from wechat_api import WeChatAPI, WeChatError, WeChatResponseUnknown  # noqa: E402

BODY_IMAGE_LIMIT = 1_000_000
COVER_IMAGE_LIMIT = 2_000_000
MAX_HTML_BYTES = 1_000_000


def _push_row_to_dict(row: sqlite3.Row) -> dict[str, Any]:
    return {
        "id": row["id"],
        "operationId": row["operation_id"],
        "articleId": row["article_id"],
        "articleRevision": int(row["article_revision"]),
        "stage": row["stage"],
        "status": row["status"],
        "wechatMediaId": row["wechat_media_id"],
        "readbackStatus": row["readback_status"],
        "errorMessage": row["error_message"],
        "createdAt": row["created_at"],
        "updatedAt": row["updated_at"],
    }


class WeChatPushService:
    def __init__(
        self,
        db: Database,
        settings: Settings,
        api_factory: Callable[[], WeChatAPI] | None = None,
    ) -> None:
        self.db = db
        self.settings = settings
        self._api_factory = api_factory
        self._recover_interrupted_pushes()

    def _connect_wechat(self) -> WeChatAPI:
        if self._api_factory is not None:
            return self._api_factory()
        wx_cfg = resolve_effective_wechat_config(self.db, self.settings)
        if not wx_cfg.configured:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail={"code": "WECHAT_NOT_CONFIGURED", "message": "尚未配置微信公众号 AppID 或 AppSecret，请在后台管理中填写。"},
            )
        return WeChatAPI(wx_cfg.app_id, wx_cfg.app_secret)

    def _redact(self, text: str) -> str:
        out = text
        for s in collect_runtime_secrets(self.db, self.settings):
            out = out.replace(s, "<redacted>")
        return out

    def _recover_interrupted_pushes(self) -> None:
        """服务重启后安全收敛中断的推稿记录，创建结果不明时严禁重放。"""
        now = utc_now()
        with self.db.transaction() as conn:
            rows = conn.execute("SELECT * FROM pushes WHERE status = 'running'").fetchall()
            for r in rows:
                if r["wechat_media_id"]:
                    conn.execute(
                        """
                        UPDATE pushes
                        SET status = 'created_readback_failed',
                            readback_status = 'pending',
                            error_message = '草稿已创建，服务重启中断了回读校验，请点击「仅重查回读」。',
                            updated_at = ?
                        WHERE id = ?
                        """,
                        (now, r["id"]),
                    )
                elif r["stage"] == "add_draft":
                    conn.execute(
                        """
                        UPDATE pushes
                        SET status = 'unknown',
                            error_message = '服务重启时正在调用 draft/add，创建结果未知，请先人工核对微信草稿箱，切勿自动重试。',
                            updated_at = ?
                        WHERE id = ?
                        """,
                        (now, r["id"]),
                    )
                else:
                    conn.execute(
                        """
                        UPDATE pushes
                        SET status = 'failed',
                            error_message = '服务重启中断了图片上传阶段（未创建草稿），可重新发起推送。',
                            updated_at = ?
                        WHERE id = ?
                        """,
                        (now, r["id"]),
                    )

    def _resolve_allowed_local_image(self, src: str) -> Path:
        """严格白名单校验正文图路径：仅允许受控 assets_dir 下文件或指定的排版素材与旧版头像。"""
        if not src:
            raise ValueError("发现空图片地址")
        candidate = Path(src).resolve()
        allowed_images = {path.resolve() for path in LAYOUT_IMAGES.values()}
        allowed_images.add((MEDIA_ROOT / "icon.jpg").resolve())
        is_allowed = candidate.is_relative_to(self.settings.assets_dir.resolve()) or candidate in allowed_images
        if not is_allowed or not candidate.is_file():
            raise ValueError(f"图片路径不在受控目录内或文件缺失：{Path(src).name}")
        return candidate

    def _verify_readback(
        self,
        api: WeChatAPI,
        *,
        media_id: str,
        expected_title: str,
        expected_image_count: int | None,
    ) -> tuple[bool, str]:
        """调用 draft/get 回读核对标题、非空正文、封面存在、正文图片数量与微信域名。"""
        result = api.get_draft(media_id)
        articles = result.get("news_item") or []
        saved = articles[0] if articles else {}
        saved_content = saved.get("content") or ""
        saved_images = ImageTags(saved_content).images

        reasons: list[str] = []
        if saved.get("title") != expected_title:
            reasons.append("回读标题与预期不一致")
        if not saved_content.strip():
            reasons.append("回读正文为空")
        if not (saved.get("thumb_media_id") or saved.get("thumb_url")):
            reasons.append("回读缺少封面素材")
        if expected_image_count is not None and len(saved_images) != expected_image_count:
            reasons.append(f"回读正文图数量不符（预期 {expected_image_count}，实际 {len(saved_images)}）")
        if any(not wechat_url(img.src) for img in saved_images):
            reasons.append("回读正文存在非微信域名图片")

        if reasons:
            return False, "草稿已创建，但回读核对未通过：" + "；".join(reasons)
        return True, f"回读通过：标题、封面与 {len(saved_images)} 张正文图均已核对一致。"

    def get_push(self, push_id: str) -> dict[str, Any]:
        conn = self.db.connect()
        try:
            row = conn.execute("SELECT * FROM pushes WHERE id = ?", (push_id,)).fetchone()
            if not row:
                raise HTTPException(status_code=404, detail={"code": "PUSH_NOT_FOUND", "message": "推稿记录不存在"})
            return _push_row_to_dict(row)
        finally:
            conn.close()

    def list_article_pushes(self, article_id: str) -> list[dict[str, Any]]:
        conn = self.db.connect()
        try:
            rows = conn.execute(
                "SELECT * FROM pushes WHERE article_id = ? ORDER BY created_at DESC LIMIT 10",
                (article_id,),
            ).fetchall()
            return [_push_row_to_dict(r) for r in rows]
        finally:
            conn.close()

    def resolve_unknown_push(self, push_id: str) -> dict[str, Any]:
        """作者人工核对微信草稿箱确认未创建后，解除 unknown 阻断状态。"""
        with self.db.transaction() as conn:
            row = conn.execute("SELECT * FROM pushes WHERE id = ?", (push_id,)).fetchone()
            if not row:
                raise HTTPException(status_code=404, detail={"code": "PUSH_NOT_FOUND", "message": "推稿记录不存在"})
            if row["status"] != "unknown":
                return _push_row_to_dict(row)
            now = utc_now()
            conn.execute(
                """
                UPDATE pushes
                SET status = 'resolved_manual',
                    error_message = '作者已人工核对微信草稿箱，确认未创建重复草稿。',
                    updated_at = ?
                WHERE id = ?
                """,
                (now, push_id),
            )
            updated = conn.execute("SELECT * FROM pushes WHERE id = ?", (push_id,)).fetchone()
            return _push_row_to_dict(updated)

    def recheck_readback(self, push_id: str) -> dict[str, Any]:
        """收到草稿 ID 后仅重查该 ID（draft/get），绝不重新调用 draft/add。"""
        conn = self.db.connect()
        try:
            row = conn.execute("SELECT * FROM pushes WHERE id = ?", (push_id,)).fetchone()
            if not row:
                raise HTTPException(status_code=404, detail={"code": "PUSH_NOT_FOUND", "message": "推稿记录不存在"})
            if not row["wechat_media_id"]:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail={"code": "NO_MEDIA_ID", "message": "该次推送尚未收到微信草稿 ID，禁止重查或自动重建，请先人工核对草稿箱。"},
                )
            arow = conn.execute("SELECT title FROM articles WHERE id = ?", (row["article_id"],)).fetchone()
            expected_title = arow["title"] if arow else ""
            media_id = row["wechat_media_id"]
        finally:
            conn.close()

        try:
            api = self._connect_wechat()
            ok, msg = self._verify_readback(
                api,
                media_id=media_id,
                expected_title=expected_title,
                expected_image_count=None,
            )
        except (WeChatError, WeChatResponseUnknown) as exc:
            ok = False
            msg = self._redact(f"重查回读失败：{exc}")

        with self.db.transaction() as conn:
            conn.execute(
                """
                UPDATE pushes
                SET stage = ?, status = ?, readback_status = ?, error_message = ?, updated_at = ?
                WHERE id = ?
                """,
                (
                    "done" if ok else "readback",
                    "verified" if ok else "created_readback_failed",
                    "passed" if ok else "failed",
                    "" if ok else msg,
                    utc_now(),
                    push_id,
                ),
            )
            updated = conn.execute("SELECT * FROM pushes WHERE id = ?", (push_id,)).fetchone()
            return _push_row_to_dict(updated)

    def create_draft(
        self,
        article_id: str,
        *,
        expected_revision: int,
        operation_id: str,
    ) -> dict[str, Any]:
        """按 operationId 幂等执行：预检 -> 锁定快照 -> 传正文图 -> 传封面 -> draft/add -> 落盘 ID -> draft/get 回读。"""
        op_id = operation_id.strip()
        if not op_id:
            raise HTTPException(status_code=400, detail={"code": "OPERATION_ID_REQUIRED", "message": "缺少本次操作 ID"})

        # 1. 幂等快速路径 + 修订号/预检/快照锁定（单一事务内原子完成，防毫秒级并发双击）
        with self.db.transaction() as conn:
            existing = conn.execute("SELECT * FROM pushes WHERE operation_id = ?", (op_id,)).fetchone()
            if existing:
                if existing["article_id"] != article_id:
                    raise HTTPException(
                        status_code=status.HTTP_409_CONFLICT,
                        detail={"code": "OPERATION_ID_MISMATCH", "message": "该操作 ID 已被其他稿件占用，请生成新操作 ID。"},
                    )
                return _push_row_to_dict(existing)

            # 若存在尚未人工核对的 unknown 记录，阻断新建，防产生重复草稿
            unresolved_unknown = conn.execute(
                "SELECT id FROM pushes WHERE article_id = ? AND status = 'unknown' ORDER BY created_at DESC LIMIT 1",
                (article_id,),
            ).fetchone()
            if unresolved_unknown:
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail={
                        "code": "UNKNOWN_PUSH_PENDING",
                        "message": "上次送稿创建结果未知，请先人工核对微信草稿箱并确认后再发起新的推送。",
                        "pushId": unresolved_unknown["id"],
                    },
                )

            bundle = load_article_bundle(conn, article_id)
            art = bundle["article"]
            if int(art["revision"]) != expected_revision:
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail={
                        "code": "REVISION_CONFLICT",
                        "message": f"页面版本已过时（当前 v{art['revision']}，你提交的是 v{expected_revision}），请刷新核对后再送稿。",
                        "currentRevision": int(art["revision"]),
                    },
                )

            # 完整预检：正文、标题、署名、摘要、封面、未决图位、运行中任务、HTML 体积
            try:
                preview_ser = serialize_article(
                    article=art,
                    groups=bundle["groups"],
                    cards=bundle["cards"],
                    assets=bundle["assets"],
                    assets_dir=self.settings.assets_dir,
                    mode="preview",
                )
            except SerializationError as exc:
                raise HTTPException(
                    status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                    detail={"code": "SERIALIZATION_ERROR", "nodeId": exc.node_id, "message": exc.message},
                ) from None

            issues: list[dict[str, Any]] = []
            if not art["title"].strip():
                issues.append({"kind": "meta", "field": "title", "message": "文章标题为空"})
            if not art["author"].strip():
                issues.append({"kind": "meta", "field": "author", "message": "文章署名为空"})
            if not art["digest"].strip():
                issues.append({"kind": "meta", "field": "digest", "message": "文章摘要为空"})
            if not preview_ser.plain_text.strip() and not any(b.kind == "image" for b in preview_ser.render_blocks):
                issues.append({"kind": "meta", "field": "body", "message": "正文为空"})
            if bundle["active_job"] and bundle["active_job"]["status"] in ("queued", "running"):
                issues.append({"kind": "job", "jobId": bundle["active_job"]["id"], "message": "仍有后台排版任务执行中"})
            issues.extend(preview_ser.unresolved)

            if issues:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail={
                        "code": "PREFLIGHT_FAILED",
                        "message": f"送稿预检未通过，尚有 {len(issues)} 项需处理。",
                        "issues": issues,
                    },
                )

            # 构建干净的 publish HTML（绝不包含占位符或工作台交互属性）
            pub_ser = serialize_article(
                article=art,
                groups=bundle["groups"],
                cards=bundle["cards"],
                assets=bundle["assets"],
                assets_dir=self.settings.assets_dir,
                mode="publish",
            )
            pub_html = render_serialized_hit_style(pub_ser, preview_mode=False)
            if len(pub_html.encode("utf-8")) >= MAX_HTML_BYTES:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail={"code": "HTML_TOO_LARGE", "message": "正文 HTML 超过微信 1 MB 限制，请精简篇幅。"},
                )

            # 校验封面与全部正文图文件存在且均在受控白名单目录内
            cover_card = bundle["cards"].get(art["cover_card_id"])
            cover_asset = bundle["assets"].get(cover_card["asset_id"]) if (cover_card and cover_card.get("asset_id")) else None
            if not cover_asset:
                raise HTTPException(status_code=400, detail={"code": "COVER_MISSING", "message": "缺少已采用的独立封面图片。"})

            try:
                cover_path = self._resolve_allowed_local_image(
                    str((self.settings.assets_dir / cover_asset["orig_rel_path"]).resolve())
                )
                local_tags: list[tuple[Any, Path]] = []
                for img_tag in ImageTags(pub_html).images:
                    if not wechat_url(img_tag.src):
                        local_tags.append((img_tag, self._resolve_allowed_local_image(img_tag.src)))
            except ValueError as exc:
                raise HTTPException(status_code=400, detail={"code": "IMAGE_INVALID", "message": str(exc)}) from None

            # 送稿前自动留恢复点并锁定本次推送记录
            save_recovery_snapshot(conn, self.settings, article_id, reason="送入微信草稿箱前", trigger_kind="milestone")

            push_id = f"push_{uuid.uuid4().hex[:10]}"
            now = utc_now()
            conn.execute(
                """
                INSERT INTO pushes (
                    id, operation_id, article_id, article_revision, stage, status,
                    wechat_media_id, readback_status, error_message, created_at, updated_at
                ) VALUES (?, ?, ?, ?, 'upload_body_images', 'running', '', '', '', ?, ?)
                """,
                (push_id, op_id, article_id, expected_revision, now, now),
            )

            # 快照锁定本次推送要发送的标题、署名与摘要
            snap_title = art["title"].strip()
            snap_author = art["author"].strip()
            snap_digest = art["digest"].strip()

        def _update_push(
            *,
            stage: str | None = None,
            st: str | None = None,
            media_id: str | None = None,
            readback: str | None = None,
            err: str | None = None,
        ) -> dict[str, Any]:
            with self.db.transaction() as conn:
                cur = conn.execute("SELECT * FROM pushes WHERE id = ?", (push_id,)).fetchone()
                conn.execute(
                    """
                    UPDATE pushes
                    SET stage = ?, status = ?, wechat_media_id = ?, readback_status = ?,
                        error_message = ?, updated_at = ?
                    WHERE id = ?
                    """,
                    (
                        stage if stage is not None else cur["stage"],
                        st if st is not None else cur["status"],
                        media_id if media_id is not None else cur["wechat_media_id"],
                        readback if readback is not None else cur["readback_status"],
                        err if err is not None else cur["error_message"],
                        utc_now(),
                        push_id,
                    ),
                )
                return _push_row_to_dict(conn.execute("SELECT * FROM pushes WHERE id = ?", (push_id,)).fetchone())

        # 2. 准备图片压缩副本 + 建立微信连接
        try:
            body_images: dict[Path, tuple[bytes, str]] = {}
            for path in dict.fromkeys(p for _, p in local_tags):
                body_images[path] = prepare_image(path, BODY_IMAGE_LIMIT)
            cover_copy = prepare_image(cover_path, COVER_IMAGE_LIMIT)
            api = self._connect_wechat()
        except HTTPException:
            _update_push(st="failed", err="微信凭据未配置")
            raise
        except (ValueError, OSError, WeChatError, WeChatResponseUnknown) as exc:
            return _update_push(st="failed", err=self._redact(f"图片处理或微信鉴权失败：{exc}"))

        # 3. 阶段 1：上传正文图并只替换正文图片 URL
        try:
            image_urls: dict[Path, str] = {}
            for path, data in body_images.items():
                url = api.upload_body_image(data)
                if not wechat_url(url):
                    raise WeChatError("微信正文图上传返回了非预期域名 URL")
                image_urls[path] = url

            content_html = pub_html
            for img_tag, path in reversed(local_tags):
                content_html = content_html[: img_tag.start] + img_tag.with_src(image_urls[path]) + content_html[img_tag.end :]
            if len(content_html.encode("utf-8")) >= MAX_HTML_BYTES:
                raise WeChatError("替换图片地址后正文 HTML 超过微信 1 MB 限制")
            expected_image_count = len(ImageTags(content_html).images)
        except (WeChatError, WeChatResponseUnknown) as exc:
            return _update_push(stage="upload_body_images", st="failed", err=self._redact(f"上传正文图失败：{exc}"))

        # 4. 阶段 2：单独上传独立封面到素材库
        _update_push(stage="upload_cover")
        try:
            thumb_media_id = api.upload_cover(cover_copy)
        except (WeChatError, WeChatResponseUnknown) as exc:
            return _update_push(stage="upload_cover", st="failed", err=self._redact(f"上传独立封面失败：{exc}"))

        # 5. 阶段 3：调用 draft/add 新建草稿（绝不群发，不更新旧草稿）
        _update_push(stage="add_draft")
        article_payload = {
            "article_type": "news",
            "title": snap_title,
            "author": snap_author,
            "digest": snap_digest,
            "content": content_html,
            "thumb_media_id": thumb_media_id,
        }
        try:
            media_id = api.add_draft(article_payload)
        except WeChatResponseUnknown as exc:
            # 创建结果未知：绝不自动重建！必须人工核对微信草稿箱
            return _update_push(
                stage="add_draft",
                st="unknown",
                err=self._redact(f"{exc}。创建结果未知，请先人工核对微信草稿箱，切勿自动重试。"),
            )
        except WeChatError as exc:
            return _update_push(
                stage="add_draft",
                st="rejected",
                err=self._redact(f"微信明确拒绝创建草稿：{exc}"),
            )

        # 收到草稿 ID 后立即持久化，再执行回读！
        _update_push(stage="readback", st="created_pending_readback", media_id=media_id, readback="pending")

        # 6. 阶段 4：draft/get 回读核对
        try:
            ok, msg = self._verify_readback(
                api,
                media_id=media_id,
                expected_title=snap_title,
                expected_image_count=expected_image_count,
            )
        except (WeChatError, WeChatResponseUnknown) as exc:
            return _update_push(
                stage="readback",
                st="created_readback_failed",
                media_id=media_id,
                readback="failed",
                err=self._redact(f"草稿已创建（ID: {media_id}），回读失败：{exc}，请点击「仅重查回读」。"),
            )

        return _update_push(
            stage="done" if ok else "readback",
            st="verified" if ok else "created_readback_failed",
            media_id=media_id,
            readback="passed" if ok else "failed",
            err="" if ok else msg,
        )
