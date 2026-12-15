"""AI 运行时文本模型渠道与生图配置服务（SQLite 覆盖层，只写不回显明文密钥）。"""

from __future__ import annotations

import json
import uuid
from dataclasses import replace
from typing import Any
from urllib.parse import urlparse

from fastapi import HTTPException, status

from .config import ImageModelConfig, Settings, TextModelProfile, VALID_REASONING_EFFORTS
from .db import Database, utc_now

KEY_ACTIVE_TEXT_PROFILE = "ai.active_text_profile"
KEY_DEEPSEEK_REASONING_EFFORT = "ai.deepseek_reasoning_effort"
KEY_PROFILE_OVERRIDE_PREFIX = "ai.profile_override."
KEY_CUSTOM_PROFILES = "ai.custom_profiles"
KEY_IMAGE_CONFIG_OVERRIDE = "ai.image_config_override"

VALID_JSON_MODES = ("json_schema", "json_object")
VALID_IMAGE_QUALITIES = ("high", "medium", "low", "auto")
VALID_IMAGE_FIDELITIES = ("high", "low")


def mask_secret(secret: str) -> str:
    """将 API Key 脱敏为掩码（绝不向前端回传明文）。"""
    val = (secret or "").strip()
    if not val:
        return ""
    if len(val) <= 8:
        return "••••"
    return f"{val[:4]}••••{val[-4:]}"


def _validate_http_url(raw_url: str, *, field_label: str) -> str:
    cleaned = raw_url.strip().rstrip("/")
    parsed = urlparse(cleaned)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail={"code": "INVALID_BASE_URL", "message": f"{field_label} 必须为合法的 http:// 或 https:// 地址。"},
        )
    return cleaned


def _profile_override_key(profile_id: str) -> str:
    return f"{KEY_PROFILE_OVERRIDE_PREFIX}{profile_id.strip().lower()}"


def _load_runtime_ai_settings(db: Database) -> dict[str, str]:
    conn = db.connect()
    try:
        rows = conn.execute(
            "SELECT key, value FROM app_settings WHERE key LIKE 'ai.%'"
        ).fetchall()
        return {str(r["key"]): str(r["value"]) for r in rows}
    finally:
        conn.close()


def _parse_json_dict(raw: str | None) -> dict[str, Any]:
    if not raw:
        return {}
    try:
        parsed = json.loads(raw)
        return parsed if isinstance(parsed, dict) else {}
    except ValueError:
        return {}


def _apply_runtime_overrides(profile: TextModelProfile, runtime: dict[str, str]) -> TextModelProfile:
    override = _parse_json_dict(runtime.get(_profile_override_key(profile.id)))
    updates: dict[str, Any] = {}

    if isinstance(override.get("base_url"), str) and override["base_url"].strip():
        updates["base_url"] = override["base_url"].strip()
    if isinstance(override.get("model"), str):
        updates["model"] = override["model"].strip()
    if isinstance(override.get("api_key"), str) and override["api_key"].strip():
        updates["api_key"] = override["api_key"].strip()
    if isinstance(override.get("json_mode"), str) and override["json_mode"].strip().lower() in VALID_JSON_MODES:
        updates["json_mode"] = override["json_mode"].strip().lower()
    if isinstance(override.get("timeout_seconds"), (int, float)) and float(override["timeout_seconds"]) >= 5:
        updates["timeout_seconds"] = float(override["timeout_seconds"])

    if profile.supports_reasoning_effort:
        ov_effort = str(override.get("reasoning_effort") or "").strip().lower()
        saved_effort = (runtime.get(KEY_DEEPSEEK_REASONING_EFFORT) or "").strip().lower()
        chosen = saved_effort if saved_effort in VALID_REASONING_EFFORTS else (
            ov_effort if ov_effort in VALID_REASONING_EFFORTS else ""
        )
        if chosen:
            updates["reasoning_effort"] = chosen

    return replace(profile, **updates) if updates else profile


def _parse_json_list(raw: str | None) -> list[dict[str, Any]]:
    if not raw:
        return []
    try:
        parsed = json.loads(raw)
        return [item for item in parsed if isinstance(item, dict)] if isinstance(parsed, list) else []
    except ValueError:
        return []


