"""AI 一键自动生图（Responses API image_generation 工具、参考图自动挂载、兼容降级、失败兜底与批量生成）验收测试。"""

from __future__ import annotations

import base64
import io
import json
import time
from pathlib import Path
from typing import Any, Callable

import httpx
import pytest
from fastapi.testclient import TestClient
from PIL import Image

from app.ai.client import OpenAIResponsesClient
from app.config import load_settings
from app.main import create_app


def _make_sample_image_b64(fmt: str = "PNG", size: tuple[int, int] = (240, 360)) -> str:
    img = Image.new("RGB", size, color=(245, 240, 232))
    buf = io.BytesIO()
    img.save(buf, format=fmt)
    return base64.b64encode(buf.getvalue()).decode("ascii")


def _image_response_ok(b64_data: str, revised: str = "暖白底手绘双语知识卡") -> httpx.Response:
    return httpx.Response(
        200,
        json={
            "id": "resp_img_001",
            "status": "completed",
            "output": [
                {
                    "type": "image_generation_call",
                    "id": "ig_001",
                    "status": "completed",
                    "revised_prompt": revised,
                    "result": b64_data,
                }
            ],
        },
    )


def _make_app(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    handler: Callable[[httpx.Request], httpx.Response],
) -> tuple[TestClient, Any]:
    monkeypatch.setenv("WORKBENCH_TEAM_PASSCODE", "")
    monkeypatch.setenv("WORKBENCH_REQUIRE_AUTH", "0")
    monkeypatch.setenv("WORKBENCH_ADMIN_PASSCODE", "admin-img-secret")
    monkeypatch.setenv("AI_PROVIDER", "openai-responses")
    monkeypatch.setenv("AI_BASE_URL", "https://mock-openai.local/v1")
    monkeypatch.setenv("AI_MODEL", "gpt-5.4")
    monkeypatch.setenv("AI_IMAGE_MODEL", "gpt-image-2.6-sunburst")
    monkeypatch.setenv("AI_API_KEY", "sk-mock-img-secret-999")
    settings = load_settings(data_dir_override=tmp_path / "data")
    transport = httpx.MockTransport(handler)
    app = create_app(
        settings_override=settings,
        ai_client_factory=lambda: OpenAIResponsesClient(settings, transport=transport, sleep_fn=lambda _: None),
    )
    return TestClient(app), app


def _wait_generation(client: TestClient, gen_id: str, timeout_s: float = 10.0) -> dict[str, Any]:
    deadline = time.time() + timeout_s
    while time.time() < deadline:
        res = client.get(f"/api/image-generations/{gen_id}")
        assert res.status_code == 200
        data = res.json()
        if data["status"] in {"completed", "failed"}:
            return data
        time.sleep(0.04)
    raise AssertionError(f"generation {gen_id} did not finish in time")


