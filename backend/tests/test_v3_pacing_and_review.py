"""V3 Batch 2 专项回归测试：程序节奏检查、条件单次复审、作用域/改善校验与拆卡复查（T04 / T05 / T07）。"""

from __future__ import annotations

import copy
import json
from pathlib import Path
from typing import Any, Callable

import httpx
import pytest
from fastapi.testclient import TestClient

from app.ai.client import OpenAIResponsesClient
from app.ai.pacing import inspect_pacing
from app.config import load_settings
from app.main import create_app


def _responses_ok(obj: dict[str, Any]) -> httpx.Response:
    return httpx.Response(
        200,
        json={
            "id": "resp_v3_batch2",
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
        "goal": f"讲清{name}",
        "roles": ["robot"],
        "copy": [[name, f"EN {name}"]],
    }


def test_t04_inspect_pacing_detects_text_run_image_run_and_is_side_effect_free() -> None:
    """T04: 20 段各 50 字（2/4/6/8/10/12 段放图、尾部 400 字）与三个仅隔标题的独立图组；且绝不修改候选对象。"""
    # 场景 1: 20 个各 50 字的段落，在 2, 4, 6, 8, 10, 12 放图（6 张卡 >= 1000 字下限 3 张），尾部 8 段共 400 字
    structure = [{"id": f"p_{i}", "kind": "p"} for i in range(1, 21)]
    paragraphs = [{"id": f"p_{i}", "cjk": 50, "zh": "汉" * 50, "en": "English text."} for i in range(1, 21)]
    plan = {
        "cover": {"type": "cover", "goal": "封面", "roles": ["elder"], "copy": [["标题", "Title"]]},
        "groups": [
            {"sourceIds": [f"p_{idx}"], "after": ["", ""], "cards": [_card_spec(f"图{idx}")]}
            for idx in (2, 4, 6, 8, 10, 12)
        ],
        "ratioReason": "",
        "warnings": ["原有提醒"],
    }
    plan_before = copy.deepcopy(plan)

    report = inspect_pacing(structure, paragraphs, plan)
    # 严禁修改候选对象或污染其 warnings
    assert plan == plan_before
    codes = [it["code"] for it in report["triggerIssues"]]
    assert "TEXT_RUN" in codes
    assert "LOW_RATIO" in codes  # 300/1000 = 30% < 35% 且无 ratioReason
    tail_issue = next(it for it in report["triggerIssues"] if it["code"] == "TEXT_RUN")
    assert tail_issue["position"] == "closing"
    assert tail_issue["cjk"] == 400
    assert tail_issue["paragraphCount"] == 8

    # 若给出 ratioReason，LOW_RATIO 不再触发复审，但尾部 TEXT_RUN 仍触发
    plan_explained = copy.deepcopy(plan)
    plan_explained["ratioReason"] = "部分段落保留原文"
    report_explained = inspect_pacing(structure, paragraphs, plan_explained)
    assert [it["code"] for it in report_explained["triggerIssues"]] == ["TEXT_RUN"]

    # 场景 2: 三个仅隔章节标题的独立图组 -> 识别为 IMAGE_RUN（触发复审）
    struct_h = [
        {"id": "p_1", "kind": "p"},
        {"id": "h_1", "kind": "bilingualHeading", "zh": "第一节", "en": "S1"},
        {"id": "p_2", "kind": "p"},
        {"id": "h_2", "kind": "bilingualHeading", "zh": "第二节", "en": "S2"},
        {"id": "p_3", "kind": "p"},
        {"id": "h_3", "kind": "bilingualHeading", "zh": "第三节", "en": "S3"},
        {"id": "p_4", "kind": "p"},
        {"id": "p_5", "kind": "p"},
    ]
    paras_h = [{"id": f"p_{i}", "cjk": 120, "zh": "汉" * 120, "en": "En"} for i in range(1, 6)]
    plan_3_imgs = {
        "cover": {"type": "cover", "goal": "封面", "roles": ["elder"], "copy": [["标题", "Title"]]},
        "groups": [
            {"sourceIds": ["p_2"], "after": ["", ""], "cards": [_card_spec("图1")]},
            {"sourceIds": ["p_3"], "after": ["", ""], "cards": [_card_spec("图2")]},
            {"sourceIds": ["p_4"], "after": ["", ""], "cards": [_card_spec("图3")]},
        ],
        "ratioReason": "",
        "warnings": [],
    }
    rep_3 = inspect_pacing(struct_h, paras_h, plan_3_imgs)
    assert rep_3["needsReview"] is True
    assert [it["code"] for it in rep_3["triggerIssues"]] == ["IMAGE_RUN"]

    # 场景 3: 仅两个隔标题独立图组 -> IMAGE_PAIR（仅提醒，不强制复审）
    plan_2_imgs = {
        "cover": {"type": "cover", "goal": "封面", "roles": ["elder"], "copy": [["标题", "Title"]]},
        "groups": [
            {"sourceIds": ["p_2"], "after": ["", ""], "cards": [_card_spec("图1")]},
            {"sourceIds": ["p_3"], "after": ["", ""], "cards": [_card_spec("图2")]},
        ],
        "ratioReason": "",
        "warnings": [],
    }
    rep_2 = inspect_pacing(struct_h, paras_h, plan_2_imgs)
    assert rep_2["needsReview"] is False
    assert any(it["code"] == "IMAGE_PAIR" for it in rep_2["issues"])


def _build_t05_article_md() -> str:
    # 10 个段落，每段 ~60 汉字（共 ~600 字，minBodyCards=2），初始规划只放前两段 -> 尾部连续 6 段 ~360 字触发 TEXT_RUN + LOW_RATIO
    paras = [f"第{i}段医院信息科现场排查记录，说明中央监护与护理记录系统之间的数据同步口径、床位号绑定关系、采集时间点与设备状态核对细节。" for i in range(1, 11)]
    return "# 复审场景测试稿\n\n" + "\n\n".join(paras) + "\n"


@pytest.mark.parametrize(
    ("review_mode", "expected_review_result", "expected_group_count", "expected_review_calls"),
    [
        ("keep", "kept", 2, 1),
        ("improve", "applied", 3, 1),
        ("no_improve", "failed_fallback", 2, 1),
        ("out_of_scope", "failed_fallback", 2, 1),
        ("bad_json", "failed_fallback", 2, 1),
        ("timeout", "failed_fallback", 2, 1),
        ("network_error", "failed_fallback", 2, 1),
        ("skip_budget", "skipped_budget", 2, 0),
    ],
)
def test_t05_conditional_review_outcomes_and_single_http_cap(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    review_mode: str,
    expected_review_result: str,
    expected_group_count: int,
    expected_review_calls: int,
) -> None:
    """T05: 覆盖 keep、合法改善、无改善、越界改动、坏 JSON、超时、网络错与超时预算跳过，复审请求严格 <= 1 次。"""
    counts = {"plan": 0, "review": 0, "card": 0}

    def handler(req: httpx.Request) -> httpx.Response:
        body = json.loads(req.content.decode("utf-8"))
        payload = json.loads(body["input"][0]["content"][0]["text"])
        if "chunkId" in payload:
            return _responses_ok(
                {
                    "titleZh": payload["titleZh"],
                    "titleEn": "Review Test",
                    "blocks": [
                        {
                            "sourceIds": [b["id"]],
                            "kind": "protected" if b["protected"] else b["kind"],
                            "zh": "" if b["protected"] else b["zh"],
                            "en": "" if b["protected"] else "Hospital sync diagnostic note.",
                            "translated": not b["protected"],
                        }
                        for b in payload["blocks"]
                    ],
                    "warnings": [],
                }
            )
        if "candidateGroups" in payload:
            counts["review"] += 1
            pids = [p["id"] for p in payload["paragraphs"]]
            orig_groups = payload["candidateGroups"]
            if review_mode == "timeout":
                raise httpx.ReadTimeout("mock review timeout")
            if review_mode == "network_error":
                raise httpx.ConnectError("mock review network error")
            if review_mode == "bad_json":
                return httpx.Response(
                    200,
                    json={
                        "id": "resp_bad",
                        "status": "completed",
                        "output": [{"type": "message", "role": "assistant", "content": [{"type": "output_text", "text": "{not valid json"}]}],
                    },
                )
            if review_mode == "keep":
                return _responses_ok(
                    {
                        "action": "keep",
                        "groups": [],
                        "ratioReason": "尾部段落属于完整现场原话，适合保留纯文字阅读。",
                        "warnings": [],
                    }
                )
            if review_mode == "improve":
                # 保持原范围外图组不变，并在尾部 TEXT_RUN（p_5..p_10）的中间段落 p_7 新增 1 组图，消除 TEXT_RUN 与 LOW_RATIO
                new_groups = copy.deepcopy(orig_groups) + [
                    {
                        "sourceIds": [pids[6], pids[7]],
                        "after": ["", ""],
                        "cards": [_card_spec("换机核对对照", "compare", "inline")],
                    }
                ]
                return _responses_ok(
                    {
                        "action": "replace_groups",
                        "groups": new_groups,
                        "ratioReason": "",
                        "warnings": [],
                    }
                )
            if review_mode == "no_improve":
                # 只改了 p_3 名称，尾部 6 段 TEXT_RUN 仍在 -> 无改善，必须回退原候选
                bad_groups = copy.deepcopy(orig_groups)
                bad_groups[1]["cards"][0]["name"] = "改了个名字但没解决尾部字墙"
                return _responses_ok(
                    {
                        "action": "replace_groups",
                        "groups": bad_groups,
                        "ratioReason": "",
                        "warnings": [],
                    }
                )
            if review_mode == "out_of_scope":
                # 越界改动不在 editableGroupIndices 内的第 0 组（p_1）
                tampered = copy.deepcopy(orig_groups)
                tampered[0]["cards"][0]["name"] = "越界篡改第一组"
                tampered.append(
                    {
                        "sourceIds": [pids[6], pids[7]],
                        "after": ["", ""],
                        "cards": [_card_spec("尾部图", "info", "inline")],
                    }
                )
                return _responses_ok(
                    {
                        "action": "replace_groups",
                        "groups": tampered,
                        "ratioReason": "",
                        "warnings": [],
                    }
                )
            raise AssertionError(f"Unhandled mode {review_mode}")

        if "paragraphs" in payload and "budget" in payload:
            counts["plan"] += 1
            pids = [p["id"] for p in payload["paragraphs"]]
            # 把第 1 段（idx=0）和第 4 段（idx=3）做成两个图组，尾部 idx=4..9 共 6 段约 360 字触发 TEXT_RUN + LOW_RATIO
            # 此时第 0 组（idx=0）不紧邻尾部 TEXT_RUN，在 editableGroupIndices 之外
            return _responses_ok(
                {
                    "articleType": "复盘",
                    "headingReason": "短故事按线索连贯叙述",
                    "headings": [],
                    "dividerBeforeIds": [],
                    "signatureId": "field",
                    "ratioReason": "",
                    "cover": {"type": "cover", "goal": "封面", "roles": ["elder"], "copy": [["标题", "Title"]]},
                    "groups": [
                        {"sourceIds": [pids[0]], "after": ["", ""], "cards": [_card_spec("首图")]},
                        {"sourceIds": [pids[3]], "after": ["", ""], "cards": [_card_spec("中图")]},
                    ],
                    "warnings": [],
                }
            )

        if "card" in payload:
            counts["card"] += 1
            c = payload["card"]
            if c["type"] == "cover":
                return _responses_ok(
                    {
                        "summary": "封面",
                        "captionZh": "封面",
                        "captionEn": "Cover",
                        "ratio": "2.35:1",
                        "refIds": ["elder"],
                        "copy": c["copy"],
                        "prompt": "2.35:1 超宽横版公众号头图",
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
    if review_mode == "skip_budget":
        app.state.job_runner._review_skip_after_seconds = 0.0

    art = client.post("/api/articles", json={"text": _build_t05_article_md(), "readingLayout": "paired"}).json()
    aid = art["id"]
    job = app.state.job_runner.start_auto_layout(aid, run_async=False)

    assert job["status"] == "completed", job
    assert counts["plan"] == 1
    assert counts["review"] == expected_review_calls
    assert job["review"]["result"] == expected_review_result
    bundle = client.get(f"/api/articles/{aid}").json()
    assert len(bundle["groups"]) == expected_group_count
    if review_mode == "out_of_scope":
        # 原第 0 组保持未被篡改
        assert any(c["name"] == "首图" for c in bundle["cards"])
        assert not any(c["name"] == "越界篡改第一组" for c in bundle["cards"])


def test_t05_review_cancelled_or_article_edited_never_commits_stale_layout(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """T05 补充：复审期间任务被取消（invalidated），迟到复审结果绝不落库。"""
    app_ref: dict[str, Any] = {}

    def handler(req: httpx.Request) -> httpx.Response:
        body = json.loads(req.content.decode("utf-8"))
        payload = json.loads(body["input"][0]["content"][0]["text"])
        if "chunkId" in payload:
            return _responses_ok(
                {
                    "titleZh": payload["titleZh"],
                    "titleEn": "Cancel During Review",
                    "blocks": [
                        {"sourceIds": [b["id"]], "kind": b["kind"], "zh": b["zh"], "en": "En.", "translated": True}
                        for b in payload["blocks"]
                    ],
                    "warnings": [],
                }
            )
        if "candidateGroups" in payload:
            # 模拟复审请求在途时任务被取消/失效
            with app_ref["app"].state.db.transaction() as conn:
                conn.execute("UPDATE jobs SET invalidated = 1, status = 'cancelled'")
            return _responses_ok({"action": "keep", "groups": [], "ratioReason": "迟到结果", "warnings": []})
        if "paragraphs" in payload and "budget" in payload:
            pids = [p["id"] for p in payload["paragraphs"]]
            return _responses_ok(
                {
                    "articleType": "复盘",
                    "headingReason": "不分节",
                    "headings": [],
                    "dividerBeforeIds": [],
                    "signatureId": "field",
                    "ratioReason": "",
                    "cover": {"type": "cover", "goal": "封面", "roles": ["elder"], "copy": [["标题", "Title"]]},
                    "groups": [
                        {"sourceIds": [pids[0]], "after": ["", ""], "cards": [_card_spec("首图")]},
                        {"sourceIds": [pids[3]], "after": ["", ""], "cards": [_card_spec("中图")]},
                    ],
                    "warnings": [],
                }
            )
        raise AssertionError("Should not dispatch cards after cancel")

    client, app = _make_app(tmp_path, monkeypatch, handler)
    app_ref["app"] = app
    art = client.post("/api/articles", json={"text": _build_t05_article_md(), "readingLayout": "paired"}).json()
    aid = art["id"]
    job = app.state.job_runner.start_auto_layout(aid, run_async=False)
    assert job["invalidated"] is True
    assert job["planDone"] is False
    bundle = client.get(f"/api/articles/{aid}").json()
    assert bundle["groups"] == []


def test_t07_split_into_three_cards_failed_card_not_retried_and_limit_fails_cleanly(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """T07: 一组拆成 3 张卡同时另一组 1 张卡失败 -> 拆卡循环不误重试失败卡、拆后更新诊断与连续图提醒、不重调全文模型；超上限仍拆图置失败无空提示词成功。"""
    calls = {"plan": 0, "review": 0}
    card_calls: dict[str, int] = {}
    splits_requested = {"n": 0}
    fail_second_card = {"fail": True}

    def handler(req: httpx.Request) -> httpx.Response:
        body = json.loads(req.content.decode("utf-8"))
        payload = json.loads(body["input"][0]["content"][0]["text"])
        if "chunkId" in payload:
            return _responses_ok(
                {
                    "titleZh": payload["titleZh"],
                    "titleEn": "Split & Retry Isolation",
                    "blocks": [
                        {"sourceIds": [b["id"]], "kind": b["kind"], "zh": b["zh"], "en": "En.", "translated": True}
                        for b in payload["blocks"]
                    ],
                    "warnings": [],
                }
            )
        if "candidateGroups" in payload:
            calls["review"] += 1
            return _responses_ok({"action": "keep", "groups": [], "ratioReason": "ok", "warnings": []})
        if "paragraphs" in payload and "budget" in payload:
            calls["plan"] += 1
            pids = [p["id"] for p in payload["paragraphs"]]
            return _responses_ok(
                {
                    "articleType": "教程",
                    "headingReason": "",
                    "headings": [],
                    "dividerBeforeIds": [],
                    "signatureId": "manuals",
                    "ratioReason": "",
                    "cover": {"type": "cover", "goal": "封面", "roles": ["elder"], "copy": [["标题", "Title"]]},
                    "groups": [
                        {
                            "sourceIds": [pids[0], pids[1]],
                            "after": ["", ""],
                            "cards": [
                                {
                                    "type": "flow",
                                    "mode": "inline",
                                    "name": "主链路",
                                    "goal": "完整链路",
                                    "roles": ["robot"],
                                    "copy": [["步1", "S1"], ["步2", "S2"], ["步3", "S3"], ["步4", "S4"]],
                                }
                            ],
                        },
                        {
                            "sourceIds": [pids[3]],
                            "after": ["", ""],
                            "cards": [
                                {
                                    "type": "info",
                                    "mode": "standalone",
                                    "name": "会失败的卡",
                                    "goal": "说明核对点",
                                    "roles": ["elder"],
                                    "copy": [["核对点A", "Check A"], ["核对点B", "Check B"]],
                                }
                            ],
                        },
                    ],
                    "warnings": [],
                }
            )
        if "card" in payload:
            c = payload["card"]
            cid = c["cardId"]
            card_calls[cid] = card_calls.get(cid, 0) + 1
            if c["type"] == "cover":
                return _responses_ok(
                    {
                        "summary": "封面",
                        "captionZh": "封面",
                        "captionEn": "Cover",
                        "ratio": "2.35:1",
                        "refIds": ["elder"],
                        "copy": c["copy"],
                        "prompt": "2.35:1 超宽横版公众号头图",
                        "splitNeeded": False,
                        "splitReason": "",
                        "warnings": [],
                    }
                )
            if "会失败的卡" in c["name"]:
                if fail_second_card["fail"]:
                    return httpx.Response(500, json={"error": {"message": "mock upstream 500"}})
                return _responses_ok(
                    {
                        "summary": "重试成功",
                        "captionZh": "核对点",
                        "captionEn": "Checkpoints",
                        "ratio": "1:1",
                        "refIds": ["elder"],
                        "copy": c["copy"],
                        "prompt": "画幅 1:1 方形\n老师傅展示核对点。",
                        "splitNeeded": False,
                        "splitReason": "",
                        "warnings": [],
                    }
                )
            # 第一组连续拆 2 次 -> 共 3 张子卡
            if splits_requested["n"] < 2 and len(c["copy"]) >= 2:
                splits_requested["n"] += 1
                return _responses_ok(
                    {
                        "summary": "需拆图",
                        "captionZh": "",
                        "captionEn": "",
                        "ratio": "3:2",
                        "refIds": ["robot"],
                        "copy": c["copy"],
                        "prompt": "",
                        "splitNeeded": True,
                        "splitReason": "步骤过多需拆分",
                        "warnings": [],
                    }
                )
            return _responses_ok(
                {
                    "summary": c["name"],
                    "captionZh": c["name"],
                    "captionEn": "Step",
                    "ratio": "3:2",
                    "refIds": ["robot"],
                    "copy": c["copy"],
                    "prompt": f"画幅 3:2 横版\n小机器人指引{c['name']}。",
                    "splitNeeded": False,
                    "splitReason": "",
                    "warnings": [],
                }
            )
        raise AssertionError(f"Unexpected payload: {payload}")

    client, app = _make_app(tmp_path, monkeypatch, handler)
    md = (
        "# 拆卡与失败隔离测试\n\n"
        "第一段描述完整四步流程的前半段内容和状态。\n\n"
        "第二段描述完整四步流程的后半段内容和异常分支。\n\n"
        "第三段作为中间保留文字承接上下文。\n\n"
        "第四段给出核对点 A 和核对点 B 的关键检查项。\n"
    )
    art = client.post("/api/articles", json={"text": md, "readingLayout": "paired"}).json()
    aid = art["id"]
    job = app.state.job_runner.start_auto_layout(aid, run_async=False)

    assert job["status"] == "partial_failed"
    assert calls["plan"] == 1
    assert calls["review"] == 0
    # 拆成 3 张卡 + 1 张失败正文卡 = 4 张正文卡；live 复查识别到 3 张连续图（IMAGE_RUN），不重调全文模型
    assert job["diagnostics"]["splitCount"] == 2
    assert job["diagnostics"]["finalBodyCards"] == 4
    assert any(it["code"] == "IMAGE_RUN" for it in job["pacingIssues"])

    failed_cids = [cid for cid, meta in job["cards"].items() if meta["status"] == "failed"]
    assert len(failed_cids) == 1
    failed_cid = failed_cids[0]
    # 失败卡在 2 轮拆卡循环中没有被误重派（OpenAIResponsesClient 自身 5xx 重试 2 次共 3 次 HTTP，但 unit 仅派发 1 次）
    done_before_retry = {cid: card_calls[cid] for cid, meta in job["cards"].items() if meta["status"] == "done"}
    failed_calls_before = card_calls[failed_cid]

    # 单卡重试失败卡：不动任何已成功卡
    fail_second_card["fail"] = False
    retried = app.state.job_runner.retry_job(job["id"], target_type="card", target_id=failed_cid, run_async=False)
    assert retried["status"] == "completed", retried
    assert card_calls[failed_cid] == failed_calls_before + 1
    for cid, prev_cnt in done_before_retry.items():
        assert card_calls[cid] == prev_cnt

    # 额外验证：超过拆图上限（MAX_SPLIT_RETRIES=2）仍返回 splitNeeded=True 且 prompt 为空 -> 必须失败，禁止空提示词成功
    def always_split_handler(req: httpx.Request) -> httpx.Response:
        body = json.loads(req.content.decode("utf-8"))
        payload = json.loads(body["input"][0]["content"][0]["text"])
        if "chunkId" in payload:
            return _responses_ok(
                {
                    "titleZh": payload["titleZh"],
                    "titleEn": "Always Split",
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
                    "articleType": "教程",
                    "headingReason": "",
                    "headings": [],
                    "dividerBeforeIds": [],
                    "signatureId": "manuals",
                    "ratioReason": "",
                    "cover": {"type": "cover", "goal": "封面", "roles": ["elder"], "copy": [["标题", "Title"]]},
                    "groups": [
                        {
                            "sourceIds": [pids[0]],
                            "after": ["", ""],
                            "cards": [
                                {
                                    "type": "info",
                                    "mode": "inline",
                                    "name": "无限拆卡",
                                    "goal": "测试上限",
                                    "roles": ["robot"],
                                    "copy": [["A", "A"], ["B", "B"], ["C", "C"], ["D", "D"]],
                                }
                            ],
                        }
                    ],
                    "warnings": [],
                }
            )
        if "card" in payload:
            c = payload["card"]
            if c["type"] == "cover":
                return _responses_ok(
                    {
                        "summary": "封面",
                        "captionZh": "封面",
                        "captionEn": "Cover",
                        "ratio": "2.35:1",
                        "refIds": ["elder"],
                        "copy": c["copy"],
                        "prompt": "2.35:1 超宽横版公众号头图",
                        "splitNeeded": False,
                        "splitReason": "",
                        "warnings": [],
                    }
                )
            return _responses_ok(
                {
                    "summary": "仍需拆",
                    "captionZh": "",
                    "captionEn": "",
                    "ratio": "3:2",
                    "refIds": ["robot"],
                    "copy": c["copy"],
                    "prompt": "",
                    "splitNeeded": True,
                    "splitReason": "依然太挤",
                    "warnings": [],
                }
            )
        raise AssertionError(f"Unexpected payload: {payload}")

    client2, app2 = _make_app(tmp_path / "sub2", monkeypatch, always_split_handler)
    art2 = client2.post("/api/articles", json={"text": "# 超限拆图测试\n\n包含四个复杂要点的超长技术段落。\n", "readingLayout": "paired"}).json()
    job2 = app2.state.job_runner.start_auto_layout(art2["id"], run_async=False)
    assert job2["status"] == "partial_failed"
    bundle2 = client2.get(f"/api/articles/{art2['id']}").json()
    body_cards2 = [c for c in bundle2["cards"] if not c["isCover"]]
    assert any(c["state"] == "failed" for c in body_cards2)
    # 绝不允许任何标为 done 的卡片拥有空提示词
    for cid, meta in job2["cards"].items():
        if meta["status"] == "done":
            card_obj = next(c for c in bundle2["cards"] if c["id"] == cid)
            assert card_obj["prompt"].strip() != ""