def _custom_dict_to_profile(item: dict[str, Any]) -> TextModelProfile | None:
    pid = str(item.get("id") or "").strip().lower()
    if not pid:
        return None
    provider = str(item.get("provider") or "openai-responses").strip()
    supports_reasoning = bool(item.get("supports_reasoning_effort")) or ("deepseek" in provider.lower())
    raw_effort = str(item.get("reasoning_effort") or ("auto" if supports_reasoning else "")).strip().lower()
    effort = raw_effort if (supports_reasoning and raw_effort in VALID_REASONING_EFFORTS) else (
        "auto" if supports_reasoning else ""
    )
    jm = str(item.get("json_mode") or ("json_object" if supports_reasoning else "json_schema")).strip().lower()
    if jm not in VALID_JSON_MODES:
        jm = "json_object" if supports_reasoning else "json_schema"
    timeout_val = float(item.get("timeout_seconds") or (120.0 if supports_reasoning else 90.0))
    return TextModelProfile(
        id=pid,
        label=str(item.get("label") or pid).strip(),
        provider=provider,
        base_url=str(item.get("base_url") or "").strip(),
        model=str(item.get("model") or "").strip(),
        api_key=str(item.get("api_key") or "").strip(),
        json_mode=jm,
        reasoning_effort=effort,
        timeout_seconds=timeout_val,
        supports_reasoning_effort=supports_reasoning,
    )


def _list_custom_profiles(runtime: dict[str, str]) -> list[TextModelProfile]:
    items = _parse_json_list(runtime.get(KEY_CUSTOM_PROFILES))
    out: list[TextModelProfile] = []
    for item in items:
        p = _custom_dict_to_profile(item)
        if p is not None:
            out.append(p)
    return out


def list_text_profiles(db: Database, settings: Settings) -> list[TextModelProfile]:
    runtime = _load_runtime_ai_settings(db)
    built_in = [_apply_runtime_overrides(p, runtime) for p in settings.effective_text_profiles()]
    custom = _list_custom_profiles(runtime)
    return built_in + custom


def resolve_active_text_profile(
    db: Database,
    settings: Settings,
    *,
    profile_id_override: str | None = None,
) -> TextModelProfile:
    """解析当前激活（或显式指定）的文本模型渠道。"""
    profiles = list_text_profiles(db, settings)
    runtime = _load_runtime_ai_settings(db)
    by_id = {p.id: p for p in profiles}

    if profile_id_override:
        target = profile_id_override.strip().lower()
        if target in by_id:
            return by_id[target]

    saved_id = (runtime.get(KEY_ACTIVE_TEXT_PROFILE) or "").strip().lower()
    if saved_id in by_id and by_id[saved_id].configured:
        return by_id[saved_id]

    preferred = by_id.get(settings.ai_default_text_profile)
    if preferred is not None and preferred.configured:
        return preferred
    for p in profiles:
        if p.configured:
            return p
    return preferred or profiles[0]