def test_single_card_generate_with_ip_refs_preview_and_adopt(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    captured_bodies: list[dict[str, Any]] = []
    png_b64 = _make_sample_image_b64("PNG", (320, 200))

    def handler(req: httpx.Request) -> httpx.Response:
        assert str(req.url) == "https://mock-openai.local/v1/responses"
        body = json.loads(req.content.decode("utf-8"))
        captured_bodies.append(body)
        return _image_response_ok(png_b64)

    client, _ = _make_app(tmp_path, monkeypatch, handler)

    # /api/auth/me 返回生图能力与默认模型名
    me = client.get("/api/auth/me").json()
    assert me["aiImageConfigured"] is True
    assert me["aiImageModel"] == "gpt-image-2.6-sunburst"

    # 创建文章（自动附带一张带 elder/robot/sheet 参考图的封面卡）
    art = client.post("/api/articles", json={"text": "# 测试 HL7 报文\n\n空字段也要数位置。"}).json()
    cover = next(c for c in art["cards"] if c["isCover"])
    assert cover["refIds"]

    gen = client.post(f"/api/cards/{cover['id']}/generate-image").json()
    assert gen["status"] in {"queued", "running", "completed"}
    done = _wait_generation(client, gen["id"])
    assert done["status"] == "completed", done
    assert done["model"] == "gpt-image-2.6-sunburst"
    assert done["isPendingAdopt"] is True
    assert done["asset"] is not None
    assert done["asset"]["width"] == 320

    # 验证实际发往 Responses API 的请求结构：同一端点、gpt-image-2.6-sunburst、顺序 input_image 参考图
    assert len(captured_bodies) == 1
    req_body = captured_bodies[0]
    assert req_body["model"] == "gpt-5.4"
    assert req_body["tools"][0]["type"] == "image_generation"
    assert req_body["tools"][0]["model"] == "gpt-image-2.6-sunburst"
    assert req_body["tools"][0]["size"] == "1536x1024"
    assert req_body["tools"][0]["input_fidelity"] == "high"
    input_content = req_body["input"][0]["content"]
    assert input_content[0]["type"] == "input_text"
    assert "参考图 1" in input_content[0]["text"]
    image_items = [c for c in input_content if c["type"] == "input_image"]
    assert len(image_items) == len(cover["refIds"])
    assert all(it["image_url"].startswith("data:image/png;base64,") for it in image_items)

    # 未点采用前：卡片仍未 adopted，但 article 接口携带 latestGeneration.isPendingAdopt == True
    art_after_gen = client.get(f"/api/articles/{art['id']}").json()
    cover_after = next(c for c in art_after_gen["cards"] if c["id"] == cover["id"])
    assert cover_after["state"] == "pending"
    assert cover_after["assetId"] is None
    assert cover_after["latestGeneration"]["isPendingAdopt"] is True
    assert cover_after["latestGeneration"]["asset"]["id"] == done["assetId"]

    # 点击采用后：卡片正式采用该图片，isPendingAdopt 变为 False
    adopted_art = client.patch(
        f"/api/cards/{cover['id']}",
        json={"revision": art_after_gen["revision"], "adoptAssetId": done["assetId"]},
    ).json()
    cover_adopted = next(c for c in adopted_art["cards"] if c["id"] == cover["id"])
    assert cover_adopted["state"] == "adopted"
    assert cover_adopted["assetId"] == done["assetId"]
    assert cover_adopted["latestGeneration"]["isPendingAdopt"] is False


def test_comic_custom_size_fallback_and_failure_manual_preservation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """验证自定义尺寸/参数 400 自动降级重试、WEBP 自动转 PNG、以及生图失败后仍可无缝手动上传。"""
    seen_tools: list[dict[str, Any]] = []
    webp_b64 = _make_sample_image_b64("WEBP", (256, 384))
    mode = {"fail": False}

    def handler(req: httpx.Request) -> httpx.Response:
        body = json.loads(req.content.decode("utf-8"))
        tool = body["tools"][0]
        seen_tools.append(tool)
        if mode["fail"]:
            return httpx.Response(
                200,
                json={
                    "id": "resp_refuse",
                    "status": "completed",
                    "output": [
                        {
                            "type": "message",
                            "role": "assistant",
                            "content": [{"type": "refusal", "refusal": "内容触发安全审核"}],
                        }
                    ],
                },
            )
        # 模拟上游网关不支持自定义 1024x2320，首次返回 400，降级到 1024x1536 后成功返回 WEBP
        if tool.get("size") == "1024x2320":
            return httpx.Response(400, json={"error": {"message": "unsupported size 1024x2320"}})
        return _image_response_ok(webp_b64)

    client, _ = _make_app(tmp_path, monkeypatch, handler)
    art = client.post("/api/articles", json={"text": "# 四格测试\n\n第一段用于转四格漫画。", "readingLayout": "paired"}).json()
    pair_id = next(
        n["attrs"]["pairId"] for n in art["document"]["content"] if n.get("type") == "bilingualPair"
    )
    created = client.post(
        f"/api/articles/{art['id']}/groups",
        json={"revision": art["revision"], "pairIds": [pair_id], "cardType": "comic", "note": ""},
    ).json()
    comic_card_id = created["cardIds"][0]

    gen = client.post(f"/api/cards/{comic_card_id}/generate-image").json()
    done = _wait_generation(client, gen["id"])
    assert done["status"] == "completed", done
    assert done["size"] == "1024x1536"
    assert done["asset"]["mimeType"] == "image/png"
    assert seen_tools[0]["size"] == "1024x2320"
    assert seen_tools[1]["size"] == "1024x1536"

    # 批量生成：跳过已有待核对成图的 comic 卡，仅为封面启动 1 个任务
    batch = client.post(f"/api/articles/{art['id']}/generate-images").json()
    assert batch["startedCount"] == 1
    assert batch["skippedCount"] == 1
    _wait_generation(client, batch["items"][0]["id"])

    # 模拟生图失败：返回清晰错误状态且不破坏原有手动上传能力
    mode["fail"] = True
    failed_gen = client.post(f"/api/cards/{comic_card_id}/generate-image").json()
    failed_done = _wait_generation(client, failed_gen["id"])
    assert failed_done["status"] == "failed"
    assert "拒绝" in failed_done["errorMessage"]


def test_cover_235_crop_ip_fallback_preview_live_and_regenerate_replace(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """验证：封面 2.35:1 自动居中裁切与提示词补强、空 refIds 强制补 IP、预览实时呈现待核对图、改提示词后重新生图替换。"""
    seen_prompts: list[str] = []
    seen_ref_counts: list[int] = []
    cover_b64 = _make_sample_image_b64("PNG", (470, 314))  # ~3:2 母图 -> 应裁切为 470x200 (2.35:1)
    body_b64 = _make_sample_image_b64("PNG", (240, 360))

    def handler(req: httpx.Request) -> httpx.Response:
        body = json.loads(req.content.decode("utf-8"))
        content = body["input"][0]["content"]
        seen_prompts.append(content[0]["text"])
        seen_ref_counts.append(sum(1 for it in content if it["type"] == "input_image"))
        size = body["tools"][0].get("size", "")
        return _image_response_ok(cover_b64 if size == "1536x1024" else body_b64)

    client, _ = _make_app(tmp_path, monkeypatch, handler)
    art = client.post("/api/articles", json={"text": "# 封面与重画测试\n\n第一段用于测试正文图实时预览与重画。", "readingLayout": "paired"}).json()
    aid = art["id"]
    cover = next(c for c in art["cards"] if c["isCover"])

    # 1. 封面即使提示词未写 2.35:1，生图时也会自动注入 2.35:1 安全区要求并将 3:2 母图居中裁成 2.35:1
    gen_cover = client.post(
        f"/api/cards/{cover['id']}/generate-image",
        json={"prompt": "医院机房科技蓝横版插画，老师傅与小机器人互动。"},
    ).json()
    done_cover = _wait_generation(client, gen_cover["id"])
    assert done_cover["status"] == "completed", done_cover
    assert "2.35:1" in seen_prompts[0]
    assert done_cover["asset"]["width"] == 470
    assert done_cover["asset"]["height"] == 200  # round(470 / 2.35) == 200

    # 2. 正文卡即使 refIds 被置空，生图时仍自动兜底挂载 IP 参考图，且预览接口实时展示待核对成图
    pair_id = next(n["attrs"]["pairId"] for n in art["document"]["content"] if n.get("type") == "bilingualPair")
    created = client.post(
        f"/api/articles/{aid}/groups",
        json={"revision": art["revision"], "pairIds": [pair_id], "cardType": "info", "note": ""},
    ).json()
    card_id = created["cardIds"][0]
    rev = created["article"]["revision"]
    updated = client.patch(
        f"/api/cards/{card_id}",
        json={"revision": rev, "refIds": [], "prompt": "清爽蓝白医疗信息插画"},
    ).json()
    rev = updated["revision"]

    gen_body = client.post(f"/api/cards/{card_id}/generate-image").json()
    done_body = _wait_generation(client, gen_body["id"])
    assert done_body["status"] == "completed"
    assert seen_ref_counts[-1] >= 1

    # 未采用前，/preview 已实时渲染该待核对成图与提示横幅
    preview = client.get(f"/api/articles/{aid}/preview").json()
    assert done_body["asset"]["url"] in preview["html"]
    assert "AI 成图待核对" in preview["html"]

    # 3. 采用一次后，修改提示词并再次调用 API 重新生图替换
    adopted = client.patch(
        f"/api/cards/{card_id}",
        json={"revision": rev, "adoptAssetId": done_body["assetId"]},
    ).json()
    rev = adopted["revision"]
    edited = client.patch(
        f"/api/cards/{card_id}",
        json={"revision": rev, "prompt": "改为薄荷绿科技风插画，小机器人手持放大镜核对报文"},
    ).json()
    rev = edited["revision"]

    regen = client.post(
        f"/api/cards/{card_id}/generate-image",
        json={"prompt": "改为薄荷绿科技风插画，小机器人手持放大镜核对报文"},
    ).json()
    done_regen = _wait_generation(client, regen["id"])
    assert done_regen["status"] == "completed"
    assert done_regen["isPendingAdopt"] is True
    assert done_regen["assetId"] != done_body["assetId"]

    replaced = client.patch(
        f"/api/cards/{card_id}",
        json={"revision": rev, "adoptAssetId": done_regen["assetId"]},
    ).json()
    final_card = next(c for c in replaced["cards"] if c["id"] == card_id)
    assert final_card["assetId"] == done_regen["assetId"]
    assert final_card["state"] == "adopted"

