"""微信公众号运行时配置服务（SQLite 覆盖层，只写不回显明文 AppSecret）。"""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any

from .ai_config_service import mask_secret
from .config import Settings
from .db import Database, utc_now

KEY_WECHAT_CONFIG_OVERRIDE = "wechat.config_override"
DEFAULT_ACCOUNT_NAME = "HIT 扫地僧"


@dataclass(frozen=True)
class WeChatRuntimeConfig:
    account_name: str
    default_author: str
    app_id: str
    app_secret: str

    @property
    def configured(self) -> bool:
        return bool(self.app_id and self.app_secret)


def _load_wechat_override(db: Database) -> dict[str, Any]:
    conn = db.connect()
    try:
        row = conn.execute(
            "SELECT value FROM app_settings WHERE key = ?",
            (KEY_WECHAT_CONFIG_OVERRIDE,),
        ).fetchone()
    finally:
        conn.close()
    if not row or not row["value"]:
        return {}
    try:
        parsed = json.loads(str(row["value"]))
        return parsed if isinstance(parsed, dict) else {}
    except ValueError:
        return {}


def resolve_effective_wechat_config(db: Database, settings: Settings) -> WeChatRuntimeConfig:
    """解析生效中的微信公众号配置：SQLite 后台覆盖 > workbench/.env 默认值。"""
    ov = _load_wechat_override(db)

    account_name = DEFAULT_ACCOUNT_NAME
    if isinstance(ov.get("account_name"), str) and ov["account_name"].strip():
        account_name = ov["account_name"].strip()

    default_author = settings.default_author
    if isinstance(ov.get("default_author"), str) and ov["default_author"].strip():
        default_author = ov["default_author"].strip()

    app_id = settings.wechat_app_id
    if "app_id" in ov and isinstance(ov["app_id"], str):
        app_id = ov["app_id"].strip()

    app_secret = settings.wechat_app_secret
    if ov.get("clear_app_secret"):
        app_secret = ""
    elif isinstance(ov.get("app_secret"), str) and ov["app_secret"].strip():
        app_secret = ov["app_secret"].strip()

    return WeChatRuntimeConfig(
        account_name=account_name,
        default_author=default_author,
        app_id=app_id,
        app_secret=app_secret,
    )


def collect_wechat_runtime_secrets(db: Database) -> tuple[str, ...]:
    """收集后台保存的微信 AppSecret，供日志与错误脱敏过滤使用。"""
    ov = _load_wechat_override(db)
    secret = str(ov.get("app_secret") or "").strip()
    if secret and len(secret) >= 4:
        return (secret,)
    return ()


def sanitized_wechat_summary(db: Database, settings: Settings) -> dict[str, Any]:
    """返回脱敏后的公众号配置摘要（绝不向前端回传明文 AppSecret）。"""
    ov = _load_wechat_override(db)
    eff = resolve_effective_wechat_config(db, settings)
    return {
        "accountName": eff.account_name,
        "defaultAuthor": eff.default_author,
        "appId": eff.app_id,
        "appSecretMasked": mask_secret(eff.app_secret),
        "hasAppSecret": bool(eff.app_secret),
        "configured": eff.configured,
        "hasOverride": bool(ov),
        "hasCustomAppSecret": bool(str(ov.get("app_secret") or "").strip()),
    }


def update_wechat_config(
    db: Database,
    settings: Settings,
    *,
    account_name: str | None = None,
    default_author: str | None = None,
    app_id: str | None = None,
    app_secret: str | None = None,
    clear_app_secret: bool = False,
) -> dict[str, Any]:
    """在线更新公众号 AppID / AppSecret / 名称 / 默认作者，写入 SQLite 即刻生效。"""
    ov = _load_wechat_override(db)

    if account_name is not None:
        cleaned = account_name.strip()
        if cleaned:
            ov["account_name"] = cleaned
        else:
            ov.pop("account_name", None)

    if default_author is not None:
        cleaned = default_author.strip()
        if cleaned:
            ov["default_author"] = cleaned
        else:
            ov.pop("default_author", None)

    if app_id is not None:
        cleaned = app_id.strip()
        ov["app_id"] = cleaned

    if clear_app_secret:
        ov.pop("app_secret", None)
        ov["clear_app_secret"] = True
    elif app_secret is not None and app_secret.strip():
        ov["app_secret"] = app_secret.strip()
        ov.pop("clear_app_secret", None)

    now = utc_now()
    with db.transaction() as conn:
        if ov:
            conn.execute(
                """
                INSERT INTO app_settings (key, value, updated_at)
                VALUES (?, ?, ?)
                ON CONFLICT(key) DO UPDATE SET value = excluded.value, updated_at = excluded.updated_at
                """,
                (KEY_WECHAT_CONFIG_OVERRIDE, json.dumps(ov, ensure_ascii=False), now),
            )
        else:
            conn.execute("DELETE FROM app_settings WHERE key = ?", (KEY_WECHAT_CONFIG_OVERRIDE,))

    return sanitized_wechat_summary(db, settings)


def reset_wechat_config(db: Database, settings: Settings) -> dict[str, Any]:
    """清除后台公众号配置覆盖，恢复 workbench/.env 默认值。"""
    with db.transaction() as conn:
        conn.execute("DELETE FROM app_settings WHERE key = ?", (KEY_WECHAT_CONFIG_OVERRIDE,))
    return sanitized_wechat_summary(db, settings)
