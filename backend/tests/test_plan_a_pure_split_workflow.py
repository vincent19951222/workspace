"""方案 A 专项端到端验收测试：
1. 升级前老库重复迁移静默兼容 paired 历史稿，新稿默认 zh_then_en（含 raw_input 恢复与快照双轨统计）；
2. 默认新稿原生一键 AI 排版（表格/链接列表自动补译 + 复杂列表降级 warning + full_plan 容量指令 + Stage 3 原生 card_prompt_split + 封面沿用旧模板 + 0 次生图调用 + 导出/模拟推稿回读）；
3. Stage 3 并发失败单卡/整批重试、运行中人工改稿与图组恢复防覆盖、局部 stale vs 共享 stale 修复状态判定。
"""

from __future__ import annotations

import copy
import io
import json
import sqlite3
import threading
import zipfile
from dataclasses import replace
from pathlib import Path
from typing import Any, Callable

import httpx
import pytest
from fastapi.testclient import TestClient
from PIL import Image

from app.ai.client import OpenAIResponsesClient
from app.ai.split_spec import (
    SplitValidationError,
    compute_list_source_hash,
    match_quantities,
    validate_prepare_split_result,
    validate_revise_split_result,
)
from app.config import load_settings
from app.db import Database, utc_now
from app.main import create_app


def _make_png(color: tuple[int, int, int] = (30, 120, 160), size: tuple[int, int] = (140, 140)) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", size, color).save(buf, format="PNG")
    return buf.getvalue()


def _responses_ok(obj: dict[str, Any]) -> httpx.Response:
    return httpx.Response(
        200,
        json={
            "id": "resp_plan_a",
            "status": "completed",
            "output": [
                {
                    "type": "message",
                    "role": "assistant",
                    "content": [{"type": "output_text", "text": json.dumps(obj, ensure_ascii=False)}],
                }
            ],
        },
    )


class FakeWeChatAPI:
    def __init__(self) -> None:
        self.body_uploads = 0
        self.cover_uploads = 0
        self.drafts: dict[str, dict[str, Any]] = {}

    def upload_body_image(self, image: tuple[bytes, str]) -> str:
        self.body_uploads += 1
        return f"https://mmbiz.qpic.cn/mmbiz_png/plan_a_body_{self.body_uploads}/0"

    def upload_cover(self, image: tuple[bytes, str]) -> str:
        self.cover_uploads += 1
        return f"thumb_plan_a_{self.cover_uploads}"

    def add_draft(self, article: dict[str, Any]) -> str:
        mid = f"WX_PLAN_A_{len(self.drafts) + 1}"
        self.drafts[mid] = dict(article)
        return mid

    def get_draft(self, media_id: str) -> dict[str, Any]:
        return {"news_item": [self.drafts[media_id]]}


def _make_app(
    tmp_path: Path,
    handler: Callable[[httpx.Request], httpx.Response] | None = None,
    *,
    wechat_api: FakeWeChatAPI | None = None,
) -> tuple[TestClient, Any]:
    base = load_settings(data_dir_override=tmp_path / "data")
    settings = replace(
        base,
        team_passcode="",
        require_team_auth=False,
        admin_passcode="admin-plan-a",
        ai_provider="openai-responses",
        ai_base_url="https://mock-openai.local/v1",
        ai_model="gpt-5-mini-test",
        ai_api_key="sk-plan-a-mock",
        ai_image_api_key_env="",
        text_profiles=(),
        image_config=None,
        wechat_app_id="wx_plan_a" if wechat_api else "",
        wechat_app_secret="wx_secret_plan_a" if wechat_api else "",
    )
    transport = httpx.MockTransport(handler or (lambda _req: _responses_ok({"ok": True})))
    app = create_app(
        settings_override=settings,
        ai_client_factory=lambda _p=None: OpenAIResponsesClient(settings, transport=transport, sleep_fn=lambda _: None),
        wechat_api_factory=(lambda: wechat_api) if wechat_api is not None else None,
    )
    return TestClient(app), app


def _make_split_card_response(payload: dict[str, Any], *, quote: str, field_name: str = "MSH-9", qty_val: str = "0.50") -> dict[str, Any]:
    pid = payload["source"][0]["pairId"]
    ratio = payload["locks"]["ratio"]
    ref_ids = payload["locks"]["refIds"]
    zh_first = {"3:2": "画幅 3:2 横版", "1:1": "画幅 1:1 方形", "2:3": "画幅 2:3 竖版", "1024x2320": "画幅 1024x2320 单列四格"}[ratio]
    en_first = {"3:2": "Canvas 3:2 landscape", "1:1": "Canvas 1:1 square", "2:3": "Canvas 2:3 portrait", "1024x2320": "Canvas 1024x2320 four stacked panels"}[ratio]
    return {
        "blueprint": {
            "cardType": payload["cardType"],
            "visualMode": payload["visualMode"],
            "ratio": ratio,
            "refIds": ref_ids,
            "facts": [
                {
                    "id": "F1",
                    "sourcePairId": pid,
                    "sourceQuote": quote,
                    "claimZh": f"核对 {field_name} 耗时 {qty_val} ms",
                    "claimEn": f"Verify {field_name} latency {qty_val} ms",
                    "quantities": [{"value": qty_val, "unit": "ms"}],
                    "fieldNames": [field_name],
                }
            ],
            "steps": ["F1"],
            "exceptions": [],
            "panels": [],
        },
        "copyZh": [{"factId": "F1", "text": f"查 {field_name} 耗时 {qty_val} ms"}],
        "copyEn": [{"factId": "F1", "text": f"Check {field_name} latency {qty_val} ms"}],
        "promptZh": f'{zh_first}\n小机器人指向 {field_name} 耗时 {qty_val} ms，手机 350px 清晰可读，无水印。\n文案=["查 {field_name} 耗时 {qty_val} ms"]',
        "promptEn": f'{en_first}\nSmall robot points to {field_name} latency {qty_val} ms, crisp at 350px width, no watermark.\nCopy=["Check {field_name} latency {qty_val} ms"]',
    }


