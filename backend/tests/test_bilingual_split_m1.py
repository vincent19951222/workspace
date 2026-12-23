"""M1 垂直切片测试：双语版式（paired / zh_then_en）、card_variants 无双写、渲染、严格原图策略、推稿与导出。"""

from __future__ import annotations

import io
import re
import sqlite3
import zipfile
from dataclasses import replace
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient
from PIL import Image

from app.config import MAX_PUBLISH_HTML_BYTES, load_settings
from app.db import Database
from app.main import create_app


def _make_png(color: tuple[int, int, int] = (20, 120, 180), size: tuple[int, int] = (120, 120)) -> bytes:
    img = Image.new("RGB", size, color)
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


class FakeWeChatAPI:
    def __init__(self) -> None:
        self.uploaded_body_calls = 0
        self.uploaded_cover_calls = 0
        self.drafts: dict[str, dict[str, Any]] = {}

    def upload_body_image(self, image: tuple[bytes, str]) -> str:
        self.uploaded_body_calls += 1
        return f"https://mmbiz.qpic.cn/mmbiz_png/body_{self.uploaded_body_calls}/0"

    def upload_cover(self, image: tuple[bytes, str]) -> str:
        self.uploaded_cover_calls += 1
        return f"thumb_media_{self.uploaded_cover_calls}"

    def add_draft(self, article: dict[str, Any]) -> str:
        mid = f"draft_media_{len(self.drafts) + 1}"
        self.drafts[mid] = dict(article)
        return mid

    def get_draft(self, media_id: str) -> dict[str, Any]:
        return {"news_item": [self.drafts[media_id]]}


def _make_client(tmp_path: Path, wechat_api: FakeWeChatAPI | None = None) -> tuple[TestClient, Any]:
    base = load_settings(data_dir_override=tmp_path / "data")
    settings = replace(
        base,
        team_passcode="",
        require_team_auth=False,
        admin_passcode="",
        ai_api_key="",
        ai_image_api_key_env="",
        text_profiles=(),
        image_config=None,
        wechat_app_id="",
        wechat_app_secret="",
    )
    app = create_app(
        settings_override=settings,
        wechat_api_factory=(lambda: wechat_api) if wechat_api is not None else None,
    )
    return TestClient(app), app


def _sample_bilingual_markdown() -> str:
    return (
        "# 医院接口排障手记 · Hospital Interface Troubleshooting\n\n"
        "## 日志怎么看 // Reading the Logs\n\n"
        "### 三级小节 // Level 3 Section\n\n"
        "#### 四级细节 // Level 4 Detail\n\n"
        "先看第一行消息头，确认发送系统与时间戳。\n\n"
        "Start with the MSH header to verify sender and timestamp.\n\n"
        "> [!MASTER]\n"
        "> 现场先看时间差，别急着重启接口机。\n"
        ">\n"
        "> Always check clock skew first before restarting the engine.\n\n"
        "```hl7\n"
        "MSH|^~\\&|LIS|HOSP|HIS|HOSP|20261201091500||ORU^R01|MSG001|P|2.4\n"
        "```\n\n"
        "这段用于转为配图卡片的核心说明。\n\n"
        "This paragraph will be converted into a figure card.\n"
    )


def test_db_schema_and_idempotent_migration(tmp_path: Path) -> None:
    db_path = tmp_path / "m1.db"
    db = Database(db_path)
    # 再次初始化应幂等无报错
    db.init_schema()

    conn = db.connect()
    try:
        art_cols = {r["name"] for r in conn.execute("PRAGMA table_info(articles)").fetchall()}
        assert "reading_layout" in art_cols

        card_cols = {r["name"] for r in conn.execute("PRAGMA table_info(cards)").fetchall()}
        assert {"fact_manifest_json", "shared_plan_version"}.issubset(card_cols)

        variant_cols = {r["name"] for r in conn.execute("PRAGMA table_info(card_variants)").fetchall()}
        assert {
            "card_id",
            "image_language",
            "article_id",
            "shared_plan_version",
            "plan_version",
            "copy_json",
            "prompt",
            "ratio",
            "asset_id",
            "state",
        }.issubset(variant_cols)

        asset_cols = {r["name"] for r in conn.execute("PRAGMA table_info(assets)").fetchall()}
        assert {"image_language", "shared_plan_version"}.issubset(asset_cols)

        gen_cols = {r["name"] for r in conn.execute("PRAGMA table_info(image_generations)").fetchall()}
        assert {"image_language", "shared_plan_version"}.issubset(gen_cols)

        snap_cols = {r["name"] for r in conn.execute("PRAGMA table_info(recovery_snapshots)").fetchall()}
        assert {"reading_layout", "card_variants_json"}.issubset(snap_cols)
    finally:
        conn.close()


