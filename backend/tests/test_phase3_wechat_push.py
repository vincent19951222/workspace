"""Phase 3 微信公众号草稿推送、幂等防重放、回读核对与重启恢复验收测试（plan.md §5.4）。"""

from __future__ import annotations

import io
import re
import sys
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from PIL import Image

from app.config import PUBLISH_VENDOR_ROOT, load_settings
from app.db import Database, utc_now
from app.main import create_app
from app.renderer import LAYOUT_IMAGES
from app.wechat.push_service import WeChatPushService

if str(PUBLISH_VENDOR_ROOT) not in sys.path:
    sys.path.insert(0, str(PUBLISH_VENDOR_ROOT))

from wechat_api import WeChatError, WeChatResponseUnknown  # noqa: E402


def _make_png(color: tuple[int, int, int] = (200, 16, 46)) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (160, 100), color).save(buf, format="PNG")
    return buf.getvalue()


class FakeWeChatAPI:
    """可控的微信公众号 API 模拟器，记录每次调用并支持注入超时、拒绝与回读失败。"""

    def __init__(self) -> None:
        self.body_uploads = 0
        self.cover_uploads = 0
        self.draft_adds = 0
        self.draft_gets = 0
        self.stored_drafts: dict[str, dict[str, Any]] = {}
        self.fail_add_mode: str | None = None  # "unknown" | "reject" | None
        self.fail_get_once = False
        self.tamper_readback_title = False

    def upload_body_image(self, image: tuple[bytes, str]) -> str:
        self.body_uploads += 1
        return f"https://mmbiz.qpic.cn/mmbiz_png/mock_body_{self.body_uploads}/0"

    def upload_cover(self, image: tuple[bytes, str]) -> str:
        self.cover_uploads += 1
        return f"thumb_media_{self.cover_uploads}"

    def add_draft(self, article: dict[str, Any]) -> str:
        self.draft_adds += 1
        if self.fail_add_mode == "unknown":
            raise WeChatResponseUnknown("draft/add: 响应读取失败（TimeoutError）")
        if self.fail_add_mode == "reject":
            raise WeChatError("draft/add: 微信错误 45007 content rejected secret=wx-secret-phase3")
        media_id = f"WX_DRAFT_{self.draft_adds:03d}"
        self.stored_drafts[media_id] = dict(article)
        return media_id

    def get_draft(self, media_id: str) -> dict[str, Any]:
        self.draft_gets += 1
        if self.fail_get_once:
            self.fail_get_once = False
            raise WeChatResponseUnknown("draft/get: 响应读取失败（TimeoutError）")
        art = dict(self.stored_drafts[media_id])
        if self.tamper_readback_title:
            art["title"] = "错乱标题"
        return {"news_item": [art]}


def _setup_ready_article(client: TestClient) -> dict[str, Any]:
    md = """# HL7 推送验收试稿 · HL7 Push Test

第一段讲清三个分隔符。

First paragraph explains three delimiters.

第二段总结排查要点。

Second paragraph summarizes triage steps.
"""
    art = client.post("/api/articles", json={"text": md, "readingLayout": "paired"}).json()
    aid = art["id"]
    pairs = [n["attrs"]["pairId"] for n in art["document"]["content"] if n["type"] == "bilingualPair"]

    # 第一段转成正文配图卡
    grp = client.post(
        f"/api/articles/{aid}/groups",
        json={"revision": art["revision"], "pairIds": [pairs[0]], "cardType": "info"},
    ).json()
    art = grp["article"]
    body_card_id = grp["cardIds"][0]
    cover_card_id = art["coverCardId"]

    # 上传并采用正文图与独立封面
    a_body = client.post(f"/api/cards/{body_card_id}/assets", files={"file": ("fig1.png", _make_png((20, 120, 90)), "image/png")}).json()
    art = client.patch(f"/api/cards/{body_card_id}", json={"revision": art["revision"], "adoptAssetId": a_body["id"]}).json()
    a_cov = client.post(f"/api/cards/{cover_card_id}/assets", files={"file": ("cov.png", _make_png((200, 16, 46)), "image/png")}).json()
    art = client.patch(f"/api/cards/{cover_card_id}", json={"revision": art["revision"], "adoptAssetId": a_cov["id"]}).json()
    return art