def resolve_effective_image_config(db: Database, settings: Settings) -> ImageModelConfig:
    """解析生图配置：SQLite 覆盖 > AI_IMAGE_* 环境变量 > 生效中的 OpenAI 渠道（与 DeepSeek 文本切换解耦）。"""
    runtime = _load_runtime_ai_settings(db)
    base_cfg = settings.effective_image_config()
    openai_env = settings.get_text_profile("openai")
    openai_eff = _apply_runtime_overrides(openai_env, runtime) if openai_env is not None else None

    # 若未显式配置 AI_IMAGE_* 环境变量，则自动继承已生效（含后台覆盖）的 OpenAI 渠道
    base_url = settings.ai_image_base_url_env or (openai_eff.base_url if openai_eff else base_cfg.base_url)
    api_key = settings.ai_image_api_key_env or (openai_eff.api_key if openai_eff else base_cfg.api_key)
    orchestrator_model = settings.ai_image_orchestrator_model_env or (
        openai_eff.model if openai_eff else base_cfg.orchestrator_model
    )
    image_model = base_cfg.image_model
    quality = base_cfg.quality
    input_fidelity = base_cfg.input_fidelity
    timeout_seconds = base_cfg.timeout_seconds

    override = _parse_json_dict(runtime.get(KEY_IMAGE_CONFIG_OVERRIDE))
    if isinstance(override.get("base_url"), str) and override["base_url"].strip():
        base_url = override["base_url"].strip()
    if isinstance(override.get("orchestrator_model"), str) and override["orchestrator_model"].strip():
        orchestrator_model = override["orchestrator_model"].strip()
    if isinstance(override.get("image_model"), str) and override["image_model"].strip():
        image_model = override["image_model"].strip()
    if isinstance(override.get("api_key"), str) and override["api_key"].strip():
        api_key = override["api_key"].strip()
    if isinstance(override.get("quality"), str) and override["quality"].strip().lower() in VALID_IMAGE_QUALITIES:
        quality = override["quality"].strip().lower()
    if (
        isinstance(override.get("input_fidelity"), str)
        and override["input_fidelity"].strip().lower() in VALID_IMAGE_FIDELITIES
    ):
        input_fidelity = override["input_fidelity"].strip().lower()
    if isinstance(override.get("timeout_seconds"), (int, float)) and float(override["timeout_seconds"]) >= 10:
        timeout_seconds = float(override["timeout_seconds"])

    return ImageModelConfig(
        base_url=base_url,
        orchestrator_model=orchestrator_model,
        image_model=image_model,
        api_key=api_key,
        quality=quality,
        input_fidelity=input_fidelity,
        timeout_seconds=timeout_seconds,
    )


def collect_runtime_secrets(db: Database, settings: Settings) -> tuple[str, ...]:
    """收集所有环境变量与 SQLite 覆盖层/自定义渠道/微信配置中的密钥，供日志和错误脱敏使用。"""
    runtime = _load_runtime_ai_settings(db)
    collected = list(settings.secret_values)
    for k, raw in runtime.items():
        if k.startswith(KEY_PROFILE_OVERRIDE_PREFIX) or k == KEY_IMAGE_CONFIG_OVERRIDE:
            ov = _parse_json_dict(raw)
            secret = str(ov.get("api_key") or "").strip()
            if secret and len(secret) >= 4:
                collected.append(secret)
        elif k == KEY_CUSTOM_PROFILES:
            for item in _parse_json_list(raw):
                secret = str(item.get("api_key") or "").strip()
                if secret and len(secret) >= 4:
                    collected.append(secret)
    conn = db.connect()
    try:
        wx_row = conn.execute(
            "SELECT value FROM app_settings WHERE key = 'wechat.config_override'"
        ).fetchone()
    finally:
        conn.close()
    if wx_row and wx_row["value"]:
        wx_ov = _parse_json_dict(str(wx_row["value"]))
        wx_secret = str(wx_ov.get("app_secret") or "").strip()
        if wx_secret and len(wx_secret) >= 4:
            collected.append(wx_secret)
    return tuple(dict.fromkeys(collected))


def get_text_profile_by_id(db: Database, settings: Settings, profile_id: str) -> TextModelProfile | None:
    target = (profile_id or "").strip().lower()
    for p in list_text_profiles(db, settings):
        if p.id == target:
            return p
    return None