def test_reading_layout_switch_and_no_dual_write_variants(tmp_path: Path) -> None:
    client, app = _make_client(tmp_path)
    art = client.post(
        "/api/articles",
        json={"text": _sample_bilingual_markdown(), "sourceType": "md", "readingLayout": "paired"},
    ).json()
    assert art["readingLayout"] == "paired"

    # 把最后一段转为配图组
    pairs = [n for n in art["document"]["content"] if n.get("type") == "bilingualPair"]
    target_pid = pairs[-1]["attrs"]["pairId"]
    grp_resp = client.post(
        f"/api/articles/{art['id']}/groups",
        json={"revision": art["revision"], "pairIds": [target_pid], "cardType": "info", "note": ""},
    )
    assert grp_resp.status_code == 201
    art = grp_resp.json()["article"]
    body_card_id = grp_resp.json()["cardIds"][0]

    # 1. paired 模式下不传 imageLanguage 默认写入 cards（bilingual），card_variants 保持 0 行（无双写）
    up_bi = client.post(
        f"/api/cards/{body_card_id}/assets",
        files={"file": ("bi.png", _make_png((30, 80, 160)), "image/png")},
    )
    assert up_bi.status_code == 201
    bi_asset = up_bi.json()
    assert bi_asset["imageLanguage"] == "bilingual"
    assert "?variant=compressed" in bi_asset["url"]
    assert "?variant=orig" in bi_asset["origUrl"]

    upd_bi = client.patch(
        f"/api/cards/{body_card_id}",
        json={"revision": art["revision"], "adoptAssetId": bi_asset["id"]},
    )
    assert upd_bi.status_code == 200
    art = upd_bi.json()

    conn = app.state.db.connect()
    try:
        cnt = conn.execute("SELECT COUNT(*) FROM card_variants WHERE card_id = ?", (body_card_id,)).fetchone()[0]
        assert cnt == 0
    finally:
        conn.close()

    # 2. 切换到 zh_then_en（校验 revision 锁）
    bad_switch = client.patch(
        f"/api/articles/{art['id']}",
        json={"revision": art["revision"] - 1, "readingLayout": "zh_then_en"},
    )
    assert bad_switch.status_code == 409

    ok_switch = client.patch(
        f"/api/articles/{art['id']}",
        json={"revision": art["revision"], "readingLayout": "zh_then_en"},
    )
    assert ok_switch.status_code == 200
    art = ok_switch.json()
    assert art["readingLayout"] == "zh_then_en"

    # 3. zh_then_en 模式下操作正文卡缺少 imageLanguage 必须显式报错
    missing_lang_upload = client.post(
        f"/api/cards/{body_card_id}/assets",
        files={"file": ("x.png", _make_png(), "image/png")},
    )
    assert missing_lang_upload.status_code == 400
    assert missing_lang_upload.json()["detail"]["code"] == "IMAGE_LANGUAGE_REQUIRED"

    missing_lang_patch = client.patch(
        f"/api/cards/{body_card_id}",
        json={"revision": art["revision"], "prompt": "new prompt"},
    )
    assert missing_lang_patch.status_code == 400
    assert missing_lang_patch.json()["detail"]["code"] == "IMAGE_LANGUAGE_REQUIRED"

    # 4. 分别上传并采用 zh / en 变体，且禁止串语言采纳
    up_zh = client.post(
        f"/api/cards/{body_card_id}/assets",
        data={"imageLanguage": "zh"},
        files={"file": ("zh.png", _make_png((200, 40, 40)), "image/png")},
    )
    assert up_zh.status_code == 201
    zh_asset = up_zh.json()
    assert zh_asset["imageLanguage"] == "zh"

    wrong_adopt = client.patch(
        f"/api/cards/{body_card_id}",
        json={"revision": art["revision"], "imageLanguage": "en", "adoptAssetId": zh_asset["id"]},
    )
    assert wrong_adopt.status_code == 400
    assert wrong_adopt.json()["detail"]["code"] == "ASSET_LANGUAGE_MISMATCH"

    art = client.patch(
        f"/api/cards/{body_card_id}",
        json={"revision": art["revision"], "imageLanguage": "zh", "prompt": "纯中文提示词", "adoptAssetId": zh_asset["id"]},
    ).json()

    up_en = client.post(
        f"/api/cards/{body_card_id}/assets",
        data={"imageLanguage": "en"},
        files={"file": ("en.png", _make_png((40, 160, 80)), "image/png")},
    ).json()
    art = client.patch(
        f"/api/cards/{body_card_id}",
        json={"revision": art["revision"], "imageLanguage": "en", "prompt": "English only prompt", "adoptAssetId": up_en["id"]},
    ).json()

    # 验证 bilingual 主卡完整无损
    card = next(c for c in art["cards"] if c["id"] == body_card_id)
    assert card["assetId"] == bi_asset["id"]
    assert card["state"] == "adopted"
    assert card["variants"]["zh"]["assetId"] == zh_asset["id"]
    assert card["variants"]["zh"]["state"] == "adopted"
    assert card["variants"]["en"]["assetId"] == up_en["id"]
    assert card["variants"]["en"]["state"] == "adopted"

    # 5. 快照与恢复：切回 paired 后恢复快照应还原 zh_then_en 与 card_variants
    snap = client.post(
        f"/api/articles/{art['id']}/snapshots",
        json={"revision": art["revision"], "reason": "双语分图完成点"},
    ).json()
    snap_id = snap["snapshotId"]
    assert snap_id

    art = client.patch(
        f"/api/articles/{art['id']}",
        json={"revision": art["revision"], "readingLayout": "paired"},
    ).json()
    assert art["readingLayout"] == "paired"

    restored = client.post(
        f"/api/articles/{art['id']}/restore",
        json={"revision": art["revision"], "targetType": "snapshot", "snapshotId": snap_id},
    ).json()
    assert restored["readingLayout"] == "zh_then_en"
    restored_card = next(c for c in restored["cards"] if c["id"] == body_card_id)
    assert restored_card["variants"]["zh"]["assetId"] == zh_asset["id"]
    assert restored_card["variants"]["en"]["assetId"] == up_en["id"]


