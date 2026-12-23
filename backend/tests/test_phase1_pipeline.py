"""Phase 1 确定性文章链路全面验收测试（对应 plan.md §5.2）。"""

from __future__ import annotations

import io
import zipfile
from pathlib import Path

import docx
import pytest
from fastapi.testclient import TestClient
from PIL import Image

from app.config import load_settings
from app.main import create_app
from app.importers.parser import parse_markdown_text
from app.serializer.document import serialize_article


@pytest.mark.parametrize("prefix", ["# ", ""])
def test_pasted_title_is_not_the_opening_paragraph(client: TestClient, prefix: str) -> None:
    title = "被鸭子打了，也有专属编码：ICD-10 的奇妙世界"
    opening = "医院里每一个诊断，最后都要变成一串编码。"
    source = f"{prefix}{title}\n\n{opening}\n\n它的规则很简单。"
    article = client.post("/api/articles", json={"text": source}).json()
    assert article["title"] == title
    preview = client.get(f"/api/articles/{article['id']}/preview").json()
    assert preview["plainText"].startswith(opening)
    assert title not in preview["html"]


def test_inferred_title_preserves_body_and_explicit_heading() -> None:
    for text in ("这是一句完整的开场。\n\n第二段。", "单段短稿", "作者的第一句\n接着说下去。\n\n第二段。",
                 "# 明确的标题\n\n作者的第一句\n\n第二段。"):
        parsed = parse_markdown_text(text)
        assert parsed.document["content"][0]["content"][0]["content"][0]["text"] == text.splitlines()[
            2 if text.startswith("# ") else 0
        ]


def test_old_duplicate_title_is_filtered_only_when_both_languages_match(tmp_path: Path) -> None:
    doc = parse_markdown_text("# 原稿\n\n编码的故事\n\nThe Story of Medical Codes\n\n正文内容。").document
    article = {"document": doc, "title": "编码的故事", "title_en": "The Story of Medical Codes"}
    for mode in ("preview", "publish", "bundle"):
        result = serialize_article(article=article, groups={}, cards={}, assets={}, assets_dir=tmp_path, mode=mode)
        assert result.clean_markdown.count("编码的故事") == result.clean_markdown.count(article["title_en"]) == 1
        assert result.plain_text == "正文内容。"
    assert len(doc["content"]) == 2
    article["title_en"] = "Another Title"
    result = serialize_article(article=article, groups={}, cards={}, assets={}, assets_dir=tmp_path)
    assert "The Story of Medical Codes" in result.clean_markdown


def _make_png_bytes(color: tuple[int, int, int] = (200, 16, 46), size: tuple[int, int] = (120, 80)) -> bytes:
    buf = io.BytesIO()
    img = Image.new("RGB", size, color)
    img.save(buf, format="PNG")
    return buf.getvalue()


def _make_docx_bytes(paragraphs: list[tuple[str, str | None]], table_rows: list[list[str]] | None = None, embed_png: bytes | None = None) -> bytes:
    d = docx.Document()
    for text, style in paragraphs:
        p = d.add_paragraph(text)
        if style:
            p.style = style
    if table_rows:
        tbl = d.add_table(rows=len(table_rows), cols=len(table_rows[0]))
        for r_idx, row in enumerate(table_rows):
            for c_idx, val in enumerate(row):
                tbl.cell(r_idx, c_idx).text = val
    if embed_png:
        d.add_picture(io.BytesIO(embed_png))
    buf = io.BytesIO()
    d.save(buf)
    return buf.getvalue()


@pytest.fixture()
def client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> TestClient:
    monkeypatch.setenv("WORKBENCH_TEAM_PASSCODE", "")
    monkeypatch.setenv("WORKBENCH_REQUIRE_AUTH", "0")
    monkeypatch.setenv("WORKBENCH_ADMIN_PASSCODE", "admin-secret-999")
    monkeypatch.setenv("AI_API_KEY", "sk-super-secret-token")
    monkeypatch.setenv("WECHAT_APP_SECRET", "wx-super-secret-value")
    settings = load_settings(data_dir_override=tmp_path / "data")
    app = create_app(settings_override=settings)
    return TestClient(app)


