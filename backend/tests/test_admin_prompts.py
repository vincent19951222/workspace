"""Admin 提示词配置管理（SQLite 覆盖、版本历史、回滚、恢复默认与流水线即时生效）验收测试。"""

from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any, Callable

import httpx
import pytest
from fastapi.testclient import TestClient

from app.ai.client import OpenAIResponsesClient
from app.ai.prompts_loader import compose_instructions
from app.config import load_settings
from app.main import create_app
from app.prompt_service import PROMPTS_DIR


def _responses_ok(obj: dict[str, Any]) -> httpx.Response:
    return httpx.Response(
        200,
        json={
            "id": "resp_prompt_test",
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


def _make_test_app(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    handler: Callable[[httpx.Request], httpx.Response] | None = None,
) -> tuple[TestClient, Any]:
    monkeypatch.setenv("WORKBENCH_TEAM_PASSCODE", "")
    monkeypatch.setenv("WORKBENCH_REQUIRE_AUTH", "0")
    monkeypatch.setenv("WORKBENCH_ADMIN_PASSCODE", "admin-prompt-secret")
    monkeypatch.setenv("AI_PROVIDER", "openai-responses")
    monkeypatch.setenv("AI_BASE_URL", "https://mock-openai.local/v1")
    monkeypatch.setenv("AI_MODEL", "gpt-5-mini-test")
    monkeypatch.setenv("AI_API_KEY", "sk-mock-secret-key-888")
    settings = load_settings(data_dir_override=tmp_path / "data")
    transport = httpx.MockTransport(handler or (lambda _req: _responses_ok({"ok": True})))
    app = create_app(
        settings_override=settings,
        ai_client_factory=lambda: OpenAIResponsesClient(settings, transport=transport, sleep_fn=lambda _: None),
    )
    return TestClient(app), app


def test_admin_prompts_require_admin_auth(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    client, _ = _make_test_app(tmp_path, monkeypatch)

    assert client.get("/api/admin/prompts").status_code == 403
    assert client.put("/api/admin/prompts/system", json={"content": "test"}).status_code == 403
    assert client.post("/api/admin/prompts/system/reset").status_code == 403
    assert client.get("/api/admin/prompts/system/history").status_code == 403
    assert client.post("/api/admin/prompts/system/rollback", json={"historyId": "ph_1"}).status_code == 403

    login = client.post("/api/auth/admin/login", json={"passcode": "admin-prompt-secret"})
    assert login.status_code == 200

    res = client.get("/api/admin/prompts")
    assert res.status_code == 200
    data = res.json()
    assert data["totalCount"] == 16
    assert data["customizedCount"] == 0
    keys = [item["key"] for item in data["items"]]
    assert keys[:7] == ["system", "section_refine", "prose_fix", "full_plan", "plan_review", "card_prompt", "card_revise"]
    assert "card_prompt_split" in keys
    assert "card_revise_split" in keys
    assert "card_rule_cover" in keys
    assert "card_rule_comic" in keys


def test_admin_prompts_crud_history_rollback_and_reset(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    client, app = _make_test_app(tmp_path, monkeypatch)
    assert client.post("/api/auth/admin/login", json={"passcode": "admin-prompt-secret"}).status_code == 200

    baseline_file = (PROMPTS_DIR / "section_refine.txt").read_text(encoding="utf-8").strip()

    # 未知 key 与空白内容均返回明确错误
    assert client.put("/api/admin/prompts/unknown_key", json={"content": "abc"}).status_code == 404
    assert client.put("/api/admin/prompts/section_refine", json={"content": "   "}).status_code == 400

    # 保存第 1 版自定义提示词
    v1_text = baseline_file + "\n额外要求：测试自定义版本 V1。"
    r1 = client.put(
        "/api/admin/prompts/section_refine",
        json={"content": v1_text, "note": "首轮收紧短段"},
    )
    assert r1.status_code == 200
    body1 = r1.json()
    assert body1["item"]["isCustomized"] is True
    assert body1["item"]["currentContent"] == v1_text
    assert body1["item"]["defaultContent"] == baseline_file
    assert body1["item"]["note"] == "首轮收紧短段"
    assert len(body1["history"]) == 1
    v1_history_id = body1["history"][0]["id"]

    # 磁盘默认文件保持纯净不被覆写
    assert (PROMPTS_DIR / "section_refine.txt").read_text(encoding="utf-8").strip() == baseline_file

    # compose_instructions 传入 db 时立即生效，未传 db 时回退文件基线
    assert "测试自定义版本 V1" in compose_instructions("section_refine.txt", db=app.state.db)
    assert "测试自定义版本 V1" not in compose_instructions("section_refine.txt")

    # 保存第 2 版自定义提示词
    v2_text = baseline_file + "\n额外要求：测试自定义版本 V2。"
    r2 = client.put(
        "/api/admin/prompts/section_refine",
        json={"content": v2_text, "note": "第二轮优化"},
    )
    assert r2.status_code == 200
    assert "测试自定义版本 V2" in compose_instructions("section_refine.txt", db=app.state.db)
    assert len(r2.json()["history"]) == 2

    # 回滚至第 1 版
    rb = client.post(
        "/api/admin/prompts/section_refine/rollback",
        json={"historyId": v1_history_id},
    )
    assert rb.status_code == 200
    assert rb.json()["item"]["currentContent"] == v1_text
    assert rb.json()["history"][0]["action"] == "rollback"
    assert "测试自定义版本 V1" in compose_instructions("section_refine.txt", db=app.state.db)

    # 一键恢复系统默认
    rst = client.post("/api/admin/prompts/section_refine/reset")
    assert rst.status_code == 200
    assert rst.json()["item"]["isCustomized"] is False
    assert rst.json()["item"]["currentContent"] == baseline_file
    assert rst.json()["history"][0]["action"] == "reset"
    assert "测试自定义版本 V1" not in compose_instructions("section_refine.txt", db=app.state.db)


def test_pipeline_uses_admin_prompt_overrides_immediately(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """确认 Admin 修改 system、section_refine 与 card_rule_cover 后，新触发的流水线实际发给模型的 instructions 立即生效。"""
    seen_instructions: dict[str, list[str]] = {}

    def handler(req: httpx.Request) -> httpx.Response:
        body = json.loads(req.content.decode("utf-8"))
        schema_name = body["text"]["format"].get("name", "json_object")
        seen_instructions.setdefault(schema_name, []).append(body["instructions"])
        payload = json.loads(body["input"][0]["content"][0]["text"])

        if schema_name == "section_refine":
            blocks = []
            for b in payload["blocks"]:
                blocks.append(
                    {
                        "sourceIds": [b["id"]],
                        "kind": b["kind"],
                        "zh": b["zh"],
                        "en": f"EN: {b['zh']}",
                        "translated": True,
                    }
                )
            return _responses_ok(
                {"titleZh": "接口排查记录", "titleEn": "Interface Check", "blocks": blocks, "warnings": []}
            )
        if schema_name == "full_plan":
            first_pair = payload["paragraphs"][0]["id"]
            return _responses_ok(
                {
                    "cover": {
                        "type": "cover",
                        "goal": "展示日志排查",
                        "roles": ["robot"],
                        "copy": [["读懂接口日志", "Reading interface logs"]],
                    },
                    "groups": [
                        {
                            "sourceIds": [first_pair],
                            "after": ["核对字段顺序。", "Check field order."],
                            "cards": [
                                {
                                    "type": "info",
                                    "name": "字段定位卡",
                                    "goal": "解释空字段占位",
                                    "roles": ["robot"],
                                    "copy": [["空字段占位", "Empty fields count"]],
                                }
                            ],
                        }
                    ],
                    "warnings": [],
                }
            )
        if schema_name == "card_prompt":
            is_cover = payload["card"]["type"] == "cover"
            return _responses_ok(
                {
                    "summary": "封面示意" if is_cover else "知识卡示意",
                    "captionZh": "封面" if is_cover else "空字段占位示意",
                    "captionEn": "Cover" if is_cover else "Empty fields diagram",
                    "ratio": "16:9" if is_cover else "2:3",
                    "refIds": ["robot"],
                    "copy": [["空字段占位", "Empty fields count"]],
                    "prompt": "暖白底细线手绘，小机器人指向三个等宽格子。",
                    "splitNeeded": False,
                    "splitReason": "",
                    "warnings": [],
                }
            )
        return _responses_ok({"ok": True})

    client, _ = _make_test_app(tmp_path, monkeypatch, handler=handler)
    assert client.post("/api/auth/admin/login", json={"passcode": "admin-prompt-secret"}).status_code == 200

    # 在后台同时自定义 system、section_refine 与 card_rule_cover
    assert (
        client.put(
            "/api/admin/prompts/system",
            json={"content": (PROMPTS_DIR / "system.txt").read_text(encoding="utf-8") + "\n[CUSTOM_SYSTEM_MARKER]"},
        ).status_code
        == 200
    )
    assert (
        client.put(
            "/api/admin/prompts/card_rule_cover",
            json={"content": "2.35:1 头图，[CUSTOM_COVER_RULE_MARKER]，留足安全区。"},
        ).status_code
        == 200
    )

    art = client.post(
        "/api/articles",
        json={"text": "# 接口排查记录\n\n核对报文字段时，空字段也要数位置，否则后面整行都会错位。", "readingLayout": "paired"},
    ).json()
    job = client.post(f"/api/articles/{art['id']}/auto-layout").json()

    deadline = time.monotonic() + 30.0
    last_st: dict[str, Any] | None = None
    while time.monotonic() < deadline:
        st = client.get(f"/api/jobs/{job['id']}").json()
        last_st = st
        if st["status"] in {"completed", "partial_failed", "cancelled"}:
            assert st["status"] == "completed", st
            break
        time.sleep(0.05)
    else:
        pytest.fail(f"auto-layout job {job['id']} did not finish within 30s; last status={last_st}")

    assert any("[CUSTOM_SYSTEM_MARKER]" in txt for txt in seen_instructions.get("section_refine", []))
    assert any("[CUSTOM_SYSTEM_MARKER]" in txt for txt in seen_instructions.get("full_plan", []))
    assert any(
        "[CUSTOM_SYSTEM_MARKER]" in txt and "[CUSTOM_COVER_RULE_MARKER]" in txt
        for txt in seen_instructions.get("card_prompt", [])
    )


def test_split_pipeline_uses_split_prompt_and_cover_rule(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """默认新建的先中后英稿：正文卡只命中 card_prompt_split（不受旧 system/card_prompt 覆盖污染），封面仍命中原封面规则。"""
    seen_instructions: dict[str, list[str]] = {}

    def handler(req: httpx.Request) -> httpx.Response:
        body = json.loads(req.content.decode("utf-8"))
        schema_name = body["text"]["format"].get("name", "json_object")
        seen_instructions.setdefault(schema_name, []).append(body["instructions"])
        payload = json.loads(body["input"][0]["content"][0]["text"])

        if schema_name == "section_refine":
            blocks = [
                {"sourceIds": [b["id"]], "kind": b["kind"], "zh": b["zh"], "en": "Check MSH-9 latency 0.50 ms.", "translated": True}
                for b in payload["blocks"]
            ]
            return _responses_ok({"titleZh": "接口排查记录", "titleEn": "Interface Check", "blocks": blocks, "warnings": []})
        if schema_name == "full_plan":
            first_pair = payload["paragraphs"][0]["id"]
            return _responses_ok(
                {
                    "cover": {"type": "cover", "goal": "展示日志排查", "roles": ["robot"], "copy": [["读懂接口日志", "Reading interface logs"]]},
                    "groups": [
                        {
                            "sourceIds": [first_pair],
                            "after": ["核对字段顺序。", "Check field order."],
                            "cards": [
                                {
                                    "type": "info",
                                    "name": "字段定位卡",
                                    "goal": "解释 MSH-9 耗时",
                                    "roles": ["robot"],
                                    "copy": [["查 MSH-9 耗时 0.50 ms", "Check MSH-9 latency 0.50 ms"]],
                                }
                            ],
                        }
                    ],
                    "warnings": [],
                }
            )
        if schema_name == "card_prompt":
            assert payload["card"]["type"] == "cover"
            return _responses_ok(
                {
                    "summary": "封面示意",
                    "captionZh": "封面",
                    "captionEn": "Cover",
                    "ratio": "16:9",
                    "refIds": ["robot"],
                    "copy": [["读懂接口日志", "Reading interface logs"]],
                    "prompt": "暖白底细线手绘封面，小机器人站在工作台前。",
                    "splitNeeded": False,
                    "splitReason": "",
                    "warnings": [],
                }
            )
        if schema_name == "card_prompt_split":
            src_pair = payload["source"][0]
            pid = src_pair["pairId"]
            return _responses_ok(
                {
                    "blueprint": {
                        "cardType": payload["cardType"],
                        "visualMode": payload["visualMode"],
                        "ratio": payload["locks"]["ratio"],
                        "refIds": payload["locks"]["refIds"],
                        "facts": [
                            {
                                "id": "F1",
                                "sourcePairId": pid,
                                "sourceQuote": "核对 MSH-9 耗时 0.50 ms",
                                "claimZh": "核对 MSH-9 耗时 0.50 ms",
                                "claimEn": "Check MSH-9 latency 0.50 ms",
                                "quantities": [{"value": "0.50", "unit": "ms"}],
                                "fieldNames": ["MSH-9"],
                            }
                        ],
                        "steps": ["F1"],
                        "exceptions": [],
                        "panels": [],
                    },
                    "copyZh": [{"factId": "F1", "text": "查 MSH-9 耗时 0.50 ms"}],
                    "copyEn": [{"factId": "F1", "text": "Check MSH-9 latency 0.50 ms"}],
                    "promptZh": '画幅 2:3 竖版\n小机器人指向 MSH-9 耗时 0.50 ms。\n文案=["查 MSH-9 耗时 0.50 ms"]',
                    "promptEn": 'Canvas 2:3 portrait\nSmall robot points to MSH-9 latency 0.50 ms.\nCopy=["Check MSH-9 latency 0.50 ms"]',
                }
            )
        return _responses_ok({"ok": True})

    client, _ = _make_test_app(tmp_path, monkeypatch, handler=handler)
    assert client.post("/api/auth/admin/login", json={"passcode": "admin-prompt-secret"}).status_code == 200
    assert (
        client.put(
            "/api/admin/prompts/system",
            json={"content": (PROMPTS_DIR / "system.txt").read_text(encoding="utf-8") + "\n[CUSTOM_SYSTEM_MARKER]"},
        ).status_code
        == 200
    )
    assert (
        client.put(
            "/api/admin/prompts/card_rule_cover",
            json={"content": "2.35:1 头图，[CUSTOM_COVER_RULE_MARKER]，留足安全区。"},
        ).status_code
        == 200
    )
    assert (
        client.put(
            "/api/admin/prompts/card_prompt_split",
            json={"content": (PROMPTS_DIR / "card_prompt_split.txt").read_text(encoding="utf-8") + "\n[CUSTOM_SPLIT_MARKER]"},
        ).status_code
        == 200
    )

    art = client.post(
        "/api/articles",
        json={"text": "# 接口排查记录\n\n核对 MSH-9 耗时 0.50 ms，确认字段位置不错位。"},
    ).json()
    assert art["readingLayout"] == "zh_then_en"
    job = client.post(f"/api/articles/{art['id']}/auto-layout").json()

    deadline = time.monotonic() + 30.0
    last_st: dict[str, Any] | None = None
    while time.monotonic() < deadline:
        st = client.get(f"/api/jobs/{job['id']}").json()
        last_st = st
        if st["status"] in {"completed", "partial_failed", "cancelled"}:
            assert st["status"] == "completed", st
            break
        time.sleep(0.05)
    else:
        pytest.fail(f"split auto-layout job {job['id']} did not finish within 30s; last status={last_st}")

    # 封面走旧 card_prompt + system + card_rule_cover；正文卡仅走 card_prompt_split 且不受 system 污染
    assert len(seen_instructions.get("card_prompt", [])) == 1
    assert "[CUSTOM_SYSTEM_MARKER]" in seen_instructions["card_prompt"][0]
    assert "[CUSTOM_COVER_RULE_MARKER]" in seen_instructions["card_prompt"][0]
    assert len(seen_instructions.get("card_prompt_split", [])) == 1
    assert "[CUSTOM_SPLIT_MARKER]" in seen_instructions["card_prompt_split"][0]
    assert "[CUSTOM_SYSTEM_MARKER]" not in seen_instructions["card_prompt_split"][0]