def test_split_rendering_wechat_push_dedup_and_zip_export(tmp_path: Path) -> None:
    fake_wx = FakeWeChatAPI()
    client, _app = _make_client(tmp_path, wechat_api=fake_wx)
    art = client.post("/api/articles", json={"text": _sample_bilingual_markdown(), "sourceType": "md"}).json()

    # 补全作者与摘要
    art = client.patch(
        f"/api/articles/{art['id']}",
        json={"revision": art["revision"], "author": "瑞见 HIT", "digest": "接口排障手记摘要", "readingLayout": "zh_then_en"},
    ).json()

    # 转为配图
    pairs = [n for n in art["document"]["content"] if n.get("type") == "bilingualPair"]
    grp_resp = client.post(
        f"/api/articles/{art['id']}/groups",
        json={"revision": art["revision"], "pairIds": [pairs[-1]["attrs"]["pairId"]], "cardType": "info", "note": ""},
    ).json()
    art = grp_resp["article"]
    body_card_id = grp_resp["cardIds"][0]
    cover_card_id = art["coverCardId"]

    # 1. 未配图时 zh_then_en 预检应阻断（缺封面 + 缺 zh + 缺 en）
    pf_blocked = client.post(f"/api/articles/{art['id']}/preflight").json()
    assert pf_blocked["ready"] is False
    assert pf_blocked["readingLayout"] == "zh_then_en"
    langs_missing = {i.get("imageLanguage") for i in pf_blocked["issues"] if i.get("kind") == "card"}
    assert langs_missing == {"zh", "en"}

    # 2. 上传并采用封面、中文正文图、英文正文图
    cov_asset = client.post(
        f"/api/cards/{cover_card_id}/assets",
        files={"file": ("cover.png", _make_png((180, 30, 50), (300, 150)), "image/png")},
    ).json()
    art = client.patch(
        f"/api/cards/{cover_card_id}",
        json={"revision": art["revision"], "adoptAssetId": cov_asset["id"]},
    ).json()

    zh_asset = client.post(
        f"/api/cards/{body_card_id}/assets",
        data={"imageLanguage": "zh"},
        files={"file": ("zh.png", _make_png((200, 40, 40)), "image/png")},
    ).json()
    art = client.patch(
        f"/api/cards/{body_card_id}",
        json={"revision": art["revision"], "imageLanguage": "zh", "prompt": "ZH prompt", "adoptAssetId": zh_asset["id"]},
    ).json()

    en_asset = client.post(
        f"/api/cards/{body_card_id}/assets",
        data={"imageLanguage": "en"},
        files={"file": ("en.png", _make_png((40, 160, 80)), "image/png")},
    ).json()
    art = client.patch(
        f"/api/cards/{body_card_id}",
        json={"revision": art["revision"], "imageLanguage": "en", "prompt": "EN prompt", "adoptAssetId": en_asset["id"]},
    ).json()

    # 3. 预览 HTML 结构核查
    prev = client.get(f"/api/articles/{art['id']}/preview").json()
    assert prev["readingLayout"] == "zh_then_en"
    html_out = prev["html"]
    assert "ENGLISH VERSION" in html_out
    assert "Hospital Interface Troubleshooting" in html_out
    assert "href=\"#" not in html_out  # 禁止微信失效的 #id 锚点
    # h4 中英文均正确渲染
    assert "四级细节" in html_out
    assert "Level 4 Detail" in html_out
    # 师徒模块中文区纯中文抬头，英文区纯英文抬头
    assert "老师傅手记" in html_out
    assert "Field notes" in html_out
    # 英文段落在 zh_then_en 下不再使用灰底 #F7F6F2 注释框
    assert "#F7F6F2" not in html_out
    # 全文末尾仅一次落款且为英文落款文案
    assert html_out.count("hero-tea-welcome") + html_out.count("/api/assets/layout/signature") == 1
    assert "What the manuals leave out of hospital IT." in html_out
    assert "聊聊说明书里没写的那半截。" not in html_out
    # 中文区先于 ENGLISH VERSION，英文区位于其后
    banner_idx = html_out.index("ENGLISH VERSION")
    assert html_out.index("先看第一行消息头") < banner_idx
    assert html_out.index("Start with the MSH header") > banner_idx
    assert html_out.index(zh_asset["id"]) < banner_idx
    assert html_out.index(en_asset["id"]) > banner_idx
    # 校验微信内联 style 属性内无单引号或双引号
    for style_val in re.findall(r'style="([^"]*)"', html_out):
        assert "'" not in style_val and "&quot;" not in style_val

    # 4. Preflight 通过 & 微信推稿成功（回读通过）
    pf_ok = client.post(f"/api/articles/{art['id']}/preflight").json()
    assert pf_ok["ready"] is True
    assert 0 < pf_ok["htmlBytes"] < MAX_PUBLISH_HTML_BYTES

    push = client.post(
        f"/api/articles/{art['id']}/drafts",
        json={"revision": art["revision"], "operationId": "op_split_m1_001"},
    ).json()
    assert push["status"] == "verified"
    assert push["readbackStatus"] == "passed"
    assert fake_wx.uploaded_cover_calls == 1
    # 正文唯一图：robot-heading.png(1) + elder-45.png(1) + zh图(1) + en图(1) + signature(1) = 5 次上传（多处复用均已去重）
    assert fake_wx.uploaded_body_calls == 5

    # 5. 导出 ZIP 包含 -zh / -en 单语后缀以及隔离的 article-zh/en.md 与 prompts-zh/en.md
    zip_resp = client.get(f"/api/articles/{art['id']}/export?format=zip")
    assert zip_resp.status_code == 200
    with zipfile.ZipFile(io.BytesIO(zip_resp.content)) as zf:
        names = zf.namelist()
        assert any(n.endswith("-zh.png") for n in names)
        assert any(n.endswith("-en.png") for n in names)
        assert any(n.endswith("/cover.png") for n in names)
        assert any(n.endswith("/article-zh.md") for n in names)
        assert any(n.endswith("/article-en.md") for n in names)
        prompts_zh_entry = next(n for n in names if n.endswith("/prompts-zh.md"))
        prompts_en_entry = next(n for n in names if n.endswith("/prompts-en.md"))
        assert "ZH prompt" in zf.read(prompts_zh_entry).decode("utf-8")
        assert "EN prompt" not in zf.read(prompts_zh_entry).decode("utf-8")
        assert "EN prompt" in zf.read(prompts_en_entry).decode("utf-8")
        assert "ZH prompt" not in zf.read(prompts_en_entry).decode("utf-8")


