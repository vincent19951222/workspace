"""团队共享口令与独立管理员鉴权。"""

from __future__ import annotations

import hashlib
import hmac
import time
from fastapi import HTTPException, Request, Response, status

from .config import Settings

TEAM_COOKIE = "hit_team_session"
ADMIN_COOKIE = "hit_admin_session"
SESSION_TTL_SECONDS = 7 * 24 * 3600


def _sign_token(secret: str, scope: str, expires_at: int) -> str:
    payload = f"{scope}:{expires_at}"
    sig = hmac.new(secret.encode("utf-8"), payload.encode("utf-8"), hashlib.sha256).hexdigest()
    return f"{payload}:{sig}"


def _verify_token(secret: str, token: str | None, expected_scope: str) -> bool:
    if not token:
        return False
    parts = token.split(":")
    if len(parts) != 3:
        return False
    scope, exp_raw, sig = parts
    if scope != expected_scope:
        return False
    try:
        exp = int(exp_raw)
    except ValueError:
        return False
    if exp < int(time.time()):
        return False
    expected = hmac.new(
        secret.encode("utf-8"), f"{scope}:{exp}".encode("utf-8"), hashlib.sha256
    ).hexdigest()
    return hmac.compare_digest(sig, expected)


def issue_session_cookie(
    response: Response,
    settings: Settings,
    scope: str,
    request: Request | None = None,
) -> None:
    expires_at = int(time.time()) + SESSION_TTL_SECONDS
    token = _sign_token(settings.session_secret, scope, expires_at)
    cookie_name = ADMIN_COOKIE if scope == "admin" else TEAM_COOKIE
    is_https = settings.cookie_secure or (
        request is not None
        and (
            request.url.scheme == "https"
            or request.headers.get("x-forwarded-proto", "").lower() == "https"
        )
    )
    response.set_cookie(
        key=cookie_name,
        value=token,
        max_age=SESSION_TTL_SECONDS,
        httponly=True,
        secure=is_https,
        samesite="lax",
    )


def is_unified_passcode(settings: Settings) -> bool:
    """团队口令与管理员口令相同时，视为内部统一口令模式：登录一次即可访问工作台与后台。"""
    return bool(
        settings.team_passcode
        and settings.admin_passcode
        and hmac.compare_digest(settings.team_passcode, settings.admin_passcode)
    )


def verify_team_access(request: Request, settings: Settings) -> None:
    if not settings.require_team_auth:
        return
    cookie_token = request.cookies.get(TEAM_COOKIE)
    if _verify_token(settings.session_secret, cookie_token, "team"):
        return
    if is_unified_passcode(settings) and _verify_token(
        settings.session_secret, request.cookies.get(ADMIN_COOKIE), "admin"
    ):
        return
    header_code = request.headers.get("X-Team-Passcode", "")
    if settings.team_passcode and hmac.compare_digest(header_code, settings.team_passcode):
        return
    if is_unified_passcode(settings):
        admin_header = request.headers.get("X-Admin-Passcode", "")
        if admin_header and hmac.compare_digest(admin_header, settings.admin_passcode):
            return
    raise HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail={"code": "TEAM_AUTH_REQUIRED", "message": "请输入团队访问口令"},
    )


def verify_admin_access(request: Request, settings: Settings) -> None:
    if not settings.admin_passcode:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail={
                "code": "ADMIN_NOT_CONFIGURED",
                "message": "服务端未配置 WORKBENCH_ADMIN_PASSCODE，管理接口已禁用",
            },
        )
    cookie_token = request.cookies.get(ADMIN_COOKIE)
    if _verify_token(settings.session_secret, cookie_token, "admin"):
        return
    if is_unified_passcode(settings) and _verify_token(
        settings.session_secret, request.cookies.get(TEAM_COOKIE), "team"
    ):
        return
    header_code = request.headers.get("X-Admin-Passcode", "")
    if header_code and hmac.compare_digest(header_code, settings.admin_passcode):
        return
    if is_unified_passcode(settings):
        team_header = request.headers.get("X-Team-Passcode", "")
        if team_header and hmac.compare_digest(team_header, settings.team_passcode):
            return
    raise HTTPException(
        status_code=status.HTTP_403_FORBIDDEN,
        detail={"code": "ADMIN_AUTH_REQUIRED", "message": "需要管理员鉴权"},
    )