def test_legacy_db_migration_preserves_paired_and_new_articles_default_zh_then_en(tmp_path: Path) -> None:
    """升级前老库重复迁移：历史老稿保持 paired 且原双语资产零改写、可编辑/恢复/模拟推稿；新稿默认 zh_then_en。"""
    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    db_path = data_dir / "workbench.db"
    assets_dir = data_dir / "assets"
    assets_dir.mkdir(parents=True, exist_ok=True)

    # 1. 构造升级前（无 reading_layout / card_variants / fact_manifest_json）的历史 SQLite 数据库
    now = utc_now()
    old_doc = {
        "type": "doc",
        "content": [
            {
                "type": "bilingualPair",
                "attrs": {"pairId": "p_old_1", "tag": "p", "enReady": True},
                "content": [
                    {"type": "zhParagraph", "content": [{"type": "text", "text": "历史逐段稿正文。"}]},
                    {"type": "enParagraph", "content": [{"type": "text", "text": "Legacy paired article body."}]},
                ],
            }
        ],
    }
    cov_png = _make_png((200, 30, 50), (300, 150))
    (assets_dir / "art_legacy").mkdir(parents=True, exist_ok=True)
    (assets_dir / "art_legacy" / "ast_cov_orig.png").write_bytes(cov_png)
    (assets_dir / "art_legacy" / "ast_cov_comp.png").write_bytes(cov_png)

    raw_conn = sqlite3.connect(str(db_path))
    raw_conn.executescript(
        """
        CREATE TABLE articles (
            id TEXT PRIMARY KEY, slug TEXT NOT NULL, revision INTEGER NOT NULL DEFAULT 1,
            title TEXT NOT NULL, title_en TEXT NOT NULL DEFAULT '', author TEXT NOT NULL DEFAULT 'HIT 扫地僧',
            digest TEXT NOT NULL DEFAULT '', document_json TEXT NOT NULL, cover_card_id TEXT,
            status TEXT NOT NULL DEFAULT 'editing', created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE TABLE raw_inputs (
            article_id TEXT PRIMARY KEY, source_type TEXT NOT NULL, filename TEXT NOT NULL DEFAULT '',
            raw_text TEXT NOT NULL, warnings_json TEXT NOT NULL DEFAULT '[]',
            missing_images_json TEXT NOT NULL DEFAULT '[]', document_json TEXT NOT NULL, created_at TEXT NOT NULL
        );
        CREATE TABLE recovery_snapshots (
            id TEXT PRIMARY KEY, article_id TEXT NOT NULL, revision INTEGER NOT NULL,
            reason TEXT NOT NULL, trigger_kind TEXT NOT NULL DEFAULT 'auto',
            title TEXT NOT NULL, title_en TEXT NOT NULL DEFAULT '', author TEXT NOT NULL DEFAULT '',
            digest TEXT NOT NULL DEFAULT '', document_json TEXT NOT NULL, groups_json TEXT NOT NULL,
            cards_json TEXT NOT NULL, created_at TEXT NOT NULL
        );
        CREATE TABLE figure_groups (
            id TEXT PRIMARY KEY, article_id TEXT NOT NULL, source_pair_ids_json TEXT NOT NULL,
            source_nodes_json TEXT NOT NULL, after_zh TEXT NOT NULL DEFAULT '', after_en TEXT NOT NULL DEFAULT '',
            card_ids_json TEXT NOT NULL DEFAULT '[]', restored INTEGER NOT NULL DEFAULT 0,
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE TABLE cards (
            id TEXT PRIMARY KEY, article_id TEXT NOT NULL, group_id TEXT, is_cover INTEGER NOT NULL DEFAULT 0,
            card_number INTEGER NOT NULL DEFAULT 0, card_type TEXT NOT NULL DEFAULT 'info',
            name TEXT NOT NULL DEFAULT '', summary TEXT NOT NULL DEFAULT '',
            caption_zh TEXT NOT NULL DEFAULT '', caption_en TEXT NOT NULL DEFAULT '',
            copy_json TEXT NOT NULL DEFAULT '[]', ref_ids_json TEXT NOT NULL DEFAULT '[]',
            ratio TEXT NOT NULL DEFAULT '2:3', prompt TEXT NOT NULL DEFAULT '', asset_id TEXT,
            state TEXT NOT NULL DEFAULT 'pending', source_revision INTEGER NOT NULL DEFAULT 1,
            plan_version INTEGER NOT NULL DEFAULT 1, created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        );
        CREATE TABLE assets (
            id TEXT PRIMARY KEY, article_id TEXT NOT NULL, card_id TEXT, plan_version INTEGER NOT NULL DEFAULT 1,
            kind TEXT NOT NULL, mime_type TEXT NOT NULL, width INTEGER NOT NULL, height INTEGER NOT NULL,
            orig_size INTEGER NOT NULL, compressed_size INTEGER NOT NULL, sha256 TEXT NOT NULL,
            orig_rel_path TEXT NOT NULL, compressed_rel_path TEXT NOT NULL, created_at TEXT NOT NULL
        );
        """
    )
    raw_conn.execute(
        "INSERT INTO articles VALUES ('art_legacy', 'legacy', 2, '历史老稿', 'Legacy Article', '瑞见 HIT', '老稿摘要', ?, 'card_leg_cov', 'editing', ?, ?)",
        (json.dumps(old_doc, ensure_ascii=False), now, now),
    )
    raw_conn.execute(
        "INSERT INTO raw_inputs VALUES ('art_legacy', 'md', 'old.md', '# 历史老稿', '[]', '[]', ?, ?)",
        (json.dumps(old_doc, ensure_ascii=False), now),
    )
    raw_conn.execute(
        "INSERT INTO assets VALUES ('ast_cov', 'art_legacy', 'card_leg_cov', 1, 'card_image', 'image/png', 300, 150, ?, ?, 'sha_cov', 'art_legacy/ast_cov_orig.png', 'art_legacy/ast_cov_comp.png', ?)",
        (len(cov_png), len(cov_png), now),
    )
    raw_conn.execute(
        "INSERT INTO cards VALUES ('card_leg_cov', 'art_legacy', NULL, 1, 0, 'cover', '封面', '老封面', '封面', 'Cover', '[]', '[\"elder\"]', '2.35:1', '旧封面提示词', 'ast_cov', 'adopted', 1, 1, ?, ?)",
        (now, now),
    )
    old_snap_cards = [
        {"id": "card_leg_cov", "article_id": "art_legacy", "group_id": None, "is_cover": True, "card_number": 0, "card_type": "cover", "name": "封面", "summary": "老封面", "caption_zh": "封面", "caption_en": "Cover", "copy_items": [], "ref_ids": ["elder"], "ratio": "2.35:1", "prompt": "旧封面提示词", "asset_id": "ast_cov", "state": "adopted", "source_revision": 1, "plan_version": 1, "created_at": now, "updated_at": now}
    ]
    raw_conn.execute(
        "INSERT INTO recovery_snapshots VALUES ('snap_old', 'art_legacy', 2, '旧快照', 'manual', '历史老稿', 'Legacy Article', '瑞见 HIT', '老稿摘要', ?, '[]', ?, ?)",
        (json.dumps(old_doc, ensure_ascii=False), json.dumps(old_snap_cards, ensure_ascii=False), now),
    )
    raw_conn.commit()
    raw_conn.close()

    # 2. 重复迁移两次并启动应用：老稿仍为 paired、原资产未改写、不补建 card_variants、推稿通过
    db = Database(db_path)
    db.init_schema()
    db.init_schema()
    fake_wx = FakeWeChatAPI()
    client, app = _make_app(tmp_path, wechat_api=fake_wx)

    leg = client.get("/api/articles/art_legacy").json()
    assert leg["readingLayout"] == "paired"
    assert leg["cards"][0]["assetId"] == "ast_cov"
    assert leg["cards"][0]["state"] == "adopted"
    with app.state.db.connect() as conn:
        assert conn.execute("SELECT COUNT(*) FROM card_variants WHERE article_id = 'art_legacy'").fetchone()[0] == 0

    pf_leg = client.post("/api/articles/art_legacy/preflight").json()
    assert pf_leg["ready"] is True, pf_leg
    push_leg = client.post(
        "/api/articles/art_legacy/drafts",
        json={"revision": leg["revision"], "operationId": "op_legacy_push_001"},
    ).json()
    assert push_leg["status"] == "verified"

    # 老快照恢复保持 paired
    restored_leg = client.post(
        "/api/articles/art_legacy/restore",
        json={"revision": leg["revision"], "targetType": "snapshot", "snapshotId": "snap_old"},
    ).json()
    assert restored_leg["readingLayout"] == "paired"

    # 3. 新建稿件默认 zh_then_en，重开、恢复 raw_input 均保持 zh_then_en；恢复点 adoptedCount 统计两轨变体
    new_art = client.post("/api/articles", json={"text": "# 新稿默认分区\n\n新稿第一段内容。"}).json()
    assert new_art["readingLayout"] == "zh_then_en"
    reopened = client.get(f"/api/articles/{new_art['id']}").json()
    assert reopened["readingLayout"] == "zh_then_en"

    pid = reopened["document"]["content"][0]["attrs"]["pairId"]
    grp = client.post(
        f"/api/articles/{new_art['id']}/groups",
        json={"revision": reopened["revision"], "pairIds": [pid], "cardType": "info"},
    ).json()
    new_art, cid = grp["article"], grp["cardIds"][0]
    zh_a = client.post(f"/api/cards/{cid}/assets", data={"imageLanguage": "zh"}, files={"file": ("z.png", _make_png((10, 120, 80)), "image/png")}).json()
    new_art = client.patch(f"/api/cards/{cid}", json={"revision": new_art["revision"], "imageLanguage": "zh", "adoptAssetId": zh_a["id"]}).json()
    snap_new = client.post(f"/api/articles/{new_art['id']}/snapshots", json={"revision": new_art["revision"], "reason": "分区快照"}).json()
    rec = client.get(f"/api/articles/{new_art['id']}/recovery").json()
    target_snap = next(s for s in rec["snapshots"] if s["id"] == snap_new["snapshotId"])
    assert target_snap["readingLayout"] == "zh_then_en"
    assert target_snap["adoptedCount"] == 1  # 统计的是 card_variants 已采用数，而非 cards.asset_id (0)

    raw_restored = client.post(
        f"/api/articles/{new_art['id']}/restore",
        json={"revision": new_art["revision"], "targetType": "raw_input"},
    ).json()
    assert raw_restored["readingLayout"] == "zh_then_en"