def test_original_image_table_and_list_strict_blocking_in_zh_then_en(tmp_path: Path) -> None:
    fake_wx = FakeWeChatAPI()
    client, _app = _make_client(tmp_path, wechat_api=fake_wx)
    md = (
        "# 系统配置截图指南 · System Config Guide\n\n"
        "先看下面的界面截图。\n\n"
        "Look at the screenshot below.\n\n"
        "![配置界面 // Config Screen](screen.png)\n\n"
        "- 第一步检查端口\n"
        "- 第二步检查日志\n\n"
        "| 字段 | 说明 |\n"
        "| --- | --- |\n"
        "| MSH-9 | 消息类型 |\n"
    )
    art = client.post("/api/articles", json={"text": md, "sourceType": "md", "readingLayout": "paired"}).json()
    cov_asset = client.post(
        f"/api/cards/{art['coverCardId']}/assets",
        files={"file": ("cover.png", _make_png((50, 50, 150), (300, 150)), "image/png")},
    ).json()
    art = client.patch(
        f"/api/cards/{art['coverCardId']}",
        json={"revision": art["revision"], "adoptAssetId": cov_asset["id"]},
    ).json()
    art = client.patch(
        f"/api/articles/{art['id']}",
        json={"revision": art["revision"], "author": "瑞见 HIT", "digest": "配置指南"},
    ).json()

    orig_node = next(n for n in art["document"]["content"] if n.get("type") == "originalImage")
    orig_id = orig_node["attrs"]["id"]

    # 补传原图（中文原图）
    art = client.post(
        f"/api/articles/{art['id']}/original-images/{orig_id}/upload",
        data={"revision": str(art["revision"]), "imageLanguage": "zh"},
        files={"file": ("screen-zh.png", _make_png((90, 90, 90)), "image/png")},
    ).json()["article"]

    # paired 模式下：即使没配英文原图/英文表格/英文列表，也不阻断送稿
    pf_paired = client.post(f"/api/articles/{art['id']}/preflight").json()
    assert pf_paired["ready"] is True

    # 切到 zh_then_en：立即阻断（original_image_en + list_en + table_en）
    art = client.patch(
        f"/api/articles/{art['id']}",
        json={"revision": art["revision"], "readingLayout": "zh_then_en"},
    ).json()
    pf_split = client.post(f"/api/articles/{art['id']}/preflight").json()
    assert pf_split["ready"] is False
    issue_kinds = {i["kind"] for i in pf_split["issues"]}
    assert {"original_image_en", "list_en", "table_en"}.issubset(issue_kinds)

    # 策略 1：原图改用「英文文字步骤」
    art = client.patch(
        f"/api/articles/{art['id']}/original-images/{orig_id}",
        json={
            "revision": art["revision"],
            "enPolicy": "en_steps",
            "enSteps": "1. Open Interface Settings.\n2. Verify port 6661 is listening.",
            "captionEn": "Configuration Steps",
        },
    ).json()
    prev_steps = client.get(f"/api/articles/{art['id']}/preview").json()["html"]
    assert "Open Interface Settings." in prev_steps
    assert "Configuration Steps" in prev_steps

    # 策略 2：原图改用「确认无字中立图复用」，同时补齐表格和列表英文译文
    art = client.patch(
        f"/api/articles/{art['id']}/original-images/{orig_id}",
        json={"revision": art["revision"], "enPolicy": "neutral_reuse", "confirmNeutral": True},
    ).json()

    doc = art["document"]
    for node in doc["content"]:
        if node.get("type") == "bulletList":
            node.setdefault("attrs", {})["enItems"] = ["Step 1: Check the port", "Step 2: Check the logs"]
        elif node.get("type") == "protectedTable":
            node["attrs"]["headersEn"] = ["Field", "Description"]
            node["attrs"]["rowsEn"] = [["MSH-9", "Message Type"]]

    art = client.patch(
        f"/api/articles/{art['id']}",
        json={"revision": art["revision"], "document": doc},
    ).json()

    pf_resolved = client.post(f"/api/articles/{art['id']}/preflight").json()
    assert pf_resolved["ready"] is True

    # 推稿验证：中立复用原图在正文出现 2 次，但微信只上传 1 次！
    push = client.post(
        f"/api/articles/{art['id']}/drafts",
        json={"revision": art["revision"], "operationId": "op_neutral_reuse_001"},
    ).json()
    assert push["status"] == "verified"
    # 正文唯一图：screen-zh.png(1, 复用于中英两区) + signature(1) = 2 次上传
    assert fake_wx.uploaded_body_calls == 2


def test_image_generation_concurrency_lock_by_card_and_language(tmp_path: Path) -> None:
    client, app = _make_client(tmp_path)
    art = client.post("/api/articles", json={"text": _sample_bilingual_markdown(), "sourceType": "md"}).json()
    pairs = [n for n in art["document"]["content"] if n.get("type") == "bilingualPair"]
    grp_resp = client.post(
        f"/api/articles/{art['id']}/groups",
        json={"revision": art["revision"], "pairIds": [pairs[-1]["attrs"]["pairId"]], "cardType": "info", "note": ""},
    ).json()
    art = grp_resp["article"]
    body_card_id = grp_resp["cardIds"][0]

    # 切到 zh_then_en 并写入 zh / en 提示词
    art = client.patch(
        f"/api/articles/{art['id']}",
        json={"revision": art["revision"], "readingLayout": "zh_then_en"},
    ).json()
    art = client.patch(
        f"/api/cards/{body_card_id}",
        json={"revision": art["revision"], "imageLanguage": "zh", "prompt": "中文提示词"},
    ).json()
    art = client.patch(
        f"/api/cards/{body_card_id}",
        json={"revision": art["revision"], "imageLanguage": "en", "prompt": "English prompt"},
    ).json()

    # 不调用真实付费模型：直接注入假客户端与同步阻塞桩，校验按 (card_id, image_language) 隔离查重
    class DummyImageClient:
        is_image_configured = True

        class _Cfg:
            image_model = "dummy-img"

        image_config = _Cfg()

    runner = app.state.image_gen_runner
    runner._custom_client_factory = lambda: DummyImageClient()
    submitted: list[str] = []
    runner._executor.submit = lambda fn, gid: submitted.append(gid)  # type: ignore[method-assign]

    g_zh_1 = runner.start_card_generation(body_card_id, image_language="zh")
    g_zh_2 = runner.start_card_generation(body_card_id, image_language="zh")
    g_en_1 = runner.start_card_generation(body_card_id, image_language="en")

    assert g_zh_1["id"] == g_zh_2["id"]  # 同卡同语言去重
    assert g_zh_1["id"] != g_en_1["id"]  # 同卡不同语言互不阻塞
    assert g_zh_1["imageLanguage"] == "zh"
    assert g_en_1["imageLanguage"] == "en"
    assert len(submitted) == 2


