"""瑞见 HIT 图文工作台 FastAPI 主应用。"""

from __future__ import annotations

import hashlib
import hmac
import json
import logging
import re
from pathlib import Path
from typing import Any

from fastapi import Depends, FastAPI, File, Form, HTTPException, Query, Request, Response, UploadFile, status
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, PlainTextResponse
from fastapi.staticfiles import StaticFiles

from .ai.split_service import (
    prepare_split_prompts,
    suggest_split_card_revision,
    translate_article_blocks,
)

from .ai_config_service import (
    collect_runtime_secrets,
    create_custom_text_profile,
    delete_custom_text_profile,
    get_text_profile_by_id,
    reset_image_config,
    reset_text_profile_config,
    resolve_active_text_profile,
    resolve_effective_image_config,
    sanitized_ai_summary,
    update_active_text_model,
    update_image_config,
    update_text_profile_config,
)
from .article_service import (
    create_article_from_import,
    create_figure_group,
    delete_article,
    evaluate_preflight,
    format_article_api_response,
    get_raw_input,
    get_recovery_history,
    list_articles,
    load_article_bundle,
    resolve_card_image_language,
    resolve_original_image_en,
    restore_article,
    restore_figure_group,
    save_recovery_snapshot,
    update_article,
    update_card,
    update_original_image_policy,
)
from .diff_service import get_article_diff
from .assets_service import AssetValidationError, store_validated_image
from .auth import is_unified_passcode, issue_session_cookie, verify_admin_access, verify_team_access
from .config import (
    IP_ASSET_WHITELIST,
    IP_ROOT,
    MAX_PUBLISH_HTML_BYTES,
    MEDIA_ROOT,
    SAMPLES_ROOT,
    WORKBENCH_ROOT,
    SecretRedactingFilter,
    Settings,
    load_settings,
)
from .db import Database, utc_now
from .image_gen_service import ImageGenerationRunner
from .importers import ImportErrorDetail, parse_docx_bytes, parse_markdown_text
from .jobs import AIJobRunner
from .models import (
    AdminAiImageConfigRequest,
    AdminAiModelUpdateRequest,
    AdminAiProfileConfigRequest,
    AdminAiProfileCreateRequest,
    AdminPromptRollbackRequest,
    AdminPromptUpdateRequest,
    AdminTestRequest,
    AdminWechatConfigRequest,
    ArticleBatchGenerateImagesRequest,
    ArticleCreateTextRequest,
    ArticleUpdateRequest,
    AuthLoginRequest,
    CardGenerateImageRequest,
    CardSuggestRequest,
    CardUpdateRequest,
    DraftPushRequest,
    GroupCreateRequest,
    GroupRestoreRequest,
    JobRetryRequest,
    OriginalImageEnPolicyRequest,
    PrepareSplitPromptsRequest,
    RestoreRequest,
    SnapshotCreateRequest,
    SplitBatchGenerateImagesRequest,
    TranslateBlocksRequest,
)
from .prompt_service import (
    list_admin_prompts,
    list_prompt_history,
    reset_admin_prompt,
    rollback_admin_prompt,
    update_admin_prompt,
)
from .renderer import LAYOUT_IMAGES, render_serialized_hit_style
from .serializer import SerializationError, build_export_zip, serialize_article
from .wechat import WeChatPushService
from .wechat_config_service import (
    reset_wechat_config,
    resolve_effective_wechat_config,
    sanitized_wechat_summary,
    update_wechat_config,
)