def test_bilingual_import_explicit_render_and_code_verbatim(client: TestClient) -> None:
    sample_md = """# SQL 与 HL7 联调核对 · SQL & HL7 Triage

医院检验回传异常时，优先核对 ==`MSH-9`== 与 ++患者主键 `PID-3`++。

Verify Patient 张伟 (P10086): check `MSH-9` — never skip empty slots.

核对完毕直接放行。

Done.

SELECT COUNT(*) AS total_orders FROM lis_lab_orders WHERE patient_id = 'P10086';

```hl7
MSH|^~\\&|LIS|HOSP|HIS|HOSP|20261201091500||ORU^R01|MSG001|P|2.4
PID|1||P10086||张伟||19880512|M
```

## 排查空值回写 // Checking NULL Write-Backs

![缺失的本地截图 // Missing local screenshot](./images/missing-shot.png)
"""
    res = client.post("/api/articles", json={"text": sample_md, "filename": "triage.md", "readingLayout": "paired"})
    assert res.status_code == 201, res.text
    art = res.json()
    assert art["title"] == "SQL 与 HL7 联调核对"
    assert art["titleEn"] == "SQL & HL7 Triage"
    assert art["revision"] == 1
    assert len(art["missingImages"]) == 1

    # 检查预览：短英文 "Done." 和含中文人名的英文均被显式标为 EN；独立 SQL 段落不被误标 EN
    prev = client.get(f"/api/articles/{art['id']}/preview").json()
    roles = [r["role"] for r in prev["roleMap"]]
    assert roles == ["zh", "en", "zh", "en", "none"], f"Unexpected role map: {prev['roleMap']}"
    html = prev["html"]
    assert html.count('lang="en"') == 3  # 两段明确配对的译文及固定双语落款
    assert html.count("#F7F6F2") == 2
    assert ">EN<" not in html
    assert "Verify Patient 张伟 (P10086)" in html
    assert "Done." in html
    assert "SELECT COUNT(*) AS total_orders" in html
    assert "MSH|^~\\&amp;|LIS|HOSP|HIS|HOSP|20261201091500||ORU^R01|MSG001|P|2.4" in html
    assert "<mark " in html
    assert "<u " in html
    assert "排查空值回写" in html and "Checking NULL Write-Backs" in html

    # 补传原稿缺失图片
    missing_node_id = art["missingImages"][0]["nodeId"]
    up = client.post(
        f"/api/articles/{art['id']}/original-images/{missing_node_id}/upload",
        data={"revision": str(art["revision"])},
        files={"file": ("shot.png", _make_png_bytes((30, 120, 90)), "image/png")},
    )
    assert up.status_code == 200, up.text
    assert up.json()["article"]["revision"] == 2
    prev2 = client.get(f"/api/articles/{art['id']}/preview").json()
    assert not any(u["kind"] == "original_image" for u in prev2["unresolved"])