def test_missing_english_translation_blocks_preflight_and_no_zh_heading_fallback(tmp_path: Path) -> None:
    client, _app = _make_client(tmp_path)
    md = (
        "# 只有中文标题没有英文标题\n\n"
        "## 纯中文二级标题\n\n"
        "这是一段没有英文译文的正文。\n\n"
        "> [!MASTER]\n"
        "> 这是一条没有英文译文的老师傅手记。\n"
    )
    art = client.post("/api/articles", json={"text": md, "sourceType": "md"}).json()
    cov_asset = client.post(
        f"/api/cards/{art['coverCardId']}/assets",
        files={"file": ("cover.png", _make_png((50, 50, 150), (300, 150)), "image/png")},
    ).json()
    art = client.patch(
        f"/api/cards/{art['coverCardId']}",
        json={"revision": art["revision"], "adoptAssetId": cov_asset["id"]},
    ).json()
    art = client.patch(
        f"/api/articles/{art['id']}",
        json={"revision": art["revision"], "author": "瑞见 HIT", "digest": "缺译测试", "readingLayout": "zh_then_en"},
    ).json()

    # 再补一个缺少英文的 blockquote 节点
    doc = art["document"]
    doc["content"].append(
        {
            "type": "bilingualPair",
            "attrs": {"pairId": "pair_bq_missing_en", "tag": "blockquote", "originPairId": None, "enReady": False},
            "content": [
                {"type": "zhParagraph", "content": [{"type": "text", "text": "没有英文译文的引用段。"}]},
                {"type": "enParagraph", "content": []},
            ],
        }
    )
    art = client.patch(
        f"/api/articles/{art['id']}",
        json={"revision": art["revision"], "document": doc},
    ).json()

    pf = client.post(f"/api/articles/{art['id']}/preflight").json()
    assert pf["ready"] is False
    missing_en_issues = [i for i in pf["issues"] if i.get("kind") == "english_translation_missing"]
    missing_types = {i.get("nodeType") for i in missing_en_issues}
    assert {"title", "heading", "p", "elder", "blockquote"}.issubset(missing_types)

    prev_html = client.get(f"/api/articles/{art['id']}/preview").json()["html"]
    assert "ENGLISH VERSION" in prev_html
    en_part = prev_html.split("ENGLISH VERSION", 1)[1]
    assert "[English translation pending]" in en_part
    assert "纯中文二级标题" not in en_part


def test_split_zip_export_separates_zh_en_markdown_prompts_and_after_captions(tmp_path: Path) -> None:
    client, app = _make_client(tmp_path)
    art = client.post("/api/articles", json={"text": _sample_bilingual_markdown(), "sourceType": "md"}).json()
    pairs = [n for n in art["document"]["content"] if n.get("type") == "bilingualPair"]
    grp_resp = client.post(
        f"/api/articles/{art['id']}/groups",
        json={"revision": art["revision"], "pairIds": [pairs[-1]["attrs"]["pairId"]], "cardType": "info", "note": ""},
    ).json()
    art = grp_resp["article"]
    group_id = grp_resp["groupId"]
    body_card_id = grp_resp["cardIds"][0]

    # 给配图组补上 after_zh 与 after_en（存储在 figure_groups 表）
    conn = app.state.db.connect()
    try:
        conn.execute(
            "UPDATE figure_groups SET after_zh = ?, after_en = ? WHERE id = ?",
            ("中文图后收尾说明。", "English after-figure wrap-up.", group_id),
        )
        conn.commit()
    finally:
        conn.close()

    art = client.patch(
        f"/api/articles/{art['id']}",
        json={"revision": art["revision"], "readingLayout": "zh_then_en"},
    ).json()

    # 分别配置 bilingual、zh、en 图片与提示词
    zh_asset = client.post(
        f"/api/cards/{body_card_id}/assets",
        data={"imageLanguage": "zh"},
        files={"file": ("zh.png", _make_png((200, 40, 40)), "image/png")},
    ).json()
    art = client.patch(
        f"/api/cards/{body_card_id}",
        json={"revision": art["revision"], "imageLanguage": "zh", "prompt": "ONLY_ZH_PROMPT", "adoptAssetId": zh_asset["id"]},
    ).json()
    en_asset = client.post(
        f"/api/cards/{body_card_id}/assets",
        data={"imageLanguage": "en"},
        files={"file": ("en.png", _make_png((40, 160, 80)), "image/png")},
    ).json()
    art = client.patch(
        f"/api/cards/{body_card_id}",
        json={"revision": art["revision"], "imageLanguage": "en", "prompt": "ONLY_EN_PROMPT", "adoptAssetId": en_asset["id"]},
    ).json()

    # zh_then_en ZIP 严格隔离中/英正文与提示词
    z_split = client.get(f"/api/articles/{art['id']}/export?format=zip")
    assert z_split.status_code == 200
    with zipfile.ZipFile(io.BytesIO(z_split.content)) as zf:
        names = zf.namelist()
        art_zh = zf.read(next(n for n in names if n.endswith("/article-zh.md"))).decode("utf-8")
        art_en = zf.read(next(n for n in names if n.endswith("/article-en.md"))).decode("utf-8")
        pr_zh = zf.read(next(n for n in names if n.endswith("/prompts-zh.md"))).decode("utf-8")
        pr_en = zf.read(next(n for n in names if n.endswith("/prompts-en.md"))).decode("utf-8")
        assert not any(n.endswith("/article.md") for n in names)
        assert not any(n.endswith("/prompts.md") for n in names)

        assert "-zh.png" in art_zh and "-en.png" not in art_zh
        assert "中文图后收尾说明。" in art_zh and "English after-figure wrap-up." not in art_zh
        assert "-en.png" in art_en and "-zh.png" not in art_en
        assert "English after-figure wrap-up." in art_en and "中文图后收尾说明。" not in art_en
        assert "ONLY_ZH_PROMPT" in pr_zh and "ONLY_EN_PROMPT" not in pr_zh
        assert "ONLY_EN_PROMPT" in pr_en and "ONLY_ZH_PROMPT" not in pr_en

    # 切回 paired，ZIP 恢复为 article.md 与 prompts.md
    art = client.patch(
        f"/api/articles/{art['id']}",
        json={"revision": art["revision"], "readingLayout": "paired"},
    ).json()
    z_paired = client.get(f"/api/articles/{art['id']}/export?format=zip")
    assert z_paired.status_code == 200
    with zipfile.ZipFile(io.BytesIO(z_paired.content)) as zf:
        names = zf.namelist()
        assert any(n.endswith("/article.md") for n in names)
        assert any(n.endswith("/prompts.md") for n in names)
        assert not any(n.endswith("/article-zh.md") for n in names)
        assert not any(n.endswith("/article-en.md") for n in names)


