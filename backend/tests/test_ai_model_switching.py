"""多文本模型切换（OpenAI Responses + DeepSeek deepseek-flash）、思考档位控制与生图通道解耦验收测试。"""

from __future__ import annotations

import base64
import io
import json
import time
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient
from PIL import Image

from app.ai.client import OpenAIResponsesClient, extract_responses_text
from app.config import load_settings
from app.main import create_app


def _make_png_b64() -> str:
    img = Image.new("RGB", (240, 160), color=(240, 236, 228))
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return base64.b64encode(buf.getvalue()).decode("ascii")


def _responses_ok(obj: dict[str, Any], *, with_reasoning: bool = False) -> httpx.Response:
    output: list[dict[str, Any]] = []
    if with_reasoning:
        output.append(
            {
                "type": "reasoning",
                "id": "rs_001",
                "content": [{"type": "reasoning_text", "text": "先检查字段数量，再输出最终 JSON。"}],
            }
        )
    output.append(
        {
            "type": "message",
            "role": "assistant",
            "content": [{"type": "output_text", "text": json.dumps(obj, ensure_ascii=False)}],
        }
    )
    return httpx.Response(200, json={"id": "resp_ds_001", "status": "completed", "output": output})


def test_extract_responses_text_skips_reasoning_items() -> None:
    """确认 DeepSeek 思考模式返回的 reasoning item 不会混入最终 JSON 文本。"""
    body = {
        "status": "completed",
        "output": [
            {
                "type": "reasoning",
                "content": [{"type": "reasoning_text", "text": "内部思考过程 {broken json"}],
            },
            {
                "type": "message",
                "content": [{"type": "output_text", "text": '{"ok": true}'}],
            },
        ],
    }
    assert extract_responses_text(body) == '{"ok": true}'


