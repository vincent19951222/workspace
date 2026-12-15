"""微信公众号后台在线配置（SQLite 覆盖层、掩码脱敏、即时生效与恢复默认）测试。"""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path

from fastapi.testclient import TestClient

from app.config import load_settings
from app.main import create_app


def _make_client(tmp_path: Path, *, env_app_id: str = "wx_env_id_0001", env_secret: str = "env_secret_value_123456"):
    base = load_settings(data_dir_override=tmp_path)
    settings = replace(
        base,
        team_passcode="",
        require_team_auth=False,
        admin_passcode="admin-pass-test",
        wechat_app_id=env_app_id,
        wechat_app_secret=env_secret,
        default_author="HIT 扫地僧",
    )
    app = create_app(settings)
    return TestClient(app)


def test_wechat_admin_config_crud_and_secret_masking(tmp_path: Path):
    client = _make_client(tmp_path)

    # 未鉴权管理员禁止修改公众号配置
    denied = client.put("/api/admin/wechat-config", json={"appId": "wx_new_999"})
    assert denied.status_code == 403

    # 登录管理员
    login = client.post("/api/auth/admin/login", json={"passcode": "admin-pass-test"})
    assert login.status_code == 200

    # 读取初始状态：展示 AppID 与脱敏掩码，绝不返回明文 AppSecret
    st = client.get("/api/admin/status")
    assert st.status_code == 200
    wx = st.json()["wechat"]
    assert wx["appId"] == "wx_env_id_0001"
    assert wx["configured"] is True
    assert wx["hasOverride"] is False
    assert "env_secret_value_123456" not in st.text
    assert wx["appSecretMasked"] == "env_••••3456"

    # 在线切换为新公众号 AppID、AppSecret 与默认作者
    upd = client.put(
        "/api/admin/wechat-config",
        json={
            "accountName": "测试医疗号",
            "defaultAuthor": "李面条",
            "appId": "wx_company_2026",
            "appSecret": "new_company_secret_987654",
        },
    )
    assert upd.status_code == 200
    assert "new_company_secret_987654" not in upd.text
    wx2 = upd.json()["wechat"]
    assert wx2["accountName"] == "测试医疗号"
    assert wx2["defaultAuthor"] == "李面条"
    assert wx2["appId"] == "wx_company_2026"
    assert wx2["appSecretMasked"] == "new_••••7654"
    assert wx2["hasOverride"] is True
    assert wx2["hasCustomAppSecret"] is True

    # 只改默认作者（AppSecret 留空）时保留现有密钥
    upd2 = client.put(
        "/api/admin/wechat-config",
        json={
            "defaultAuthor": "王医生",
            "appSecret": "",
        },
    )
    assert upd2.status_code == 200
    wx3 = upd2.json()["wechat"]
    assert wx3["defaultAuthor"] == "王医生"
    assert wx3["appId"] == "wx_company_2026"
    assert wx3["appSecretMasked"] == "new_••••7654"

    # 新建稿件自动继承后台更新后的默认作者
    created = client.post("/api/articles", json={"text": "# 测试默认作者\n\n一段正文。\n"})
    assert created.status_code == 201
    assert created.json()["author"] == "王医生"

    # /api/auth/me 同步返回最新默认作者与微信配置状态
    me = client.get("/api/auth/me").json()
    assert me["defaultAuthor"] == "王医生"
    assert me["wechatConfigured"] is True

    # 一键恢复默认后回到 .env 初始值
    rst = client.post("/api/admin/wechat-config/reset")
    assert rst.status_code == 200
    wx4 = rst.json()["wechat"]
    assert wx4["appId"] == "wx_env_id_0001"
    assert wx4["defaultAuthor"] == "HIT 扫地僧"
    assert wx4["hasOverride"] is False
    assert wx4["appSecretMasked"] == "env_••••3456"