def test_original_image_missing_caption_en_blocks_and_no_zh_fallback(tmp_path: Path) -> None:
    client, _app = _make_client(tmp_path)
    md = (
        "# 原图图注检查 · Original Image Caption Check\n\n"
        "查看下面这张图。\n\n"
        "Check the image below.\n\n"
        "![中文界面截图](screen.png)\n"
    )
    art = client.post("/api/articles", json={"text": md, "sourceType": "md"}).json()
    cov_asset = client.post(
        f"/api/cards/{art['coverCardId']}/assets",
        files={"file": ("cover.png", _make_png((50, 50, 150), (300, 150)), "image/png")},
    ).json()
    art = client.patch(
        f"/api/cards/{art['coverCardId']}",
        json={"revision": art["revision"], "adoptAssetId": cov_asset["id"]},
    ).json()
    art = client.patch(
        f"/api/articles/{art['id']}",
        json={"revision": art["revision"], "author": "瑞见 HIT", "digest": "图注检查", "readingLayout": "zh_then_en"},
    ).json()

    orig_node = next(n for n in art["document"]["content"] if n.get("type") == "originalImage")
    orig_id = orig_node["attrs"]["id"]
    art = client.post(
        f"/api/articles/{art['id']}/original-images/{orig_id}/upload",
        data={"revision": str(art["revision"]), "imageLanguage": "zh"},
        files={"file": ("screen-zh.png", _make_png((90, 90, 90)), "image/png")},
    ).json()["article"]
    # 即使确认中立复用，只要 captionZh 非空且 captionEn 为空，也必须阻断且英文区不回退中文图注
    art = client.patch(
        f"/api/articles/{art['id']}/original-images/{orig_id}",
        json={"revision": art["revision"], "enPolicy": "neutral_reuse", "confirmNeutral": True},
    ).json()

    pf_blocked = client.post(f"/api/articles/{art['id']}/preflight").json()
    assert pf_blocked["ready"] is False
    assert any(i.get("kind") == "original_image_caption_en" for i in pf_blocked["issues"])

    prev_html = client.get(f"/api/articles/{art['id']}/preview").json()["html"]
    en_part = prev_html.split("ENGLISH VERSION", 1)[1]
    assert "中文界面截图" not in en_part

    # 补全英文图注后预检放行，且英文区正确渲染英文图注
    art = client.patch(
        f"/api/articles/{art['id']}/original-images/{orig_id}",
        json={"revision": art["revision"], "enPolicy": "neutral_reuse", "confirmNeutral": True, "captionEn": "English UI Screenshot"},
    ).json()
    pf_ok = client.post(f"/api/articles/{art['id']}/preflight").json()
    assert pf_ok["ready"] is True
    prev_ok = client.get(f"/api/articles/{art['id']}/preview").json()["html"]
    assert "English UI Screenshot" in prev_ok.split("ENGLISH VERSION", 1)[1]


def test_variant_adopt_rejects_stale_plan_and_shared_plan_version(tmp_path: Path) -> None:
    client, app = _make_client(tmp_path)
    art = client.post("/api/articles", json={"text": _sample_bilingual_markdown(), "sourceType": "md"}).json()
    pairs = [n for n in art["document"]["content"] if n.get("type") == "bilingualPair"]
    grp_resp = client.post(
        f"/api/articles/{art['id']}/groups",
        json={"revision": art["revision"], "pairIds": [pairs[-1]["attrs"]["pairId"]], "cardType": "info", "note": ""},
    ).json()
    art = grp_resp["article"]
    body_card_id = grp_resp["cardIds"][0]

    art = client.patch(
        f"/api/articles/{art['id']}",
        json={"revision": art["revision"], "readingLayout": "zh_then_en"},
    ).json()

    # 初次上传 v1 并采用（同请求写入初始 prompt + adoptAssetId）应正常通过
    v1_asset = client.post(
        f"/api/cards/{body_card_id}/assets",
        data={"imageLanguage": "zh"},
        files={"file": ("zh-v1.png", _make_png((200, 40, 40)), "image/png")},
    ).json()
    art = client.patch(
        f"/api/cards/{body_card_id}",
        json={"revision": art["revision"], "imageLanguage": "zh", "prompt": "ZH v1 prompt", "adoptAssetId": v1_asset["id"]},
    ).json()

    # 修改提示词导致 plan_version 递增并进入 stale
    art = client.patch(
        f"/api/cards/{body_card_id}",
        json={"revision": art["revision"], "imageLanguage": "zh", "prompt": "ZH v2 prompt"},
    ).json()
    card_after_edit = next(c for c in art["cards"] if c["id"] == body_card_id)
    assert card_after_edit["variants"]["zh"]["state"] == "stale"

    # 未传 confirmStaleImage 时尝试采用旧版 v1 资产 -> 409 STALE_ASSET_VERSION
    stale_reject = client.patch(
        f"/api/cards/{body_card_id}",
        json={"revision": art["revision"], "imageLanguage": "zh", "adoptAssetId": v1_asset["id"]},
    )
    assert stale_reject.status_code == 409
    assert stale_reject.json()["detail"]["code"] == "STALE_ASSET_VERSION"

    # 显式 confirmStaleImage=True 后允许采用
    confirm_ok = client.patch(
        f"/api/cards/{body_card_id}",
        json={
            "revision": art["revision"],
            "imageLanguage": "zh",
            "adoptAssetId": v1_asset["id"],
            "confirmStaleImage": True,
        },
    )
    assert confirm_ok.status_code == 200
    art = confirm_ok.json()

    # 上传当前版本 v2 新资产可直接采用，无需 confirmStaleImage
    v2_asset = client.post(
        f"/api/cards/{body_card_id}/assets",
        data={"imageLanguage": "zh"},
        files={"file": ("zh-v2.png", _make_png((180, 60, 60)), "image/png")},
    ).json()
    adopt_v2 = client.patch(
        f"/api/cards/{body_card_id}",
        json={"revision": art["revision"], "imageLanguage": "zh", "adoptAssetId": v2_asset["id"]},
    )
    assert adopt_v2.status_code == 200
    art = adopt_v2.json()

    # 模拟 shared_plan_version 升级后，旧 shared_plan_version 资产未经确认拒绝采用
    conn = app.state.db.connect()
    try:
        conn.execute("UPDATE cards SET shared_plan_version = shared_plan_version + 1 WHERE id = ?", (body_card_id,))
        conn.commit()
    finally:
        conn.close()

    shared_stale_reject = client.patch(
        f"/api/cards/{body_card_id}",
        json={"revision": art["revision"], "imageLanguage": "zh", "adoptAssetId": v2_asset["id"]},
    )
    assert shared_stale_reject.status_code == 409
    assert shared_stale_reject.json()["detail"]["code"] == "STALE_ASSET_VERSION"