def test_plan_a_native_zh_then_en_auto_layout_blocks_cards_export_and_push(tmp_path: Path) -> None:
    """方案 A 完整新稿链路：含表格+链接列表+复杂列表+原图+2张正文卡+封面 -> 2次 split + 1次 cover + 0次生图 -> 导出与模拟推稿通过。"""
    schema_calls: dict[str, int] = {}
    plan_instructions_seen: list[str] = []

    def handler(req: httpx.Request) -> httpx.Response:
        body = json.loads(req.content.decode("utf-8"))
        schema_name = body["text"]["format"].get("name", "json_object")
        schema_calls[schema_name] = schema_calls.get(schema_name, 0) + 1
        payload = json.loads(body["input"][0]["content"][0]["text"])

        if schema_name == "section_refine":
            blocks = []
            for b in payload["blocks"]:
                if b["protected"]:
                    blocks.append({"sourceIds": [b["id"]], "kind": "protected", "zh": "", "en": "", "translated": False})
                else:
                    en_txt = (
                        "Check MSH-9 latency 0.50 ms first."
                        if "MSH-9" in b["zh"]
                        else "Verify PID-3 latency 0.80 ms next."
                    )
                    blocks.append({"sourceIds": [b["id"]], "kind": b["kind"], "zh": b["zh"], "en": en_txt, "translated": True})
            return _responses_ok({"titleZh": "接口双轨联调", "titleEn": "Dual-Track Interface Debugging", "blocks": blocks, "warnings": []})

        if schema_name == "translate_blocks":
            out = []
            for blk in payload["blocks"]:
                if blk["type"] == "protectedTable":
                    out.append(
                        {
                            "id": blk["id"],
                            "type": "protectedTable",
                            "sourceHash": blk["sourceHash"],
                            "headersEn": ["Field", "Limit"],
                            "rowsEn": [["[[T0]]", "Under [[T0]]"]],
                        }
                    )
                else:
                    en_items = []
                    for row in blk["items"]:
                        en_row = []
                        for seg in row:
                            if "[[T0]]" in seg and seg.strip() == "[[T0]]":
                                en_row.append("[[T0]]")
                            elif "[[T0]]" in seg:
                                en_row.append("Check [[T0]] ")
                            else:
                                en_row.append("Interface Docs")
                        en_items.append(en_row)
                    out.append(
                        {
                            "id": blk["id"],
                            "type": blk["type"],
                            "sourceHash": blk["sourceHash"],
                            "start": blk["start"],
                            "enItems": en_items,
                        }
                    )
            return _responses_ok({"blocks": out})

        if schema_name == "full_plan":
            plan_instructions_seen.append(body["instructions"])
            pids = [p["id"] for p in payload["paragraphs"]]
            return _responses_ok(
                {
                    "articleType": "教程",
                    "headingReason": "",
                    "headings": [],
                    "dividerBeforeIds": [],
                    "signatureId": "manuals",
                    "ratioReason": "",
                    "cover": {"type": "cover", "goal": "双轨封面", "roles": ["elder", "robot"], "copy": [["接口双轨联调", "Dual-Track Debugging"]]},
                    "groups": [
                        {
                            "sourceIds": [pids[0]],
                            "after": ["核对消息头耗时。", "Verify header latency."],
                            "cards": [
                                {"type": "info", "mode": "inline", "name": "MSH排查卡", "goal": "解释 MSH-9 耗时", "roles": ["robot"], "copy": [["查 MSH-9 耗时 0.50 ms", "Check MSH-9 latency 0.50 ms"]]},
                            ],
                        },
                        {
                            "sourceIds": [pids[1]],
                            "after": ["核对患者号耗时。", "Verify patient ID latency."],
                            "cards": [
                                {"type": "flow", "mode": "standalone", "name": "PID排查卡", "goal": "解释 PID-3 耗时", "roles": ["elder"], "copy": [["查 PID-3 耗时 0.80 ms", "Check PID-3 latency 0.80 ms"]]},
                            ],
                        },
                    ],
                    "warnings": [],
                }
            )

        if schema_name == "card_prompt":
            assert payload["card"]["type"] == "cover"
            return _responses_ok(
                {
                    "summary": "双轨封面",
                    "captionZh": "封面",
                    "captionEn": "Cover",
                    "ratio": "2.35:1",
                    "refIds": ["elder", "robot"],
                    "copy": [["接口双轨联调", "Dual-Track Debugging"]],
                    "prompt": "2.35:1 暖色手绘封面，老师傅与小机器人站在机房工作台前。",
                    "splitNeeded": False,
                    "splitReason": "",
                    "warnings": [],
                }
            )

        if schema_name == "card_prompt_split":
            src_txt = json.dumps(payload["source"], ensure_ascii=False)
            if "MSH-9" in src_txt:
                return _responses_ok(_make_split_card_response(payload, quote="先查 MSH-9 耗时 0.50 ms", field_name="MSH-9", qty_val="0.50"))
            return _responses_ok(_make_split_card_response(payload, quote="再查 PID-3 耗时 0.80 ms", field_name="PID-3", qty_val="0.80"))

        raise AssertionError(f"Unexpected schema call: {schema_name}")

    fake_wx = FakeWeChatAPI()
    client, app = _make_app(tmp_path, handler, wechat_api=fake_wx)

    md = (
        "# 接口双轨联调\n\n"
        "先查 `MSH-9` 耗时 0.50 ms，确认消息类型正常。\n\n"
        "再查 `PID-3` 耗时 0.80 ms，确认患者号对齐。\n\n"
        "最后保留这段文字用于承接。\n\n"
        "- 核对 `MSH-9` 并查看 [接口文档](https://docs.example.com/hl7)\n\n"
        "| 字段 | 阈值 |\n"
        "| --- | --- |\n"
        "| MSH-9 | 50ms |\n\n"
        "![系统截图 // System UI](ui.png)\n"
    )
    art = client.post("/api/articles", json={"text": md, "sourceType": "md"}).json()
    assert art["readingLayout"] == "zh_then_en"

    # 额外在文档中插入一个复杂多段列表（模拟复杂列表：排版时应降级 warning 不阻断排版，但仍阻断送稿）
    doc = copy.deepcopy(art["document"])
    doc["content"].append(
        {
            "type": "bulletList",
            "attrs": {"id": "list_complex_1"},
            "content": [
                {
                    "type": "listItem",
                    "content": [
                        {"type": "paragraph", "content": [{"type": "text", "text": "复杂列表第一段"}]},
                        {"type": "paragraph", "content": [{"type": "text", "text": "复杂列表第二段"}]},
                    ],
                }
            ],
        }
    )
    art = client.patch(f"/api/articles/{art['id']}", json={"revision": art["revision"], "document": doc}).json()

    job = app.state.job_runner.start_auto_layout(art["id"], run_async=False)
    assert job["status"] == "completed", job

    # 校验调用次数：2 张正文卡 -> 2 次 card_prompt_split；1 张封面 -> 1 次 card_prompt；full_plan 含分区容量指令
    assert schema_calls.get("card_prompt_split") == 2
    assert schema_calls.get("card_prompt") == 1
    assert schema_calls.get("translate_blocks") == 2  # 1 表格 + 1 链接列表（复杂列表被隔离）
    assert any("同一逻辑卡分别成两张单语图" in ins for ins in plan_instructions_seen)
    assert any("list_complex_1" in w for w in job["warnings"])

    after = client.get(f"/api/articles/{art['id']}").json()
    body_cards = [c for c in after["cards"] if not c["isCover"]]
    assert len(body_cards) == 2
    for bc in body_cards:
        # 主卡占位保持 prompt='', state='pending', assetId=None, copyItems 保留规划草案；双单语变体均已就绪
        assert bc["prompt"] == ""
        assert bc["state"] == "pending"
        assert bc["assetId"] is None
        assert len(bc["copyItems"]) >= 1
        assert bc["captionZh"] == "" and bc["captionEn"] == ""
        assert bc["variants"]["zh"]["prompt"].startswith("画幅 ")
        assert bc["variants"]["en"]["prompt"].startswith("Canvas ")
        assert bc["splitPromptStatus"]["status"] == "ready"
        assert bc["splitPromptStatus"]["needsRepair"] is False

    # 表格与链接列表已自动补译且源指纹匹配；复杂列表仍阻断 Preflight
    tbl = next(n for n in after["document"]["content"] if n.get("type") == "protectedTable")
    assert tbl["attrs"]["headersEn"] == ["Field", "Limit"]
    assert tbl["attrs"]["rowsEn"] == [["MSH-9", "Under 50ms"]]
    assert tbl["attrs"]["enNeedsReview"] is False and tbl["attrs"]["enSourceHash"]

    link_list = next(n for n in after["document"]["content"] if n.get("type") == "bulletList" and n["attrs"]["id"] != "list_complex_1")
    assert link_list["attrs"]["enNeedsReview"] is False and link_list["attrs"]["enSourceHash"]

    pf_blocked = client.post(f"/api/articles/{art['id']}/preflight").json()
    assert pf_blocked["ready"] is False
    assert any(i.get("kind") == "list_en" and i.get("nodeId") == "list_complex_1" for i in pf_blocked["issues"])
    assert any(i.get("kind") in {"original_image", "original_image_en"} for i in pf_blocked["issues"])

    # 拆平复杂列表、补齐原图与英文步骤、采用封面与 2×2 单语图 -> Preflight/导出/推稿全通
    doc_fix = copy.deepcopy(after["document"])
    for n in doc_fix["content"]:
        if n.get("type") == "bulletList" and (n.get("attrs") or {}).get("id") == "list_complex_1":
            n["content"] = [{"type": "listItem", "content": [{"type": "paragraph", "content": [{"type": "text", "text": "拆平后的单段列表"}]}]}]
            n["attrs"]["enItems"] = [["Flattened single-paragraph item"]]
            n["attrs"]["enSourceHash"] = compute_list_source_hash(n)
            n["attrs"]["enNeedsReview"] = False
    patch_fix = client.patch(
        f"/api/articles/{art['id']}",
        json={"revision": after["revision"], "author": "瑞见 HIT", "digest": "双轨摘要", "document": doc_fix},
    )
    assert patch_fix.status_code == 200, patch_fix.text
    after = patch_fix.json()

    orig_id = next(n["attrs"]["id"] for n in after["document"]["content"] if n.get("type") == "originalImage")
    after = client.post(
        f"/api/articles/{art['id']}/original-images/{orig_id}/upload",
        data={"revision": str(after["revision"]), "imageLanguage": "zh"},
        files={"file": ("ui-zh.png", _make_png((80, 80, 90)), "image/png")},
    ).json()["article"]
    res_steps = client.post(
        f"/api/articles/{art['id']}/original-image/en-resolution",
        data={"revision": str(after["revision"]), "nodeId": orig_id, "enPolicy": "en_steps", "enSteps": "1. Open Interface Settings.\n2. Check MSH-9 latency.", "captionEn": "System UI Steps"},
    )
    assert res_steps.status_code == 200
    after = client.get(f"/api/articles/{art['id']}").json()

    cov_a = client.post(f"/api/cards/{after['coverCardId']}/assets", files={"file": ("cov.png", _make_png((200, 20, 40), (300, 150)), "image/png")}).json()
    after = client.patch(f"/api/cards/{after['coverCardId']}", json={"revision": after["revision"], "adoptAssetId": cov_a["id"]}).json()
    for idx_c, bc in enumerate(body_cards):
        for lang, rgb in (("zh", (20 + idx_c * 30, 140, 80)), ("en", (40 + idx_c * 30, 90, 200))):
            a = client.post(f"/api/cards/{bc['id']}/assets", data={"imageLanguage": lang}, files={"file": (f"{lang}{idx_c}.png", _make_png(rgb), "image/png")}).json()
            after = client.patch(f"/api/cards/{bc['id']}", json={"revision": after["revision"], "imageLanguage": lang, "adoptAssetId": a["id"]}).json()

    assert client.post(f"/api/articles/{art['id']}/preflight").json()["ready"] is True

    # ZIP 导出验证 -zh / -en
    zresp = client.get(f"/api/articles/{art['id']}/export?format=zip")
    assert zresp.status_code == 200
    with zipfile.ZipFile(io.BytesIO(zresp.content)) as zf:
        znames = zf.namelist()
        assert sum(1 for n in znames if n.endswith("-zh.png")) == 2
        assert sum(1 for n in znames if n.endswith("-en.png")) == 2
        assert any(n.endswith("/article-zh.md") for n in znames)
        assert any(n.endswith("/article-en.md") for n in znames)

    # 微信模拟推稿：2 张 zh + 2 张 en + 1 张原图 + 1 张落款 = 6 次正文图上传，1 次封面上传，仅一次落款
    push = client.post(
        f"/api/articles/{art['id']}/drafts",
        json={"revision": after["revision"], "operationId": "op_plan_a_push_001"},
    ).json()
    assert push["status"] == "verified"
    assert push["readbackStatus"] == "passed"
    assert fake_wx.cover_uploads == 1
    assert fake_wx.body_uploads == 6
    saved_html = fake_wx.drafts[push["wechatMediaId"]]["content"]
    assert saved_html.count(">HIT 扫地僧</p>") == 1
    assert "https://docs.example.com/hl7" in saved_html.split("ENGLISH VERSION", 1)[1]