def update_active_text_model(
    db: Database,
    settings: Settings,
    *,
    profile_id: str,
    reasoning_effort: str | None = None,
) -> dict[str, Any]:
    """切换当前激活的文本模型渠道（及可选的思考模式档位），写入 SQLite 持久化。"""
    target_id = (profile_id or "").strip().lower()
    effective_profile = get_text_profile_by_id(db, settings, target_id)
    if effective_profile is None:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail={"code": "INVALID_AI_PROFILE", "message": f"不支持的模型渠道：{profile_id}"},
        )
    if not effective_profile.configured:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail={
                "code": "AI_PROFILE_NOT_CONFIGURED",
                "message": f"{effective_profile.label} 尚未填写 API Key 或模型名，请先输入 API Key 并保存。",
            },
        )

    cleaned_effort: str | None = None
    if reasoning_effort is not None:
        cleaned_effort = reasoning_effort.strip().lower()
        if cleaned_effort not in VALID_REASONING_EFFORTS:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail={"code": "INVALID_REASONING_EFFORT", "message": f"不支持的思考档位：{reasoning_effort}"},
            )

    now = utc_now()
    runtime = _load_runtime_ai_settings(db)
    custom_items = _parse_json_list(runtime.get(KEY_CUSTOM_PROFILES))
    custom_updated = False
    if effective_profile.supports_reasoning_effort and cleaned_effort is not None:
        for item in custom_items:
            if str(item.get("id") or "").strip().lower() == target_id:
                item["reasoning_effort"] = cleaned_effort
                custom_updated = True
                break

    with db.transaction() as conn:
        conn.execute(
            """
            INSERT INTO app_settings (key, value, updated_at)
            VALUES (?, ?, ?)
            ON CONFLICT(key) DO UPDATE SET value = excluded.value, updated_at = excluded.updated_at
            """,
            (KEY_ACTIVE_TEXT_PROFILE, target_id, now),
        )
        if effective_profile.supports_reasoning_effort and cleaned_effort is not None:
            if custom_updated:
                conn.execute(
                    """
                    INSERT INTO app_settings (key, value, updated_at)
                    VALUES (?, ?, ?)
                    ON CONFLICT(key) DO UPDATE SET value = excluded.value, updated_at = excluded.updated_at
                    """,
                    (KEY_CUSTOM_PROFILES, json.dumps(custom_items, ensure_ascii=False), now),
                )
            elif settings.get_text_profile(target_id) is not None:
                conn.execute(
                    """
                    INSERT INTO app_settings (key, value, updated_at)
                    VALUES (?, ?, ?)
                    ON CONFLICT(key) DO UPDATE SET value = excluded.value, updated_at = excluded.updated_at
                    """,
                    (KEY_DEEPSEEK_REASONING_EFFORT, cleaned_effort, now),
                )

    return sanitized_ai_summary(db, settings)


def create_custom_text_profile(
    db: Database,
    settings: Settings,
    *,
    label: str,
    provider: str,
    base_url: str,
    model: str,
    api_key: str,
    json_mode: str | None = None,
    reasoning_effort: str | None = None,
    timeout_seconds: float | None = None,
    activate: bool = False,
) -> dict[str, Any]:
    """新增一个可随时切换的自定义文本模型渠道（互不覆盖，独立保存密钥与参数）。"""
    clean_label = label.strip()
    if not clean_label:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail={"code": "INVALID_LABEL", "message": "请填写渠道名称。"},
        )
    clean_url = _validate_http_url(base_url, field_label="端点 Base URL")
    clean_model = model.strip()
    if not clean_model:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail={"code": "INVALID_MODEL", "message": "请填写模型名。"},
        )
    clean_key = api_key.strip()
    if not clean_key:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail={"code": "API_KEY_REQUIRED", "message": "请输入 API Key。"},
        )

    clean_provider = (provider or "openai-responses").strip().lower()
    if clean_provider not in {"openai-responses", "deepseek-responses"}:
        clean_provider = "openai-responses"
    supports_reasoning = clean_provider == "deepseek-responses"

    jm = (json_mode or ("json_object" if supports_reasoning else "json_schema")).strip().lower()
    if jm not in VALID_JSON_MODES:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail={"code": "INVALID_JSON_MODE", "message": f"不支持的 JSON 模式：{json_mode}"},
        )

    eff = ""
    if supports_reasoning:
        eff = (reasoning_effort or "auto").strip().lower()
        if eff not in VALID_REASONING_EFFORTS:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail={"code": "INVALID_REASONING_EFFORT", "message": f"不支持的思考档位：{reasoning_effort}"},
            )

    t_sec = float(timeout_seconds) if timeout_seconds is not None else (120.0 if supports_reasoning else 90.0)
    if t_sec < 5 or t_sec > 600:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail={"code": "INVALID_TIMEOUT", "message": "请求超时需在 5～600 秒之间。"},
        )

    runtime = _load_runtime_ai_settings(db)
    custom_items = _parse_json_list(runtime.get(KEY_CUSTOM_PROFILES))
    new_id = f"custom_{uuid.uuid4().hex[:8]}"
    custom_items.append(
        {
            "id": new_id,
            "label": clean_label,
            "provider": clean_provider,
            "base_url": clean_url,
            "model": clean_model,
            "api_key": clean_key,
            "json_mode": jm,
            "reasoning_effort": eff,
            "timeout_seconds": t_sec,
            "supports_reasoning_effort": supports_reasoning,
        }
    )

    now = utc_now()
    with db.transaction() as conn:
        conn.execute(
            """
            INSERT INTO app_settings (key, value, updated_at)
            VALUES (?, ?, ?)
            ON CONFLICT(key) DO UPDATE SET value = excluded.value, updated_at = excluded.updated_at
            """,
            (KEY_CUSTOM_PROFILES, json.dumps(custom_items, ensure_ascii=False), now),
        )
        if activate:
            conn.execute(
                """
                INSERT INTO app_settings (key, value, updated_at)
                VALUES (?, ?, ?)
                ON CONFLICT(key) DO UPDATE SET value = excluded.value, updated_at = excluded.updated_at
                """,
                (KEY_ACTIVE_TEXT_PROFILE, new_id, now),
            )

    return {"createdId": new_id, "ai": sanitized_ai_summary(db, settings)}