def create_app(
    settings_override: Settings | None = None,
    ai_client_factory: Any = None,
    wechat_api_factory: Any = None,
) -> FastAPI:
    settings = settings_override or load_settings()
    db = Database(settings.db_path)
    job_runner = AIJobRunner(db, settings, client_factory=ai_client_factory)
    image_gen_runner = ImageGenerationRunner(db, settings, client_factory=ai_client_factory)
    push_service = WeChatPushService(db, settings, api_factory=wechat_api_factory)

    secret_filter = SecretRedactingFilter(collect_runtime_secrets(db, settings))
    logging.getLogger().addFilter(secret_filter)

    app = FastAPI(title="HIT 扫地僧 图文工作台 API", version="0.3.0")
    app.state.settings = settings
    app.state.db = db
    app.state.job_runner = job_runner
    app.state.image_gen_runner = image_gen_runner
    app.state.push_service = push_service

    app.add_middleware(
        CORSMiddleware,
        allow_origins=[
            "http://127.0.0.1:5173",
            "http://localhost:5173",
            "http://127.0.0.1:5174",
            "http://localhost:5174",
        ],
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    def require_team(request: Request) -> None:
        verify_team_access(request, settings)

    def require_admin(request: Request) -> None:
        verify_admin_access(request, settings)

    # ------------------------------------------------------------------
    # Health & Auth
    # ------------------------------------------------------------------

    @app.get("/api/health")
    def health() -> dict[str, Any]:
        return {"ok": True, "phase": "phase-3-wechat-drafts"}

    @app.get("/api/auth/me")
    def auth_status(request: Request) -> dict[str, Any]:
        team_ok = True
        try:
            verify_team_access(request, settings)
        except HTTPException:
            team_ok = False
        admin_ok = True
        try:
            verify_admin_access(request, settings)
        except HTTPException:
            admin_ok = False
        active_profile = resolve_active_text_profile(db, settings)
        img_cfg = resolve_effective_image_config(db, settings)
        wx_cfg = resolve_effective_wechat_config(db, settings)
        return {
            "requireTeamAuth": settings.require_team_auth,
            "teamAuthenticated": team_ok,
            "adminConfigured": bool(settings.admin_passcode),
            "adminAuthenticated": admin_ok,
            "defaultAuthor": wx_cfg.default_author,
            "aiConfigured": job_runner.get_client().is_configured,
            "aiTextProfileId": active_profile.id,
            "aiTextProfileLabel": active_profile.label,
            "aiTextModel": active_profile.model,
            "aiImageConfigured": image_gen_runner.get_client().is_image_configured,
            "aiImageModel": img_cfg.image_model,
            "wechatConfigured": wx_cfg.configured or wechat_api_factory is not None,
        }

    async def _read_upload_limited(upload: UploadFile, max_bytes: int, label: str) -> bytes:
        data = await upload.read(max_bytes + 1)
        if len(data) > max_bytes:
            raise HTTPException(
                status_code=status.HTTP_413_CONTENT_TOO_LARGE,
                detail={"code": "FILE_TOO_LARGE", "message": f"{label}超过 {max_bytes // (1024 * 1024)} MB 限制。"},
            )
        return data

    def _safe_download_stem(slug: str) -> str:
        return re.sub(r"[^a-zA-Z0-9._-]+", "-", slug).strip("-") or "article"

    @app.post("/api/auth/login")
    def team_login(payload: AuthLoginRequest, request: Request, response: Response) -> dict[str, Any]:
        if not settings.require_team_auth:
            return {"ok": True}
        if not settings.team_passcode or not hmac.compare_digest(payload.passcode, settings.team_passcode):
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail={"code": "INVALID_PASSCODE", "message": "团队口令不正确"},
            )
        issue_session_cookie(response, settings, "team", request=request)
        if is_unified_passcode(settings):
            issue_session_cookie(response, settings, "admin", request=request)
        return {"ok": True}

    @app.post("/api/auth/admin/login")
    def admin_login(payload: AuthLoginRequest, request: Request, response: Response) -> dict[str, Any]:
        if not settings.admin_passcode:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail={"code": "ADMIN_NOT_CONFIGURED", "message": "服务端未配置管理员口令"},
            )
        if not hmac.compare_digest(payload.passcode, settings.admin_passcode):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail={"code": "INVALID_ADMIN_PASSCODE", "message": "管理员口令不正确"},
            )
        issue_session_cookie(response, settings, "admin", request=request)
        if is_unified_passcode(settings):
            issue_session_cookie(response, settings, "team", request=request)
        return {"ok": True}

    # ------------------------------------------------------------------
    # Samples & Articles CRUD / Import
    # ------------------------------------------------------------------

    @app.get("/api/samples/hl7", dependencies=[Depends(require_team)])
    def get_hl7_sample() -> dict[str, str]:
        """只读返回 HL7 中文试稿，使用 workbench/assets/samples/ 内置示例。"""
        sample_path = SAMPLES_ROOT / "hl7-article.md"
        if sample_path.is_file():
            raw = sample_path.read_text(encoding="utf-8-sig")
        else:
            raw = (
                "# 1 分钟看懂带竖线 | 的 HL7 日志\n\n"
                "医院联调群里甩来一截带竖线 `|` 的日志，新人扫一眼往往发懵。其实它就是一张==没画边框的纯文本表格==。\n\n"
                "```hl7\n"
                "MSH|^~\\&|LIS|HOSP|HIS|HOSP|20261201091500||ORU^R01|MSG001|P|2.4\n"
                "PID|1||P10086||张伟||19880512|M\n"
                "OBX|1|NM|GLU^空腹血糖||5.6|mmol/L|3.9-6.1|N|||F\n"
                "```\n"
            )
        return {"filename": "hl7-sample.md", "text": raw}

    @app.get("/api/articles", dependencies=[Depends(require_team)])
    def api_list_articles(q: str = Query(default="")) -> dict[str, Any]:
        return {"items": list_articles(db, q=q)}

    @app.post("/api/articles", dependencies=[Depends(require_team)], status_code=status.HTTP_201_CREATED)
    def api_create_article_text(payload: ArticleCreateTextRequest) -> dict[str, Any]:
        if len(payload.text.encode("utf-8")) > settings.max_text_bytes:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail={"code": "TEXT_TOO_LARGE", "message": "正文超过 2 MB 限制，请拆分后导入。"},
            )
        try:
            imp = parse_markdown_text(payload.text, title_override=payload.title)
        except ImportErrorDetail as exc:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail={"code": exc.code, "message": exc.message},
            ) from None
        return create_article_from_import(
            db,
            settings,
            imp,
            source_type=payload.sourceType,
            filename=payload.filename,
            author=payload.author,
            reading_layout=payload.readingLayout or "zh_then_en",
        )

    @app.post("/api/articles/import", dependencies=[Depends(require_team)], status_code=status.HTTP_201_CREATED)
    async def api_create_article_file(
        file: UploadFile = File(...),
        author: str | None = Form(default=None),
        readingLayout: str | None = Form(default=None),
    ) -> dict[str, Any]:
        if readingLayout is not None and readingLayout not in {"paired", "zh_then_en"}:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail={"code": "INVALID_READING_LAYOUT", "message": f"不支持的阅读版式：{readingLayout}"},
            )
        fname = (file.filename or "upload").strip()
        suffix = Path(fname).suffix.lower()

        if suffix == ".doc":
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail={"code": "LEGACY_DOC_UNSUPPORTED", "message": "暂不支持旧版 .doc 文件，请在 Word 中另存为 .docx 或直接复制正文粘贴。"},
            )
        if suffix not in {".txt", ".md", ".markdown", ".docx"}:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail={"code": "UNSUPPORTED_FILE", "message": "仅支持导入 .md、.txt 或 .docx 文件。"},
            )

        max_limit = settings.max_docx_bytes if suffix == ".docx" else settings.max_text_bytes
        raw_bytes = await _read_upload_limited(file, max_limit, "导入文件")

        try:
            if suffix == ".docx":
                imp = parse_docx_bytes(
                    raw_bytes,
                    filename=fname,
                    max_bytes=settings.max_docx_bytes,
                    max_uncompressed_bytes=settings.max_docx_uncompressed_bytes,
                )
                source_type = "docx"
            else:
                if len(raw_bytes) > settings.max_text_bytes:
                    raise ImportErrorDetail("FILE_TOO_LARGE", "文本文件超过 2 MB 限制。")
                try:
                    text = raw_bytes.decode("utf-8-sig")
                except UnicodeDecodeError:
                    try:
                        text = raw_bytes.decode("gb18030")
                    except UnicodeDecodeError as exc:
                        raise ImportErrorDetail("ENCODING_ERROR", "文件编码无法识别，请另存为 UTF-8 后重试。") from exc
                imp = parse_markdown_text(text)
                source_type = "md" if suffix in {".md", ".markdown"} else "text"
        except ImportErrorDetail as exc:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail={"code": exc.code, "message": exc.message},
            ) from None

        return create_article_from_import(
            db,
            settings,
            imp,
            source_type=source_type,
            filename=fname,
            author=author,
            reading_layout=readingLayout or "zh_then_en",
        )

    @app.get("/api/articles/{article_id}", dependencies=[Depends(require_team)])
    def api_get_article(article_id: str) -> dict[str, Any]:
        conn = db.connect()
        try:
            bundle = load_article_bundle(conn, article_id)
            return format_article_api_response(bundle)
        finally:
            conn.close()

    @app.patch("/api/articles/{article_id}", dependencies=[Depends(require_team)])
    def api_update_article(article_id: str, payload: ArticleUpdateRequest) -> dict[str, Any]:
        return update_article(
            db,
            settings,
            article_id,
            expected_revision=payload.revision,
            title=payload.title,
            title_en=payload.titleEn,
            author=payload.author,
            digest=payload.digest,
            reading_layout=payload.readingLayout,
            document=payload.document,
            snapshot_reason=payload.snapshotReason,
            force_snapshot=payload.forceSnapshot,
        )

    @app.delete("/api/articles/{article_id}", dependencies=[Depends(require_team)])
    def api_delete_article(article_id: str) -> dict[str, Any]:
        return delete_article(db, settings, article_id)

    # ------------------------------------------------------------------
    # Recovery Snapshots & Restore
    # ------------------------------------------------------------------

    @app.get("/api/articles/{article_id}/raw-input", dependencies=[Depends(require_team)])
    def api_get_raw_input(article_id: str) -> dict[str, Any]:
        return get_raw_input(db, article_id)

    @app.get("/api/articles/{article_id}/recovery", dependencies=[Depends(require_team)])
    def api_get_recovery(article_id: str) -> dict[str, Any]:
        return get_recovery_history(db, article_id)

    @app.get("/api/articles/{article_id}/diff", dependencies=[Depends(require_team)])
    def api_get_article_diff(article_id: str) -> dict[str, Any]:
        return get_article_diff(db, article_id)

    @app.post("/api/articles/{article_id}/snapshots", dependencies=[Depends(require_team)])
    def api_create_snapshot(article_id: str, payload: SnapshotCreateRequest) -> dict[str, Any]:
        with db.transaction() as conn:
            row = conn.execute("SELECT revision FROM articles WHERE id = ?", (article_id,)).fetchone()
            if not row:
                raise HTTPException(status_code=404, detail={"code": "ARTICLE_NOT_FOUND", "message": "稿件不存在"})
            if int(row["revision"]) != payload.revision:
                raise HTTPException(
                    status_code=409,
                    detail={"code": "REVISION_CONFLICT", "message": "稿件版本已更新，请刷新后再记录恢复点。", "currentRevision": int(row["revision"])},
                )
            snap_id = save_recovery_snapshot(
                conn,
                settings,
                article_id,
                reason=payload.reason,
                trigger_kind="manual",
            )
            count = conn.execute(
                "SELECT COUNT(*) FROM recovery_snapshots WHERE article_id = ?", (article_id,)
            ).fetchone()[0]
            return {"snapshotId": snap_id, "snapshotCount": int(count)}

    @app.post("/api/articles/{article_id}/restore", dependencies=[Depends(require_team)])
    def api_restore_article(article_id: str, payload: RestoreRequest) -> dict[str, Any]:
        return restore_article(
            db,
            settings,
            article_id,
            expected_revision=payload.revision,
            target_type=payload.targetType,
            snapshot_id=payload.snapshotId,
        )

    # ------------------------------------------------------------------
    # Figure Groups & Cards
    # ------------------------------------------------------------------

    @app.post("/api/articles/{article_id}/groups", dependencies=[Depends(require_team)], status_code=status.HTTP_201_CREATED)
    def api_create_group(article_id: str, payload: GroupCreateRequest) -> dict[str, Any]:
        return create_figure_group(
            db,
            settings,
            article_id,
            expected_revision=payload.revision,
            pair_ids=payload.pairIds,
            card_type=payload.cardType,
            note=payload.note,
            explicit_cards=payload.cards,
            after_zh=payload.afterZh,
            after_en=payload.afterEn,
        )

    @app.post("/api/groups/{group_id}/restore", dependencies=[Depends(require_team)])
    def api_restore_group(group_id: str, payload: GroupRestoreRequest) -> dict[str, Any]:
        return restore_figure_group(db, settings, group_id, expected_revision=payload.revision)

    @app.patch("/api/cards/{card_id}", dependencies=[Depends(require_team)])
    def api_update_card(card_id: str, payload: CardUpdateRequest) -> dict[str, Any]:
        return update_card(
            db,
            card_id,
            expected_revision=payload.revision,
            image_language=payload.imageLanguage,
            card_type=payload.cardType,
            visual_mode=payload.visualMode,
            name=payload.name,
            summary=payload.summary,
            caption_zh=payload.captionZh,
            caption_en=payload.captionEn,
            copy_items=payload.copyItems,
            ref_ids=payload.refIds,
            ratio=payload.ratio,
            prompt=payload.prompt,
            adopt_asset_id=payload.adoptAssetId,
            confirm_stale_image=payload.confirmStaleImage,
        )

    @app.post("/api/cards/{card_id}/suggest", dependencies=[Depends(require_team)])
    def api_suggest_card(card_id: str, payload: CardSuggestRequest) -> dict[str, Any]:
        """单卡局部改图建议（zh/en 分区变体走 card_revise_split，其余沿用逐段 card_revise）。"""
        if payload.imageLanguage in {"zh", "en"}:
            return suggest_split_card_revision(
                db,
                client_factory=job_runner.get_client,
                card_id=card_id,
                image_language=payload.imageLanguage,
                feedback=payload.feedback,
                expected_shared_plan_version=payload.sharedPlanVersion,
                expected_plan_version=payload.planVersion,
            )
        return job_runner.suggest_card_revision(card_id, payload.feedback)

    @app.post("/api/articles/{article_id}/prepare-split-prompts", dependencies=[Depends(require_team)])
    def api_prepare_split_prompts(article_id: str, payload: PrepareSplitPromptsRequest) -> dict[str, Any]:
        """M2：单次文本调用为选定活动正文卡产出共享蓝图与纯中文/纯英文独立生图提示词（0 次生图调用）。"""
        return prepare_split_prompts(
            db,
            client_factory=job_runner.get_client,
            article_id=article_id,
            revision=payload.revision,
            card_ids=payload.cardIds,
        )

    @app.post("/api/articles/{article_id}/batch-generate-images", dependencies=[Depends(require_team)])
    def api_batch_generate_images(article_id: str, payload: SplitBatchGenerateImagesRequest) -> JSONResponse:
        """M2：按单轨语种（zh 或 en）与持久化 operationId 幂等批量启动 AI 生图。"""
        status_code, body = image_gen_runner.start_split_batch_generation(
            article_id,
            revision=payload.revision,
            operation_id=payload.operationId,
            image_language=payload.imageLanguage,
            card_ids=payload.cardIds,
        )
        return JSONResponse(status_code=status_code, content=body)

    @app.post("/api/articles/{article_id}/translate-blocks", dependencies=[Depends(require_team)])
    def api_translate_blocks(article_id: str, payload: TranslateBlocksRequest) -> dict[str, Any]:
        """M2：为选中的受保护表格与列表生成英文补译草案（仅校验返回，不写库不改 revision）。"""
        return translate_article_blocks(
            db,
            client_factory=job_runner.get_client,
            article_id=article_id,
            revision=payload.revision,
            block_ids=payload.blockIds,
        )

    @app.post("/api/articles/{article_id}/original-image/en-resolution", dependencies=[Depends(require_team)])
    async def api_resolve_original_image_en(
        article_id: str,
        revision: int = Form(...),
        nodeId: str = Form(...),
        enPolicy: str = Form(...),
        enSteps: str = Form(default=""),
        captionEn: str | None = Form(default=None),
        sourceLanguage: str | None = Form(default=None),
        confirmNeutral: bool | None = Form(default=None),
        file: UploadFile | None = File(default=None),
    ) -> dict[str, Any]:
        """M2：统一 multipart/form-data 原图英文处置入口（严格绑定源指纹与中立图声明）。"""
        raw_bytes: bytes | None = None
        if file is not None:
            raw_bytes = await _read_upload_limited(file, settings.max_image_bytes, "图片文件")
        resolution, _article = resolve_original_image_en(
            db,
            settings,
            article_id,
            nodeId,
            expected_revision=revision,
            en_policy=enPolicy,
            en_steps=enSteps,
            caption_en=captionEn,
            source_language=sourceLanguage,
            confirm_neutral=confirmNeutral,
            en_file_bytes=raw_bytes,
            require_explicit_confirm_neutral=True,
        )
        return resolution

    # ------------------------------------------------------------------
    # Unattended AI Pipeline Jobs
    # ------------------------------------------------------------------

    @app.post("/api/articles/{article_id}/auto-layout", dependencies=[Depends(require_team)], status_code=status.HTTP_202_ACCEPTED)
    def api_start_auto_layout(article_id: str) -> dict[str, Any]:
        return job_runner.start_auto_layout(article_id, run_async=True)

    @app.get("/api/jobs/{job_id}", dependencies=[Depends(require_team)])
    def api_get_job(job_id: str) -> dict[str, Any]:
        return job_runner.get_job_status(job_id)

    @app.post("/api/jobs/{job_id}/retry", dependencies=[Depends(require_team)])
    def api_retry_job(job_id: str, payload: JobRetryRequest | None = None) -> dict[str, Any]:
        req = payload or JobRetryRequest()
        return job_runner.retry_job(
            job_id,
            target_type=req.targetType,
            target_id=req.targetId,
            run_async=True,
        )

    # ------------------------------------------------------------------
    # Controlled Assets & Whitelisted IP References
    # ------------------------------------------------------------------

    @app.post("/api/cards/{card_id}/assets", dependencies=[Depends(require_team)], status_code=status.HTTP_201_CREATED)
    async def api_upload_card_asset(
        card_id: str,
        file: UploadFile = File(...),
        imageLanguage: str | None = Form(default=None),
    ) -> dict[str, Any]:
        raw_bytes = await _read_upload_limited(file, settings.max_image_bytes, "图片文件")
        with db.transaction() as conn:
            crow = conn.execute("SELECT * FROM cards WHERE id = ?", (card_id,)).fetchone()
            if not crow:
                raise HTTPException(status_code=404, detail={"code": "CARD_NOT_FOUND", "message": "配图卡片不存在"})
            arow = conn.execute("SELECT reading_layout FROM articles WHERE id = ?", (crow["article_id"],)).fetchone()
            reading_layout = str(arow["reading_layout"] or "paired") if arow else "paired"
            is_cover = bool(crow["is_cover"])
            target_lang = resolve_card_image_language(reading_layout, is_cover=is_cover, requested=imageLanguage)

            crow_keys = set(crow.keys())
            shared_pv = int(crow["shared_plan_version"]) if "shared_plan_version" in crow_keys and crow["shared_plan_version"] is not None else 1
            if target_lang in {"zh", "en"}:
                vrow = conn.execute(
                    "SELECT plan_version FROM card_variants WHERE card_id = ? AND image_language = ?",
                    (card_id, target_lang),
                ).fetchone()
                plan_ver = int(vrow["plan_version"]) if vrow else 1
            else:
                plan_ver = int(crow["plan_version"])

            try:
                stored = store_validated_image(
                    conn,
                    settings,
                    article_id=crow["article_id"],
                    raw_bytes=raw_bytes,
                    card_id=card_id,
                    image_language=target_lang,
                    shared_plan_version=shared_pv,
                    plan_version=plan_ver,
                    kind="card_image",
                    is_cover=is_cover,
                )
            except AssetValidationError as exc:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail={"code": "INVALID_IMAGE", "message": str(exc)},
                ) from None
            return stored

    @app.post("/api/cards/{card_id}/generate-image", dependencies=[Depends(require_team)])
    def api_generate_card_image(
        card_id: str,
        payload: CardGenerateImageRequest | None = None,
    ) -> dict[str, Any]:
        """异步触发单张配图卡的 AI 一键生图（复用 Responses API image_generation 工具与服务端 IP 参考图）。"""
        return image_gen_runner.start_card_generation(
            card_id,
            prompt_override=payload.prompt if payload else None,
            image_language=payload.imageLanguage if payload else None,
        )

    @app.post("/api/articles/{article_id}/generate-images", dependencies=[Depends(require_team)])
    def api_generate_article_images(
        article_id: str,
        payload: ArticleBatchGenerateImagesRequest | None = None,
    ) -> dict[str, Any]:
        """批量为文章中尚未采用且已有提示词的卡片启动 AI 生图。"""
        return image_gen_runner.start_article_batch_generation(
            article_id,
            image_language=payload.imageLanguage if payload else None,
        )

    @app.get("/api/articles/{article_id}/image-generations", dependencies=[Depends(require_team)])
    def api_list_article_image_generations(article_id: str) -> dict[str, Any]:
        """查询某篇文章各卡片最新的 AI 生图状态（供前端轮询与断点恢复）。"""
        return {"items": image_gen_runner.list_article_latest_generations(article_id)}

    @app.get("/api/image-generations/{generation_id}", dependencies=[Depends(require_team)])
    def api_get_image_generation(generation_id: str) -> dict[str, Any]:
        return image_gen_runner.get_generation(generation_id)

    @app.post("/api/articles/{article_id}/original-images/{node_id}/upload", dependencies=[Depends(require_team)])
    async def api_upload_original_image(
        article_id: str,
        node_id: str,
        revision: int = Form(...),
        file: UploadFile = File(...),
        imageLanguage: str = Form(default="zh"),
    ) -> dict[str, Any]:
        if imageLanguage not in {"bilingual", "zh", "en"}:
            raise HTTPException(status_code=400, detail={"code": "INVALID_IMAGE_LANGUAGE", "message": f"不支持的 imageLanguage：{imageLanguage}"})
        raw_bytes = await _read_upload_limited(file, settings.max_image_bytes, "图片文件")
        with db.transaction() as conn:
            row = conn.execute("SELECT * FROM articles WHERE id = ?", (article_id,)).fetchone()
            if not row:
                raise HTTPException(status_code=404, detail={"code": "ARTICLE_NOT_FOUND", "message": "稿件不存在"})
            if int(row["revision"]) != revision:
                raise HTTPException(
                    status_code=409,
                    detail={"code": "REVISION_CONFLICT", "message": "稿件版本已更新，请刷新后补图。", "currentRevision": int(row["revision"])},
                )
            doc = json.loads(row["document_json"])
            target = next(
                (n for n in (doc.get("content") or []) if n.get("type") == "originalImage" and (n.get("attrs") or {}).get("id") == node_id),
                None,
            )
            if not target:
                raise HTTPException(status_code=404, detail={"code": "NODE_NOT_FOUND", "message": "未找到对应的原稿图片节点"})
            if imageLanguage == "en":
                src_aid = target["attrs"].get("assetId")
                if src_aid:
                    src_arow_pre = conn.execute("SELECT sha256 FROM assets WHERE id = ? AND article_id = ?", (src_aid, article_id)).fetchone()
                    if src_arow_pre and str(src_arow_pre["sha256"]) == hashlib.sha256(raw_bytes).hexdigest():
                        raise HTTPException(
                            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                            detail={"code": "DUPLICATE_SOURCE_IMAGE_BYTES", "nodeId": node_id, "message": "英文截图与中文原图字节完全一致，不得充数。"},
                        )
            try:
                stored = store_validated_image(
                    conn,
                    settings,
                    article_id=article_id,
                    raw_bytes=raw_bytes,
                    image_language=imageLanguage,
                    kind="original_image_en" if imageLanguage == "en" else "missing_upload",
                )
            except AssetValidationError as exc:
                raise HTTPException(status_code=400, detail={"code": "INVALID_IMAGE", "message": str(exc)}) from None

            if imageLanguage == "en":
                src_aid = target["attrs"].get("assetId")
                if src_aid:
                    src_arow = conn.execute("SELECT sha256 FROM assets WHERE id = ? AND article_id = ?", (src_aid, article_id)).fetchone()
                    target["attrs"]["sourceAssetId"] = src_aid
                    target["attrs"]["sourceSha256"] = str(src_arow["sha256"]) if src_arow else ""
                target["attrs"]["enAssetId"] = stored["id"]
                target["attrs"]["enPolicy"] = "en_screenshot"
                target["attrs"]["enSteps"] = ""
            else:
                prev_aid = target["attrs"].get("assetId")
                target["attrs"]["assetId"] = stored["id"]
                target["attrs"]["missing"] = False
                target["attrs"]["sourceAssetId"] = stored["id"]
                target["attrs"]["sourceSha256"] = stored["sha256"]
                # 更换原图时强制重置英文处置回 pending，避免旧英文处置误挂到新原图
                if prev_aid and prev_aid != stored["id"]:
                    target["attrs"]["enPolicy"] = "pending"
                    target["attrs"]["enAssetId"] = None
                    target["attrs"]["enSteps"] = ""
            now = utc_now()
            conn.execute(
                "UPDATE articles SET revision = ?, document_json = ?, updated_at = ? WHERE id = ?",
                (revision + 1, json.dumps(doc, ensure_ascii=False), now, article_id),
            )
            bundle = load_article_bundle(conn, article_id)
            return {"asset": stored, "article": format_article_api_response(bundle)}

    @app.patch("/api/articles/{article_id}/original-images/{node_id}", dependencies=[Depends(require_team)])
    def api_update_original_image_policy(
        article_id: str,
        node_id: str,
        payload: OriginalImageEnPolicyRequest,
    ) -> dict[str, Any]:
        return update_original_image_policy(
            db,
            settings,
            article_id,
            node_id,
            expected_revision=payload.revision,
            en_policy=payload.enPolicy,
            en_steps=payload.enSteps,
            caption_en=payload.captionEn,
            source_language=payload.sourceLanguage,
            confirm_neutral=payload.confirmNeutral,
        )

    @app.get("/api/assets/layout/{name}", dependencies=[Depends(require_team)])
    def api_layout_image(name: str) -> FileResponse:
        path = LAYOUT_IMAGES.get(name)
        if path is None or not path.is_file():
            raise HTTPException(status_code=404, detail={"code": "LAYOUT_IMAGE_MISSING", "message": "排版素材不存在"})
        return FileResponse(path, media_type="image/png")

    @app.get("/api/assets/signature-avatar", dependencies=[Depends(require_team)])
    def api_signature_avatar() -> FileResponse:
        avatar_path = MEDIA_ROOT / "icon.jpg"
        if not avatar_path.is_file():
            raise HTTPException(status_code=404, detail={"code": "AVATAR_MISSING", "message": "缺少落款头像 assets/icon.jpg"})
        return FileResponse(avatar_path, media_type="image/jpeg")

    @app.get("/api/assets/ip/{ref_id}", dependencies=[Depends(require_team)])
    def api_ip_asset(ref_id: str, download: bool = Query(default=False)) -> FileResponse:
        meta = IP_ASSET_WHITELIST.get(ref_id)
        if not meta:
            raise HTTPException(status_code=404, detail={"code": "IP_NOT_IN_WHITELIST", "message": "不支持的 IP 参考素材标识"})
        path = (IP_ROOT / meta["filename"]).resolve()
        if not path.is_file() or not path.is_relative_to(IP_ROOT.resolve()):
            raise HTTPException(status_code=404, detail={"code": "IP_FILE_MISSING", "message": f"服务端缺少素材 {meta['filename']}"})
        headers = {"Content-Disposition": f'attachment; filename="{meta["filename"]}"'} if download else {}
        return FileResponse(path, media_type="image/png", headers=headers)

    @app.get("/api/assets/{asset_id}", dependencies=[Depends(require_team)])
    def api_get_asset(asset_id: str, variant: str = Query(default="compressed")) -> FileResponse:
        conn = db.connect()
        try:
            row = conn.execute("SELECT * FROM assets WHERE id = ?", (asset_id,)).fetchone()
            if not row:
                raise HTTPException(status_code=404, detail={"code": "ASSET_NOT_FOUND", "message": "图片资产不存在"})
            rel = row["orig_rel_path"] if variant == "orig" else row["compressed_rel_path"]
            path = (settings.assets_dir / rel).resolve()
            if not path.is_file() or not path.is_relative_to(settings.assets_dir.resolve()):
                raise HTTPException(status_code=404, detail={"code": "ASSET_FILE_MISSING", "message": "图片文件缺失"})
            media_type = "image/png" if path.suffix.lower() == ".png" else "image/jpeg"
            return FileResponse(path, media_type=media_type)
        finally:
            conn.close()

    # ------------------------------------------------------------------
    # Preview, Export & Pre-flight Check
    # ------------------------------------------------------------------

    @app.get("/api/articles/{article_id}/preview", dependencies=[Depends(require_team)])
    def api_preview_article(article_id: str) -> dict[str, Any]:
        conn = db.connect()
        try:
            bundle = load_article_bundle(conn, article_id)
            latest_gens = {
                (item["cardId"], item.get("imageLanguage", "bilingual")): item
                for item in image_gen_runner.list_article_latest_generations(article_id)
            }
            try:
                serialized = serialize_article(
                    article=bundle["article"],
                    groups=bundle["groups"],
                    cards=bundle["cards"],
                    card_variants=bundle.get("card_variants"),
                    assets=bundle["assets"],
                    assets_dir=settings.assets_dir,
                    mode="preview",
                    latest_generations=latest_gens,
                )
                rendered_html = render_serialized_hit_style(serialized, preview_mode=True)
            except SerializationError as exc:
                raise HTTPException(
                    status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                    detail={"code": "SERIALIZATION_ERROR", "nodeId": exc.node_id, "message": exc.message},
                ) from None
            return {
                "articleId": article_id,
                "revision": bundle["article"]["revision"],
                "readingLayout": serialized.reading_layout,
                "html": rendered_html,
                "htmlBytes": len(rendered_html.encode("utf-8")),
                "hasBilingual": serialized.has_bilingual,
                "roleMap": serialized.role_map,
                "unresolved": serialized.unresolved,
                "plainText": serialized.plain_text,
            }
        finally:
            conn.close()

    @app.post("/api/articles/{article_id}/preflight", dependencies=[Depends(require_team)])
    def api_preflight_article(article_id: str) -> dict[str, Any]:
        """离线送稿预检：校验标题、署名、摘要、独立封面、未决/过期卡、HTML 体积与残留任务。"""
        conn = db.connect()
        try:
            bundle = load_article_bundle(conn, article_id)
            art = bundle["article"]
            try:
                serialized, issues = evaluate_preflight(bundle, settings.assets_dir)
            except SerializationError as exc:
                raise HTTPException(
                    status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                    detail={"code": "SERIALIZATION_ERROR", "nodeId": exc.node_id, "message": exc.message},
                ) from None

            html_bytes = 0
            if not serialized.unresolved:
                pub_ser = serialize_article(
                    article=art,
                    groups=bundle["groups"],
                    cards=bundle["cards"],
                    card_variants=bundle.get("card_variants"),
                    assets=bundle["assets"],
                    assets_dir=settings.assets_dir,
                    mode="publish",
                )
                pub_html = render_serialized_hit_style(pub_ser, preview_mode=False)
                html_bytes = len(pub_html.encode("utf-8"))
                if html_bytes >= MAX_PUBLISH_HTML_BYTES:
                    issues.append({"kind": "size", "message": f"正文 HTML 体积 {html_bytes:,} 字节，超过微信 1 MB 限制"})

            return {
                "ready": len(issues) == 0,
                "revision": art["revision"],
                "readingLayout": serialized.reading_layout,
                "htmlBytes": html_bytes,
                "issues": issues,
            }
        finally:
            conn.close()

    @app.get("/api/articles/{article_id}/export", dependencies=[Depends(require_team)])
    def api_export_article(
        article_id: str,
        format: str = Query(default="zip", pattern="^(clean_md|clean_md_zh|clean_md_en|work_md|zip)$"),
    ) -> Response:
        conn = db.connect()
        try:
            bundle = load_article_bundle(conn, article_id)
            art = bundle["article"]
            serialized = serialize_article(
                article=art,
                groups=bundle["groups"],
                cards=bundle["cards"],
                card_variants=bundle.get("card_variants"),
                assets=bundle["assets"],
                assets_dir=settings.assets_dir,
                mode="bundle",
            )
            safe_stem = _safe_download_stem(art["slug"])
            if format == "clean_md":
                return PlainTextResponse(
                    serialized.clean_markdown,
                    media_type="text/markdown; charset=utf-8",
                    headers={"Content-Disposition": f'attachment; filename="{safe_stem}.md"'},
                )
            if format == "clean_md_zh":
                return PlainTextResponse(
                    serialized.clean_markdown_zh,
                    media_type="text/markdown; charset=utf-8",
                    headers={"Content-Disposition": f'attachment; filename="{safe_stem}-zh.md"'},
                )
            if format == "clean_md_en":
                return PlainTextResponse(
                    serialized.clean_markdown_en,
                    media_type="text/markdown; charset=utf-8",
                    headers={"Content-Disposition": f'attachment; filename="{safe_stem}-en.md"'},
                )
            if format == "work_md":
                return PlainTextResponse(
                    serialized.work_draft_markdown,
                    media_type="text/markdown; charset=utf-8",
                    headers={"Content-Disposition": f'attachment; filename="{safe_stem}.work.md"'},
                )
            zip_bytes = build_export_zip(safe_stem, serialized)
            return Response(
                content=zip_bytes,
                media_type="application/zip",
                headers={"Content-Disposition": f'attachment; filename="{safe_stem}.zip"'},
            )
        finally:
            conn.close()

    # ------------------------------------------------------------------
    # WeChat Draft Push, Idempotency & Readback (No Public Mass-Send)
    # ------------------------------------------------------------------

    @app.post("/api/articles/{article_id}/drafts", dependencies=[Depends(require_team)])
    def api_create_wechat_draft(article_id: str, payload: DraftPushRequest) -> dict[str, Any]:
        return push_service.create_draft(
            article_id,
            expected_revision=payload.revision,
            operation_id=payload.operationId,
        )

    @app.get("/api/articles/{article_id}/pushes", dependencies=[Depends(require_team)])
    def api_list_article_pushes(article_id: str) -> dict[str, Any]:
        return {"items": push_service.list_article_pushes(article_id)}

    @app.get("/api/pushes/{push_id}", dependencies=[Depends(require_team)])
    def api_get_push(push_id: str) -> dict[str, Any]:
        return push_service.get_push(push_id)

    @app.post("/api/pushes/{push_id}/readback", dependencies=[Depends(require_team)])
    def api_recheck_push_readback(push_id: str) -> dict[str, Any]:
        return push_service.recheck_readback(push_id)

    @app.post("/api/pushes/{push_id}/resolve-unknown", dependencies=[Depends(require_team)])
    def api_resolve_unknown_push(push_id: str) -> dict[str, Any]:
        return push_service.resolve_unknown_push(push_id)

    # ------------------------------------------------------------------
    # Admin Diagnostics & Prompt Management (Independent Auth)
    # ------------------------------------------------------------------

    @app.get("/api/admin/status", dependencies=[Depends(require_admin)])
    def api_admin_status() -> dict[str, Any]:
        summary = settings.sanitized_summary()
        summary["ai"] = sanitized_ai_summary(db, settings)
        summary["wechat"] = sanitized_wechat_summary(db, settings)
        return summary

    @app.put("/api/admin/ai-model", dependencies=[Depends(require_admin)])
    def api_admin_update_ai_model(payload: AdminAiModelUpdateRequest) -> dict[str, Any]:
        """在线切换当前激活的文本模型渠道与思考档位（写入 SQLite，即时对后续新任务生效）。"""
        ai_summary = update_active_text_model(
            db,
            settings,
            profile_id=payload.profileId,
            reasoning_effort=payload.reasoningEffort,
        )
        return {"ai": ai_summary}

    @app.post("/api/admin/ai-profiles", dependencies=[Depends(require_admin)], status_code=status.HTTP_201_CREATED)
    def api_admin_create_ai_profile(payload: AdminAiProfileCreateRequest) -> dict[str, Any]:
        """新增一个可随时切换的自定义文本模型渠道（各渠道独立并存、互不覆盖）。"""
        res = create_custom_text_profile(
            db,
            settings,
            label=payload.label,
            provider=payload.provider,
            base_url=payload.baseUrl,
            model=payload.model,
            api_key=payload.apiKey,
            json_mode=payload.jsonMode,
            reasoning_effort=payload.reasoningEffort,
            timeout_seconds=payload.timeoutSeconds,
            activate=payload.activate,
        )
        secret_filter.add_secrets(collect_runtime_secrets(db, settings))
        return res

    @app.put("/api/admin/ai-profiles/{profile_id}", dependencies=[Depends(require_admin)])
    def api_admin_update_ai_profile(profile_id: str, payload: AdminAiProfileConfigRequest) -> dict[str, Any]:
        """在后台在线编辑文本渠道密钥与参数（只写不回显明文密钥，可选同时设为当前使用）。"""
        ai_summary = update_text_profile_config(
            db,
            settings,
            profile_id=profile_id,
            label=payload.label,
            base_url=payload.baseUrl,
            model=payload.model,
            api_key=payload.apiKey,
            json_mode=payload.jsonMode,
            reasoning_effort=payload.reasoningEffort,
            timeout_seconds=payload.timeoutSeconds,
            clear_api_key=payload.clearApiKey,
            activate=payload.activate,
        )
        secret_filter.add_secrets(collect_runtime_secrets(db, settings))
        return {"ai": ai_summary}

    @app.delete("/api/admin/ai-profiles/{profile_id}", dependencies=[Depends(require_admin)])
    def api_admin_delete_ai_profile(profile_id: str) -> dict[str, Any]:
        """删除一个自定义文本模型渠道。"""
        ai_summary = delete_custom_text_profile(db, settings, profile_id=profile_id)
        return {"ai": ai_summary}

    @app.post("/api/admin/ai-profiles/{profile_id}/reset", dependencies=[Depends(require_admin)])
    def api_admin_reset_ai_profile(profile_id: str) -> dict[str, Any]:
        """清除某文本渠道的后台覆盖配置，一键恢复 workbench/.env 默认值。"""
        ai_summary = reset_text_profile_config(db, settings, profile_id=profile_id)
        return {"ai": ai_summary}

    @app.put("/api/admin/ai-image-config", dependencies=[Depends(require_admin)])
    def api_admin_update_ai_image_config(payload: AdminAiImageConfigRequest) -> dict[str, Any]:
        """在后台在线编辑独立生图通道配置（留空项自动继承 OpenAI 渠道）。"""
        ai_summary = update_image_config(
            db,
            settings,
            base_url=payload.baseUrl,
            orchestrator_model=payload.orchestratorModel,
            image_model=payload.imageModel,
            api_key=payload.apiKey,
            quality=payload.quality,
            input_fidelity=payload.inputFidelity,
            timeout_seconds=payload.timeoutSeconds,
            clear_api_key=payload.clearApiKey,
        )
        secret_filter.add_secrets(collect_runtime_secrets(db, settings))
        return {"ai": ai_summary}

    @app.post("/api/admin/ai-image-config/reset", dependencies=[Depends(require_admin)])
    def api_admin_reset_ai_image_config() -> dict[str, Any]:
        """清除生图通道后台覆盖，恢复 workbench/.env 或 OpenAI 渠道继承值。"""
        ai_summary = reset_image_config(db, settings)
        return {"ai": ai_summary}

    @app.put("/api/admin/wechat-config", dependencies=[Depends(require_admin)])
    def api_admin_update_wechat_config(payload: AdminWechatConfigRequest) -> dict[str, Any]:
        """在后台在线编辑微信公众号 AppID / AppSecret / 名称 / 默认作者（只写不回显明文 AppSecret）。"""
        wx_summary = update_wechat_config(
            db,
            settings,
            account_name=payload.accountName,
            default_author=payload.defaultAuthor,
            app_id=payload.appId,
            app_secret=payload.appSecret,
            clear_app_secret=payload.clearAppSecret,
        )
        secret_filter.add_secrets(collect_runtime_secrets(db, settings))
        return {"wechat": wx_summary}

    @app.post("/api/admin/wechat-config/reset", dependencies=[Depends(require_admin)])
    def api_admin_reset_wechat_config() -> dict[str, Any]:
        """清除后台公众号配置覆盖，一键恢复 workbench/.env 默认值。"""
        wx_summary = reset_wechat_config(db, settings)
        return {"wechat": wx_summary}

    @app.get("/api/admin/prompts", dependencies=[Depends(require_admin)])
    def api_admin_list_prompts() -> dict[str, Any]:
        """列出全部 AI 步骤提示词与图型规则（含默认基线、自定义覆盖状态与结构约束说明）。"""
        return list_admin_prompts(db)

    @app.put("/api/admin/prompts/{prompt_key}", dependencies=[Depends(require_admin)])
    def api_admin_update_prompt(prompt_key: str, payload: AdminPromptUpdateRequest) -> dict[str, Any]:
        """保存某步骤或图型规则的自定义提示词到 SQLite 覆盖层并写入历史记录。"""
        return update_admin_prompt(db, prompt_key, content=payload.content, note=payload.note)

    @app.post("/api/admin/prompts/{prompt_key}/reset", dependencies=[Depends(require_admin)])
    def api_admin_reset_prompt(prompt_key: str) -> dict[str, Any]:
        """清除自定义覆盖，一键恢复为 workbench/backend/prompts/ 中的默认模板。"""
        return reset_admin_prompt(db, prompt_key)

    @app.get("/api/admin/prompts/{prompt_key}/history", dependencies=[Depends(require_admin)])
    def api_admin_prompt_history(prompt_key: str) -> dict[str, Any]:
        """查看单个提示词的历史修改与恢复记录。"""
        return list_prompt_history(db, prompt_key)

    @app.post("/api/admin/prompts/{prompt_key}/rollback", dependencies=[Depends(require_admin)])
    def api_admin_rollback_prompt(prompt_key: str, payload: AdminPromptRollbackRequest) -> dict[str, Any]:
        """回滚单个提示词至指定历史版本。"""
        return rollback_admin_prompt(db, prompt_key, history_id=payload.historyId)

    @app.get("/api/admin/jobs", dependencies=[Depends(require_admin)])
    def api_admin_jobs() -> dict[str, Any]:
        conn = db.connect()
        try:
            rows = conn.execute(
                """
                SELECT j.id, j.article_id, a.title AS article_title, j.job_type,
                       j.status, j.error_code, j.error_message, j.updated_at
                FROM jobs j
                LEFT JOIN articles a ON a.id = j.article_id
                ORDER BY j.updated_at DESC
                LIMIT 25
                """
            ).fetchall()
            items = []
            all_secrets = collect_runtime_secrets(db, settings)
            for r in rows:
                item = dict(r)
                # 脱敏摘要：确保绝不泄露任何密钥
                msg = str(item.get("error_message") or "")
                for s in all_secrets:
                    msg = msg.replace(s, "<redacted>")
                item["error_message"] = msg[:160]
                items.append(item)
            return {"items": items}
        finally:
            conn.close()

    @app.post("/api/admin/test", dependencies=[Depends(require_admin)])
    def api_admin_test(payload: AdminTestRequest) -> dict[str, Any]:
        """按需测试指定模型渠道或微信连通性（只读检测，不修改配置、绝不创建微信草稿）。"""
        if payload.target == "ai":
            if payload.profileId and get_text_profile_by_id(db, settings, payload.profileId) is None:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail={"code": "INVALID_AI_PROFILE", "message": f"不支持的模型渠道：{payload.profileId}"},
                )
            client = job_runner.get_client(profile_id=payload.profileId)
            res = client.test_connection()
            return {"target": "ai", "profileId": client.profile.id, "testedAt": utc_now(), **res}

        # 微信连通测试：仅校验 stable_token 与出口白名单，不建草稿
        wx_cfg = resolve_effective_wechat_config(db, settings)
        if not wx_cfg.configured:
            return {
                "target": "wechat",
                "testedAt": utc_now(),
                "ok": False,
                "stage": "config",
                "latencyMs": 0,
                "message": "尚未配置微信公众号 AppID 或 AppSecret，请在后台管理中填写。",
            }
        import time
        from wechat_api import WeChatAPI, WeChatError

        started = time.perf_counter()
        try:
            WeChatAPI(wx_cfg.app_id, wx_cfg.app_secret)
            elapsed = int((time.perf_counter() - started) * 1000)
            return {
                "target": "wechat",
                "testedAt": utc_now(),
                "ok": True,
                "stage": "stable_token",
                "latencyMs": elapsed,
                "message": f"微信稳定版 access_token 获取成功（耗时 {elapsed}ms），未创建任何草稿。",
            }
        except WeChatError as exc:
            elapsed = int((time.perf_counter() - started) * 1000)
            msg = str(exc)
            for s in collect_runtime_secrets(db, settings):
                msg = msg.replace(s, "<redacted>")
            return {
                "target": "wechat",
                "testedAt": utc_now(),
                "ok": False,
                "stage": "stable_token",
                "latencyMs": elapsed,
                "message": f"微信连通检测失败：{msg}（请核对 AppID/AppSecret 及固定公网出口 IP 白名单）",
            }

    # ------------------------------------------------------------------
    # Static Frontend Bundle (strictly limited to workbench/frontend/dist)
    # ------------------------------------------------------------------

    dist_dir = (WORKBENCH_ROOT / "frontend" / "dist").resolve()
    if dist_dir.is_dir() and (dist_dir / "index.html").is_file():
        assets_sub = dist_dir / "assets"
        if assets_sub.is_dir():
            app.mount("/assets", StaticFiles(directory=str(assets_sub)), name="frontend-assets")

        @app.get("/{full_path:path}", include_in_schema=False)
        def spa_fallback(full_path: str) -> FileResponse:
            if full_path.startswith("api/") or full_path == "api":
                raise HTTPException(status_code=404, detail={"code": "NOT_FOUND", "message": "API 路由不存在"})
            candidate = (dist_dir / full_path).resolve()
            if full_path and candidate.is_file() and candidate.is_relative_to(dist_dir):
                return FileResponse(candidate)
            return FileResponse(dist_dir / "index.html")

    return app


app = create_app()