def test_docx_import_with_table_and_embedded_image(client: TestClient) -> None:
    raw_docx = _make_docx_bytes(
        paragraphs=[
            ("医院端口排查记录", "Heading 1"),
            ("网络连通性 // Network Reachability", "Heading 2"),
            ("先跑 ping 再跑 tnc。", None),
            ("Run ping first, then tnc.", None),
        ],
        table_rows=[["命令", "作用"], ["ping", "ICMP 探测"], ["tnc", "TCP 端口探测"]],
        embed_png=_make_png_bytes((15, 110, 94)),
    )
    res = client.post(
        "/api/articles/import",
        files={"file": ("network.docx", raw_docx, "application/vnd.openxmlformats-officedocument.wordprocessingml.document")},
    )
    assert res.status_code == 201, res.text
    art = res.json()
    assert art["title"] == "医院端口排查记录"
    assert art["readingLayout"] == "zh_then_en"
    # 同时校验纯文本与 Markdown 省略 readingLayout 时默认新建 zh_then_en，非法值返回 422
    txt_art = client.post("/api/articles", json={"text": "# 纯文本新稿\n\n正文内容。", "sourceType": "text"}).json()
    md_art = client.post("/api/articles", json={"text": "# Markdown 新稿\n\n正文内容。", "sourceType": "md"}).json()
    assert txt_art["readingLayout"] == "zh_then_en"
    assert md_art["readingLayout"] == "zh_then_en"
    assert client.post("/api/articles", json={"text": "# 非法版式\n\n正文。", "readingLayout": "invalid"}).status_code == 422
    assert (
        client.post(
            "/api/articles/import",
            data={"readingLayout": "invalid"},
            files={"file": ("bad.md", b"# Test\n\nBody", "text/markdown")},
        ).status_code
        == 422
    )
    node_types = [n["type"] for n in art["document"]["content"]]
    assert "bilingualHeading" in node_types
    assert "bilingualPair" in node_types
    assert "protectedTable" in node_types
    assert "originalImage" in node_types
    img_node = next(n for n in art["document"]["content"] if n["type"] == "originalImage")
    assert img_node["attrs"]["assetId"] is not None
    assert img_node["attrs"]["missing"] is False