def test_split_mode_rejects_explicit_bilingual_on_body_card_only(tmp_path: Path) -> None:
    client, app = _make_client(tmp_path)
    art = client.post(
        "/api/articles",
        json={"text": _sample_bilingual_markdown(), "sourceType": "md", "readingLayout": "paired"},
    ).json()
    pairs = [n for n in art["document"]["content"] if n.get("type") == "bilingualPair"]
    grp_resp = client.post(
        f"/api/articles/{art['id']}/groups",
        json={"revision": art["revision"], "pairIds": [pairs[-1]["attrs"]["pairId"]], "cardType": "info", "note": ""},
    ).json()
    art = grp_resp["article"]
    body_card_id = grp_resp["cardIds"][0]
    cover_card_id = art["coverCardId"]

    # 先在 paired 下记录原 cards.prompt，确保切到 zh_then_en 后不被显式 bilingual 污染
    art = client.patch(
        f"/api/cards/{body_card_id}",
        json={"revision": art["revision"], "prompt": "ORIGINAL_BILINGUAL_PROMPT"},
    ).json()
    art = client.patch(
        f"/api/articles/{art['id']}",
        json={"revision": art["revision"], "readingLayout": "zh_then_en"},
    ).json()

    # 1. 正文卡显式传 bilingual 上传 -> 400 BILINGUAL_NOT_ALLOWED_IN_SPLIT
    up_bad = client.post(
        f"/api/cards/{body_card_id}/assets",
        data={"imageLanguage": "bilingual"},
        files={"file": ("bi.png", _make_png(), "image/png")},
    )
    assert up_bad.status_code == 400
    assert up_bad.json()["detail"]["code"] == "BILINGUAL_NOT_ALLOWED_IN_SPLIT"

    # 2. 正文卡显式传 bilingual PATCH -> 400 BILINGUAL_NOT_ALLOWED_IN_SPLIT，且不污染 cards.prompt
    patch_bad = client.patch(
        f"/api/cards/{body_card_id}",
        json={"revision": art["revision"], "imageLanguage": "bilingual", "prompt": "POLLUTED_PROMPT"},
    )
    assert patch_bad.status_code == 400
    assert patch_bad.json()["detail"]["code"] == "BILINGUAL_NOT_ALLOWED_IN_SPLIT"

    refreshed = client.get(f"/api/articles/{art['id']}").json()
    body_card = next(c for c in refreshed["cards"] if c["id"] == body_card_id)
    assert body_card["prompt"] == "ORIGINAL_BILINGUAL_PROMPT"

    # 3. 正文卡显式传 bilingual 生图 -> 400 BILINGUAL_NOT_ALLOWED_IN_SPLIT
    gen_bad = client.post(
        f"/api/cards/{body_card_id}/generate-image",
        json={"imageLanguage": "bilingual"},
    )
    assert gen_bad.status_code == 400
    assert gen_bad.json()["detail"]["code"] == "BILINGUAL_NOT_ALLOWED_IN_SPLIT"

    # 4. 封面卡在 zh_then_en 下仍允许 bilingual
    cov_up = client.post(
        f"/api/cards/{cover_card_id}/assets",
        data={"imageLanguage": "bilingual"},
        files={"file": ("cover.png", _make_png((50, 50, 150), (300, 150)), "image/png")},
    )
    assert cov_up.status_code == 201
    assert cov_up.json()["imageLanguage"] == "bilingual"


def test_empty_or_whitespace_table_en_cells_block_preflight(tmp_path: Path) -> None:
    client, _app = _make_client(tmp_path)
    md = (
        "# 表格英译检查 · Table EN Check\n\n"
        "查看字段映射表。\n\n"
        "Check the field mapping table.\n\n"
        "| 字段 | 说明 |\n"
        "| --- | --- |\n"
        "| MSH-9 | 消息类型 |\n"
    )
    art = client.post("/api/articles", json={"text": md, "sourceType": "md"}).json()
    cov_asset = client.post(
        f"/api/cards/{art['coverCardId']}/assets",
        files={"file": ("cover.png", _make_png((50, 50, 150), (300, 150)), "image/png")},
    ).json()
    art = client.patch(
        f"/api/cards/{art['coverCardId']}",
        json={"revision": art["revision"], "adoptAssetId": cov_asset["id"]},
    ).json()
    art = client.patch(
        f"/api/articles/{art['id']}",
        json={"revision": art["revision"], "author": "瑞见 HIT", "digest": "表格检查", "readingLayout": "zh_then_en"},
    ).json()

    # 填入全空/空白字符串的 headersEn 与 rowsEn，仍必须阻断 table_en
    doc = art["document"]
    for node in doc["content"]:
        if node.get("type") == "protectedTable":
            node["attrs"]["headersEn"] = ["", "   "]
            node["attrs"]["rowsEn"] = [["   ", ""]]
    art = client.patch(
        f"/api/articles/{art['id']}",
        json={"revision": art["revision"], "document": doc},
    ).json()

    pf_empty = client.post(f"/api/articles/{art['id']}/preflight").json()
    assert pf_empty["ready"] is False
    assert any(i.get("kind") == "table_en" for i in pf_empty["issues"])

    # 部分为空（表头有效但单元格为空白）也必须阻断
    doc = art["document"]
    for node in doc["content"]:
        if node.get("type") == "protectedTable":
            node["attrs"]["headersEn"] = ["Field", "Description"]
            node["attrs"]["rowsEn"] = [["MSH-9", "   "]]
    art = client.patch(
        f"/api/articles/{art['id']}",
        json={"revision": art["revision"], "document": doc},
    ).json()

    pf_partial = client.post(f"/api/articles/{art['id']}/preflight").json()
    assert pf_partial["ready"] is False
    assert any(i.get("kind") == "table_en" for i in pf_partial["issues"])

    # 全部非空中文格都有非空英译后通过
    doc = art["document"]
    for node in doc["content"]:
        if node.get("type") == "protectedTable":
            node["attrs"]["headersEn"] = ["Field", "Description"]
            node["attrs"]["rowsEn"] = [["MSH-9", "Message Type"]]
    art = client.patch(
        f"/api/articles/{art['id']}",
        json={"revision": art["revision"], "document": doc},
    ).json()

    pf_ok = client.post(f"/api/articles/{art['id']}/preflight").json()
    assert pf_ok["ready"] is True