def test_plan_a_card_failure_retry_local_vs_shared_stale_and_concurrent_edit_guard(tmp_path: Path) -> None:
    """方案 A 并发容错：一张正文卡失败 -> 单卡重试不重跑成功卡；局部改图 stale 不触发修复；共享字段变更触发修复；在途人工修改/恢复不被覆盖。"""
    fail_second = {"active": True}
    split_calls_by_card: dict[str, int] = {}
    block_calls = {"n": 0}

    def handler(req: httpx.Request) -> httpx.Response:
        body = json.loads(req.content.decode("utf-8"))
        schema_name = body["text"]["format"].get("name", "json_object")
        payload = json.loads(body["input"][0]["content"][0]["text"])

        if schema_name == "section_refine":
            return _responses_ok(
                {
                    "titleZh": "容错测试",
                    "titleEn": "Retry Guard Test",
                    "blocks": [
                        {
                            "sourceIds": [b["id"]],
                            "kind": "protected" if b["protected"] else b["kind"],
                            "zh": "" if b["protected"] else b["zh"],
                            "en": "" if b["protected"] else "Check latency 0.50 ms.",
                            "translated": not b["protected"],
                        }
                        for b in payload["blocks"]
                    ],
                    "warnings": [],
                }
            )
        if schema_name == "translate_blocks":
            block_calls["n"] += 1
            blk = payload["blocks"][0]
            return _responses_ok({"blocks": [{"id": blk["id"], "type": "protectedTable", "sourceHash": blk["sourceHash"], "headersEn": ["Col"], "rowsEn": [["Val"]]}]})
        if schema_name == "full_plan":
            pids = [p["id"] for p in payload["paragraphs"]]
            return _responses_ok(
                {
                    "articleType": "教程",
                    "headingReason": "",
                    "headings": [],
                    "dividerBeforeIds": [],
                    "signatureId": "manuals",
                    "ratioReason": "",
                    "cover": {"type": "cover", "goal": "封面", "roles": ["elder"], "copy": [["容错测试", "Retry Guard"]]},
                    "groups": [
                        {"sourceIds": [pids[0]], "after": ["", ""], "cards": [{"type": "info", "mode": "inline", "name": "卡1", "goal": "卡1说明", "roles": ["robot"], "copy": [["查 MSH-9 耗时 0.50 ms", "Check MSH-9 latency 0.50 ms"]]}]},
                        {"sourceIds": [pids[1]], "after": ["", ""], "cards": [{"type": "info", "mode": "inline", "name": "卡2", "goal": "卡2说明", "roles": ["elder"], "copy": [["查 PID-3 耗时 0.80 ms", "Check PID-3 latency 0.80 ms"]]}]},
                    ],
                    "warnings": [],
                }
            )
        if schema_name == "card_prompt":
            return _responses_ok({"summary": "封面", "captionZh": "封面", "captionEn": "Cover", "ratio": "2.35:1", "refIds": ["elder"], "copy": [["容错测试", "Retry Guard"]], "prompt": "2.35:1 暖色封面", "splitNeeded": False, "splitReason": "", "warnings": []})
        if schema_name == "card_prompt_split":
            cid = payload["cardId"]
            split_calls_by_card[cid] = split_calls_by_card.get(cid, 0) + 1
            src_txt = json.dumps(payload["source"], ensure_ascii=False)
            if "PID-3" in src_txt:
                if fail_second["active"]:
                    return httpx.Response(500, json={"error": {"message": "transient split error"}})
                return _responses_ok(_make_split_card_response(payload, quote="再查 PID-3 耗时 0.80 ms", field_name="PID-3", qty_val="0.80"))
            return _responses_ok(_make_split_card_response(payload, quote="先查 MSH-9 耗时 0.50 ms", field_name="MSH-9", qty_val="0.50"))
        raise AssertionError(f"Unexpected schema: {schema_name}")

    client, app = _make_app(tmp_path, handler)
    md = "# 容错测试\n\n先查 `MSH-9` 耗时 0.50 ms。\n\n再查 `PID-3` 耗时 0.80 ms。\n\n| 列 |\n| --- |\n| 值 |\n"
    art = client.post("/api/articles", json={"text": md}).json()

    job1 = app.state.job_runner.start_auto_layout(art["id"], run_async=False)
    assert job1["status"] == "partial_failed"
    assert block_calls["n"] == 1
    failed_cids = [cid for cid, m in job1["cards"].items() if m["status"] == "failed"]
    assert len(failed_cids) == 1
    failed_cid = failed_cids[0]
    ok_body_cid = next(cid for cid, m in job1["cards"].items() if m["status"] == "done" and not m["isCover"])

    mid_art = client.get(f"/api/articles/{art['id']}").json()
    failed_card = next(c for c in mid_art["cards"] if c["id"] == failed_cid)
    ok_card = next(c for c in mid_art["cards"] if c["id"] == ok_body_cid)
    # 失败正文卡不污染主卡 state 为 failed；服务端 splitPromptStatus 标为 needsRepair
    assert failed_card["state"] == "pending"
    assert failed_card["splitPromptStatus"]["needsRepair"] is True
    assert ok_card["splitPromptStatus"]["needsRepair"] is False

    # 单卡重试失败卡：不重跑成功卡、不重译表格块
    fail_second["active"] = False
    ok_calls_before = split_calls_by_card[ok_body_cid]
    job2 = app.state.job_runner.retry_job(job1["id"], target_type="card", target_id=failed_cid, run_async=False)
    assert job2["status"] == "completed", job2
    assert split_calls_by_card[ok_body_cid] == ok_calls_before
    assert block_calls["n"] == 1

    done_art = client.get(f"/api/articles/{art['id']}").json()
    assert all(c["splitPromptStatus"]["needsRepair"] is False for c in done_art["cards"] if not c["isCover"])

    # 局部改图（仅修改 zh 提示词使 zh 资产 stale）：绝不触发 needsRepair
    zh_a = client.post(f"/api/cards/{ok_body_cid}/assets", data={"imageLanguage": "zh"}, files={"file": ("z.png", _make_png((20, 120, 60)), "image/png")}).json()
    done_art = client.patch(f"/api/cards/{ok_body_cid}", json={"revision": done_art["revision"], "imageLanguage": "zh", "adoptAssetId": zh_a["id"]}).json()
    done_art = client.patch(f"/api/cards/{ok_body_cid}", json={"revision": done_art["revision"], "imageLanguage": "zh", "prompt": '画幅 2:3 竖版\n局部调整后的中文提示词\n文案=["查 MSH-9 耗时 0.50 ms"]'}).json()
    c_local_stale = next(c for c in done_art["cards"] if c["id"] == ok_body_cid)
    assert c_local_stale["variants"]["zh"]["state"] == "stale"
    assert c_local_stale["splitPromptStatus"]["needsRepair"] is False

    # 共享字段变更（ratio 改为 3:2）：服务端立即标为 needsRepair=True
    done_art = client.patch(f"/api/cards/{ok_body_cid}", json={"revision": done_art["revision"], "imageLanguage": "zh", "ratio": "3:2"}).json()
    c_shared_stale = next(c for c in done_art["cards"] if c["id"] == ok_body_cid)
    assert c_shared_stale["splitPromptStatus"]["needsRepair"] is True
    assert "sourceHash" in c_shared_stale["splitPromptStatus"]["reason"]

    # 竞态防线：后台 Stage 3 运行期间作者恢复图组 + 修改单语提示词 -> 迟到 worker 不覆盖人工修改也不复活已恢复组
    entered = threading.Event()
    release = threading.Event()
    race_cards = {"n": 0}
    race_lock = threading.Lock()

    def race_handler(req: httpx.Request) -> httpx.Response:
        body = json.loads(req.content.decode("utf-8"))
        schema_name = body["text"]["format"].get("name", "json_object")
        payload = json.loads(body["input"][0]["content"][0]["text"])
        if schema_name == "section_refine":
            return _responses_ok({"titleZh": "竞态", "titleEn": "Race", "blocks": [{"sourceIds": [b["id"]], "kind": b["kind"], "zh": b["zh"], "en": "Check MSH-9 latency 0.50 ms.", "translated": True} for b in payload["blocks"]], "warnings": []})
        if schema_name == "full_plan":
            pids = [p["id"] for p in payload["paragraphs"]]
            return _responses_ok(
                {
                    "articleType": "教程", "headingReason": "", "headings": [], "dividerBeforeIds": [], "signatureId": "manuals", "ratioReason": "",
                    "cover": {"type": "cover", "goal": "封面", "roles": ["elder"], "copy": [["竞态", "Race"]]},
                    "groups": [
                        {"sourceIds": [pids[0]], "after": ["", ""], "cards": [{"type": "info", "mode": "inline", "name": "竞态卡1", "goal": "g1", "roles": ["robot"], "copy": [["查 MSH-9 耗时 0.50 ms", "Check MSH-9 latency 0.50 ms"]]}]},
                        {"sourceIds": [pids[1]], "after": ["", ""], "cards": [{"type": "info", "mode": "inline", "name": "竞态卡2", "goal": "g2", "roles": ["elder"], "copy": [["查 PID-3 耗时 0.80 ms", "Check PID-3 latency 0.80 ms"]]}]},
                    ],
                    "warnings": [],
                }
            )
        if schema_name == "card_prompt":
            return _responses_ok({"summary": "封面", "captionZh": "封面", "captionEn": "Cover", "ratio": "2.35:1", "refIds": ["elder"], "copy": [["竞态", "Race"]], "prompt": "2.35:1 封面", "splitNeeded": False, "splitReason": "", "warnings": []})
        if schema_name == "card_prompt_split":
            with race_lock:
                race_cards["n"] += 1
                if race_cards["n"] >= 2:
                    entered.set()
            release.wait(timeout=30.0)
            src_txt = json.dumps(payload["source"], ensure_ascii=False)
            if "PID-3" in src_txt:
                return _responses_ok(_make_split_card_response(payload, quote="再查 PID-3 耗时 0.80 ms", field_name="PID-3", qty_val="0.80"))
            return _responses_ok(_make_split_card_response(payload, quote="先查 MSH-9 耗时 0.50 ms", field_name="MSH-9", qty_val="0.50"))
        raise AssertionError(f"Unexpected schema: {schema_name}")

    client_r, app_r = _make_app(tmp_path / "race", race_handler)
    art_r = client_r.post("/api/articles", json={"text": "# 竞态\n\n先查 `MSH-9` 耗时 0.50 ms。\n\n再查 `PID-3` 耗时 0.80 ms。\n"}).json()
    j_r = app_r.state.job_runner.start_auto_layout(art_r["id"], run_async=True)
    assert entered.wait(timeout=30.0), client_r.get(f"/api/jobs/{j_r['id']}").json()

    mid_r = client_r.get(f"/api/articles/{art_r['id']}").json()
    rcards = [c for c in mid_r["cards"] if not c["isCover"]]
    c1_r, c2_r = rcards[0], rcards[1]
    # 作者抢先手写 c1_r 的 zh 提示词，并恢复 c2_r 图组
    mid_r = client_r.patch(f"/api/cards/{c1_r['id']}", json={"revision": mid_r["revision"], "imageLanguage": "zh", "prompt": "AUTHOR_MANUAL_ZH_PROMPT"}).json()
    mid_r = client_r.post(f"/api/groups/{c2_r['groupId']}/restore", json={"revision": mid_r["revision"]}).json()
    release.set()

    import time
    deadline = time.monotonic() + 30.0
    last_st: dict[str, Any] | None = None
    while time.monotonic() < deadline:
        st = client_r.get(f"/api/jobs/{j_r['id']}").json()
        last_st = st
        if st["status"] in ("completed", "partial_failed"):
            break
        time.sleep(0.05)
    assert last_st is not None and last_st["status"] in ("completed", "partial_failed"), last_st

    final_r = client_r.get(f"/api/articles/{art_r['id']}").json()
    final_c1 = next(c for c in final_r["cards"] if c["id"] == c1_r["id"])
    assert final_c1["variants"]["zh"]["prompt"] == "AUTHOR_MANUAL_ZH_PROMPT"  # 未被迟到 worker 覆盖
    assert all(g["id"] != c2_r["groupId"] for g in final_r["groups"])  # 已恢复图组未被复活