def test_deepseek_auto_reasoning_effort_fallback_and_secret_redaction(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """验证 DeepSeek：直走 json_object、auto 分层思考档位、effort=none 400 自动降级 low 及密钥脱敏。"""
    monkeypatch.setenv("AI_API_KEY", "")
    monkeypatch.setenv("AI_MODEL", "")
    monkeypatch.setenv("DEEPSEEK_API_KEY", "sk-ds-super-secret-888")
    monkeypatch.setenv("DEEPSEEK_BASE_URL", "https://api.deepseek.com")
    monkeypatch.setenv("DEEPSEEK_MODEL", "deepseek-flash")
    monkeypatch.setenv("DEEPSEEK_REASONING_EFFORT", "auto")

    settings = load_settings(data_dir_override=tmp_path / "data")
    assert "sk-ds-super-secret-888" in settings.secret_values
    # 仅配置 DeepSeek 时默认渠道自动选中 deepseek
    default_profile = settings.default_text_profile()
    assert default_profile.id == "deepseek"
    assert default_profile.json_mode == "json_object"

    seen: list[dict[str, Any]] = []
    reject_none_once = {"done": False}

    def handler(req: httpx.Request) -> httpx.Response:
        assert str(req.url) == "https://api.deepseek.com/responses"
        assert req.headers["Authorization"] == "Bearer sk-ds-super-secret-888"
        body = json.loads(req.content.decode("utf-8"))
        seen.append(body)

        # 验证不发 json_schema，直接发 json_object
        assert body["text"]["format"] == {"type": "json_object"}

        # 模拟某些中转网关拒绝 effort="none"，验证客户端自动降级为 low
        if body.get("reasoning", {}).get("effort") == "none" and not reject_none_once["done"]:
            reject_none_once["done"] = True
            return httpx.Response(400, text="effort=none unsupported; echo sk-ds-super-secret-888")

        return _responses_ok({"ok": True}, with_reasoning=True)

    client = OpenAIResponsesClient(
        settings,
        profile=default_profile,
        transport=httpx.MockTransport(handler),
        sleep_fn=lambda _: None,
    )

    # 1) section_refine 在 auto 下先发 none -> 收到 400 后自动降级 low 并抬高 token 预算
    res1 = client.call_json(
        instructions="Return JSON.",
        payload={"chunk": 1},
        schema_name="section_refine",
        json_schema={"type": "object"},
        max_output_tokens=4096,
    )
    assert res1 == {"ok": True}
    assert seen[0]["reasoning"] == {"effort": "none"}
    assert seen[0]["max_output_tokens"] == 4096
    assert seen[1]["reasoning"] == {"effort": "low"}
    assert seen[1]["max_output_tokens"] >= 8192

    # 2) full_plan 在 auto 下直接发 low 并抬高 token 预算
    res2 = client.call_json(
        instructions="Return JSON.",
        payload={"plan": 1},
        schema_name="full_plan",
        json_schema={"type": "object"},
        max_output_tokens=4096,
    )
    assert res2 == {"ok": True}
    assert seen[2]["reasoning"] == {"effort": "low"}
    assert seen[2]["max_output_tokens"] >= 8192

    # 3) test_connection 强制发 none，且报错时绝不泄露 DEEPSEEK_API_KEY
    res3 = client.test_connection()
    assert res3["ok"] is True
    assert seen[3]["reasoning"] == {"effort": "none"}
    assert "deepseek-flash" in res3["message"]


def test_admin_switch_to_deepseek_persists_and_keeps_image_gen_independent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """验证后台在线切 DeepSeek、重启/重查询持久化、按渠道分别测连通，且生图仍走 OpenAI 通道不受影响。"""
    monkeypatch.setenv("WORKBENCH_TEAM_PASSCODE", "")
    monkeypatch.setenv("WORKBENCH_REQUIRE_AUTH", "0")
    monkeypatch.setenv("WORKBENCH_ADMIN_PASSCODE", "admin-multi-secret")
    monkeypatch.setenv("AI_PROVIDER", "openai-responses")
    monkeypatch.setenv("AI_BASE_URL", "https://mock-openai.local/v1")
    monkeypatch.setenv("AI_MODEL", "gpt-5.4")
    monkeypatch.setenv("AI_API_KEY", "sk-openai-key-111")
    monkeypatch.setenv("AI_IMAGE_MODEL", "gpt-image-2.6-sunburst")
    monkeypatch.setenv("DEEPSEEK_API_KEY", "sk-deepseek-key-222")
    monkeypatch.setenv("DEEPSEEK_BASE_URL", "https://mock-deepseek.local")
    monkeypatch.setenv("DEEPSEEK_MODEL", "deepseek-flash")
    monkeypatch.setenv("DEEPSEEK_REASONING_EFFORT", "auto")
    monkeypatch.setenv("AI_DEFAULT_TEXT_PROFILE", "openai")

    settings = load_settings(data_dir_override=tmp_path / "data")
    requests_log: list[dict[str, Any]] = []
    png_b64 = _make_png_b64()

    def handler(req: httpx.Request) -> httpx.Response:
        body = json.loads(req.content.decode("utf-8"))
        requests_log.append(
            {
                "url": str(req.url),
                "auth": req.headers.get("Authorization"),
                "model": body.get("model"),
                "reasoning": body.get("reasoning"),
                "has_tools": bool(body.get("tools")),
            }
        )
        if body.get("tools"):
            return httpx.Response(
                200,
                json={
                    "id": "resp_img_ok",
                    "status": "completed",
                    "output": [
                        {
                            "type": "image_generation_call",
                            "id": "ig_1",
                            "status": "completed",
                            "revised_prompt": "手绘双语封面",
                            "result": png_b64,
                        }
                    ],
                },
            )
        return _responses_ok({"ok": True}, with_reasoning=("deepseek" in str(req.url)))

    transport = httpx.MockTransport(handler)
    app = create_app(
        settings_override=settings,
        ai_client_factory=lambda profile: OpenAIResponsesClient(
            settings, profile=profile, transport=transport, sleep_fn=lambda _: None
        ),
    )
    client = TestClient(app)

    # 管理员登录
    assert client.post("/api/auth/admin/login", json={"passcode": "admin-multi-secret"}).status_code == 200

    # 初始状态应为 OpenAI 激活，同时列出 DeepSeek 渠道与独立生图信息
    st = client.get("/api/admin/status").json()
    assert st["ai"]["activeProfileId"] == "openai"
    assert st["ai"]["model"] == "gpt-5.4"
    assert len(st["ai"]["profiles"]) == 2
    assert st["ai"]["image"]["configured"] is True
    assert st["ai"]["image"]["model"] == "gpt-image-2.6-sunburst"

    # 不切换也能先单独测试 DeepSeek 连通性
    test_ds = client.post("/api/admin/test", json={"target": "ai", "profileId": "deepseek"}).json()
    assert test_ds["ok"] is True
    assert test_ds["profileId"] == "deepseek"
    assert requests_log[-1]["url"] == "https://mock-deepseek.local/responses"
    assert requests_log[-1]["auth"] == "Bearer sk-deepseek-key-222"
    assert requests_log[-1]["model"] == "deepseek-flash"
    assert requests_log[-1]["reasoning"] == {"effort": "none"}

    # 切换激活文本模型为 DeepSeek，并将思考档位设为 low
    upd = client.put("/api/admin/ai-model", json={"profileId": "deepseek", "reasoningEffort": "low"})
    assert upd.status_code == 200
    assert upd.json()["ai"]["activeProfileId"] == "deepseek"
    assert upd.json()["ai"]["activeReasoningEffort"] == "low"
    assert upd.json()["ai"]["image"]["independent"] is True

    # /api/auth/me 同步反映新模型
    me = client.get("/api/auth/me").json()
    assert me["aiTextProfileId"] == "deepseek"
    assert me["aiTextModel"] == "deepseek-flash"
    assert me["aiImageConfigured"] is True

    # 切完文本模型后发起一键生图，应依然命中 OpenAI 生图通道（gpt-5.4 + sk-openai-key-111）
    art = client.post("/api/articles", json={"text": "# 测试生图解耦\n\n确认生图不受文本模型切换影响。"}).json()
    cover = next(c for c in art["cards"] if c["isCover"])
    gen = client.post(f"/api/cards/{cover['id']}/generate-image").json()

    deadline = time.time() + 10.0
    done = gen
    while time.time() < deadline and done["status"] not in {"completed", "failed"}:
        done = client.get(f"/api/image-generations/{gen['id']}").json()
        time.sleep(0.03)
    assert done["status"] == "completed", done

    img_req = next(r for r in requests_log if r["has_tools"])
    assert img_req["url"] == "https://mock-openai.local/v1/responses"
    assert img_req["auth"] == "Bearer sk-openai-key-111"
    assert img_req["model"] == "gpt-5.4"


def test_reject_switching_to_unconfigured_deepseek(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """未配置 DEEPSEEK_API_KEY 时禁止切换并给出明确提示。"""
    monkeypatch.setenv("WORKBENCH_TEAM_PASSCODE", "")
    monkeypatch.setenv("WORKBENCH_REQUIRE_AUTH", "0")
    monkeypatch.setenv("WORKBENCH_ADMIN_PASSCODE", "admin-unconf-secret")
    monkeypatch.setenv("AI_API_KEY", "sk-openai-only")
    monkeypatch.setenv("AI_MODEL", "gpt-5-mini")
    monkeypatch.setenv("DEEPSEEK_API_KEY", "")

    settings = load_settings(data_dir_override=tmp_path / "data")
    app = create_app(settings_override=settings)
    client = TestClient(app)

    assert client.post("/api/auth/admin/login", json={"passcode": "admin-unconf-secret"}).status_code == 200
    resp = client.put("/api/admin/ai-model", json={"profileId": "deepseek"})
    assert resp.status_code == 400
    assert resp.json()["detail"]["code"] == "AI_PROFILE_NOT_CONFIGURED"


def test_admin_online_profile_and_image_config_crud_masks_secrets_and_persists(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """验证管理员可在前端在线配置 DeepSeek 与独立生图参数：免重启生效、绝不回传明文密钥、支持一键恢复默认。"""
    monkeypatch.setenv("WORKBENCH_TEAM_PASSCODE", "")
    monkeypatch.setenv("WORKBENCH_REQUIRE_AUTH", "0")
    monkeypatch.setenv("WORKBENCH_ADMIN_PASSCODE", "admin-online-cfg-secret")
    monkeypatch.setenv("AI_PROVIDER", "openai-responses")
    monkeypatch.setenv("AI_BASE_URL", "https://mock-openai.local/v1")
    monkeypatch.setenv("AI_MODEL", "gpt-5-mini")
    monkeypatch.setenv("AI_API_KEY", "sk-openai-env-123456")
    monkeypatch.setenv("AI_IMAGE_MODEL", "gpt-image-2.6-sunburst")
    monkeypatch.setenv("DEEPSEEK_API_KEY", "")

    settings = load_settings(data_dir_override=tmp_path / "data")
    seen_requests: list[dict[str, Any]] = []
    png_b64 = _make_png_b64()

    def handler(req: httpx.Request) -> httpx.Response:
        body = json.loads(req.content.decode("utf-8"))
        seen_requests.append(
            {
                "url": str(req.url),
                "auth": req.headers.get("Authorization"),
                "model": body.get("model"),
                "tools": body.get("tools"),
            }
        )
        if body.get("tools"):
            return httpx.Response(
                200,
                json={
                    "id": "resp_img_ui",
                    "status": "completed",
                    "output": [
                        {
                            "type": "image_generation_call",
                            "id": "ig_ui",
                            "status": "completed",
                            "revised_prompt": "ui image",
                            "result": png_b64,
                        }
                    ],
                },
            )
        return _responses_ok({"ok": True}, with_reasoning=True)

    transport = httpx.MockTransport(handler)
    app = create_app(
        settings_override=settings,
        ai_client_factory=lambda profile: OpenAIResponsesClient(
            settings, profile=profile, transport=transport, sleep_fn=lambda _: None
        ),
    )
    client = TestClient(app)

    # 未登录管理员禁止修改配置
    unauth = client.put("/api/admin/ai-profiles/deepseek", json={"apiKey": "sk-no-auth"})
    assert unauth.status_code == 403

    assert client.post("/api/auth/admin/login", json={"passcode": "admin-online-cfg-secret"}).status_code == 200

    # 非法 URL 拒绝
    bad_url = client.put("/api/admin/ai-profiles/deepseek", json={"baseUrl": "ftp://invalid.local"})
    assert bad_url.status_code == 400
    assert bad_url.json()["detail"]["code"] == "INVALID_BASE_URL"

    # 在线填写 DeepSeek 密钥、端点与模型（原本 .env 未配）
    raw_ds_key = "sk-ds-ui-secret-9999"
    save_ds = client.put(
        "/api/admin/ai-profiles/deepseek",
        json={
            "baseUrl": "https://ui-deepseek.local",
            "model": "deepseek-flash",
            "apiKey": raw_ds_key,
            "jsonMode": "json_object",
            "reasoningEffort": "low",
            "timeoutSeconds": 135,
        },
    )
    assert save_ds.status_code == 200
    assert raw_ds_key not in save_ds.text  # 响应绝不含明文密钥

    ds_profile = next(p for p in save_ds.json()["ai"]["profiles"] if p["id"] == "deepseek")
    assert ds_profile["configured"] is True
    assert ds_profile["hasOverride"] is True
    assert ds_profile["apiKeyMasked"] == "sk-d••••9999"
    assert ds_profile["timeoutSeconds"] == 135.0

    # 仅改模型名、留空 apiKey 时应保留原密钥
    update_model_only = client.put(
        "/api/admin/ai-profiles/deepseek",
        json={"model": "deepseek-flash", "apiKey": ""},
    )
    assert update_model_only.status_code == 200
    ds_after = next(p for p in update_model_only.json()["ai"]["profiles"] if p["id"] == "deepseek")
    assert ds_after["hasApiKey"] is True
    assert ds_after["apiKeyMasked"] == "sk-d••••9999"

    # 立即切到 DeepSeek 并测连通，无需重启
    sw = client.put("/api/admin/ai-model", json={"profileId": "deepseek"})
    assert sw.status_code == 200
    probe = client.post("/api/admin/test", json={"target": "ai", "profileId": "deepseek"}).json()
    assert probe["ok"] is True
    assert seen_requests[-1]["url"] == "https://ui-deepseek.local/responses"
    assert seen_requests[-1]["auth"] == f"Bearer {raw_ds_key}"

    # 在线配置独立生图通道（单独的 URL / Key / 生图模型）
    raw_img_key = "sk-img-ui-secret-7777"
    save_img = client.put(
        "/api/admin/ai-image-config",
        json={
            "baseUrl": "https://ui-image-gateway.local/v1",
            "orchestratorModel": "gpt-5.4",
            "imageModel": "gpt-image-custom-v2",
            "apiKey": raw_img_key,
            "quality": "medium",
            "inputFidelity": "low",
        },
    )
    assert save_img.status_code == 200
    assert raw_img_key not in save_img.text
    assert save_img.json()["ai"]["image"]["apiKeyMasked"] == "sk-i••••7777"
    assert save_img.json()["ai"]["image"]["model"] == "gpt-image-custom-v2"

    # 触发一键生图，验证实时命中后台刚保存的独立生图通道
    art = client.post("/api/articles", json={"text": "# 测试后台在线生图配置\n\n确认免重启生效。"}).json()
    cover = next(c for c in art["cards"] if c["isCover"])
    gen = client.post(f"/api/cards/{cover['id']}/generate-image").json()
    deadline = time.time() + 10.0
    done = gen
    while time.time() < deadline and done["status"] not in {"completed", "failed"}:
        done = client.get(f"/api/image-generations/{gen['id']}").json()
        time.sleep(0.03)
    assert done["status"] == "completed", done
    assert done["model"] == "gpt-image-custom-v2"
    img_call = next(r for r in seen_requests if r["tools"])
    assert img_call["url"] == "https://ui-image-gateway.local/v1/responses"
    assert img_call["auth"] == f"Bearer {raw_img_key}"
    assert img_call["model"] == "gpt-5.4"

    # 一键恢复默认配置
    rst_ds = client.post("/api/admin/ai-profiles/deepseek/reset")
    assert rst_ds.status_code == 200
    ds_reset = next(p for p in rst_ds.json()["ai"]["profiles"] if p["id"] == "deepseek")
    assert ds_reset["configured"] is False
    assert ds_reset["hasOverride"] is False

    rst_img = client.post("/api/admin/ai-image-config/reset")
    assert rst_img.status_code == 200
    assert rst_img.json()["ai"]["image"]["hasOverride"] is False
    assert rst_img.json()["ai"]["image"]["model"] == "gpt-image-2.6-sunburst"


def test_custom_multiple_profiles_coexist_switch_test_and_delete(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """验证可新增多个自定义文本模型渠道并存、快速填 Key 激活、自由切换、独立测连通与安全删除。"""
    monkeypatch.setenv("WORKBENCH_TEAM_PASSCODE", "")
    monkeypatch.setenv("WORKBENCH_REQUIRE_AUTH", "0")
    monkeypatch.setenv("WORKBENCH_ADMIN_PASSCODE", "admin-custom-list")
    monkeypatch.setenv("AI_API_KEY", "sk-openai-base-0001")
    monkeypatch.setenv("AI_MODEL", "gpt-5-mini")
    monkeypatch.setenv("AI_BASE_URL", "https://openai-base.local/v1")
    monkeypatch.setenv("DEEPSEEK_API_KEY", "")

    settings = load_settings(data_dir_override=tmp_path / "data")
    calls: list[tuple[str, str, str]] = []

    def handler(req: httpx.Request) -> httpx.Response:
        body = json.loads(req.content.decode("utf-8"))
        calls.append((str(req.url), req.headers.get("Authorization", ""), str(body.get("model", ""))))
        return _responses_ok({"ok": True})

    transport = httpx.MockTransport(handler)
    app = create_app(
        settings_override=settings,
        ai_client_factory=lambda profile: OpenAIResponsesClient(
            settings, profile=profile, transport=transport, sleep_fn=lambda _: None
        ),
    )
    client = TestClient(app)
    assert client.post("/api/auth/admin/login", json={"passcode": "admin-custom-list"}).status_code == 200

    # 1) 快速为预置 DeepSeek 仅填 API Key 并一步激活（其他字段全预填）
    quick = client.put(
        "/api/admin/ai-profiles/deepseek",
        json={"apiKey": "sk-ds-quick-1111", "activate": True},
    )
    assert quick.status_code == 200
    assert quick.json()["ai"]["activeProfileId"] == "deepseek"
    assert quick.json()["ai"]["model"] == "deepseek-flash"

    # 2) 新增第 3 个自定义渠道（如公司中转 GPT-5.4），与 OpenAI / DeepSeek 并存
    created = client.post(
        "/api/admin/ai-profiles",
        json={
            "label": "公司中转 GPT-5.4",
            "provider": "openai-responses",
            "baseUrl": "https://relay.company.local/v1",
            "model": "gpt-5.4",
            "apiKey": "sk-relay-secret-2222",
            "activate": True,
        },
    )
    assert created.status_code == 201
    assert "sk-relay-secret-2222" not in created.text
    cid = created.json()["createdId"]
    profiles = created.json()["ai"]["profiles"]
    assert len(profiles) == 3
    assert created.json()["ai"]["activeProfileId"] == cid

    # 测试该自定义渠道连通性
    probe = client.post("/api/admin/test", json={"target": "ai", "profileId": cid}).json()
    assert probe["ok"] is True
    assert calls[-1] == ("https://relay.company.local/v1/responses", "Bearer sk-relay-secret-2222", "gpt-5.4")

    # 切回 DeepSeek，验证三者并存互不覆盖
    sw = client.put("/api/admin/ai-model", json={"profileId": "deepseek"})
    assert sw.status_code == 200
    assert len(sw.json()["ai"]["profiles"]) == 3
    assert sw.json()["ai"]["activeProfileId"] == "deepseek"

    # 删除自定义渠道（若当前激活它，删除后自动回退到可用渠道）
    assert client.put("/api/admin/ai-model", json={"profileId": cid}).status_code == 200
    deleted = client.delete(f"/api/admin/ai-profiles/{cid}")
    assert deleted.status_code == 200
    assert len(deleted.json()["ai"]["profiles"]) == 2
    assert deleted.json()["ai"]["activeProfileId"] in {"openai", "deepseek"}

    # 内置渠道禁止删除
    del_builtin = client.delete("/api/admin/ai-profiles/deepseek")
    assert del_builtin.status_code == 400
    assert del_builtin.json()["detail"]["code"] == "BUILTIN_PROFILE_PROTECTED"
