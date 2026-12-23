"""工作台体验优化：列表状态摘要、预检丰富信息与一致性回归测试。"""

from __future__ import annotations

import io
from dataclasses import replace
from pathlib import Path

from fastapi.testclient import TestClient
from PIL import Image

from app.config import load_settings
from app.db import Database, utc_now
from app.main import create_app


def _make_png() -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (64, 64), (15, 110, 94)).save(buf, format="PNG")
    return buf.getvalue()


def _make_client(tmp_path: Path):
    base = load_settings(data_dir_override=tmp_path)
    settings = replace(
        base,
        team_passcode="",
        require_team_auth=False,
        admin_passcode="admin-test",
    )
    app = create_app(settings)
    return TestClient(app), settings


def _find_summary(client: TestClient, article_id: str) -> dict:
    items = client.get("/api/articles").json()["items"]
    return next(it for it in items if it["id"] == article_id)


def test_list_articles_unified_status_summary_matrix(tmp_path: Path):
    client, settings = _make_client(tmp_path)
    db = Database(settings.db_path)

    # 1. 未排版原稿
    created = client.post(
        "/api/articles",
        json={"text": "# ICD-10 编码现场排查\n\n第一段排查记录。\n\n第二段保留文字。\n", "readingLayout": "paired"},
    )
    assert created.status_code == 201
    art = created.json()
    aid = art["id"]
    cover_id = art["coverCardId"]

    s0 = _find_summary(client, aid)
    assert s0["hasLayout"] is False
    assert s0["status"] == "待整理"
    assert s0["bodyReady"] == 0
    assert s0["bodyTotal"] == 0
    assert s0["coverReady"] == 0
    assert s0["missingCardCount"] == 1

    # 2. 第一段转为配图卡 -> 进入已排版待配图
    pair_ids = [
        n["attrs"]["pairId"]
        for n in art["document"]["content"]
        if n["type"] == "bilingualPair"
    ]
    grp_resp = client.post(
        f"/api/articles/{aid}/groups",
        json={"revision": art["revision"], "pairIds": [pair_ids[0]], "cardType": "info", "note": ""},
    )
    assert grp_resp.status_code == 201
    grp_data = grp_resp.json()
    art = grp_data["article"]
    body_card_id = grp_data["cardIds"][0]
    group_id = grp_data["groupId"]

    s1 = _find_summary(client, aid)
    assert s1["hasLayout"] is True
    assert s1["bodyTotal"] == 1
    assert s1["bodyReady"] == 0
    assert s1["missingCardCount"] == 2
    assert s1["status"] == "待配图"

    # 3. 封面和正文卡都上传资产并写入 completed 的待采用候选记录
    up_cover = client.post(
        f"/api/cards/{cover_id}/assets",
        files={"file": ("cover.png", _make_png(), "image/png")},
    ).json()
    up_body = client.post(
        f"/api/cards/{body_card_id}/assets",
        files={"file": ("body.png", _make_png(), "image/png")},
    ).json()

    now = utc_now()
    with db.transaction() as conn:
        conn.execute(
            """
            INSERT INTO image_generations (
                id, article_id, card_id, plan_version, status, model, size,
                ref_ids_json, prompt, revised_prompt, asset_id, error_code, error_message, created_at, updated_at
            ) VALUES
                ('gen_c1', ?, ?, 1, 'completed', 'test', '1536x1024', '[]', 'p', '', ?, '', '', ?, ?),
                ('gen_b1', ?, ?, 1, 'completed', 'test', '1024x1536', '[]', 'p', '', ?, '', '', ?, ?)
            """,
            (aid, cover_id, up_cover["id"], now, now, aid, body_card_id, up_body["id"], now, now),
        )

    s2 = _find_summary(client, aid)
    assert s2["pendingAdoptCount"] == 2
    assert s2["coverPendingAdopt"] == 1
    assert s2["bodyPendingAdopt"] == 1
    assert s2["coverReady"] == 0
    assert s2["bodyReady"] == 0
    assert s2["status"] == "待核对"

    # 4. 全部采用 -> 待推送
    art = client.patch(
        f"/api/cards/{cover_id}",
        json={"revision": art["revision"], "adoptAssetId": up_cover["id"]},
    ).json()
    art = client.patch(
        f"/api/cards/{body_card_id}",
        json={"revision": art["revision"], "adoptAssetId": up_body["id"]},
    ).json()

    s3 = _find_summary(client, aid)
    assert s3["pendingAdoptCount"] == 0
    assert s3["coverReady"] == 1
    assert s3["bodyReady"] == 1
    assert s3["status"] == "待推送"

    # 5. 已有采用图 + 又生成了新候选 + 已送稿历史 -> 不应被旧已送稿覆盖成「已推草稿」
    up_body_v2 = client.post(
        f"/api/cards/{body_card_id}/assets",
        files={"file": ("body2.png", _make_png(), "image/png")},
    ).json()
    later = "2099-01-01T00:00:00+00:00"
    with db.transaction() as conn:
        conn.execute(
            """
            INSERT INTO pushes (
                id, operation_id, article_id, article_revision, stage, status,
                wechat_media_id, readback_status, error_message, created_at, updated_at
            ) VALUES ('push_v1', 'op_v1', ?, ?, 'done', 'verified', 'media_1', 'passed', '', ?, ?)
            """,
            (aid, art["revision"], now, now),
        )
        conn.execute(
            """
            INSERT INTO image_generations (
                id, article_id, card_id, plan_version, status, model, size,
                ref_ids_json, prompt, revised_prompt, asset_id, error_code, error_message, created_at, updated_at
            ) VALUES ('gen_b2', ?, ?, 1, 'completed', 'test', '1024x1536', '[]', 'p', '', ?, '', '', ?, ?)
            """,
            (aid, body_card_id, up_body_v2["id"], later, later),
        )

    s4 = _find_summary(client, aid)
    assert s4["pendingAdoptCount"] == 1
    assert s4["latestPushStatus"] == "verified"
    assert s4["lastVerifiedPushAt"] is not None
    assert s4["status"] == "待核对"

    # 6. 修改提示词进入 stale 状态，同时封面改为 running -> 混合状态计数准确
    art = client.patch(
        f"/api/cards/{body_card_id}",
        json={"revision": art["revision"], "prompt": "更新后的新提示词"},
    ).json()
    even_later = "2099-01-02T00:00:00+00:00"
    with db.transaction() as conn:
        conn.execute(
            """
            INSERT INTO image_generations (
                id, article_id, card_id, plan_version, status, model, size,
                ref_ids_json, prompt, revised_prompt, asset_id, error_code, error_message, created_at, updated_at
            ) VALUES ('gen_c_run', ?, ?, 1, 'running', 'test', '1536x1024', '[]', 'p', '', NULL, '', '', ?, ?)
            """,
            (aid, cover_id, even_later, even_later),
        )

    s5 = _find_summary(client, aid)
    assert s5["staleCount"] == 1
    assert s5["generatingCount"] == 1
    assert s5["pendingAdoptCount"] == 0

    # 7. 恢复配图组为文字 -> 已恢复卡片不再计入活动图位
    art = client.post(f"/api/groups/{group_id}/restore", json={"revision": art["revision"]}).json()
    s6 = _find_summary(client, aid)
    assert s6["bodyTotal"] == 0
    assert s6["staleCount"] == 0