def test_revision_conflict_group_split_restore_and_export_zip(client: TestClient) -> None:
    md = """# HL7 拆图测试

第一段说明 PID 空字段也占位，记住 ==空位不能漏数==。

First paragraph explains PID empty fields still count.

第二段说明 OBX 结果值与 ++终稿状态 `F`++。

Second paragraph explains OBX value and Final `F` status.

```sql
SELECT 1;
```

第三段总结。

Third paragraph summary.
"""
    art = client.post("/api/articles", json={"text": md, "readingLayout": "paired"}).json()
    aid = art["id"]
    pairs = [n["attrs"]["pairId"] for n in art["document"]["content"] if n["type"] == "bilingualPair"]
    assert len(pairs) == 3

    # 1. 跨代码块转图必须被拦截
    bad_grp = client.post(
        f"/api/articles/{aid}/groups",
        json={"revision": art["revision"], "pairIds": [pairs[1], pairs[2]]},
    )
    assert bad_grp.status_code == 400
    assert bad_grp.json()["detail"]["code"] == "CROSS_CODE"

    # 2. 连续两段转成一个包含 2 张拆分卡片的图组（PID + OBX）
    grp_res = client.post(
        f"/api/articles/{aid}/groups",
        json={
            "revision": art["revision"],
            "pairIds": [pairs[0], pairs[1]],
            "afterZh": "保留原始日志便于核对。",
            "afterEn": "Keep the original log for reference.",
            "cards": [
                {"cardType": "info", "name": "空字段也占位", "captionZh": "空字段也占位", "captionEn": "Empty fields still count"},
                {"cardType": "info", "name": "读懂检验结果", "captionZh": "读懂检验结果", "captionEn": "Reading a test result"},
            ],
        },
    )
    assert grp_res.status_code == 201, grp_res.text
    grp_data = grp_res.json()
    group_id = grp_data["groupId"]
    card_ids = grp_data["cardIds"]
    art = grp_data["article"]
    assert len(card_ids) == 2

    # 3. 模拟第二台电脑用过时 revision 保存 -> 返回 409 Conflict
    conflict = client.patch(f"/api/articles/{aid}", json={"revision": 1, "title": "旧窗口覆写"})
    assert conflict.status_code == 409
    assert conflict.json()["detail"]["code"] == "REVISION_CONFLICT"

    # 4. 同名文件 same.png 乱序上传到两张不同卡片与封面（不同颜色校验独立存储）
    cover_id = art["coverCardId"]
    a_c2 = client.post(f"/api/cards/{card_ids[1]}/assets", files={"file": ("same.png", _make_png_bytes((10, 20, 200)), "image/png")}).json()
    a_c1 = client.post(f"/api/cards/{card_ids[0]}/assets", files={"file": ("same.png", _make_png_bytes((200, 10, 20)), "image/png")}).json()
    a_cov = client.post(f"/api/cards/{cover_id}/assets", files={"file": ("same.png", _make_png_bytes((20, 180, 90)), "image/png")}).json()
    assert len({a_c1["id"], a_c2["id"], a_cov["id"]}) == 3

    # 尝试把卡片 1 的图片绑定到卡片 2 -> 必须拒绝
    mismatch = client.patch(f"/api/cards/{card_ids[1]}", json={"revision": art["revision"], "adoptAssetId": a_c1["id"]})
    assert mismatch.status_code == 400

    # 正确采用全部卡片
    for cid, asset in ((card_ids[1], a_c2), (card_ids[0], a_c1), (cover_id, a_cov)):
        art = client.patch(f"/api/cards/{cid}", json={"revision": art["revision"], "adoptAssetId": asset["id"]}).json()

    # 预检通过
    pf = client.post(f"/api/articles/{aid}/preflight").json()
    assert pf["ready"] is True, pf

    # 导出 ZIP 符合 AGENTS.md 目录结构，且原段落组只替换一次并输出图后补充短句
    zip_resp = client.get(f"/api/articles/{aid}/export?format=zip")
    assert zip_resp.status_code == 200
    with zipfile.ZipFile(io.BytesIO(zip_resp.content)) as zf:
        names = zf.namelist()
        assert any(n.endswith("/article.md") for n in names)
        assert any(n.endswith("/prompts.md") for n in names)
        assert any("/images/cover.png" in n for n in names)
        fig_files = [n for n in names if "/images/fig-" in n]
        assert len(fig_files) == 2
        article_md = zf.read(next(n for n in names if n.endswith("/article.md"))).decode("utf-8")
        # 配图卡片导出与渲染不再附带图下中英说明
        assert "空字段也占位 // Empty fields still count" not in article_md
        assert "读懂检验结果 // Reading a test result" not in article_md
        assert "![](./images/fig-" in article_md
        assert "保留原始日志便于核对。" in article_md
        assert "第一段说明 PID 空字段也占位" not in article_md

    # 预览 HTML 同样不输出配图卡片的图下说明条
    preview_html = client.get(f"/api/articles/{aid}/preview").json()["html"]
    assert "空字段也占位" not in preview_html
    assert "Empty fields still count" not in preview_html
    assert "读懂检验结果" not in preview_html

    # 修改提示词后自动标为 stale，拦截预检
    art = client.patch(f"/api/cards/{card_ids[0]}", json={"revision": art["revision"], "prompt": "更新后的提示词内容"}).json()
    pf_stale = client.post(f"/api/articles/{aid}/preflight").json()
    assert pf_stale["ready"] is False
    assert any(i.get("state") == "stale" for i in pf_stale["issues"])

    # 整组恢复原文：原顺序、双语节点和行内标记无损还原
    restored = client.post(f"/api/groups/{group_id}/restore", json={"revision": art["revision"]}).json()
    clean_md = client.get(f"/api/articles/{aid}/export?format=clean_md").text
    assert "==空位不能漏数==" in clean_md
    assert "++终稿状态 `F`++" in clean_md
    assert "First paragraph explains PID empty fields still count." in clean_md
    assert "Second paragraph explains OBX value and Final `F` status." in clean_md
    assert "fig-" not in clean_md