# ---------------------------------------------------------------------------
# P0 跨语言数值/单位/月份短语绑定匹配 & 《医院里最怕的一小时》实测回归
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("month_idx", "zh_num", "en_variants"),
    [
        (1, "一", ["January", "Jan", "Jan."]),
        (2, "二", ["February", "Feb", "Feb."]),
        (3, "三", ["March", "Mar", "Mar."]),
        (4, "四", ["April", "Apr", "Apr."]),
        (5, "五", ["May"]),
        (6, "六", ["June", "Jun", "Jun."]),
        (7, "七", ["July", "Jul", "Jul."]),
        (8, "八", ["August", "Aug", "Aug."]),
        (9, "九", ["September", "Sept", "Sept.", "Sep", "Sep."]),
        (10, "十", ["October", "Oct", "Oct."]),
        (11, "十一", ["November", "Nov", "Nov."]),
        (12, "十二", ["December", "Dec", "Dec."]),
    ],
)
def test_p0_match_quantities_all_12_calendar_months(
    month_idx: int, zh_num: str, en_variants: list[str]
) -> None:
    q = [{"value": str(month_idx), "unit": "月"}]
    assert match_quantities(q, f"每年{month_idx}月凌晨切换夏令时", "zh")[0] is True
    assert match_quantities(q, f"每年 {month_idx} 月凌晨切换夏令时", "zh")[0] is True
    assert match_quantities(q, f"每年{zh_num}月凌晨切换夏令时", "zh")[0] is True
    for en_tok in en_variants:
        ok, _, reason = match_quantities(q, f"Clock fallback in {en_tok} at 2 AM.", "en")
        assert ok is True, f"month {month_idx} failed for {en_tok}: {reason}"


@pytest.mark.parametrize(
    ("q", "zh_text", "en_variants"),
    [
        ({"value": "三", "unit": "分钟"}, "停顿三分钟后恢复", ["a three-minute pause", "a three\u2011minute pause", "lasts three minutes", "3 min pause", "3 minutes"]),
        ({"value": "两", "unit": "小时"}, "间隔两小时重试", ["two-hour window", "2 hours", "2 hr", "2h"]),
        ({"value": "五", "unit": "秒"}, "超时五秒报警", ["five seconds", "5-second timeout", "5 sec", "5s"]),
        ({"value": "七", "unit": "天"}, "保留七天日志", ["seven days", "7-day retention", "7d"]),
        ({"value": "一", "unit": "年"}, "审计留存一年", ["one year", "1-year retention", "1 yr"]),
        ({"value": "三", "unit": "个月"}, "试运行三个月", ["three months", "3-month pilot", "3 months"]),
        ({"value": "0.50", "unit": "ms"}, "接口耗时 0.50 ms", ["latency 0.50 ms", "0.50 millisecond", "0.50ms"]),
        ({"value": "12", "unit": "km"}, "跨院区 12 千米", ["12 km fiber", "12 kilometers"]),
        ({"value": "350", "unit": "px"}, "手机宽 350 像素", ["350px width", "350 pixels"]),
        ({"value": "99.9", "unit": "%"}, "可用率 99.9%", ["99.9% uptime", "99.9 percent"]),
    ],
)
def test_p0_match_quantities_time_tech_and_natural_numerals(
    q: dict[str, str], zh_text: str, en_variants: list[str]
) -> None:
    assert match_quantities([q], zh_text, "zh")[0] is True
    for en_txt in en_variants:
        ok, _, reason = match_quantities([q], en_txt, "en")
        assert ok is True, f"quantity {q} failed on '{en_txt}': {reason}"