def test_wechat_push_preflight_idempotency_and_recreate_second_draft(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("WORKBENCH_TEAM_PASSCODE", "")
    monkeypatch.setenv("WORKBENCH_REQUIRE_AUTH", "0")
    monkeypatch.setenv("WECHAT_APP_ID", "wx_mock_id")
    monkeypatch.setenv("WECHAT_APP_SECRET", "wx-secret-phase3")
    settings = load_settings(data_dir_override=tmp_path / "data")
    fake_wx = FakeWeChatAPI()
    app = create_app(settings_override=settings, wechat_api_factory=lambda: fake_wx)
    client = TestClient(app)

    # 1. 未补封面与配图前直接推稿 -> 被预检拦截，零微信 API 调用
    raw_art = client.post("/api/articles", json={"text": "# 未补图试稿\n\n正文内容。"}).json()
    blocked = client.post(
        f"/api/articles/{raw_art['id']}/drafts",
        json={"revision": raw_art["revision"], "operationId": "op_blocked_1"},
    )
    assert blocked.status_code == 400
    assert blocked.json()["detail"]["code"] == "PREFLIGHT_FAILED"
    assert fake_wx.draft_adds == 0

    # 2. 备齐正文图与独立封面，验证过期 revision 被 409 拦截
    art = _setup_ready_article(client)
    aid = art["id"]
    stale = client.post(
        f"/api/articles/{aid}/drafts",
        json={"revision": 1, "operationId": "op_stale_1"},
    )
    assert stale.status_code == 409
    assert fake_wx.draft_adds == 0

    # 3. 首次推送 -> 上传 2 张正文图（1 张正文卡 + 1 张师徒落款插画）+ 1 张封面 -> 新建第 1 条草稿并回读通过
    p1 = client.post(
        f"/api/articles/{aid}/drafts",
        json={"revision": art["revision"], "operationId": "op_first_001"},
    )
    assert p1.status_code == 200, p1.text
    d1 = p1.json()
    assert d1["status"] == "verified"
    assert d1["readbackStatus"] == "passed"
    assert d1["wechatMediaId"] == "WX_DRAFT_001"
    assert fake_wx.draft_adds == 1
    assert fake_wx.cover_uploads == 1
    assert fake_wx.body_uploads == 2  # 正文图 + 师徒落款插画
    # 正文 HTML 不包含工作台占位或本地绝对路径
    saved_html = fake_wx.stored_drafts["WX_DRAFT_001"]["content"]
    assert "data-preview-card-id" not in saved_html
    assert "mmbiz.qpic.cn" in saved_html

    # 4. 连点/重放同一个 operationId -> 幂等返回原记录，绝不建第二条草稿
    p1_dup = client.post(
        f"/api/articles/{aid}/drafts",
        json={"revision": art["revision"], "operationId": "op_first_001"},
    )
    assert p1_dup.status_code == 200
    assert p1_dup.json()["id"] == d1["id"]
    assert p1_dup.json()["wechatMediaId"] == "WX_DRAFT_001"
    assert fake_wx.draft_adds == 1

    # 5. 成功后主动「再次新建微信草稿」（新 operationId）-> 新建第二条草稿，旧草稿不动
    p2 = client.post(
        f"/api/articles/{aid}/drafts",
        json={"revision": art["revision"], "operationId": "op_second_002"},
    )
    assert p2.status_code == 200
    d2 = p2.json()
    assert d2["status"] == "verified"
    assert d2["wechatMediaId"] == "WX_DRAFT_002"
    assert fake_wx.draft_adds == 2
    assert "WX_DRAFT_001" in fake_wx.stored_drafts and "WX_DRAFT_002" in fake_wx.stored_drafts


def test_wechat_push_unknown_timeout_readback_failure_reject_and_restart_recovery(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("WORKBENCH_TEAM_PASSCODE", "")
    monkeypatch.setenv("WORKBENCH_REQUIRE_AUTH", "0")
    monkeypatch.setenv("WECHAT_APP_ID", "wx_mock_id")
    monkeypatch.setenv("WECHAT_APP_SECRET", "wx-secret-phase3")
    settings = load_settings(data_dir_override=tmp_path / "data")
    fake_wx = FakeWeChatAPI()
    app = create_app(settings_override=settings, wechat_api_factory=lambda: fake_wx)
    client = TestClient(app)

    art = _setup_ready_article(client)
    aid = art["id"]

    # 1. 模拟 draft/add 超时（创建结果未知）-> 置 unknown、禁止自动新建与无 ID 重查
    fake_wx.fail_add_mode = "unknown"
    res_unk = client.post(
        f"/api/articles/{aid}/drafts",
        json={"revision": art["revision"], "operationId": "op_unk_1"},
    ).json()
    assert res_unk["status"] == "unknown"
    assert res_unk["wechatMediaId"] == ""

    # 列表状态应显示「待核对」
    items = client.get("/api/articles").json()["items"]
    assert items[0]["status"] == "待核对"

    # 尝试直接发起新推送 -> 被 409 拦截，要求先人工核对
    blocked_by_unk = client.post(
        f"/api/articles/{aid}/drafts",
        json={"revision": art["revision"], "operationId": "op_after_unk"},
    )
    assert blocked_by_unk.status_code == 409
    assert blocked_by_unk.json()["detail"]["code"] == "UNKNOWN_PUSH_PENDING"

    # 无 media_id 尝试重查回读 -> 400 拒绝
    assert client.post(f"/api/pushes/{res_unk['id']}/readback").status_code == 400

    # 作者人工核对微信草稿箱确认未创建 -> 解除阻断
    resolved = client.post(f"/api/pushes/{res_unk['id']}/resolve-unknown").json()
    assert resolved["status"] == "resolved_manual"

    # 2. 模拟微信明确拒绝（且错误信息含 AppSecret）-> 状态 rejected 且密钥已脱敏
    fake_wx.fail_add_mode = "reject"
    res_rej = client.post(
        f"/api/articles/{aid}/drafts",
        json={"revision": art["revision"], "operationId": "op_rej_1"},
    ).json()
    assert res_rej["status"] == "rejected"
    assert "wx-secret-phase3" not in res_rej["errorMessage"]
    assert "<redacted>" in res_rej["errorMessage"]

    # 3. 模拟 draft/add 成功但 draft/get 首次回读超时 -> 持久化 media_id -> 仅重查该 ID 通过且不重复 draft/add
    fake_wx.fail_add_mode = None
    fake_wx.fail_get_once = True
    adds_before = fake_wx.draft_adds
    res_rb = client.post(
        f"/api/articles/{aid}/drafts",
        json={"revision": art["revision"], "operationId": "op_rb_1"},
    ).json()
    assert res_rb["status"] == "created_readback_failed"
    assert res_rb["wechatMediaId"].startswith("WX_DRAFT_")
    assert fake_wx.draft_adds == adds_before + 1

    # 仅重查该 ID（draft/get），draft_adds 绝不增加！
    rechecked = client.post(f"/api/pushes/{res_rb['id']}/readback").json()
    assert rechecked["status"] == "verified"
    assert rechecked["readbackStatus"] == "passed"
    assert fake_wx.draft_adds == adds_before + 1

    # 4. 模拟服务重启恢复：不同中断阶段安全收敛，add_draft 无 ID 收敛为 unknown 禁止重放
    db = Database(settings.db_path)
    now = utc_now()
    with db.transaction() as conn:
        conn.execute(
            """
            INSERT INTO pushes (id, operation_id, article_id, article_revision, stage, status, wechat_media_id, readback_status, error_message, created_at, updated_at)
            VALUES
              ('push_crash_add', 'op_c1', ?, 1, 'add_draft', 'running', '', '', '', ?, ?),
              ('push_crash_rb', 'op_c2', ?, 1, 'readback', 'running', 'WX_SAVED_99', 'pending', '', ?, ?),
              ('push_crash_up', 'op_c3', ?, 1, 'upload_body_images', 'running', '', '', '', ?, ?)
            """,
            (aid, now, now, aid, now, now, aid, now, now),
        )
    # 重新实例化 WeChatPushService 模拟重启
    recovered_svc = WeChatPushService(db, settings, api_factory=lambda: fake_wx)
    assert recovered_svc.get_push("push_crash_add")["status"] == "unknown"
    assert recovered_svc.get_push("push_crash_rb")["status"] == "created_readback_failed"
    assert recovered_svc.get_push("push_crash_up")["status"] == "failed"

@pytest.mark.parametrize("extra_heading,missing_badge", [(False, False), (True, False), (False, True)])
def test_layout_images_in_mock_wechat_draft(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, extra_heading: bool, missing_badge: bool
) -> None:
    monkeypatch.setenv("WORKBENCH_TEAM_PASSCODE", "")
    monkeypatch.setenv("WORKBENCH_REQUIRE_AUTH", "0")
    monkeypatch.setenv("WECHAT_APP_ID", "wx_mock_id")
    monkeypatch.setenv("WECHAT_APP_SECRET", "wx_mock_secret")
    fake = FakeWeChatAPI()
    client = TestClient(create_app(settings_override=load_settings(data_dir_override=tmp_path / "data"),
                                   wechat_api_factory=lambda: fake))
    article = client.post("/api/articles", json={"text": (
        "# 联调手记\n\n开场。\n\n现场核对。\n\n> [!ROBOT]\n>\n> 哪一步？\n>\n> Which step?\n\n---\n\n"
        "> [!MASTER]\n>\n> 核对回执。\n>\n> Check the receipt."
    ), "readingLayout": "paired"}).json()
    from app.jobs.pipeline import _apply_structure

    doc = article["document"]
    sid = doc["content"][1]["attrs"]["pairId"]
    headings = [{"beforeId": sid, "zh": "确认处理结果", "en": "Check the Result"}]
    if extra_heading:
        headings.insert(0, {
            "beforeId": doc["content"][0]["attrs"]["pairId"], "zh": "01 设备接入", "en": "Device Setup",
        })
    doc["content"] = _apply_structure(doc["content"], {"headings": headings})
    article = client.patch(f"/api/articles/{article['id']}", json={
        "revision": article["revision"], "document": doc,
    }).json()
    cid = article["coverCardId"]
    asset = client.post(f"/api/cards/{cid}/assets", files={"file": ("cover.png", _make_png((20, 90, 150)), "image/png")}).json()
    article = client.patch(f"/api/cards/{cid}", json={"revision": article["revision"], "adoptAssetId": asset["id"]}).json()
    if missing_badge:
        monkeypatch.setitem(LAYOUT_IMAGES, "robot-heading", tmp_path / "robot-heading.png")
    result = client.post(f"/api/articles/{article['id']}/drafts",
                         json={"revision": article["revision"], "operationId": "op_style_assets"})
    if missing_badge:
        assert result.status_code == 400
        assert result.json()["detail"]["code"] == "IMAGE_INVALID"
        assert "robot-heading.png" in result.json()["detail"]["message"]
        assert fake.body_uploads == fake.draft_adds == 0
        return
    assert result.status_code == 200, result.text
    assert result.json()["readbackStatus"] == "passed"
    saved = fake.stored_drafts["WX_DRAFT_001"]["content"]
    assert saved.count("mmbiz.qpic.cn") == 4 + len(headings)
    assert fake.body_uploads == 4  # 所有标题共用一次上传，提问和分隔线也共用一次
    urls = re.findall(r'<h2[^>]*><img [^>]*src="([^"]+)"', saved)
    assert len(urls) == len(headings) and len(set(urls)) == 1
    assert saved.count("01 设备接入") == int(extra_heading)
    assert "hero-tea-welcome" not in saved and "/api/assets" not in saved
    assert saved.count(">HIT 扫地僧</p>") == 1
    assert saved.count("确认处理结果") == saved.count("Check the Result") == 1
    assert saved.index("开场。") < saved.index("确认处理结果") < saved.index("现场核对。")
    assert saved.count("聊聊说明书里没写的那半截。") == 1