def test_preflight_fixes_empty_body_false_positive_and_enriches_issues(tmp_path: Path):
    client, settings = _make_client(tmp_path)
    db = Database(settings.db_path)

    # 1. 仅有一段正文且整段转为配图卡（未采用，但已有待采用候选）-> 不应误报「正文为空」
    created = client.post("/api/articles", json={"text": "# 纯图文卡片测试\n\n唯一的一段文字。\n", "readingLayout": "paired"})
    assert created.status_code == 201
    art = created.json()
    aid = art["id"]
    pair_ids = [
        n["attrs"]["pairId"]
        for n in art["document"]["content"]
        if n["type"] == "bilingualPair"
    ]
    grp = client.post(
        f"/api/articles/{aid}/groups",
        json={"revision": art["revision"], "pairIds": pair_ids, "cardType": "info", "note": ""},
    ).json()
    art = grp["article"]
    body_card_id = grp["cardIds"][0]

    up = client.post(
        f"/api/cards/{body_card_id}/assets",
        files={"file": ("cand.png", _make_png(), "image/png")},
    ).json()
    now = utc_now()
    with db.transaction() as conn:
        conn.execute(
            """
            INSERT INTO image_generations (
                id, article_id, card_id, plan_version, status, model, size,
                ref_ids_json, prompt, revised_prompt, asset_id, error_code, error_message, created_at, updated_at
            ) VALUES ('gen_pf_1', ?, ?, 1, 'completed', 'test', '1024x1536', '[]', 'p', '', ?, '', '', ?, ?)
            """,
            (aid, body_card_id, up["id"], now, now),
        )
        # 同时模拟一个 partial_failed 历史任务 -> 不应报「仍有后台排版任务执行中」
        conn.execute(
            """
            INSERT INTO jobs (id, article_id, base_revision, job_type, status, progress_json, created_at, updated_at)
            VALUES ('job_pf_partial', ?, 1, 'auto_layout', 'partial_failed', '{}', ?, ?)
            """,
            (aid, now, now),
        )

    pf = client.post(f"/api/articles/{aid}/preflight").json()
    assert pf["ready"] is False
    assert not any(i.get("field") == "body" for i in pf["issues"]), pf["issues"]
    assert not any(i.get("kind") == "job" for i in pf["issues"]), pf["issues"]

    card_issue = next(i for i in pf["issues"] if i.get("cardId") == body_card_id)
    assert card_issue["cardName"]
    assert card_issue["hasPendingCandidate"] is True
    assert card_issue["reason"] == "新图已生成，待核对采用"

    # 2. 仅包含代码块的稿件 -> 不应误报「正文为空」
    code_art = client.post(
        "/api/articles",
        json={"text": "# 代码片段示例\n\n```sql\nSELECT * FROM patients;\n```\n"},
    ).json()
    pf_code = client.post(f"/api/articles/{code_art['id']}/preflight").json()
    assert not any(i.get("field") == "body" for i in pf_code["issues"]), pf_code["issues"]

    # 3. 真正无任何正文内容的稿件 -> 必须继续拦截「正文为空」
    empty_art = client.post("/api/articles", json={"text": "# 空正文测试\n\n临时一句\n"}).json()
    client.patch(
        f"/api/articles/{empty_art['id']}",
        json={"revision": empty_art["revision"], "document": {"type": "doc", "content": []}},
    )
    pf_empty = client.post(f"/api/articles/{empty_art['id']}/preflight").json()
    assert any(i.get("field") == "body" and i.get("message") == "正文为空" for i in pf_empty["issues"])


def test_missing_original_image_counted_in_list_summary(tmp_path: Path):
    client, _ = _make_client(tmp_path)
    created = client.post(
        "/api/articles",
        json={"text": "# 缺原图测试\n\n正文一段。\n\n![现场架构图](./images/missing.png)\n"},
    )
    assert created.status_code == 201
    art = created.json()
    aid = art["id"]
    cover_id = art["coverCardId"]

    up_cover = client.post(
        f"/api/cards/{cover_id}/assets",
        files={"file": ("cover.png", _make_png(), "image/png")},
    ).json()
    client.patch(
        f"/api/cards/{cover_id}",
        json={"revision": art["revision"], "adoptAssetId": up_cover["id"]},
    )

    summary = _find_summary(client, aid)
    assert summary["coverReady"] == 1
    assert summary["missingOriginalCount"] == 1
    assert summary["status"] != "待推送"