def test_p0_hospital_hour_two_cards_prepare_revise_and_zero_image_calls(tmp_path: Path) -> None:
    """实测《医院里最怕的一小时：时间「倒流」了》两张卡：11月↔November/Nov.、三分钟↔three-minute/three minutes/3 min，0 次付费生图。"""
    md = (
        "# 医院里最怕的一小时：时间「倒流」了 · The Scariest Hour in a Hospital\n\n"
        "每年11月第一个周日凌晨，夏令时结束触发时钟回拨，医嘱时间轴可能出现重叠。\n\n"
        "On the first Sunday of November, daylight saving time ends and clocks fall back, overlapping medication timelines.\n\n"
        "ICU 输液泵同步暂停三分钟等待人工核对，避免重复给药。\n\n"
        "ICU infusion pumps enter a three-minute pause for manual verification to prevent duplicate dosing.\n"
    )
    img_calls: list[str] = []

    def handler(req: httpx.Request) -> httpx.Response:
        if "images" in str(req.url):
            img_calls.append(str(req.url))
            raise AssertionError("prepare/revise must never invoke image generation")
        body = json.loads(req.content.decode("utf-8"))
        schema_name = body["text"]["format"].get("name", "json_object")
        payload = json.loads(body["input"][0]["content"][0]["text"])
        if schema_name == "card_prompt_split":
            src = payload["source"][0]
            pid = src["pairId"]
            zh_txt = json.dumps(src["zh"], ensure_ascii=False)
            ratio = payload["locks"]["ratio"]
            ref_ids = payload["locks"]["refIds"]
            if "11月" in zh_txt:
                return _responses_ok(
                    {
                        "blueprint": {
                            "cardType": payload["cardType"],
                            "visualMode": payload["visualMode"],
                            "ratio": ratio,
                            "refIds": ref_ids,
                            "facts": [
                                {
                                    "id": "F1",
                                    "sourcePairId": pid,
                                    "sourceQuote": "每年11月第一个周日凌晨，夏令时结束触发时钟回拨",
                                    "claimZh": "11月夏令时结束触发时钟回拨",
                                    "claimEn": "Daylight saving fallback triggers clock rollback in November",
                                    "quantities": [{"value": "11", "unit": "月"}],
                                    "fieldNames": [],
                                }
                            ],
                            "steps": ["F1"],
                            "exceptions": [],
                            "panels": [],
                        },
                        "copyZh": [{"factId": "F1", "text": "11月时钟回拨导致医嘱重叠"}],
                        "copyEn": [{"factId": "F1", "text": "Nov. clock rollback overlaps orders"}],
                        "promptZh": '画幅 2:3 竖版\n小机器人指向11月时间轴。\n文案=["11月时钟回拨导致医嘱重叠"]',
                        "promptEn": 'Canvas 2:3 portrait\nSmall robot points to the November timeline.\nCopy=["Nov. clock rollback overlaps orders"]',
                    }
                )
            return _responses_ok(
                {
                    "blueprint": {
                        "cardType": payload["cardType"],
                        "visualMode": payload["visualMode"],
                        "ratio": ratio,
                        "refIds": ref_ids,
                        "facts": [
                            {
                                "id": "F1",
                                "sourcePairId": pid,
                                "sourceQuote": "ICU 输液泵同步暂停三分钟等待人工核对",
                                "claimZh": "ICU 输液泵暂停三分钟等待核对",
                                "claimEn": "ICU pumps hold a three-minute pause for verification",
                                "quantities": [{"value": "三", "unit": "分钟"}],
                                "fieldNames": [],
                            }
                        ],
                        "steps": ["F1"],
                        "exceptions": [],
                        "panels": [],
                    },
                    "copyZh": [{"factId": "F1", "text": "输液泵暂停三分钟人工核对"}],
                    "copyEn": [{"factId": "F1", "text": "Three-minute pause for manual check"}],
                    "promptZh": '画幅 2:3 竖版\n小机器人示意三分钟人工核对。\n文案=["输液泵暂停三分钟人工核对"]',
                    "promptEn": 'Canvas 2:3 portrait\nSmall robot highlights the three-minute verification window.\nCopy=["Three-minute pause for manual check"]',
                }
            )
        if schema_name == "card_revise_split":
            # 单语修订将英文文案改为 3 min（仍严格等义于 blueprint 中的 {"value": "三", "unit": "分钟"}）
            return _responses_ok(
                {
                    "cardId": payload["cardId"],
                    "imageLanguage": "en",
                    "copy": [{"factId": "F1", "text": "Hold 3 min for manual verification"}],
                    "prompt": 'Canvas 2:3 portrait\nCleaner layout with larger label.\nCopy=["Hold 3 min for manual verification"]',
                }
            )
        raise AssertionError(f"Unexpected schema: {schema_name}")

    client, _app = _make_app(tmp_path / "hospital", handler)
    art = client.post("/api/articles", json={"text": md, "sourceType": "md"}).json()
    assert art["readingLayout"] == "zh_then_en"
    pairs = [n for n in art["document"]["content"] if n.get("type") == "bilingualPair"]
    assert len(pairs) == 2

    g1 = client.post(
        f"/api/articles/{art['id']}/groups",
        json={"revision": art["revision"], "pairIds": [pairs[0]["attrs"]["pairId"]], "cardType": "info", "note": ""},
    ).json()
    art = g1["article"]
    c_nov = g1["cardIds"][0]

    g2 = client.post(
        f"/api/articles/{art['id']}/groups",
        json={"revision": art["revision"], "pairIds": [pairs[1]["attrs"]["pairId"]], "cardType": "info", "note": ""},
    ).json()
    art = g2["article"]
    c_min = g2["cardIds"][0]

    prep = client.post(
        f"/api/articles/{art['id']}/prepare-split-prompts",
        json={"revision": art["revision"], "cardIds": [c_nov, c_min]},
    )
    assert prep.status_code == 200, prep.text
    assert [it["status"] for it in prep.json()["items"]] == ["prepared", "prepared"]

    after = client.get(f"/api/articles/{art['id']}").json()
    card1 = next(c for c in after["cards"] if c["id"] == c_nov)
    card2 = next(c for c in after["cards"] if c["id"] == c_min)
    assert card1["variants"]["zh"]["prompt"].startswith("画幅 ")
    assert card1["variants"]["en"]["prompt"].startswith("Canvas ")
    assert card2["variants"]["zh"]["prompt"].startswith("画幅 ")
    assert card2["variants"]["en"]["prompt"].startswith("Canvas ")

    # 单语英文修订到 "3 min" 也通过校验，不改中文轨、不触发付费生图
    rev = client.post(
        f"/api/cards/{c_min}/suggest",
        json={
            "imageLanguage": "en",
            "sharedPlanVersion": card2["sharedPlanVersion"],
            "planVersion": card2["variants"]["en"]["planVersion"],
            "feedback": "Shorten three-minute to 3 min",
        },
    )
    assert rev.status_code == 200, rev.text
    rev_body = rev.json()
    assert rev_body["imageLanguage"] == "en"
    assert rev_body["status"] == "suggested"
    assert "3 min" in rev_body["replacement"]["prompt"]
    assert img_calls == []