def delete_custom_text_profile(db: Database, settings: Settings, *, profile_id: str) -> dict[str, Any]:
    """删除一个自定义文本模型渠道（内置渠道不可删除）。"""
    target_id = (profile_id or "").strip().lower()
    if settings.get_text_profile(target_id) is not None:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail={"code": "BUILTIN_PROFILE_PROTECTED", "message": "内置预置渠道不可删除，可使用「恢复默认」重置。"},
        )

    runtime = _load_runtime_ai_settings(db)
    custom_items = _parse_json_list(runtime.get(KEY_CUSTOM_PROFILES))
    remaining = [it for it in custom_items if str(it.get("id") or "").strip().lower() != target_id]
    if len(remaining) == len(custom_items):
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail={"code": "PROFILE_NOT_FOUND", "message": "未找到要删除的模型渠道。"},
        )

    now = utc_now()
    with db.transaction() as conn:
        if remaining:
            conn.execute(
                """
                INSERT INTO app_settings (key, value, updated_at)
                VALUES (?, ?, ?)
                ON CONFLICT(key) DO UPDATE SET value = excluded.value, updated_at = excluded.updated_at
                """,
                (KEY_CUSTOM_PROFILES, json.dumps(remaining, ensure_ascii=False), now),
            )
        else:
            conn.execute("DELETE FROM app_settings WHERE key = ?", (KEY_CUSTOM_PROFILES,))
        if (runtime.get(KEY_ACTIVE_TEXT_PROFILE) or "").strip().lower() == target_id:
            conn.execute("DELETE FROM app_settings WHERE key = ?", (KEY_ACTIVE_TEXT_PROFILE,))

    return sanitized_ai_summary(db, settings)