def test_recovery_snapshots_cap_at_5_and_raw_input_immutable(client: TestClient) -> None:
    art = client.post("/api/articles", json={"text": "# 恢复点测试\n\n初始正文第一版。"}).json()
    aid = art["id"]

    # 上传并采用一张封面图，验证整稿恢复后图片资产依然可访问
    cov_id = art["coverCardId"]
    cov_asset = client.post(f"/api/cards/{cov_id}/assets", files={"file": ("c.png", _make_png_bytes(), "image/png")}).json()
    art = client.patch(f"/api/cards/{cov_id}", json={"revision": art["revision"], "adoptAssetId": cov_asset["id"]}).json()

    # 连续产生 6 个不同内容的恢复点 -> 仅保留最近 5 个
    for idx in range(1, 7):
        art = client.patch(
            f"/api/articles/{aid}",
            json={
                "revision": art["revision"],
                "title": f"恢复点测试 v{idx}",
                "snapshotReason": f"里程碑 {idx}",
                "forceSnapshot": True,
            },
        ).json()

    rec = client.get(f"/api/articles/{aid}/recovery").json()
    assert len(rec["snapshots"]) == 5
    assert rec["rawInput"]["targetType"] == "raw_input"

    # 并发过时 revision 恢复必须返回 409
    bad_restore = client.post(
        f"/api/articles/{aid}/restore",
        json={"revision": 1, "targetType": "raw_input"},
    )
    assert bad_restore.status_code == 409

    # 正确恢复至首次导入原稿 -> 递增 revision，自动留恢复前备份，且已上传图片仍可读
    restored_raw = client.post(
        f"/api/articles/{aid}/restore",
        json={"revision": art["revision"], "targetType": "raw_input"},
    ).json()
    assert restored_raw["revision"] == art["revision"] + 1
    assert client.get(f"/api/assets/{cov_asset['id']}").status_code == 200

    # 撤回恢复：恢复到刚才自动留下的「整稿恢复前备份」
    rec_after = client.get(f"/api/articles/{aid}/recovery").json()
    backup_snap = rec_after["snapshots"][0]
    assert backup_snap["label"] == "整稿恢复前备份"
    undone = client.post(
        f"/api/articles/{aid}/restore",
        json={"revision": restored_raw["revision"], "targetType": "snapshot", "snapshotId": backup_snap["id"]},
    ).json()
    assert undone["title"] == "恢复点测试 v6"
    assert undone["revision"] == restored_raw["revision"] + 1


def test_admin_auth_isolation_and_secret_redaction(client: TestClient) -> None:
    # 未携带管理员口令访问管理接口 -> 403
    unauth = client.get("/api/admin/status")
    assert unauth.status_code == 403

    # 管理员登录后仅返回脱敏状态，不含任何密钥
    login = client.post("/api/auth/admin/login", json={"passcode": "admin-secret-999"})
    assert login.status_code == 200
    status_res = client.get("/api/admin/status")
    assert status_res.status_code == 200
    body_text = status_res.text
    assert "sk-super-secret-token" not in body_text
    assert "wx-super-secret-value" not in body_text
    assert "admin-secret-999" not in body_text
    data = status_res.json()
    assert len(data["ipAssets"]) == 3
    assert all(item["ready"] for item in data["ipAssets"])


