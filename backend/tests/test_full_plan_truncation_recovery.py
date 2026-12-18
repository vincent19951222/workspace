"""回归测试：长文 full_plan 截断自动恢复、网关 8K 上限兼容、原稿文风提醒去重。"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import httpx

from app.ai.client import OpenAIResponsesClient
from app.config import Settings, TextModelProfile
from app.db import Database
from app.jobs.pipeline import AIJobRunner


def _make_settings(tmp_path: Path, profile: TextModelProfile) -> Settings:
    return Settings(
        repo_root=tmp_path,
        data_dir=tmp_path / "data",
        db_path=tmp_path / "data" / "test.db",
        assets_dir=tmp_path / "data" / "assets",
        logs_dir=tmp_path / "logs",
        default_author="HIT 扫地僧",
        team_passcode="",
        admin_passcode="",
        session_secret="test-secret",
        require_team_auth=False,
        cookie_secure=False,
        ai_provider=profile.provider,
        ai_base_url=profile.base_url,
        ai_model=profile.model,
        ai_api_key=profile.api_key,
        ai_timeout_seconds=profile.timeout_seconds,
        ai_json_mode=profile.json_mode,
        ai_image_model="",
        ai_image_quality="high",
        ai_image_input_fidelity="high",
        ai_image_timeout_seconds=120.0,
        wechat_app_id="",
        wechat_app_secret="",
        ai_default_text_profile=profile.id,
        text_profiles=(profile,),
    )


def test_call_json_recovers_from_truncation_by_dropping_reasoning_effort(tmp_path: Path) -> None:
    """长文 full_plan 在 reasoning=low 下被 max_output_tokens 截断时，自动降级为 effort=none 并成功。"""
    profile = TextModelProfile(
        id="deepseek",
        label="DeepSeek Flash",
        provider="deepseek-responses",
        base_url="https://api.example.com/v1",
        model="deepseek-flash",
        api_key="sk-test-secret-key",
        json_mode="json_object",
        reasoning_effort="auto",
        timeout_seconds=90.0,
        supports_reasoning_effort=True,
    )
    settings = _make_settings(tmp_path, profile)
    seen: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        seen.append(body)
        # 第一次以 low 思考请求时模拟 max_output_tokens 截断
        if body.get("reasoning", {}).get("effort") == "low":
            return httpx.Response(
                200,
                json={
                    "status": "incomplete",
                    "incomplete_details": {"reason": "max_output_tokens"},
                    "output": [],
                },
            )
        # 降级 effort=none 后直接返回完整 JSON
        return httpx.Response(
            200,
            json={
                "status": "completed",
                "output_text": json.dumps({"ok": True, "plan": "compact"}),
            },
        )

    client = OpenAIResponsesClient(
        settings,
        profile=profile,
        transport=httpx.MockTransport(handler),
        sleep_fn=lambda _: None,
    )
    res = client.call_json(
        instructions="Return JSON",
        payload={"paragraphs": list(range(120))},
        schema_name="full_plan",
        json_schema={"type": "object"},
        max_output_tokens=12288,
        retry_on_truncate=True,
    )
    assert res == {"ok": True, "plan": "compact"}
    assert len(seen) == 2
    assert seen[0]["reasoning"] == {"effort": "low"}
    assert seen[0]["max_output_tokens"] == 16384
    assert seen[1]["reasoning"] == {"effort": "none"}


def test_call_json_clamps_max_tokens_to_8k_when_gateway_rejects_large_budget(tmp_path: Path) -> None:
    """上游网关限制 max_output_tokens <= 8192 返回 400 时，自动降回 8192；再截断时关闭思考重试成功。"""
    profile = TextModelProfile(
        id="deepseek",
        label="DeepSeek Flash",
        provider="deepseek-responses",
        base_url="https://api.example.com/v1",
        model="deepseek-flash",
        api_key="sk-test-secret-key",
        json_mode="json_object",
        reasoning_effort="auto",
        timeout_seconds=90.0,
        supports_reasoning_effort=True,
    )
    settings = _make_settings(tmp_path, profile)
    seen: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        seen.append(body)
        if body["max_output_tokens"] > 8192:
            return httpx.Response(400, json={"error": {"message": "max_output_tokens must be <= 8192"}})
        if body.get("reasoning", {}).get("effort") == "low":
            return httpx.Response(
                200,
                json={"status": "incomplete", "incomplete_details": {"reason": "max_output_tokens"}},
            )
        return httpx.Response(200, json={"status": "completed", "output_text": '{"ok": true}'})

    client = OpenAIResponsesClient(
        settings,
        profile=profile,
        transport=httpx.MockTransport(handler),
        sleep_fn=lambda _: None,
    )
    res = client.call_json(
        instructions="Return JSON",
        payload={"long": True},
        schema_name="full_plan",
        json_schema={"type": "object"},
        max_output_tokens=12288,
        retry_on_truncate=True,
    )
    assert res == {"ok": True}
    assert len(seen) == 3
    assert seen[0]["max_output_tokens"] == 16384
    assert seen[1]["max_output_tokens"] == 8192
    assert seen[1]["reasoning"] == {"effort": "low"}
    assert seen[2]["max_output_tokens"] == 8192
    assert seen[2]["reasoning"] == {"effort": "none"}


def test_preexisting_prose_notes_are_deduplicated_per_chunk(tmp_path: Path) -> None:
    """原稿多处冒号生成的汇总提醒只挂载一次，不再重复渲染多条相同横幅。"""
    profile = TextModelProfile(
        id="openai",
        label="Test",
        provider="openai-responses",
        base_url="https://api.example.com/v1",
        model="gpt-5-mini",
        api_key="sk-test",
        json_mode="json_object",
    )
    settings = _make_settings(tmp_path, profile)
    settings.ensure_dirs()
    db = Database(settings.db_path)
    runner = AIJobRunner(db, settings)
    client = OpenAIResponsesClient(settings, profile=profile)

    orig_items = [
        {"id": "p_1", "protected": False, "zh": "第一句示例：这里是测试一。"},
        {"id": "p_2", "protected": False, "zh": "第二句示例：这里是测试二。"},
        {"id": "p_3", "protected": False, "zh": "第三句示例：这里是测试三。"},
    ]
    refined_blocks = [
        {"sourceIds": ["p_1"], "kind": "paragraph", "zh": "第一句示例：这里是测试一。", "en": "Test 1.", "translated": True},
        {"sourceIds": ["p_2"], "kind": "paragraph", "zh": "第二句示例：这里是测试二。", "en": "Test 2.", "translated": True},
        {"sourceIds": ["p_3"], "kind": "paragraph", "zh": "第三句示例：这里是测试三。", "en": "Test 3.", "translated": True},
    ]

    _, prose_notes, _ = runner._run_prose_check_and_single_fix(
        client=client,
        orig_items=orig_items,
        refined_blocks=refined_blocks,
    )
    colon_msgs = [n["msg"] for n in prose_notes.values() if "冒号" in n.get("msg", "")]
    assert len(colon_msgs) <= 1