def update_text_profile_config(
    db: Database,
    settings: Settings,
    *,
    profile_id: str,
    label: str | None = None,
    base_url: str | None = None,
    model: str | None = None,
    api_key: str | None = None,
    json_mode: str | None = None,
    reasoning_effort: str | None = None,
    timeout_seconds: float | None = None,
    clear_api_key: bool = False,
    activate: bool = False,
) -> dict[str, Any]:
    """在后台在线更新任意文本渠道（内置或自定义）的密钥与参数，即时生效，可选同时切换为当前启用模型。"""
    target_id = (profile_id or "").strip().lower()
    env_profile = settings.get_text_profile(target_id)
    runtime = _load_runtime_ai_settings(db)

    if env_profile is None:
        # 更新自定义渠道
        custom_items = _parse_json_list(runtime.get(KEY_CUSTOM_PROFILES))
        target_item = next(
            (it for it in custom_items if str(it.get("id") or "").strip().lower() == target_id),
            None,
        )
        if target_item is None:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail={"code": "INVALID_AI_PROFILE", "message": f"不支持的模型渠道：{profile_id}"},
            )
        if label is not None and label.strip():
            target_item["label"] = label.strip()
        if base_url is not None and base_url.strip():
            target_item["base_url"] = _validate_http_url(base_url, field_label="端点 Base URL")
        if model is not None and model.strip():
            target_item["model"] = model.strip()
        if clear_api_key:
            target_item["api_key"] = ""
        elif api_key is not None and api_key.strip():
            target_item["api_key"] = api_key.strip()
        if json_mode is not None:
            jm = json_mode.strip().lower()
            if jm not in VALID_JSON_MODES:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail={"code": "INVALID_JSON_MODE", "message": f"不支持的 JSON 模式：{json_mode}"},
                )
            target_item["json_mode"] = jm
        if timeout_seconds is not None:
            if timeout_seconds < 5 or timeout_seconds > 600:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail={"code": "INVALID_TIMEOUT", "message": "请求超时需在 5～600 秒之间。"},
                )
            target_item["timeout_seconds"] = float(timeout_seconds)
        if bool(target_item.get("supports_reasoning_effort")) and reasoning_effort is not None:
            eff = reasoning_effort.strip().lower()
            if eff not in VALID_REASONING_EFFORTS:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail={"code": "INVALID_REASONING_EFFORT", "message": f"不支持的思考档位：{reasoning_effort}"},
                )
            target_item["reasoning_effort"] = eff

        now = utc_now()
        with db.transaction() as conn:
            conn.execute(
                """
                INSERT INTO app_settings (key, value, updated_at)
                VALUES (?, ?, ?)
                ON CONFLICT(key) DO UPDATE SET value = excluded.value, updated_at = excluded.updated_at
                """,
                (KEY_CUSTOM_PROFILES, json.dumps(custom_items, ensure_ascii=False), now),
            )
            if activate and target_item.get("api_key") and target_item.get("model"):
                conn.execute(
                    """
                    INSERT INTO app_settings (key, value, updated_at)
                    VALUES (?, ?, ?)
                    ON CONFLICT(key) DO UPDATE SET value = excluded.value, updated_at = excluded.updated_at
                    """,
                    (KEY_ACTIVE_TEXT_PROFILE, target_id, now),
                )
        return sanitized_ai_summary(db, settings)

    # 更新内置渠道
    ov_key = _profile_override_key(target_id)
    override = _parse_json_dict(runtime.get(ov_key))

    if base_url is not None:
        cleaned_url = base_url.strip()
        if cleaned_url:
            override["base_url"] = _validate_http_url(cleaned_url, field_label="端点 Base URL")
        else:
            override.pop("base_url", None)

    if model is not None:
        cleaned_model = model.strip()
        if cleaned_model:
            override["model"] = cleaned_model
        else:
            override.pop("model", None)

    if clear_api_key:
        override.pop("api_key", None)
    elif api_key is not None and api_key.strip():
        override["api_key"] = api_key.strip()

    if json_mode is not None:
        jm = json_mode.strip().lower()
        if jm not in VALID_JSON_MODES:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail={"code": "INVALID_JSON_MODE", "message": f"不支持的 JSON 模式：{json_mode}"},
            )
        override["json_mode"] = jm

    if timeout_seconds is not None:
        if timeout_seconds < 5 or timeout_seconds > 600:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail={"code": "INVALID_TIMEOUT", "message": "请求超时需在 5～600 秒之间。"},
            )
        override["timeout_seconds"] = float(timeout_seconds)

    cleaned_effort: str | None = None
    if env_profile.supports_reasoning_effort and reasoning_effort is not None:
        cleaned_effort = reasoning_effort.strip().lower()
        if cleaned_effort not in VALID_REASONING_EFFORTS:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail={"code": "INVALID_REASONING_EFFORT", "message": f"不支持的思考档位：{reasoning_effort}"},
            )
        override["reasoning_effort"] = cleaned_effort

    now = utc_now()
    with db.transaction() as conn:
        if override:
            conn.execute(
                """
                INSERT INTO app_settings (key, value, updated_at)
                VALUES (?, ?, ?)
                ON CONFLICT(key) DO UPDATE SET value = excluded.value, updated_at = excluded.updated_at
                """,
                (ov_key, json.dumps(override, ensure_ascii=False), now),
            )
        else:
            conn.execute("DELETE FROM app_settings WHERE key = ?", (ov_key,))

        if env_profile.supports_reasoning_effort and cleaned_effort is not None:
            conn.execute(
                """
                INSERT INTO app_settings (key, value, updated_at)
                VALUES (?, ?, ?)
                ON CONFLICT(key) DO UPDATE SET value = excluded.value, updated_at = excluded.updated_at
                """,
                (KEY_DEEPSEEK_REASONING_EFFORT, cleaned_effort, now),
            )

    if activate:
        eff_profile = get_text_profile_by_id(db, settings, target_id)
        if eff_profile is not None and eff_profile.configured:
            with db.transaction() as conn:
                conn.execute(
                    """
                    INSERT INTO app_settings (key, value, updated_at)
                    VALUES (?, ?, ?)
                    ON CONFLICT(key) DO UPDATE SET value = excluded.value, updated_at = excluded.updated_at
                    """,
                    (KEY_ACTIVE_TEXT_PROFILE, target_id, utc_now()),
                )

    return sanitized_ai_summary(db, settings)