def test_unified_internal_passcode_unlocks_team_and_admin(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("WORKBENCH_TEAM_PASSCODE", "mindray")
    monkeypatch.setenv("WORKBENCH_ADMIN_PASSCODE", "")
    monkeypatch.setenv("WORKBENCH_REQUIRE_AUTH", "1")
    settings = load_settings(data_dir_override=tmp_path / "unified-data")
    assert settings.team_passcode == "mindray"
    assert settings.admin_passcode == "mindray"
    unified_client = TestClient(create_app(settings_override=settings))

    # 登录前：工作台和后台均被拦截
    assert unified_client.get("/api/articles").status_code == 401
    assert unified_client.get("/api/admin/status").status_code == 403
    assert unified_client.post("/api/auth/login", json={"passcode": "admin"}).status_code == 401

    # 统一口令登录一次后：工作台与后台管理同时解锁，无需二次输密码
    login = unified_client.post("/api/auth/login", json={"passcode": "mindray"})
    assert login.status_code == 200
    me = unified_client.get("/api/auth/me").json()
    assert me["requireTeamAuth"] is True
    assert me["teamAuthenticated"] is True
    assert me["adminConfigured"] is True
    assert me["adminAuthenticated"] is True
    assert unified_client.get("/api/articles").status_code == 200
    assert unified_client.get("/api/admin/status").status_code == 200


def test_hl7_sample_dropped_pairing_and_nested_inline_code(client: TestClient) -> None:
    sample = client.get("/api/samples/hl7").json()
    art = client.post("/api/articles", json={"text": sample["text"], "filename": sample["filename"]}).json()
    prev = client.get(f"/api/articles/{art['id']}/preview").json()
    # 第一段 "Dropped a raw pipe-filled log..." 不应被 DROP SQL 关键字误伤，应正确配对为 EN
    assert prev["roleMap"][0]["role"] == "zh"
    assert prev["roleMap"][1]["role"] == "en"
    # **pipes `|` split fields** 应正确拆成 <strong> + <code>，不残留反引号
    assert "`|`" not in prev["html"]
    assert "`^`" not in prev["html"]


def test_heading_badge_preserves_author_numbers(client: TestClient) -> None:
    text = "# 接口联调\n\n## 01 设备接入\n\n正文。\n\n## 现场核对\n\n正文。\n\n## 查看结果\n\n### 明细"
    aid = client.post("/api/articles", json={"text": text, "readingLayout": "paired"}).json()["id"]
    html = client.get(f"/api/articles/{aid}/preview").json()["html"]
    assert html.count("/api/assets/layout/robot-heading") == 3
    assert html.count("01 设备接入") == 1
    assert ">01</span>" not in html and ">02</span>" not in html
    assert "<h3" in html
    exported = client.get(f"/api/articles/{aid}/export?format=clean_md").content.decode("utf-8-sig")
    assert "01 设备接入" in exported and "robot-heading" not in exported


def test_layout_ip_notes_roundtrip_and_shared_images(client: TestClient) -> None:
    text = """# 师徒联调 · Field notes

> [!ROBOT]
>
> 哪一步？
>
> Which step?

---

> [!MASTER]
>
> 看回执。
>
> Check the receipt.

> 普通引文。
"""
    art = client.post("/api/articles", json={"text": text, "readingLayout": "paired"}).json()
    aid = art["id"]
    html = client.get(f"/api/articles/{aid}/preview").json()["html"]
    assert html.count("老师傅手记") == html.count("小机器人问") == 1
    assert html.count(">HIT 扫地僧</p>") == 1
    assert html.count("聊聊说明书里没写的那半截。") == 1
    assert html.count("/api/assets/layout/robot") == 2
    assert "普通引文。" in html and "[!MASTER]" not in html
    for name in ("signature", "robot", "elder", "robot-heading"):
        res = client.get(f"/api/assets/layout/{name}")
        assert res.status_code == 200 and res.headers["content-type"] == "image/png"
        if name == "robot-heading":
            with Image.open(io.BytesIO(res.content)) as badge:
                assert badge.size == (84, 72) and badge.format == "PNG"
    assert client.get("/api/assets/layout/other").status_code == 404
    exported = client.get(f"/api/articles/{aid}/export?format=clean_md").content.decode("utf-8-sig")
    assert "[!MASTER]" in exported and "[!ROBOT]" in exported
    assert "hero-tea-welcome" not in exported
    new_art = client.post("/api/articles", json={"text": exported}).json()
    tags = [n["attrs"]["tag"] for n in new_art["document"]["content"] if n["type"] == "bilingualPair"]
    assert tags == ["robot", "elder", "blockquote"]