def test_p0_quantity_strict_negative_cases_and_502(tmp_path: Path) -> None:
    """严格拦截精度丢失、量纲换算、错月/错数、互换单位、矛盾额外数量、情态动词 may、时长 11个月误配 November 及空 quantities 漏覆盖。"""
    # 1. 直接验证 match_quantities 严格负例
    negatives = [
        ([{"value": "0.50", "unit": "ms"}], "latency 0.5 ms", "en"),
        ([{"value": "001", "unit": ""}], "code 1 error", "en"),
        ([{"value": "50", "unit": "ms"}], "latency 500 ms", "en"),
        ([{"value": "50", "unit": "ms"}], "latency 50 s", "en"),
        ([{"value": "12", "unit": "km"}], "distance 12 m", "en"),
        ([{"value": "10", "unit": "KB"}], "size 10 KiB", "en"),
        ([{"value": "100", "unit": "Mbps"}], "speed 100 Gbps", "en"),
        ([{"value": "3", "unit": "分钟"}], "wait 4 minutes", "en"),
        ([{"value": "11", "unit": "月"}], "rollback in December", "en"),
        ([{"value": "三", "unit": "分钟"}], "wait thirteen minutes", "en"),
        ([{"value": "三", "unit": "分钟"}], "wait twenty-three minutes", "en"),
        ([{"value": "三", "unit": "分钟"}], "暂停十三分钟", "zh"),
        ([{"value": "3", "unit": "ms"}, {"value": "4", "unit": "s"}], "3 s and 4 ms", "en"),
        ([{"value": "3", "unit": "ms"}], "3 checks, wait ms", "en"),
        ([{"value": "5", "unit": "月"}], "latency may spike at night", "en"),
        ([{"value": "5", "unit": "月"}], "May cause timeout on sync", "en"),
        ([{"value": "11", "unit": "个月"}], "outage in November", "en"),
    ]
    for quants, txt, lang in negatives:
        ok, _, _ = match_quantities(quants, txt, lang, check_contradictions=True)
        assert ok is False, f"Should reject {quants} on '{txt}' ({lang})"

    # 上下文时长消解：「持续11月」不得匹配孤立 November
    ok_dur, _, _ = match_quantities(
        [{"value": "11", "unit": "月"}],
        "outage in November",
        "en",
        context_text="系统排查持续11月才结束",
    )
    assert ok_dur is False

    # 新增矛盾数量不得靠另一处正确值过关
    for quants, txt, lang in [
        ([{"value": "0.50", "unit": "ms"}], "latency 0.50 ms (0.5 ms)", "en"),
        ([{"value": "11", "unit": "月"}], "in November or December", "en"),
        ([{"value": "三", "unit": "分钟"}], "three minutes (4 minutes)", "en"),
    ]:
        ok_extra, _, _ = match_quantities(quants, txt, lang, check_contradictions=True)
        assert ok_extra is False, f"Should reject contradictory extra in '{txt}'"

    # 2. HTTP 502 断言（不靠末行文案不一致触发：prompt 末行与 copyEn 完全同步，精确触发 FACT_QUANTITY_DRIFT）
    md = (
        "# 精度验证 · Precision Check\n\n"
        "核对 `MSH-9` 耗时 0.50 ms 与 4 s 超时，不要四舍五入。\n\n"
        "Verify `MSH-9` latency 0.50 ms and 4 s timeout without rounding.\n"
    )
    bad_mode = {"kind": "precision"}

    def bad_handler(req: httpx.Request) -> httpx.Response:
        body = json.loads(req.content.decode("utf-8"))
        payload = json.loads(body["input"][0]["content"][0]["text"])
        pid = payload["source"][0]["pairId"]
        ratio = payload["locks"]["ratio"]
        ref_ids = payload["locks"]["refIds"]
        if bad_mode["kind"] == "precision":
            # 0.50 -> 0.5（末行与 copyEn 完全一致，确保是由 FACT_QUANTITY_DRIFT 拦截而非末行不一致）
            copy_en = [{"factId": "F1", "text": "Verify MSH-9 latency 0.5 ms"}]
            return _responses_ok(
                {
                    "blueprint": {
                        "cardType": payload["cardType"],
                        "visualMode": payload["visualMode"],
                        "ratio": ratio,
                        "refIds": ref_ids,
                        "facts": [
                            {
                                "id": "F1",
                                "sourcePairId": pid,
                                "sourceQuote": "核对 MSH-9 耗时 0.50 ms",
                                "claimZh": "核对 MSH-9 耗时 0.50 ms",
                                "claimEn": "Verify MSH-9 latency 0.5 ms",
                                "quantities": [{"value": "0.50", "unit": "ms"}],
                                "fieldNames": ["MSH-9"],
                            }
                        ],
                        "steps": ["F1"],
                        "exceptions": [],
                        "panels": [],
                    },
                    "copyZh": [{"factId": "F1", "text": "查 MSH-9 耗时 0.50 ms"}],
                    "copyEn": copy_en,
                    "promptZh": '画幅 2:3 竖版\n小机器人指 MSH-9。\n文案=["查 MSH-9 耗时 0.50 ms"]',
                    "promptEn": f'Canvas 2:3 portrait\nSmall robot points to MSH-9.\nCopy={json.dumps([x["text"] for x in copy_en])}',
                }
            )
        # swap_units: 0.50 s and 4 ms
        copy_en = [{"factId": "F1", "text": "MSH-9 0.50 s and 4 ms"}]
        return _responses_ok(
            {
                "blueprint": {
                    "cardType": payload["cardType"],
                    "visualMode": payload["visualMode"],
                    "ratio": ratio,
                    "refIds": ref_ids,
                    "facts": [
                        {
                            "id": "F1",
                            "sourcePairId": pid,
                            "sourceQuote": "核对 MSH-9 耗时 0.50 ms 与 4 s 超时",
                            "claimZh": "MSH-9 耗时 0.50 ms，超时 4 s",
                            "claimEn": "MSH-9 0.50 s and 4 ms",
                            "quantities": [{"value": "0.50", "unit": "ms"}, {"value": "4", "unit": "s"}],
                            "fieldNames": ["MSH-9"],
                        }
                    ],
                    "steps": ["F1"],
                    "exceptions": [],
                    "panels": [],
                },
                "copyZh": [{"factId": "F1", "text": "MSH-9 耗时 0.50 ms 与 4 s"}],
                "copyEn": copy_en,
                "promptZh": '画幅 2:3 竖版\n小机器人。\n文案=["MSH-9 耗时 0.50 ms 与 4 s"]',
                "promptEn": f'Canvas 2:3 portrait\nSmall robot.\nCopy={json.dumps([x["text"] for x in copy_en])}',
            }
        )

    client, _app = _make_app(tmp_path / "neg502", bad_handler)
    art = client.post("/api/articles", json={"text": md, "sourceType": "md"}).json()
    pid = next(n["attrs"]["pairId"] for n in art["document"]["content"] if n.get("type") == "bilingualPair")
    g = client.post(
        f"/api/articles/{art['id']}/groups",
        json={"revision": art["revision"], "pairIds": [pid], "cardType": "info", "note": ""},
    ).json()
    cid = g["cardIds"][0]
    art = g["article"]

    r_prec = client.post(f"/api/articles/{art['id']}/prepare-split-prompts", json={"revision": art["revision"], "cardIds": [cid]})
    assert r_prec.status_code == 502
    assert r_prec.json()["detail"]["code"] == "FACT_QUANTITY_DRIFT"
    assert r_prec.json()["detail"]["cardId"] == cid

    bad_mode["kind"] = "swap"
    r_swap = client.post(f"/api/articles/{art['id']}/prepare-split-prompts", json={"revision": art["revision"], "cardIds": [cid]})
    assert r_swap.status_code == 502
    assert r_swap.json()["detail"]["code"] == "FACT_QUANTITY_DRIFT"

    # locked_copy_items 校验：即使 quantities=[]，丢掉锁定数值 0.50 仍被拦截
    with pytest.raises(SplitValidationError) as exc_info:
        validate_prepare_split_result(
            {
                "blueprint": {
                    "cardType": "info",
                    "visualMode": "inline",
                    "ratio": "2:3",
                    "refIds": ["robot"],
                    "facts": [
                        {
                            "id": "F1",
                            "sourcePairId": pid,
                            "sourceQuote": "核对 MSH-9 耗时 0.50 ms",
                            "claimZh": "核对 MSH-9 耗时极短",
                            "claimEn": "Verify MSH-9 latency is short",
                            "quantities": [],
                            "fieldNames": ["MSH-9"],
                        }
                    ],
                    "steps": ["F1"],
                    "exceptions": [],
                    "panels": [],
                },
                "copyZh": [{"factId": "F1", "text": "查 MSH-9 耗时极短"}],
                "copyEn": [{"factId": "F1", "text": "Verify MSH-9 latency is short"}],
                "promptZh": '画幅 2:3 竖版\n小机器人。\n文案=["查 MSH-9 耗时极短"]',
                "promptEn": 'Canvas 2:3 portrait\nSmall robot.\nCopy=["Verify MSH-9 latency is short"]',
            },
            card_id=cid,
            locked_card_type="info",
            locked_visual_mode="inline",
            locked_ratio="2:3",
            locked_ref_ids=["robot"],
            source_pairs_by_id={
                pid: {
                    "zh": [{"type": "text", "text": "核对 MSH-9 耗时 0.50 ms"}],
                    "en": [{"type": "text", "text": "Verify MSH-9 latency 0.50 ms"}],
                }
            },
            locked_copy_items=[["查 MSH-9 耗时 0.50 ms", "Verify MSH-9 latency 0.50 ms"]],
        )
    assert exc_info.value.code in {"FACT_QUANTITY_DRIFT", "FACT_COVERAGE_INCOMPLETE"}