def reset_text_profile_config(db: Database, settings: Settings, *, profile_id: str) -> dict[str, Any]:
    """清除某文本渠道的后台覆盖配置，恢复使用 workbench/.env 默认值。"""
    target_id = (profile_id or "").strip().lower()
    env_profile = settings.get_text_profile(target_id)
    if env_profile is None:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail={"code": "INVALID_AI_PROFILE", "message": f"不支持的模型渠道：{profile_id}"},
        )

    ov_key = _profile_override_key(target_id)
    with db.transaction() as conn:
        conn.execute("DELETE FROM app_settings WHERE key = ?", (ov_key,))
        if env_profile.supports_reasoning_effort:
            conn.execute("DELETE FROM app_settings WHERE key = ?", (KEY_DEEPSEEK_REASONING_EFFORT,))

    return sanitized_ai_summary(db, settings)


def update_image_config(
    db: Database,
    settings: Settings,
    *,
    base_url: str | None = None,
    orchestrator_model: str | None = None,
    image_model: str | None = None,
    api_key: str | None = None,
    quality: str | None = None,
    input_fidelity: str | None = None,
    timeout_seconds: float | None = None,
    clear_api_key: bool = False,
) -> dict[str, Any]:
    """在线更新独立生图通道配置（留空的 Base URL / 编排模型 / API Key 自动继承 OpenAI 渠道）。"""
    runtime = _load_runtime_ai_settings(db)
    override = _parse_json_dict(runtime.get(KEY_IMAGE_CONFIG_OVERRIDE))

    if base_url is not None:
        cleaned_url = base_url.strip()
        if cleaned_url:
            override["base_url"] = _validate_http_url(cleaned_url, field_label="生图端点 Base URL")
        else:
            override.pop("base_url", None)

    if orchestrator_model is not None:
        cleaned_orch = orchestrator_model.strip()
        if cleaned_orch:
            override["orchestrator_model"] = cleaned_orch
        else:
            override.pop("orchestrator_model", None)

    if image_model is not None:
        cleaned_img = image_model.strip()
        if cleaned_img:
            override["image_model"] = cleaned_img
        else:
            override.pop("image_model", None)

    if clear_api_key:
        override.pop("api_key", None)
    elif api_key is not None and api_key.strip():
        override["api_key"] = api_key.strip()

    if quality is not None:
        q = quality.strip().lower()
        if q not in VALID_IMAGE_QUALITIES:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail={"code": "INVALID_IMAGE_QUALITY", "message": f"不支持的生图画质：{quality}"},
            )
        override["quality"] = q

    if input_fidelity is not None:
        fid = input_fidelity.strip().lower()
        if fid not in VALID_IMAGE_FIDELITIES:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail={"code": "INVALID_IMAGE_FIDELITY", "message": f"不支持的参考图保真度：{input_fidelity}"},
            )
        override["input_fidelity"] = fid

    if timeout_seconds is not None:
        if timeout_seconds < 10 or timeout_seconds > 600:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail={"code": "INVALID_TIMEOUT", "message": "生图超时需在 10～600 秒之间。"},
            )
        override["timeout_seconds"] = float(timeout_seconds)

    now = utc_now()
    with db.transaction() as conn:
        if override:
            conn.execute(
                """
                INSERT INTO app_settings (key, value, updated_at)
                VALUES (?, ?, ?)
                ON CONFLICT(key) DO UPDATE SET value = excluded.value, updated_at = excluded.updated_at
                """,
                (KEY_IMAGE_CONFIG_OVERRIDE, json.dumps(override, ensure_ascii=False), now),
            )
        else:
            conn.execute("DELETE FROM app_settings WHERE key = ?", (KEY_IMAGE_CONFIG_OVERRIDE,))

    return sanitized_ai_summary(db, settings)


