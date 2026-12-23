"""服务端配置加载与脱敏工具。"""

from __future__ import annotations

import hashlib
import logging
import os
import secrets
from dataclasses import dataclass, field
from pathlib import Path

BACKEND_ROOT = Path(__file__).resolve().parents[1]
WORKBENCH_ROOT = BACKEND_ROOT.parent
# 独立自包含部署：所有运行时资源均在 workbench/ 内部，不再越界访问上级仓库目录
REPO_ROOT = WORKBENCH_ROOT
ASSETS_BUNDLE_ROOT = WORKBENCH_ROOT / "assets"
MEDIA_ROOT = ASSETS_BUNDLE_ROOT
IP_ROOT = ASSETS_BUNDLE_ROOT / "ip"
SAMPLES_ROOT = ASSETS_BUNDLE_ROOT / "samples"
VENDOR_ROOT = BACKEND_ROOT / "vendor"
PUBLISH_VENDOR_ROOT = VENDOR_ROOT / "wechat_publish"
CHECK_PROSE_VENDOR_SCRIPT = VENDOR_ROOT / "check_prose.py"
MAX_PUBLISH_HTML_BYTES = 1_000_000

# IP 素材白名单：仅允许访问登记在册的角色与设定图，禁止任意路径遍历
IP_ASSET_WHITELIST: dict[str, dict[str, str]] = {
    "elder": {"filename": "elder-45.png", "label": "老师傅"},
    "robot": {"filename": "robot-45.png", "label": "小机器人"},
    "sheet": {"filename": "character-sheet-v1.png", "label": "角色设定图"},
}