def test_p2_2_stage3_shared_change_marks_failed_and_single_card_retry(tmp_path: Path) -> None:
    """P2-2: Stage 3 挂起期间修改共享字段（ratio）-> 旧结果丢弃不落库且该卡标 failed（非 done），作业为 partial_failed，单卡重试仅重跑该卡并按最新设计成功。"""
    import time

    entered_c1 = threading.Event()
    release_c1 = threading.Event()
    split_calls_by_ratio: list[tuple[str, str]] = []
    lock = threading.Lock()
    first_round_seen = {"c1": False}

    def handler(req: httpx.Request) -> httpx.Response:
        body = json.loads(req.content.decode("utf-8"))
        schema_name = body["text"]["format"].get("name", "json_object")
        payload = json.loads(body["input"][0]["content"][0]["text"])
        if schema_name == "section_refine":
            return _responses_ok(
                {
                    "titleZh": "P2-2 竞态测试",
                    "titleEn": "P2-2 Race Test",
                    "blocks": [
                        {
                            "sourceIds": [b["id"]],
                            "kind": b["kind"],
                            "zh": b["zh"],
                            "en": "Check MSH-9 latency 0.50 ms." if "MSH-9" in b["zh"] else "Check PID-3 latency 0.80 ms.",
                            "translated": True,
                        }
                        for b in payload["blocks"]
                    ],
                    "warnings": [],
                }
            )
        if schema_name == "full_plan":
            pids = [p["id"] for p in payload["paragraphs"]]
            return _responses_ok(
                {
                    "articleType": "教程",
                    "headingReason": "",
                    "headings": [],
                    "dividerBeforeIds": [],
                    "signatureId": "manuals",
                    "ratioReason": "",
                    "cover": {"type": "cover", "goal": "封面", "roles": ["elder"], "copy": [["P2-2 测试", "P2-2 Test"]]},
                    "groups": [
                        {
                            "sourceIds": [pids[0]],
                            "after": ["", ""],
                            "cards": [{"type": "info", "mode": "inline", "name": "共享变更卡", "goal": "g1", "roles": ["robot"], "copy": [["查 MSH-9 耗时 0.50 ms", "Check MSH-9 latency 0.50 ms"]]}],
                        },
                        {
                            "sourceIds": [pids[1]],
                            "after": ["", ""],
                            "cards": [{"type": "info", "mode": "inline", "name": "正常稳定卡", "goal": "g2", "roles": ["elder"], "copy": [["查 PID-3 耗时 0.80 ms", "Check PID-3 latency 0.80 ms"]]}],
                        },
                    ],
                    "warnings": [],
                }
            )
        if schema_name == "card_prompt":
            return _responses_ok(
                {
                    "summary": "封面",
                    "captionZh": "封面",
                    "captionEn": "Cover",
                    "ratio": "2.35:1",
                    "refIds": ["elder"],
                    "copy": [["P2-2 测试", "P2-2 Test"]],
                    "prompt": "2.35:1 封面",
                    "splitNeeded": False,
                    "splitReason": "",
                    "warnings": [],
                }
            )
        if schema_name == "card_prompt_split":
            src_txt = json.dumps(payload["source"], ensure_ascii=False)
            ratio = payload["locks"]["ratio"]
            is_c1 = "MSH-9" in src_txt
            with lock:
                split_calls_by_ratio.append(("c1" if is_c1 else "c2", ratio))
                if is_c1 and not first_round_seen["c1"]:
                    first_round_seen["c1"] = True
                    wait_this = True
                else:
                    wait_this = False
            if wait_this:
                entered_c1.set()
                release_c1.wait(timeout=30.0)
            if is_c1:
                return _responses_ok(_make_split_card_response(payload, quote="先查 MSH-9 耗时 0.50 ms", field_name="MSH-9", qty_val="0.50"))
            return _responses_ok(_make_split_card_response(payload, quote="再查 PID-3 耗时 0.80 ms", field_name="PID-3", qty_val="0.80"))
        raise AssertionError(f"Unexpected schema: {schema_name}")

    client, app = _make_app(tmp_path / "p22", handler)
    art = client.post(
        "/api/articles",
        json={"text": "# P2-2 竞态测试\n\n先查 `MSH-9` 耗时 0.50 ms。\n\n再查 `PID-3` 耗时 0.80 ms。\n"},
    ).json()
    job = app.state.job_runner.start_auto_layout(art["id"], run_async=True)
    assert entered_c1.wait(timeout=30.0), client.get(f"/api/jobs/{job['id']}").json()

    mid = client.get(f"/api/articles/{art['id']}").json()
    c1 = next(c for c in mid["cards"] if not c["isCover"] and c["name"] == "共享变更卡")
    c2 = next(c for c in mid["cards"] if not c["isCover"] and c["name"] == "正常稳定卡")
    old_ratio = c1["ratio"]
    new_ratio = "3:2" if old_ratio != "3:2" else "1:1"

    # 在 c1 写提示词挂起期间修改共享字段 ratio（触发 shared_plan_version 升级）
    upd = client.patch(
        f"/api/cards/{c1['id']}",
        json={"revision": mid["revision"], "imageLanguage": "zh", "ratio": new_ratio},
    )
    assert upd.status_code == 200, upd.text
    release_c1.set()

    deadline = time.monotonic() + 30.0
    st1: dict[str, Any] | None = None
    while time.monotonic() < deadline:
        st1 = client.get(f"/api/jobs/{job['id']}").json()
        if st1["status"] in ("completed", "partial_failed"):
            break
        time.sleep(0.05)
    assert st1 is not None
    # 旧结果丢弃、c1 标 failed 且提示按最新设计重试、整任务为 partial_failed（非误报 completed）
    assert st1["status"] == "partial_failed", st1
    assert st1["cards"][c1["id"]]["status"] == "failed"
    assert "设计已变更，旧结果未采用，请按最新设计重试" in st1["cards"][c1["id"]]["error"]
    assert st1["cards"][c2["id"]]["status"] == "done"

    after_fail = client.get(f"/api/articles/{art['id']}").json()
    c1_after = next(c for c in after_fail["cards"] if c["id"] == c1["id"])
    assert c1_after["ratio"] == new_ratio
    assert c1_after["splitPromptStatus"]["needsRepair"] is True
    assert not (c1_after.get("variants", {}).get("zh", {}).get("prompt") or "").strip()

    # 单卡重试仅重跑 c1（不重跑 c2），使用最新 new_ratio 落库成功
    c2_calls_before = sum(1 for who, _ in split_calls_by_ratio if who == "c2")
    retry_resp = client.post(
        f"/api/jobs/{job['id']}/retry",
        json={"targetType": "card", "targetId": c1["id"]},
    )
    assert retry_resp.status_code == 200, retry_resp.text

    deadline2 = time.monotonic() + 30.0
    st2: dict[str, Any] | None = None
    while time.monotonic() < deadline2:
        st2 = client.get(f"/api/jobs/{job['id']}").json()
        if st2["status"] in ("completed", "partial_failed"):
            break
        time.sleep(0.05)
    assert st2 is not None and st2["status"] == "completed", st2
    assert st2["cards"][c1["id"]]["status"] == "done"
    assert sum(1 for who, _ in split_calls_by_ratio if who == "c2") == c2_calls_before
    assert any(who == "c1" and r == new_ratio for who, r in split_calls_by_ratio)

    final_art = client.get(f"/api/articles/{art['id']}").json()
    c1_final = next(c for c in final_art["cards"] if c["id"] == c1["id"])
    assert c1_final["splitPromptStatus"]["status"] == "ready"
    assert c1_final["variants"]["zh"]["ratio"] == new_ratio
    assert c1_final["variants"]["en"]["ratio"] == new_ratio


def test_p1_1_patch_article_rejects_restored_or_unknown_figure_group_slot(tmp_path: Path) -> None:
    """P1-1 后端兜底：PATCH /api/articles/{id} 携带已恢复或不存在的 figureGroupSlot 必须返回 409 且不污染数据库。"""
    client, _app = _make_app(tmp_path / "slot_guard", lambda _req: _responses_ok({"ok": True}))
    art = client.post(
        "/api/articles",
        json={"text": "# 槽位防复活\n\n第一段测试正文。\n\nFirst paragraph.\n", "sourceType": "md"},
    ).json()
    pair_id = next(n["attrs"]["pairId"] for n in art["document"]["content"] if n.get("type") == "bilingualPair")

    # 1. 转图创建活跃图组
    grp = client.post(
        f"/api/articles/{art['id']}/groups",
        json={"revision": art["revision"], "pairIds": [pair_id], "cardType": "info", "note": ""},
    ).json()
    art_with_slot = grp["article"]
    group_id = grp["groupId"]
    doc_with_slot = copy.deepcopy(art_with_slot["document"])

    # 活跃图组正常 PATCH 保存应放行（不误伤正常编辑）
    ok_patch = client.patch(
        f"/api/articles/{art['id']}",
        json={"revision": art_with_slot["revision"], "title": "槽位防复活（已编辑）", "document": doc_with_slot},
    )
    assert ok_patch.status_code == 200, ok_patch.text
    art_active = ok_patch.json()

    # 2. 恢复原文后，该 group_id 已变为 restored=1；若客户端误提交旧的 figureGroupSlot，后端必须 409 拦截
    restored = client.post(f"/api/groups/{group_id}/restore", json={"revision": art_active["revision"]}).json()
    bad_revive = client.patch(
        f"/api/articles/{art['id']}",
        json={"revision": restored["revision"], "document": doc_with_slot},
    )
    assert bad_revive.status_code == 409
    assert bad_revive.json()["detail"]["code"] == "INVALID_FIGURE_GROUP_SLOT"
    assert bad_revive.json()["detail"]["groupId"] == group_id

    # 3. 指向完全不存在 groupId 的 figureGroupSlot 也必须 409 拦截
    doc_unknown = copy.deepcopy(restored["document"])
    doc_unknown["content"].append({"type": "figureGroupSlot", "attrs": {"id": "slot_bad", "groupId": "grp_nonexistent"}})
    bad_unknown = client.patch(
        f"/api/articles/{art['id']}",
        json={"revision": restored["revision"], "document": doc_unknown},
    )
    assert bad_unknown.status_code == 409
    assert bad_unknown.json()["detail"]["code"] == "INVALID_FIGURE_GROUP_SLOT"

    # 数据库中文档仍保持恢复后的干净状态
    after = client.get(f"/api/articles/{art['id']}").json()
    assert after["revision"] == restored["revision"]
    assert all(n.get("type") != "figureGroupSlot" for n in after["document"]["content"])


def test_clock_meridiem_quantity_matching():
    """实测回归：英文 1:00 a.m. 不得误杀中文「凌晨 1:00 / 1:00」，但必须拒绝相反时段与错时刻。"""
    from app.ai.split_spec import match_quantities

    q_am = [{"value": "1:00", "unit": "a.m."}]
    # 正向：中文允许「凌晨 1:00」或句首交代时段后的「1:00」，英文支持 a.m./AM 及区间尾缀
    assert match_quantities(q_am, "第一遍凌晨 1:00 到 1:59", "zh")[0] is True
    assert match_quantities(q_am, "时钟走到 2:00 会被拨回 1:00", "zh")[0] is True
    assert match_quantities(q_am, "clocks go back from 2:00 a.m. to 1:00 a.m.", "en")[0] is True
    assert match_quantities(q_am, "First 1:00–1:59 a.m. happens twice", "en")[0] is True
    assert match_quantities(
        [{"value": "1:00", "unit": "a.m."}, {"value": "1:59", "unit": "a.m."}],
        "First 1:00–1:59 a.m. happens twice",
        "en",
    )[0] is True
    # 负向：相反时段与错误时刻仍严格拦截
    assert match_quantities(q_am, "下午 1:00 开始记录", "zh")[0] is False
    assert match_quantities(q_am, "1:00 p.m. rollback", "en")[0] is False
    assert match_quantities(q_am, "2:00 a.m. rollback", "en")[0] is False
    assert match_quantities(q_am, "11:00 a.m. rollback", "en")[0] is False
    assert match_quantities(q_am, "1:00 rollback without meridiem", "en")[0] is False