def test_shared_plan_version_upgrade_blocks_preflight_and_recovers_on_reupload(tmp_path: Path) -> None:
    client, app = _make_client(tmp_path)
    art = client.post("/api/articles", json={"text": _sample_bilingual_markdown(), "sourceType": "md"}).json()
    art = client.patch(
        f"/api/articles/{art['id']}",
        json={"revision": art["revision"], "author": "瑞见 HIT", "digest": "共享版本一致性测试", "readingLayout": "zh_then_en"},
    ).json()

    cov_asset = client.post(
        f"/api/cards/{art['coverCardId']}/assets",
        files={"file": ("cover.png", _make_png((50, 50, 150), (300, 150)), "image/png")},
    ).json()
    art = client.patch(
        f"/api/cards/{art['coverCardId']}",
        json={"revision": art["revision"], "adoptAssetId": cov_asset["id"]},
    ).json()

    pairs = [n for n in art["document"]["content"] if n.get("type") == "bilingualPair"]
    grp_resp = client.post(
        f"/api/articles/{art['id']}/groups",
        json={"revision": art["revision"], "pairIds": [pairs[-1]["attrs"]["pairId"]], "cardType": "info", "note": ""},
    ).json()
    art = grp_resp["article"]
    body_card_id = grp_resp["cardIds"][0]

    # 1. 在 shared_plan_version=1 下分别上传并采用 zh / en 图 -> Preflight 通过
    old_zh = client.post(
        f"/api/cards/{body_card_id}/assets",
        data={"imageLanguage": "zh"},
        files={"file": ("zh-v1.png", _make_png((200, 40, 40)), "image/png")},
    ).json()
    art = client.patch(
        f"/api/cards/{body_card_id}",
        json={"revision": art["revision"], "imageLanguage": "zh", "prompt": "ZH v1", "adoptAssetId": old_zh["id"]},
    ).json()

    old_en = client.post(
        f"/api/cards/{body_card_id}/assets",
        data={"imageLanguage": "en"},
        files={"file": ("en-v1.png", _make_png((40, 160, 80)), "image/png")},
    ).json()
    art = client.patch(
        f"/api/cards/{body_card_id}",
        json={"revision": art["revision"], "imageLanguage": "en", "prompt": "EN v1", "adoptAssetId": old_en["id"]},
    ).json()

    assert client.post(f"/api/articles/{art['id']}/preflight").json()["ready"] is True

    # 2. 升级 cards.shared_plan_version += 1 -> Preflight 必须立即阻断（zh & en 均判为 stale）
    conn = app.state.db.connect()
    try:
        conn.execute("UPDATE cards SET shared_plan_version = shared_plan_version + 1 WHERE id = ?", (body_card_id,))
        conn.commit()
    finally:
        conn.close()

    pf_stale = client.post(f"/api/articles/{art['id']}/preflight").json()
    assert pf_stale["ready"] is False
    stale_card_issues = [i for i in pf_stale["issues"] if i.get("kind") == "card" and i.get("cardId") == body_card_id]
    assert {i.get("imageLanguage") for i in stale_card_issues} == {"zh", "en"}
    assert all(i.get("state") == "stale" for i in stale_card_issues)

    # 3. 尝试重采用旧资产（未传 confirmStaleImage）仍返回 409 STALE_ASSET_VERSION
    stale_zh_adopt = client.patch(
        f"/api/cards/{body_card_id}",
        json={"revision": art["revision"], "imageLanguage": "zh", "adoptAssetId": old_zh["id"]},
    )
    assert stale_zh_adopt.status_code == 409
    assert stale_zh_adopt.json()["detail"]["code"] == "STALE_ASSET_VERSION"

    stale_en_adopt = client.patch(
        f"/api/cards/{body_card_id}",
        json={"revision": art["revision"], "imageLanguage": "en", "adoptAssetId": old_en["id"]},
    )
    assert stale_en_adopt.status_code == 409
    assert stale_en_adopt.json()["detail"]["code"] == "STALE_ASSET_VERSION"

    # 4. 重新上传 zh / en 新图：应记录当前 cards.shared_plan_version=2，且可直接采用 200（无需 confirmStaleImage）
    new_zh = client.post(
        f"/api/cards/{body_card_id}/assets",
        data={"imageLanguage": "zh"},
        files={"file": ("zh-v2.png", _make_png((210, 60, 60)), "image/png")},
    ).json()
    assert new_zh["sharedPlanVersion"] == 2
    adopt_zh = client.patch(
        f"/api/cards/{body_card_id}",
        json={"revision": art["revision"], "imageLanguage": "zh", "adoptAssetId": new_zh["id"]},
    )
    assert adopt_zh.status_code == 200
    art = adopt_zh.json()

    new_en = client.post(
        f"/api/cards/{body_card_id}/assets",
        data={"imageLanguage": "en"},
        files={"file": ("en-v2.png", _make_png((60, 180, 90)), "image/png")},
    ).json()
    assert new_en["sharedPlanVersion"] == 2
    adopt_en = client.patch(
        f"/api/cards/{body_card_id}",
        json={"revision": art["revision"], "imageLanguage": "en", "adoptAssetId": new_en["id"]},
    )
    assert adopt_en.status_code == 200
    art = adopt_en.json()

    # 验证 card_variants.shared_plan_version 已同步为 2，且 Preflight 恢复 ready=True
    refreshed_card = next(c for c in art["cards"] if c["id"] == body_card_id)
    assert refreshed_card["variants"]["zh"]["sharedPlanVersion"] == 2
    assert refreshed_card["variants"]["en"]["sharedPlanVersion"] == 2
    assert refreshed_card["variants"]["zh"]["state"] == "adopted"
    assert refreshed_card["variants"]["en"]["state"] == "adopted"

    pf_recovered = client.post(f"/api/articles/{art['id']}/preflight").json()
    assert pf_recovered["ready"] is True
