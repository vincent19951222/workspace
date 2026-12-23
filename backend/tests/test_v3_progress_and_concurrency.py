"""V3 Batch 3 后端专项回归测试：并发调度、实时 startedAt、真实步骤成果与编辑安全护栏（T01 / T09 后端）。"""

from __future__ import annotations

import json
import threading
from pathlib import Path
from typing import Any, Callable

import httpx
import pytest
from fastapi.testclient import TestClient

from app.ai.client import OpenAIResponsesClient
from app.config import load_settings
from app.main import create_app


def _responses_ok(obj: dict[str, Any]) -> httpx.Response:
    return httpx.Response(
        200,
        json={
            "id": "resp_v3_batch3",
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


def _make_app(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    handler: Callable[[httpx.Request], httpx.Response],
) -> tuple[TestClient, Any]:
    monkeypatch.setenv("WORKBENCH_TEAM_PASSCODE", "")
    monkeypatch.setenv("WORKBENCH_REQUIRE_AUTH", "0")
    monkeypatch.setenv("AI_PROVIDER", "openai-responses")
    monkeypatch.setenv("AI_BASE_URL", "https://mock-openai.local/v1")
    monkeypatch.setenv("AI_MODEL", "gpt-5-mini-test")
    monkeypatch.setenv("AI_API_KEY", "sk-mock-secret")
    settings = load_settings(data_dir_override=tmp_path / "data")
    transport = httpx.MockTransport(handler)
    app = create_app(
        settings_override=settings,
        ai_client_factory=lambda: OpenAIResponsesClient(settings, transport=transport, sleep_fn=lambda _: None),
    )
    return TestClient(app), app


def _card_spec(name: str, ctype: str = "info", mode: str = "inline") -> dict[str, Any]:
    return {
        "type": ctype,
        "mode": mode,
        "name": name,
        "goal": f"解释{name}",
        "roles": ["robot"],
        "copy": [[name, f"EN {name}"]],
    }


def test_t01_standard_sample_concurrency_started_at_and_out_of_order_completion(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """T01: 1500 字标准样本、K 批 + 1 次规划 + 7 张卡（6 正文 + 1 封面），验证最多 3 并发、实时 startedAt、乱序先完成可用、且不触发复审。"""
    lock = threading.Lock()
    active_cards = {"cur": 0, "max": 0}
    started_cards: list[str] = []
    first_batch_entered = threading.Event()
    release_first_one = threading.Event()
    release_rest = threading.Event()
    call_counts = {"translate": 0, "plan": 0, "review": 0, "card": 0}
    first_card_id_holder: dict[str, str] = {}

    def handler(req: httpx.Request) -> httpx.Response:
        body = json.loads(req.content.decode("utf-8"))
        payload = json.loads(body["input"][0]["content"][0]["text"])
        if "chunkId" in payload:
            with lock:
                call_counts["translate"] += 1
            return _responses_ok(
                {
                    "titleZh": payload["titleZh"],
                    "titleEn": "Standard 1500 Sample",
                    "blocks": [
                        {
                            "sourceIds": [b["id"]],
                            "kind": "protected" if b["protected"] else b["kind"],
                            "zh": "" if b["protected"] else b["zh"],
                            "en": "" if b["protected"] else "Hospital engineering explanation.",
                            "translated": not b["protected"],
                        }
                        for b in payload["blocks"]
                    ],
                    "warnings": [],
                }
            )
        if "candidateGroups" in payload:
            with lock:
                call_counts["review"] += 1
            raise AssertionError("Distribution is healthy; review should not trigger")

        if "paragraphs" in payload and "budget" in payload:
            with lock:
                call_counts["plan"] += 1
            pids = [p["id"] for p in payload["paragraphs"]]
            # 12 段各 ~125 字（共 ~1500 字），在 1, 3, 5, 7, 9, 11 间隔放 6 张正文图（50% 覆盖、无 TEXT_RUN / IMAGE_RUN）
            groups = [
                {
                    "sourceIds": [pids[i]],
                    "after": ["", ""],
                    "cards": [_card_spec(f"核心图{idx + 1}", "compare" if idx % 2 == 0 else "info", "inline")],
                }
                for idx, i in enumerate((1, 3, 5, 7, 9, 11))
            ]
            return _responses_ok(
                {
                    "articleType": "复盘",
                    "headingReason": "",
                    "headings": [],
                    "dividerBeforeIds": [],
                    "signatureId": "field",
                    "ratioReason": "",
                    "cover": {"type": "cover", "goal": "封面", "roles": ["elder", "robot"], "copy": [["标题", "Title"]]},
                    "groups": groups,
                    "warnings": [],
                }
            )

        if "card" in payload:
            c = payload["card"]
            cid = c["cardId"]
            with lock:
                call_counts["card"] += 1
                active_cards["cur"] += 1
                active_cards["max"] = max(active_cards["max"], active_cards["cur"])
                started_cards.append(cid)
                if not first_card_id_holder.get("id") and c["type"] != "cover":
                    first_card_id_holder["id"] = cid
                if len(started_cards) >= 3:
                    first_batch_entered.set()

            try:
                if cid == first_card_id_holder.get("id"):
                    release_first_one.wait(timeout=5.0)
                else:
                    release_rest.wait(timeout=5.0)
            finally:
                with lock:
                    active_cards["cur"] -= 1

            if c["type"] == "cover":
                return _responses_ok(
                    {
                        "summary": "封面",
                        "captionZh": "封面",
                        "captionEn": "Cover",
                        "ratio": "2.35:1",
                        "refIds": ["elder", "robot"],
                        "copy": c["copy"],
                        "prompt": "2.35:1 超宽横版公众号头图，1536x1024 母图居中安全区。",
                        "splitNeeded": False,
                        "splitReason": "",
                        "warnings": [],
                    }
                )
            return _responses_ok(
                {
                    "summary": c["name"],
                    "captionZh": c["name"],
                    "captionEn": "Diagram",
                    "ratio": "3:2",
                    "refIds": ["robot"],
                    "copy": c["copy"],
                    "prompt": f"画幅 3:2 横版\n小机器人展示{c['name']}。",
                    "splitNeeded": False,
                    "splitReason": "",
                    "warnings": [],
                }
            )
        raise AssertionError(f"Unexpected payload: {payload}")

    client, app = _make_app(tmp_path, monkeypatch, handler)
    # 12 段 × ~125 汉字 ≈ 1500 汉字，带 2 个已有标题 -> K 批
    para_text = "医院监护仪把波形与数值按床位发往中央站，而护理记录单按患者编号和采集时间点查询入库记录，换机后若未在系统内更新设备绑定关系，新设备数据就会落在旧映射或未归属队列里，导致护理单对应时间格显示为空白，需要核对设备序列号与床位绑定时间。"
    md = (
        "# 1500字标准样本测试\n\n"
        "## 第一节 现象与字段\n\n"
        + "\n\n".join(f"第{i}段：{para_text}" for i in range(1, 7))
        + "\n\n## 第二节 链路与核对\n\n"
        + "\n\n".join(f"第{i}段：{para_text}" for i in range(7, 13))
        + "\n"
    )
    art = client.post("/api/articles", json={"text": md, "readingLayout": "paired"}).json()
    aid = art["id"]

    # 异步启动任务以便观测并发中间态
    started_job = app.state.job_runner.start_auto_layout(aid, run_async=True)
    jid = started_job["id"]

    # 等待首批 3 张卡进入工作线程
    assert first_batch_entered.wait(timeout=5.0), "首批 3 张卡未及时进入工作线程"

    # 放行第 1 张正文卡，保持其余 6 张卡阻塞 -> 此时应同时观察到：已就绪（done）、处理中（pending+startedAt）、等待处理（pending+!startedAt）
    release_first_one.set()

    mid_status: dict[str, Any] = {}
    for _ in range(50):
        st = client.get(f"/api/jobs/{jid}").json()
        cards_vals = list(st["cards"].values())
        done_n = sum(1 for c in cards_vals if c["status"] == "done")
        running_n = sum(1 for c in cards_vals if c["status"] == "pending" and c.get("startedAt"))
        queued_n = sum(1 for c in cards_vals if c["status"] == "pending" and not c.get("startedAt"))
        if done_n >= 1 and running_n >= 1 and queued_n >= 1:
            mid_status = st
            break
        threading.Event().wait(0.05)

    assert mid_status, f"未同时观察到 已就绪/处理中/等待处理 三态：{client.get(f'/api/jobs/{jid}').json()['cards']}"
    assert mid_status["planDone"] is True
    assert mid_status["layoutRevision"] is not None
    assert mid_status["review"]["result"] == "not_needed"
    # 验证已完成的第 1 张卡立即可用（提示词非空），且文章已可编辑
    mid_bundle = client.get(f"/api/articles/{aid}").json()
    assert mid_bundle["revision"] >= mid_status["layoutRevision"]
    done_cid = next(cid for cid, c in mid_status["cards"].items() if c["status"] == "done")
    done_card_obj = next(c for c in mid_bundle["cards"] if c["id"] == done_cid)
    assert done_card_obj["prompt"].strip() != ""

    # 放行其余卡片并等待完成
    release_rest.set()
    final_status: dict[str, Any] = {}
    for _ in range(100):
        st = client.get(f"/api/jobs/{jid}").json()
        if st["status"] in ("completed", "partial_failed"):
            final_status = st
            break
        threading.Event().wait(0.05)

    assert final_status["status"] == "completed", final_status
    assert active_cards["max"] <= 3
    k_batches = final_status["sectionsTotal"]
    assert call_counts["translate"] == k_batches
    assert call_counts["plan"] == 1
    assert call_counts["review"] == 0
    assert call_counts["card"] == 7  # 6 正文卡 + 1 封面
    # 验证 steps 真实成果与 elapsedMs
    step_map = {s["id"]: s for s in final_status["steps"]}
    assert step_map["import"]["state"] == "done" and "个正文段落" in step_map["import"]["resultText"]
    assert step_map["translate"]["state"] == "done" and "批" in step_map["translate"]["resultText"]
    assert step_map["plan"]["state"] == "done" and "6 张正文图" in step_map["plan"]["resultText"]
    assert step_map["review"]["state"] == "skipped"
    assert step_map["layout"]["state"] == "done" and "6 个图位" in step_map["layout"]["resultText"]
    assert step_map["cards"]["state"] == "done" and "7/7" in step_map["cards"]["resultText"]
    assert step_map["finish"]["state"] == "done" and "7 张卡的提示词已就绪" in step_map["finish"]["resultText"]
    assert final_status["elapsedMs"] >= 0

    # 验证重新打开已完成的文章：activeJob 为 null，且提供只读 latestLayoutSummary
    final_bundle = client.get(f"/api/articles/{aid}").json()
    assert final_bundle["activeJob"] is None
    assert final_bundle["latestLayoutSummary"] is not None
    assert final_bundle["latestLayoutSummary"]["jobId"] == jid


def test_t09_backend_user_card_edit_and_group_restore_not_overwritten_by_late_worker(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """T09 后端防线：后台逐卡生成期间作者修改了卡 1 并恢复了图组 2 -> 迟到 worker 不覆盖作者卡方案、不复活已恢复图组。"""
    cards_entered = threading.Event()
    release_cards = threading.Event()
    entered_count = {"n": 0}
    lock = threading.Lock()

    def handler(req: httpx.Request) -> httpx.Response:
        body = json.loads(req.content.decode("utf-8"))
        payload = json.loads(body["input"][0]["content"][0]["text"])
        if "chunkId" in payload:
            return _responses_ok(
                {
                    "titleZh": payload["titleZh"],
                    "titleEn": "Race Guard Test",
                    "blocks": [
                        {"sourceIds": [b["id"]], "kind": b["kind"], "zh": b["zh"], "en": "En.", "translated": True}
                        for b in payload["blocks"]
                    ],
                    "warnings": [],
                }
            )
        if "paragraphs" in payload and "budget" in payload:
            pids = [p["id"] for p in payload["paragraphs"]]
            return _responses_ok(
                {
                    "articleType": "科普",
                    "headingReason": "",
                    "headings": [],
                    "dividerBeforeIds": [],
                    "signatureId": "manuals",
                    "ratioReason": "",
                    "cover": {"type": "cover", "goal": "封面", "roles": ["elder"], "copy": [["标题", "Title"]]},
                    "groups": [
                        {"sourceIds": [pids[0]], "after": ["", ""], "cards": [_card_spec("卡一")]},
                        {"sourceIds": [pids[2]], "after": ["", ""], "cards": [_card_spec("卡二")]},
                    ],
                    "warnings": [],
                }
            )
        if "card" in payload:
            c = payload["card"]
            with lock:
                entered_count["n"] += 1
                if entered_count["n"] >= 3:
                    cards_entered.set()
            release_cards.wait(timeout=5.0)
            if c["type"] == "cover":
                return _responses_ok({"summary": "封面", "captionZh": "封面", "captionEn": "Cover", "ratio": "2.35:1", "refIds": ["elder"], "copy": c["copy"], "prompt": "2.35:1 超宽横版公众号头图", "splitNeeded": False, "splitReason": "", "warnings": []})
            return _responses_ok({"summary": "后台迟到覆盖", "captionZh": "后台", "captionEn": "Bg", "ratio": "3:2", "refIds": ["robot"], "copy": c["copy"], "prompt": "画幅 3:2 横版\n后台迟到提示词。", "splitNeeded": False, "splitReason": "", "warnings": []})
        raise AssertionError(f"Unexpected payload: {payload}")

    client, app = _make_app(tmp_path, monkeypatch, handler)
    md = "# 竞态防线测试\n\n第一段用于卡一测试。\n\n第二段中间保留正文。\n\n第三段用于卡二恢复测试。\n"
    art = client.post("/api/articles", json={"text": md, "readingLayout": "paired"}).json()
    aid = art["id"]

    job = app.state.job_runner.start_auto_layout(aid, run_async=True)
    jid = job["id"]
    assert cards_entered.wait(timeout=5.0)

    bundle = client.get(f"/api/articles/{aid}").json()
    body_cards = [c for c in bundle["cards"] if not c["isCover"]]
    assert len(body_cards) == 2
    card1, card2 = body_cards[0], body_cards[1]

    # 作者在 worker 阻塞期间：1) 手动改写卡 1 提示词；2) 恢复图组 2 为原文
    edited = client.patch(
        f"/api/cards/{card1['id']}",
        json={"revision": bundle["revision"], "prompt": "画幅 1:1 方形\n作者手动编写的专属提示词"},
    ).json()
    restored = client.post(
        f"/api/groups/{card2['groupId']}/restore",
        json={"revision": edited["revision"]},
    ).json()
    assert len(restored["groups"]) == 1

    # 放行迟到的 worker，等待任务结束
    release_cards.set()
    for _ in range(100):
        st = client.get(f"/api/jobs/{jid}").json()
        if st["status"] in ("completed", "partial_failed"):
            break
        threading.Event().wait(0.05)

    final_st = client.get(f"/api/jobs/{jid}").json()
    assert final_st["status"] == "completed", final_st
    assert any("已保留你的方案未覆盖" in w for w in final_st["warnings"])

    final_bundle = client.get(f"/api/articles/{aid}").json()
    final_card1 = next(c for c in final_bundle["cards"] if c["id"] == card1["id"])
    assert "作者手动编写的专属提示词" in final_card1["prompt"]
    # 已恢复的图组 2 绝不复活
    assert len(final_bundle["groups"]) == 1
    assert final_bundle["groups"][0]["id"] == card1["groupId"]