def _parse_env_file(path: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    if not path.is_file():
        return values
    for line in path.read_text(encoding="utf-8-sig").splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        key, sep, value = stripped.removeprefix("export ").partition("=")
        key = key.strip()
        if not sep or not key:
            continue
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        values[key] = value
    return values


VALID_REASONING_EFFORTS = ("auto", "none", "low", "high", "max")


@dataclass(frozen=True)
class TextModelProfile:
    id: str
    label: str
    provider: str
    base_url: str
    model: str
    api_key: str
    json_mode: str
    reasoning_effort: str = ""
    timeout_seconds: float = 90.0
    supports_reasoning_effort: bool = False

    @property
    def configured(self) -> bool:
        return bool(self.api_key and self.model)


@dataclass(frozen=True)
class ImageModelConfig:
    base_url: str
    orchestrator_model: str
    image_model: str
    api_key: str
    quality: str = "high"
    input_fidelity: str = "high"
    timeout_seconds: float = 180.0

    @property
    def configured(self) -> bool:
        return bool(self.api_key and self.orchestrator_model and self.image_model)


@dataclass(frozen=True)
class Settings:
    repo_root: Path
    data_dir: Path
    db_path: Path
    assets_dir: Path
    logs_dir: Path
    default_author: str
    team_passcode: str
    admin_passcode: str
    session_secret: str
    require_team_auth: bool
    cookie_secure: bool
    ai_provider: str
    ai_base_url: str
    ai_model: str
    ai_api_key: str
    ai_timeout_seconds: float
    ai_json_mode: str
    ai_image_model: str
    ai_image_quality: str
    ai_image_input_fidelity: str
    ai_image_timeout_seconds: float
    wechat_app_id: str
    wechat_app_secret: str
    ai_default_text_profile: str = "openai"
    ai_image_base_url_env: str = ""
    ai_image_api_key_env: str = ""
    ai_image_orchestrator_model_env: str = ""
    text_profiles: tuple[TextModelProfile, ...] = field(default_factory=tuple)
    image_config: ImageModelConfig | None = None
    max_image_bytes: int = 12 * 1024 * 1024
    max_text_bytes: int = 2 * 1024 * 1024
    max_docx_bytes: int = 10 * 1024 * 1024
    max_docx_uncompressed_bytes: int = 30 * 1024 * 1024
    max_recovery_snapshots: int = 5
    secret_values: tuple[str, ...] = field(default_factory=tuple)

    def ensure_dirs(self) -> None:
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.assets_dir.mkdir(parents=True, exist_ok=True)

    def effective_text_profiles(self) -> tuple[TextModelProfile, ...]:
        if self.text_profiles:
            return self.text_profiles
        return (
            TextModelProfile(
                id="openai",
                label="OpenAI Responses",
                provider=self.ai_provider or "openai-responses",
                base_url=self.ai_base_url,
                model=self.ai_model,
                api_key=self.ai_api_key,
                json_mode=self.ai_json_mode or "json_schema",
                reasoning_effort="",
                timeout_seconds=self.ai_timeout_seconds,
                supports_reasoning_effort=False,
            ),
        )

    def get_text_profile(self, profile_id: str) -> TextModelProfile | None:
        target = (profile_id or "").strip().lower()
        for profile in self.effective_text_profiles():
            if profile.id == target:
                return profile
        return None

    def default_text_profile(self) -> TextModelProfile:
        profiles = self.effective_text_profiles()
        preferred = self.get_text_profile(self.ai_default_text_profile)
        if preferred is not None and preferred.configured:
            return preferred
        for profile in profiles:
            if profile.configured:
                return profile
        return preferred or profiles[0]

    def effective_image_config(self) -> ImageModelConfig:
        if self.image_config is not None:
            return self.image_config
        return ImageModelConfig(
            base_url=self.ai_base_url,
            orchestrator_model=self.ai_model,
            image_model=self.ai_image_model,
            api_key=self.ai_api_key,
            quality=self.ai_image_quality,
            input_fidelity=self.ai_image_input_fidelity,
            timeout_seconds=self.ai_image_timeout_seconds,
        )

    def sanitized_summary(self) -> dict[str, object]:
        """仅供管理员只读诊断页使用的脱敏配置摘要，绝不返回任何密钥。"""
        ip_status = []
        for ref_id, meta in IP_ASSET_WHITELIST.items():
            path = IP_ROOT / meta["filename"]
            ip_status.append(
                {
                    "id": ref_id,
                    "label": meta["label"],
                    "filename": meta["filename"],
                    "ready": path.is_file(),
                    "sizeBytes": path.stat().st_size if path.is_file() else 0,
                }
            )
        active = self.default_text_profile()
        img_cfg = self.effective_image_config()
        return {
            "ai": {
                "provider": active.provider or "未配置",
                "model": active.model or "未配置",
                "imageModel": img_cfg.image_model or "未配置",
                "configured": active.configured,
                "imageConfigured": img_cfg.configured,
            },
            "wechat": {
                "accountName": "HIT 扫地僧",
                "defaultAuthor": self.default_author,
                "configured": bool(self.wechat_app_id and self.wechat_app_secret),
            },
            "ipAssets": ip_status,
            "auth": {
                "teamAuthEnabled": self.require_team_auth,
                "adminAuthEnabled": bool(self.admin_passcode),
            },
        }


def load_settings(data_dir_override: Path | None = None) -> Settings:
    env: dict[str, str] = {}
    # 独立读取 workbench/.env（不隐式继承仓库根目录 .env，避免与手工 CLI 配置串用）
    env.update(_parse_env_file(WORKBENCH_ROOT / ".env"))
    env.update(os.environ)

    data_dir = (
        data_dir_override.resolve()
        if data_dir_override is not None
        else Path(env.get("WORKBENCH_DATA_DIR") or (WORKBENCH_ROOT / "data")).resolve()
    )
    team_passcode = env.get("WORKBENCH_TEAM_PASSCODE", "").strip()
    admin_passcode = env.get("WORKBENCH_ADMIN_PASSCODE", "").strip() or team_passcode
    require_team_auth = env.get("WORKBENCH_REQUIRE_AUTH", "").strip() in {"1", "true", "yes"} or bool(
        team_passcode
    )
    raw_secret = env.get("WORKBENCH_SESSION_SECRET", "").strip()
    if not raw_secret:
        seed = f"{data_dir}:{team_passcode}:{admin_passcode}:hit-workbench"
        raw_secret = hashlib.sha256(seed.encode("utf-8")).hexdigest() if (team_passcode or admin_passcode) else secrets.token_hex(32)

    ai_provider = (env.get("AI_PROVIDER") or "openai-responses").strip()
    ai_base_url = (env.get("AI_BASE_URL") or env.get("OPENAI_BASE_URL") or "https://api.openai.com/v1").strip()
    ai_model = (env.get("AI_MODEL") or env.get("OPENAI_MODEL") or "").strip()
    ai_api_key = (env.get("AI_API_KEY") or env.get("OPENAI_API_KEY") or "").strip()
    ai_timeout_seconds = float(env.get("AI_TIMEOUT_SECONDS") or "90")
    ai_json_mode = (env.get("AI_JSON_MODE") or "json_schema").strip().lower()

    deepseek_base_url = (env.get("DEEPSEEK_BASE_URL") or "https://api.deepseek.com").strip()
    deepseek_model = (env.get("DEEPSEEK_MODEL") or "deepseek-flash").strip()
    deepseek_api_key = (env.get("DEEPSEEK_API_KEY") or "").strip()
    deepseek_json_mode = (env.get("DEEPSEEK_JSON_MODE") or "json_object").strip().lower()
    raw_ds_effort = (env.get("DEEPSEEK_REASONING_EFFORT") or "auto").strip().lower()
    deepseek_reasoning_effort = raw_ds_effort if raw_ds_effort in VALID_REASONING_EFFORTS else "auto"
    deepseek_timeout_seconds = float(env.get("DEEPSEEK_TIMEOUT_SECONDS") or str(max(ai_timeout_seconds, 120.0)))

    ai_image_base_url_env = env.get("AI_IMAGE_BASE_URL", "").strip()
    ai_image_api_key_env = env.get("AI_IMAGE_API_KEY", "").strip()
    ai_image_orchestrator_model_env = env.get("AI_IMAGE_ORCHESTRATOR_MODEL", "").strip()
    ai_image_base_url = ai_image_base_url_env or ai_base_url
    ai_image_api_key = ai_image_api_key_env or ai_api_key
    ai_image_orchestrator_model = ai_image_orchestrator_model_env or ai_model
    ai_image_model = (env.get("AI_IMAGE_MODEL") or "gpt-image-2.6-sunburst").strip()
    ai_image_quality = (env.get("AI_IMAGE_QUALITY") or "high").strip().lower()
    ai_image_input_fidelity = (env.get("AI_IMAGE_INPUT_FIDELITY") or "high").strip().lower()
    ai_image_timeout_seconds = float(env.get("AI_IMAGE_TIMEOUT_SECONDS") or "180")

    ai_default_text_profile = (env.get("AI_DEFAULT_TEXT_PROFILE") or "openai").strip().lower()
    if ai_default_text_profile not in {"openai", "deepseek"}:
        ai_default_text_profile = "openai"

    wechat_app_secret = env.get("WECHAT_APP_SECRET", "")

    secret_values = tuple(
        dict.fromkeys(
            s
            for s in (
                team_passcode,
                admin_passcode,
                raw_secret,
                ai_api_key,
                deepseek_api_key,
                ai_image_api_key,
                wechat_app_secret,
            )
            if s and len(s) >= 4
        )
    )

    text_profiles = (
        TextModelProfile(
            id="openai",
            label="OpenAI Responses",
            provider=ai_provider,
            base_url=ai_base_url,
            model=ai_model,
            api_key=ai_api_key,
            json_mode=ai_json_mode,
            reasoning_effort="",
            timeout_seconds=ai_timeout_seconds,
            supports_reasoning_effort=False,
        ),
        TextModelProfile(
            id="deepseek",
            label="DeepSeek",
            provider="deepseek-responses",
            base_url=deepseek_base_url,
            model=deepseek_model,
            api_key=deepseek_api_key,
            json_mode=deepseek_json_mode,
            reasoning_effort=deepseek_reasoning_effort,
            timeout_seconds=deepseek_timeout_seconds,
            supports_reasoning_effort=True,
        ),
    )

    image_config = ImageModelConfig(
        base_url=ai_image_base_url,
        orchestrator_model=ai_image_orchestrator_model,
        image_model=ai_image_model,
        api_key=ai_image_api_key,
        quality=ai_image_quality,
        input_fidelity=ai_image_input_fidelity,
        timeout_seconds=ai_image_timeout_seconds,
    )

    logs_dir = (data_dir / "logs") if data_dir_override is not None else (REPO_ROOT / "logs")

    settings = Settings(
        repo_root=REPO_ROOT,
        data_dir=data_dir,
        db_path=data_dir / "workbench.db",
        assets_dir=data_dir / "assets",
        logs_dir=logs_dir,
        default_author=env.get("WORKBENCH_DEFAULT_AUTHOR")
        or env.get("WECHAT_DEFAULT_AUTHOR")
        or "HIT 扫地僧",
        team_passcode=team_passcode,
        admin_passcode=admin_passcode,
        session_secret=raw_secret,
        require_team_auth=require_team_auth,
        cookie_secure=env.get("WORKBENCH_COOKIE_SECURE", "").strip() in {"1", "true", "yes"},
        ai_provider=ai_provider,
        ai_base_url=ai_base_url,
        ai_model=ai_model,
        ai_api_key=ai_api_key,
        ai_timeout_seconds=ai_timeout_seconds,
        ai_json_mode=ai_json_mode,
        ai_image_model=ai_image_model,
        ai_image_quality=ai_image_quality,
        ai_image_input_fidelity=ai_image_input_fidelity,
        ai_image_timeout_seconds=ai_image_timeout_seconds,
        wechat_app_id=env.get("WECHAT_APP_ID", ""),
        wechat_app_secret=wechat_app_secret,
        ai_default_text_profile=ai_default_text_profile,
        ai_image_base_url_env=ai_image_base_url_env,
        ai_image_api_key_env=ai_image_api_key_env,
        ai_image_orchestrator_model_env=ai_image_orchestrator_model_env,
        text_profiles=text_profiles,
        image_config=image_config,
        secret_values=secret_values,
    )
    settings.ensure_dirs()
    return settings


class SecretRedactingFilter(logging.Filter):
    """确保日志中不输出任何环境变量密钥或后台运行时配置的令牌。"""

    def __init__(self, secrets_to_mask: tuple[str, ...]) -> None:
        super().__init__()
        self._secrets: tuple[str, ...] = tuple(dict.fromkeys(s for s in secrets_to_mask if s and len(s) >= 4))

    def add_secrets(self, more_secrets: tuple[str, ...] | list[str]) -> None:
        merged = list(self._secrets)
        for s in more_secrets:
            if s and len(s) >= 4 and s not in merged:
                merged.append(s)
        self._secrets = tuple(merged)

    def filter(self, record: logging.LogRecord) -> bool:
        if self._secrets and isinstance(record.msg, str):
            msg = record.msg
            for secret in self._secrets:
                msg = msg.replace(secret, "<redacted>")
            record.msg = msg
        return True