def reset_image_config(db: Database, settings: Settings) -> dict[str, Any]:
    """清除生图通道的后台覆盖配置，恢复使用 workbench/.env 或 OpenAI 渠道继承值。"""
    with db.transaction() as conn:
        conn.execute("DELETE FROM app_settings WHERE key = ?", (KEY_IMAGE_CONFIG_OVERRIDE,))
    return sanitized_ai_summary(db, settings)


def sanitized_ai_summary(db: Database, settings: Settings) -> dict[str, Any]:
    """返回脱敏的文本渠道列表、当前激活模型与独立生图通道状态（绝不返回明文 API Key）。"""
    runtime = _load_runtime_ai_settings(db)
    profiles = list_text_profiles(db, settings)
    active = resolve_active_text_profile(db, settings)
    img_cfg = resolve_effective_image_config(db, settings)
    img_override = _parse_json_dict(runtime.get(KEY_IMAGE_CONFIG_OVERRIDE))

    built_in_ids = {p.id for p in settings.effective_text_profiles()}
    profile_items: list[dict[str, Any]] = []
    for p in profiles:
        is_builtin = p.id in built_in_ids
        ov = _parse_json_dict(runtime.get(_profile_override_key(p.id))) if is_builtin else {}
        has_override = bool(ov) or (
            is_builtin and p.supports_reasoning_effort and bool(runtime.get(KEY_DEEPSEEK_REASONING_EFFORT))
        )
        profile_items.append(
            {
                "id": p.id,
                "label": p.label,
                "provider": p.provider,
                "model": p.model or "未配置",
                "modelValue": p.model,
                "baseUrl": p.base_url,
                "jsonMode": p.json_mode,
                "reasoningEffort": p.reasoning_effort,
                "timeoutSeconds": p.timeout_seconds,
                "supportsReasoningEffort": p.supports_reasoning_effort,
                "configured": p.configured,
                "hasApiKey": bool(p.api_key),
                "apiKeyMasked": mask_secret(p.api_key),
                "hasOverride": has_override,
                "isCustom": not is_builtin,
                "active": p.id == active.id,
                "envHint": "DEEPSEEK_API_KEY / DEEPSEEK_MODEL" if p.id == "deepseek" else "AI_API_KEY / AI_BASE_URL / AI_MODEL",
            }
        )

    return {
        "provider": active.provider or "未配置",
        "model": active.model or "未配置",
        "imageModel": img_cfg.image_model or "未配置",
        "configured": active.configured,
        "imageConfigured": img_cfg.configured,
        "activeProfileId": active.id,
        "activeProfileLabel": active.label,
        "activeReasoningEffort": active.reasoning_effort,
        "profiles": profile_items,
        "image": {
            "model": img_cfg.image_model or "未配置",
            "modelValue": img_cfg.image_model,
            "orchestratorModel": img_cfg.orchestrator_model or "未配置",
            "orchestratorModelValue": str(img_override.get("orchestrator_model") or settings.ai_image_orchestrator_model_env),
            "baseUrl": img_cfg.base_url,
            "baseUrlOverrideValue": str(img_override.get("base_url") or settings.ai_image_base_url_env),
            "quality": img_cfg.quality,
            "inputFidelity": img_cfg.input_fidelity,
            "timeoutSeconds": img_cfg.timeout_seconds,
            "configured": img_cfg.configured,
            "hasApiKey": bool(img_cfg.api_key),
            "apiKeyMasked": mask_secret(img_cfg.api_key),
            "hasOverride": bool(img_override),
            "hasCustomApiKey": bool(img_override.get("api_key") or settings.ai_image_api_key_env),
            "independent": bool(
                img_cfg.api_key != active.api_key or img_cfg.base_url != active.base_url
            ),
        },
    }
