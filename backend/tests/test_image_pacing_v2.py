"""双语图文排版优化方案（v2）专项单元测试与端到端回归测试。

覆盖清单（对应 design/workbench-image-pacing-v2.md §5）：
- 分档边界（0 / 1 / 300 / 301 / 600 / 601 / 1000 / 1001 / 1500 / 1501 / 2500 / 2501）
- 零图必须重试（即使给了 ratioReason 也拦截）
- 少图无理由拦截、有理由放行并提示、低占比仅提示不重试
- 无可转图段落 / 全受保护块豁免
- 合法高替换比例（>65% 无需解释直接放行）
- 非法跨节与双语图后说明缺失拦截
- 单组多卡 & 隔着标题的连续大图复查提醒（不触发重试）
- 横版（3:2）画幅校验与非法画幅/描述冲突自动重试，并与生图尺寸对齐
- 单组拆成多卡与任务诊断指标/日志记录
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Callable

import httpx
import pytest
from fastapi.testclient import TestClient

from app.ai.client import OpenAIResponsesClient
from app.ai.validators import (
    AIValidationError,
    compute_plan_budget,
    validate_card_prompt,
    validate_card_revise,
    validate_full_plan,
)
from app.config import load_settings
from app.image_gen_service import resolve_generation_size
from app.main import create_app


def _responses_ok(obj: dict[str, Any]) -> httpx.Response:
    return httpx.Response(
        200,
        json={
            "id": "resp_pacing_v2",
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


@pytest.mark.parametrize(
    ("cjk", "expected_min", "expected_rec", "expected_warn"),
    [
        # V3 口径统一：0 字为 0.0，其余所有分档的编辑参考低占比提醒线统一为 35%（原 V2 为 15%～30%）
        (0, 0, [0, 0], 0.0),
        (1, 1, [1, 2], 0.35),
        (300, 1, [1, 2], 0.35),
        (301, 2, [2, 3], 0.35),
        (600, 2, [2, 3], 0.35),
        (601, 3, [3, 5], 0.35),
        (1000, 3, [3, 5], 0.35),
        (1001, 4, [4, 6], 0.35),
        (1500, 4, [4, 6], 0.35),
        (1501, 5, [5, 8], 0.35),
        (2500, 5, [5, 8], 0.35),
        (2501, 6, [6, 10], 0.35),
    ],
)
def test_compute_plan_budget_boundaries(
    cjk: int,
    expected_min: int,
    expected_rec: list[int],
    expected_warn: float,
) -> None:
    budget = compute_plan_budget(cjk)
    assert budget["totalCjk"] == cjk
    assert budget["minBodyCards"] == expected_min
    assert budget["recommendedBodyCards"] == expected_rec
    assert budget["ratioWarnThreshold"] == expected_warn


def test_full_plan_zero_cards_rejected_and_below_min_with_reason_allowed() -> None:
    ids = ["p1", "p2", "p3", "p4", "p5"]
    cjk_map = {"p1": 160, "p2": 160, "p3": 160, "p4": 160, "p5": 160}  # 800 字 -> 最少 3 张, 提醒线 25%
    cover = {"type": "cover", "goal": "封面", "roles": ["elder"], "copy": [["标题", "Title"]]}
    one_card = [{"type": "compare", "name": "窗口对照", "goal": "解释两个窗口差别", "roles": ["robot"], "copy": [["差异", "Diff"]]}]

    # 1. 有可转图内容却规划 0 张图：即便提供 ratioReason 也必须报错重试
    with pytest.raises(AIValidationError, match="不能规划 0 张") as exc_zero:
        validate_full_plan(
            {"cover": cover, "groups": [], "ratioReason": "想保留全部纯文字", "warnings": []},
            ordered_pair_ids=ids,
            protected_ids=set(),
            available_roles={"elder", "robot"},
            doc_node_order=ids,
            pair_cjk_map=cjk_map,
        )
    assert exc_zero.value.field == "groups"

    # 2. 非零但低于下限（1 < 3）且无 ratioReason -> 报错要求补充或说明
    with pytest.raises(AIValidationError, match="低于篇幅下限") as exc_low:
        validate_full_plan(
            {
                "cover": cover,
                "groups": [{"sourceIds": ["p2"], "after": ["", ""], "cards": one_card}],
                "ratioReason": "",
                "warnings": [],
            },
            ordered_pair_ids=ids,
            protected_ids=set(),
            available_roles={"elder", "robot"},
            doc_node_order=ids,
            pair_cjk_map=cjk_map,
        )
    assert exc_low.value.field == "ratioReason"

    # 3. 非零但低于下限（1 < 3）且有具体理由 -> 放行并记录少图说明与低占比提醒（20% < 25%）
    res_low = validate_full_plan(
        {
            "cover": cover,
            "groups": [{"sourceIds": ["p2"], "after": ["", ""], "cards": one_card}],
            "ratioReason": "其余段落为可复制报障原话与简短结论，文字更快读完。",
            "warnings": [],
        },
        ordered_pair_ids=ids,
        protected_ids=set(),
        available_roles={"elder", "robot"},
        doc_node_order=ids,
        pair_cjk_map=cjk_map,
    )
    assert any("少图依据" in w for w in res_low["warnings"])
    assert any("20%" in w and "提醒线" in w for w in res_low["warnings"])


def test_full_plan_exempts_no_convertible_paragraphs_and_allows_high_ratio() -> None:
    cover = {"type": "cover", "goal": "封面", "roles": ["elder"], "copy": [["标题", "Title"]]}

    # 1. 全受保护块（无可转图段落）-> 豁免零图检查并写明原因
    exempt = validate_full_plan(
        {"cover": cover, "groups": [], "ratioReason": "", "warnings": []},
        ordered_pair_ids=[],
        protected_ids={"code_1", "table_1"},
        available_roles={"elder", "robot"},
        doc_node_order=["code_1", "table_1"],
        pair_cjk_map={},
    )
    assert any("跳过配图数量检查" in w for w in exempt["warnings"])

    # 2. 合法高替换比例（90% 汉字转图，不填 ratioReason）-> 直接放行，不触发报错或重试
    ids = ["p1", "p2", "p3", "p4", "p5"]
    cjk_map = {"p1": 60, "p2": 180, "p3": 180, "p4": 180, "p5": 180}  # 780 字 -> 最少 3 张
    card = lambda name: [{"type": "flow", "name": name, "goal": f"讲清{name}", "roles": ["robot"], "copy": [[name, name]]}]
    high_res = validate_full_plan(
        {
            "cover": cover,
            "groups": [
                {"sourceIds": ["p2"], "after": ["承接1。", "Next 1."], "cards": card("环节1")},
                {"sourceIds": ["p3"], "after": ["承接2。", "Next 2."], "cards": card("环节2")},
                {"sourceIds": ["p4", "p5"], "after": ["", ""], "cards": card("环节3")},
            ],
            "ratioReason": "",
            "warnings": [],
        },
        ordered_pair_ids=ids,
        protected_ids=set(),
        available_roles={"elder", "robot"},
        doc_node_order=ids,
        pair_cjk_map=cjk_map,
    )
    assert len(high_res["groups"]) == 3
    assert not any("提醒线" in w for w in high_res["warnings"])


def test_full_plan_cross_section_after_missing_and_review_warnings() -> None:
    cover = {"type": "cover", "goal": "封面", "roles": ["elder"], "copy": [["标题", "Title"]]}
    structure = [
        {"id": "intro", "kind": "p"},
        {"id": "h1", "kind": "bilingualHeading", "zh": "第一部分", "en": "Part 1"},
        {"id": "p1", "kind": "p"},
        {"id": "h2", "kind": "bilingualHeading", "zh": "第二部分", "en": "Part 2"},
        {"id": "p2", "kind": "p"},
        {"id": "p3", "kind": "p"},
    ]
    node_order = [s["id"] for s in structure]
    pair_ids = ["intro", "p1", "p2", "p3"]
    cjk_map = {"intro": 80, "p1": 150, "p2": 150, "p3": 120}

    # 1. 非法跨节（跨越已有标题 h2）
    with pytest.raises(AIValidationError, match="严格连续"):
        validate_full_plan(
            {
                "cover": cover,
                "groups": [
                    {
                        "sourceIds": ["p1", "p2"],
                        "after": ["", ""],
                        "cards": [{"type": "info", "name": "跨节", "goal": "错", "roles": ["robot"], "copy": [["a", "b"]]}],
                    }
                ],
                "warnings": [],
            },
            ordered_pair_ids=pair_ids,
            protected_ids={"h1", "h2"},
            available_roles={"elder", "robot"},
            doc_node_order=node_order,
            pair_cjk_map=cjk_map,
            structure=structure,
        )

    # 2. 双语图后说明缺失英文
    with pytest.raises(AIValidationError, match="图后说明"):
        validate_full_plan(
            {
                "cover": cover,
                "groups": [
                    {
                        "sourceIds": ["p1"],
                        "after": ["只有中文说明", ""],
                        "cards": [{"type": "info", "name": "单语", "goal": "错", "roles": ["robot"], "copy": [["a", "b"]]}],
                    }
                ],
                "warnings": [],
            },
            ordered_pair_ids=pair_ids,
            protected_ids={"h1", "h2"},
            available_roles={"elder", "robot"},
            doc_node_order=node_order,
            pair_cjk_map=cjk_map,
            structure=structure,
        )

    # 3. 单组多卡 + 隔着标题的连续大图均纳入复查 warnings（不触发异常）
    reviewed = validate_full_plan(
        {
            "cover": cover,
            "groups": [
                {
                    "sourceIds": ["p1"],
                    "after": ["", ""],
                    "cards": [
                        {"type": "compare", "name": "卡1", "goal": "解释1", "roles": ["robot"], "copy": [["1", "1"]]},
                        {"type": "info", "name": "卡2", "goal": "解释2", "roles": ["elder"], "copy": [["2", "2"]]},
                    ],
                },
                {
                    "sourceIds": ["p2"],
                    "after": ["", ""],
                    "cards": [
                        {"type": "flow", "name": "卡3", "goal": "解释3", "roles": ["robot"], "copy": [["3", "3"]]},
                    ],
                },
            ],
            "warnings": [],
        },
        ordered_pair_ids=pair_ids,
        protected_ids={"h1", "h2"},
        available_roles={"elder", "robot"},
        doc_node_order=node_order,
        pair_cjk_map=cjk_map,
        structure=structure,
    )
    assert any("规划了 2 张卡片" in w for w in reviewed["warnings"])
    assert any("仅隔章节标题" in w for w in reviewed["warnings"])


def test_card_prompt_ratio_validation_and_revise_consistency() -> None:
    base = {
        "summary": "窗口对照",
        "captionZh": "窗口对照",
        "captionEn": "Window comparison",
        "refIds": ["robot"],
        "copy": [["按床位", "By bed"]],
        "splitNeeded": False,
        "splitReason": "",
        "warnings": [],
    }

    # 正文卡合法横版 3:2（支持全角冒号归一化）与生图尺寸一致
    ok_3_2 = validate_card_prompt(
        {**base, "ratio": "3：2", "prompt": "3:2 横版双栏对照图，小机器人指向两块屏幕差异。"},
        available_refs={"elder", "robot"},
        card_type="compare",
    )
    assert ok_3_2["ratio"] == "3:2"
    assert resolve_generation_size("compare", ok_3_2["ratio"], False) == "1536x1024"

    # 非法画幅（如 4:3 或附带中文）应拦截并指出 ratio 字段
    with pytest.raises(AIValidationError, match="仅允许 '3:2'") as exc_bad:
        validate_card_prompt(
            {**base, "ratio": "4:3", "prompt": "横版对照图。"},
            available_refs={"elder", "robot"},
            card_type="compare",
        )
    assert exc_bad.value.field == "ratio"

    # ratio 与 prompt 冲突（ratio=3:2 但 prompt 写了 2:3）应拦截
    with pytest.raises(AIValidationError, match="画幅指令与 ratio 字段严格一致"):
        validate_card_prompt(
            {**base, "ratio": "3:2", "prompt": "2:3 竖版双栏对照图，小机器人指向屏幕。"},
            available_refs={"elder", "robot"},
            card_type="compare",
        )

    # 漫画卡必须 1024x2320
    with pytest.raises(AIValidationError, match="1024x2320"):
        validate_card_prompt(
            {**base, "ratio": "3:2", "prompt": "四格漫画"},
            available_refs={"elder", "robot"},
            card_type="comic",
        )

    # 单卡改稿同样拦截非法 ratio
    with pytest.raises(AIValidationError, match="仅允许 '3:2'"):
        validate_card_revise(
            {
                "targetId": "card_1",
                "changeSummary": "改为横版",
                "replacement": {
                    "cardType": "compare",
                    "summary": "横版对照",
                    "captionZh": "对照",
                    "captionEn": "Compare",
                    "ratio": "16:9",
                    "refIds": ["robot"],
                    "copy": [["按床位", "By bed"]],
                    "prompt": "16:9 横版对照图",
                    "splitNeeded": False,
                },
                "warnings": [],
            },
            expected_target_id="card_1",
            available_refs={"elder", "robot"},
            expected_card_type="compare",
        )


def test_e2e_zero_card_retry_landscape_retry_split_and_diagnostics(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """端到端验证：零图规划自动重试、横版画幅错误重试、单组拆成多卡、最终写库 ratio 与日志诊断字段。"""
    plan_calls = {"n": 0}
    card_calls: dict[str, int] = {}
    split_triggered = {"done": False}

    def handler(req: httpx.Request) -> httpx.Response:
        body = json.loads(req.content.decode("utf-8"))
        payload = json.loads(body["input"][0]["content"][0]["text"])

        if "chunkId" in payload:
            return _responses_ok(
                {
                    "titleZh": payload["titleZh"],
                    "titleEn": "Monitor Data Missing",
                    "blocks": [
                        {
                            "sourceIds": [b["id"]],
                            "kind": "protected" if b["protected"] else b["kind"],
                            "zh": "" if b["protected"] else b["zh"],
                            "en": "" if b["protected"] else "Hospital monitor data workflow explanation.",
                            "translated": not b["protected"],
                        }
                        for b in payload["blocks"]
                    ],
                    "warnings": [],
                }
            )

        if "paragraphs" in payload and "budget" in payload:
            plan_calls["n"] += 1
            pids = [p["id"] for p in payload["paragraphs"]]
            if plan_calls["n"] == 1:
                # 首次故意规划 0 张图 -> 触发自动重试
                return _responses_ok(
                    {
                        "articleType": "现场排查",
                        "headingReason": "",
                        "headings": [],
                        "dividerBeforeIds": [],
                        "signatureId": "field",
                        "ratioReason": "试试零图",
                        "cover": {"type": "cover", "goal": "封面", "roles": ["elder", "robot"], "copy": [["监护仪数据去哪了", "Where did the monitor data go?"]]},
                        "groups": [],
                        "warnings": [],
                    }
                )
            # 第 2 次规划 1 个图组（1 张 compare 卡），附带 ratioReason
            return _responses_ok(
                {
                    "articleType": "现场排查",
                    "headingReason": "",
                    "headings": [],
                    "dividerBeforeIds": [],
                    "signatureId": "field",
                    "ratioReason": "短故事仅需核心对照图解，文字交代前提与结论。",
                    "cover": {"type": "cover", "goal": "封面", "roles": ["elder", "robot"], "copy": [["监护仪数据去哪了", "Where did the monitor data go?"]]},
                    "groups": [
                        {
                            "sourceIds": [pids[1]],
                            "after": ["核对设备编号后再看下个采集点。", "Check the device ID before the next interval."],
                            "cards": [
                                {
                                    "type": "compare",
                                    "name": "两张窗口对照",
                                    "goal": "回答为什么中央监护和护理记录单看到的不是同一口径",
                                    "roles": ["robot"],
                                    "copy": [
                                        ["中央监护按床位看实时数值", "Central monitor shows live bed values"],
                                        ["护理记录单按患者和时间查记录", "Nursing chart queries by patient and time"],
                                    ],
                                }
                            ],
                        }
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
                        "summary": "监护仪排查封面",
                        "captionZh": "封面",
                        "captionEn": "Cover",
                        "ratio": "2.35:1",
                        "refIds": ["elder", "robot"],
                        "copy": c["copy"],
                        "prompt": "2.35:1 超宽横版公众号头图，纵向中间 20%～80% 安全区内展示标题与师徒角色。",
                        "splitNeeded": False,
                        "splitReason": "",
                        "warnings": [],
                    }
                )

            # 非封面卡首次触发单组拆成多卡
            if not split_triggered["done"]:
                split_triggered["done"] = True
                return _responses_ok(
                    {
                        "summary": "需要拆为两张横版对照卡",
                        "captionZh": "",
                        "captionEn": "",
                        "ratio": "3:2",
                        "refIds": ["robot"],
                        "copy": c["copy"],
                        "prompt": "",
                        "splitNeeded": True,
                        "splitReason": "双语对照信息拆成两张 3:2 横图更易读",
                        "warnings": [],
                    }
                )

            # 拆卡后第一张子卡首次故意返回非法 ratio="4:3"，验证横版重试收敛到 "3:2"
            if card_calls[cid] == 2:
                return _responses_ok(
                    {
                        "summary": "窗口口径对照（上）",
                        "captionZh": "窗口对照",
                        "captionEn": "Window comparison",
                        "ratio": "4:3",
                        "refIds": ["robot"],
                        "copy": c["copy"],
                        "prompt": "3:2 横版对照图，小机器人指向左侧监护屏。",
                        "splitNeeded": False,
                        "splitReason": "",
                        "warnings": [],
                    }
                )

            return _responses_ok(
                {
                    "summary": "窗口口径对照",
                    "captionZh": "窗口对照",
                    "captionEn": "Window comparison",
                    "ratio": "3:2",
                    "refIds": ["robot"],
                    "copy": c["copy"],
                    "prompt": "3:2 横版双栏对照图，小机器人用手指指向两块屏幕的核心差异。",
                    "splitNeeded": False,
                    "splitReason": "",
                    "warnings": [],
                }
            )

        raise AssertionError(f"Unexpected payload: {payload}")

    client, app = _make_app(tmp_path, monkeypatch, handler)
    md = (
        "# 监护仪明明有数据，为什么系统里却看不到？\n\n"
        "早上护士指着中央监护屏上的 80 问，为什么护理记录单这一栏是空的。\n\n"
        "中央监护按床位直接接收实时波形和数值，而护理记录单按患者编号和采集时间点查询入库记录，两者看的根本不是同一张表。\n\n"
        "把换机后的新旧设备编号重新对应上，下一个时间点就恢复了。\n"
    )
    art = client.post("/api/articles", json={"text": md, "readingLayout": "paired"}).json()
    aid = art["id"]

    job = app.state.job_runner.start_auto_layout(aid, run_async=False)
    assert job["status"] == "completed", job
    assert plan_calls["n"] == 2  # 零图被拦截并自动重试一次成功

    # 验证单组拆成 2 张正文卡，且写库画幅均为 3:2（与生图 1536x1024 对应）
    bundle = client.get(f"/api/articles/{aid}").json()
    body_cards = [c for c in bundle["cards"] if not c["isCover"]]
    assert len(body_cards) == 2
    assert all(c["ratio"] == "3:2" for c in body_cards)
    assert all(resolve_generation_size(c["cardType"], c["ratio"], False) == "1536x1024" for c in body_cards)

    # 验证任务诊断字段独立记录（实际替换比例、图组数、规划卡数、拆卡后卡数与拆卡次数）
    diag = job["diagnostics"]
    assert diag["totalCjk"] > 0
    assert 0 < diag["convertedRatio"] < 1
    assert diag["groupCount"] == 1
    assert diag["plannedBodyCards"] == 1
    assert diag["finalBodyCards"] == 2
    assert diag["splitCount"] == 1

    # 验证滚动日志文件写入了结构化指标
    log_path = app.state.settings.logs_dir / "ai-pipeline.log"
    assert log_path.is_file()
    records = [json.loads(line) for line in log_path.read_text(encoding="utf-8").splitlines() if line.strip()]
    plan_ok = [r for r in records if r.get("event") == "stage_end" and r.get("stage") == "plan" and r.get("status") == "ok"]
    cards_ok = [r for r in records if r.get("event") == "stage_end" and r.get("stage") == "cards" and r.get("status") == "ok"]
    assert plan_ok and plan_ok[-1]["group_count"] == 1 and plan_ok[-1]["planned_card_count"] == 1
    assert cards_ok and cards_ok[-1]["final_card_count"] == 2 and cards_ok[-1]["split_count"] == 1


# ======================================================================
# V3 Batch 1 专项回归（对应 design/workbench-layout-workflow-v3.md §7 T02 / T03 / T06 / T11）
# ======================================================================


def test_t03_ratio_thresholds_never_raise_structure_error() -> None:
    """T03: 34.9%、35%、50%、超过 50% 均不能单因比例抛结构错误；缺失 mode 兼容回退 inline。"""
    cover = {"type": "cover", "goal": "封面", "roles": ["elder"], "copy": [["标题", "Title"]]}
    # 构造 1000 字，minBodyCards = 3，测试 34.9%(349字)、35%(350字)、50%(500字)、65%(650字)
    for converted_cjk, expect_warn in ((349, True), (350, False), (500, False), (650, False)):
        rem = 1000 - converted_cjk
        cjk_map = {"p1": 100, "p2": 100, "p3": converted_cjk - 200, "p4": rem}
        ids = ["p1", "p2", "p3", "p4"]
        res = validate_full_plan(
            {
                "cover": cover,
                "groups": [
                    {"sourceIds": ["p1"], "after": ["", ""], "cards": [{"type": "info", "mode": "inline", "name": "A", "goal": "A", "roles": ["robot"], "copy": [["A", "A"]]}]},
                    {"sourceIds": ["p2"], "after": ["", ""], "cards": [{"type": "compare", "mode": "standalone", "name": "B", "goal": "B", "roles": ["elder"], "copy": [["B", "B"]]}]},
                    {"sourceIds": ["p3"], "after": ["", ""], "cards": [{"type": "flow", "name": "C", "goal": "C", "roles": ["robot"], "copy": [["C", "C"]]}]},
                ],
                "ratioReason": "",
                "warnings": [],
            },
            ordered_pair_ids=ids,
            protected_ids=set(),
            available_roles={"elder", "robot"},
            doc_node_order=ids,
            pair_cjk_map=cjk_map,
        )
        assert res["groups"][2]["cards"][0]["mode"] == "inline"
        assert res.get("_compatEvents")
        has_warn = any("提醒线" in w for w in res["warnings"])
        assert has_warn is expect_warn

    # 非法 mode 报字段错误
    with pytest.raises(AIValidationError, match="mode 非法") as exc_mode:
        validate_full_plan(
            {
                "cover": cover,
                "groups": [
                    {"sourceIds": ["p1"], "after": ["", ""], "cards": [{"type": "info", "mode": "poster", "name": "A", "goal": "A", "roles": ["robot"], "copy": [["A", "A"]]}]}
                ],
                "warnings": [],
            },
            ordered_pair_ids=["p1"],
            protected_ids=set(),
            available_roles={"elder", "robot"},
            doc_node_order=["p1"],
            pair_cjk_map={"p1": 120},
        )
    assert exc_mode.value.field == "groups.cards.mode"


def test_t06_three_ratios_modes_revise_guards_and_snapshot_roundtrip(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """T06: 3:2 / 1:1 / 2:3 三画幅校验、防正文数字比误报、方向/像素冲突、正文禁改封面、拆图建议不覆盖原卡、visualMode 与快照往返。"""
    base = {
        "summary": "字段结构",
        "captionZh": "字段结构",
        "captionEn": "Field structure",
        "refIds": ["robot"],
        "copy": [["字段", "Field"]],
        "splitNeeded": False,
        "splitReason": "",
        "warnings": [],
    }

    # 1. 三画幅正常通过，且正文里的 1:1 映射 / 10:30 / 2:30 不触发误报
    for ratio, first_line, expected_size in (
        ("3:2", "画幅 3:2 横版", "1536x1024"),
        ("1:1", "画幅 1:1 方形", "1024x1024"),
        ("2:3", "画幅 2:3 竖版", "1024x1536"),
    ):
        ok = validate_card_prompt(
            {
                **base,
                "ratio": ratio,
                "prompt": f"{first_line}\n小机器人指向画面中心，图内文案含「1:1 映射对应」「10:30 采集」「医患比 2:30」。",
            },
            available_refs={"elder", "robot"},
            card_type="info",
        )
        assert ok["ratio"] == ratio
        assert resolve_generation_size("info", ok["ratio"], False) == expected_size

    # 2. 方向冲突与像素冲突拦截
    with pytest.raises(AIValidationError, match="版式方向"):
        validate_card_prompt(
            {**base, "ratio": "1:1", "prompt": "画幅 1:1 竖版\n小机器人指向结构图。"},
            available_refs={"elder", "robot"},
            card_type="info",
        )
    with pytest.raises(AIValidationError, match="冲突像素尺寸"):
        validate_card_prompt(
            {**base, "ratio": "1:1", "prompt": "画幅 1:1 方形\n按 1024x1536 输出。"},
            available_refs={"elder", "robot"},
            card_type="info",
        )

    # 3. 封面与正文禁止互转
    with pytest.raises(AIValidationError, match="不能改为封面"):
        validate_card_revise(
            {
                "targetId": "card_body",
                "changeSummary": "改成封面",
                "replacement": {
                    "cardType": "cover",
                    "summary": "封面",
                    "captionZh": "封面",
                    "captionEn": "Cover",
                    "ratio": "2.35:1",
                    "refIds": ["elder"],
                    "copy": [["标题", "Title"]],
                    "prompt": "2.35:1 超宽横版公众号头图",
                    "splitNeeded": False,
                },
                "warnings": [],
            },
            expected_target_id="card_body",
            available_refs={"elder", "robot"},
            expected_card_type="info",
        )

    # 4. 端到端验证 inline/standalone 落库、方图生图尺寸、单卡修改返回 splitNeeded=true 强制 replacement=null、快照往返
    captured_revise_payloads: list[dict[str, Any]] = []

    def handler(req: httpx.Request) -> httpx.Response:
        body = json.loads(req.content.decode("utf-8"))
        payload = json.loads(body["input"][0]["content"][0]["text"])
        if "chunkId" in payload:
            return _responses_ok(
                {
                    "titleZh": payload["titleZh"],
                    "titleEn": "Square & Mode Test",
                    "blocks": [
                        {
                            "sourceIds": [b["id"]],
                            "kind": "protected" if b["protected"] else b["kind"],
                            "zh": "" if b["protected"] else b["zh"],
                            "en": "" if b["protected"] else "Hospital system explanation.",
                            "translated": not b["protected"],
                        }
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
                        {
                            "sourceIds": [pids[1]],
                            "after": ["", ""],
                            "cards": [
                                {
                                    "type": "info",
                                    "mode": "inline",
                                    "name": "字段身份",
                                    "goal": "说明单条监护数据的字段构成",
                                    "roles": ["robot"],
                                    "copy": [["床位", "Bed"], ["患者ID", "Patient ID"]],
                                }
                            ],
                        },
                        {
                            "sourceIds": [pids[2]],
                            "after": ["", ""],
                            "cards": [
                                {
                                    "type": "checklist",
                                    "mode": "standalone",
                                    "name": "排查清单",
                                    "goal": "提供可独立保存的 3 条排查步骤",
                                    "roles": ["elder"],
                                    "copy": [["核对床位", "Check bed"], ["核对设备", "Check device"]],
                                }
                            ],
                        },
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
                        "prompt": "2.35:1 超宽横版公众号头图，1536x1024 母图居中安全区。",
                        "splitNeeded": False,
                        "splitReason": "",
                        "warnings": [],
                    }
                )
            if c["mode"] == "inline":
                # 确认 inline 卡收到了前后相邻保留段只读上下文
                assert payload["context"]["prevParagraph"] is not None
                return _responses_ok(
                    {
                        "summary": "方图字段结构",
                        "captionZh": "字段结构",
                        "captionEn": "Field structure",
                        "ratio": "1:1",
                        "refIds": ["robot"],
                        "copy": c["copy"],
                        "prompt": "画幅 1:1 方形\n中心卡片展示 4 个字段，小机器人指向患者 ID。",
                        "splitNeeded": False,
                        "splitReason": "",
                        "warnings": [],
                    }
                )
            return _responses_ok(
                {
                    "summary": "独立排查清单",
                    "captionZh": "排查清单",
                    "captionEn": "Checklist",
                    "ratio": "2:3",
                    "refIds": ["elder"],
                    "copy": c["copy"],
                    "prompt": "画幅 2:3 竖版\n老师傅指向三条排查核对项。",
                    "splitNeeded": False,
                    "splitReason": "",
                    "warnings": [],
                }
            )
        if "targetId" in payload:
            captured_revise_payloads.append(payload)
            return _responses_ok(
                {
                    "targetId": payload["targetId"],
                    "changeSummary": "内容过多建议拆图",
                    "replacement": {
                        "cardType": "info",
                        "summary": "需拆图",
                        "captionZh": "",
                        "captionEn": "",
                        "ratio": "1:1",
                        "refIds": ["robot"],
                        "copy": [["字段", "Field"]],
                        "prompt": "",
                        "splitNeeded": True,
                    },
                    "warnings": ["建议拆成两张图"],
                }
            )
        raise AssertionError(f"Unexpected payload: {payload}")

    client, app = _make_app(tmp_path, monkeypatch, handler)
    md = (
        "# 测试方图与模式\n\n"
        "开篇保留段，说明背景问题。\n\n"
        "单条数据包含床位号、患者编号、时间戳和数值四个核心字段。\n\n"
        "排查时依次核对床位绑定、设备序列号和采集时间点。\n\n"
        "结尾保留段，方便读者复盘。\n"
    )
    art = client.post("/api/articles", json={"text": md, "readingLayout": "paired"}).json()
    aid = art["id"]
    job = app.state.job_runner.start_auto_layout(aid, run_async=False)
    assert job["status"] == "completed", job

    bundle = client.get(f"/api/articles/{aid}").json()
    body_cards = [c for c in bundle["cards"] if not c["isCover"]]
    cover_card = next(c for c in bundle["cards"] if c["isCover"])
    assert cover_card["visualMode"] is None
    inline_card = next(c for c in body_cards if c["visualMode"] == "inline")
    standalone_card = next(c for c in body_cards if c["visualMode"] == "standalone")
    assert inline_card["ratio"] == "1:1"
    assert resolve_generation_size(inline_card["cardType"], inline_card["ratio"], False) == "1024x1024"
    assert standalone_card["ratio"] == "2:3"

    # API 禁止正文改封面、封面改正文
    bad_body_to_cover = client.patch(
        f"/api/cards/{inline_card['id']}",
        json={"revision": bundle["revision"], "cardType": "cover"},
    )
    assert bad_body_to_cover.status_code == 400
    bad_cover_to_body = client.patch(
        f"/api/cards/{cover_card['id']}",
        json={"revision": bundle["revision"], "cardType": "info"},
    )
    assert bad_cover_to_body.status_code == 400

    # 修改 ratio / visualMode 推进 planVersion
    old_pv = inline_card["planVersion"]
    patched = client.patch(
        f"/api/cards/{inline_card['id']}",
        json={"revision": bundle["revision"], "ratio": "3:2", "visualMode": "standalone"},
    )
    assert patched.status_code == 200
    patched_card = next(c for c in patched.json()["cards"] if c["id"] == inline_card["id"])
    assert patched_card["planVersion"] == old_pv + 1
    assert patched_card["visualMode"] == "standalone"

    # 单卡修改透传只读 visualMode，且 splitNeeded=true 时强制返回 replacement=null，不覆盖原卡
    suggest = client.post(f"/api/cards/{inline_card['id']}/suggest", json={"feedback": "再加五条字段"})
    assert suggest.status_code == 200
    sdata = suggest.json()
    assert sdata["replacement"] is None
    assert captured_revise_payloads[-1]["target"]["visualMode"] == "standalone"

    # 新快照保存并恢复后保留 visualMode；且兼容缺失 visual_mode 的旧快照
    snap = client.post(
        f"/api/articles/{aid}/snapshots",
        json={"revision": patched.json()["revision"], "reason": "V3 快照往返"},
    ).json()
    assert snap["snapshotId"]
    # 再改回 inline，然后恢复到刚才的 standalone 快照
    patched2 = client.patch(
        f"/api/cards/{inline_card['id']}",
        json={"revision": patched.json()["revision"], "visualMode": "inline"},
    ).json()
    restored = client.post(
        f"/api/articles/{aid}/restore",
        json={"revision": patched2["revision"], "targetType": "snapshot", "snapshotId": snap["snapshotId"]},
    ).json()
    restored_card = next(c for c in restored["cards"] if c["id"] == inline_card["id"])
    assert restored_card["visualMode"] == "standalone"

    # 模拟旧快照 JSON 缺少 visual_mode 字段 -> 恢复不报错且置为 None
    with app.state.db.transaction() as conn:
        srow = conn.execute("SELECT id, cards_json FROM recovery_snapshots WHERE id = ?", (snap["snapshotId"],)).fetchone()
        legacy_cards = json.loads(srow["cards_json"])
        for lc in legacy_cards:
            lc.pop("visual_mode", None)
        conn.execute(
            "UPDATE recovery_snapshots SET cards_json = ? WHERE id = ?",
            (json.dumps(legacy_cards, ensure_ascii=False), snap["snapshotId"]),
        )
    restored_legacy = client.post(
        f"/api/articles/{aid}/restore",
        json={"revision": restored["revision"], "targetType": "snapshot", "snapshotId": snap["snapshotId"]},
    ).json()
    legacy_card = next(c for c in restored_legacy["cards"] if c["id"] == inline_card["id"])
    assert legacy_card["visualMode"] is None


def test_t02_author_draft_preservation_and_protected_blocks(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """T02: 既有标题、代码受保护块、引语、限定词、师徒对白与句界拆分英文对齐保持可追溯不变。"""

    def handler(req: httpx.Request) -> httpx.Response:
        body = json.loads(req.content.decode("utf-8"))
        payload = json.loads(body["input"][0]["content"][0]["text"])
        if "chunkId" in payload:
            out_blocks = []
            for b in payload["blocks"]:
                if b["protected"]:
                    out_blocks.append({"sourceIds": [b["id"]], "kind": "protected", "zh": "", "en": "", "translated": False})
                elif b["kind"] == "heading":
                    out_blocks.append({"sourceIds": [b["id"]], "kind": "heading", "zh": b["zh"], "en": "Device Binding Check", "translated": True})
                elif "假设这是某三甲医院" in b["zh"]:
                    # 验证完整句界拆为两段并各自英文对应
                    out_blocks.append({"sourceIds": [b["id"]], "kind": "paragraph", "zh": "假设这是某三甲医院 ICU 场景。", "en": "Assume this is a tertiary hospital ICU case.", "translated": True})
                    out_blocks.append({"sourceIds": [b["id"]], "kind": "paragraph", "zh": "仅适用于本次采集，先前空栏仍需人工核对。", "en": "This applies only to the next capture; prior blank slots still require manual check.", "translated": True})
                else:
                    out_blocks.append({"sourceIds": [b["id"]], "kind": b["kind"], "zh": b["zh"], "en": "Translated line.", "translated": True})
            return _responses_ok({"titleZh": payload["titleZh"], "titleEn": "Draft Preservation", "blocks": out_blocks, "warnings": []})
        if "paragraphs" in payload and "budget" in payload:
            pids = [p["id"] for p in payload["paragraphs"]]
            return _responses_ok(
                {
                    "articleType": "复盘",
                    "headingReason": "",
                    "headings": [],
                    "dividerBeforeIds": [],
                    "signatureId": "field",
                    "ratioReason": "保留其余关键前提与代码原样。",
                    "cover": {"type": "cover", "goal": "封面", "roles": ["elder"], "copy": [["标题", "Title"]]},
                    "groups": [
                        {
                            "sourceIds": [pids[0]],
                            "after": ["", ""],
                            "cards": [{"type": "info", "mode": "inline", "name": "关键说明", "goal": "说明场景前提", "roles": ["robot"], "copy": [["场景", "Case"]]}],
                        }
                    ],
                    "warnings": [],
                }
            )
        if "card" in payload:
            c = payload["card"]
            if c["type"] == "cover":
                return _responses_ok({"summary": "封面", "captionZh": "封面", "captionEn": "Cover", "ratio": "2.35:1", "refIds": ["elder"], "copy": c["copy"], "prompt": "2.35:1 超宽横版公众号头图", "splitNeeded": False, "splitReason": "", "warnings": []})
            return _responses_ok({"summary": "前提图", "captionZh": "前提", "captionEn": "Premise", "ratio": "3:2", "refIds": ["robot"], "copy": c["copy"], "prompt": "画幅 3:2 横版\n小机器人指向场景前提。", "splitNeeded": False, "splitReason": "", "warnings": []})
        raise AssertionError(f"Unexpected payload: {payload}")

    client, app = _make_app(tmp_path, monkeypatch, handler)
    md = (
        "# 监护仪排查原稿\n\n"
        "## 01 设备绑定核对\n\n"
        "假设这是某三甲医院 ICU 场景。仅适用于本次采集，先前空栏仍需人工核对。\n\n"
        "```hl7\n"
        "PID|1||P10086||张伟\n"
        "```\n\n"
        "「早上换过监护仪」，这句话才是排查突破口。\n"
    )
    art = client.post("/api/articles", json={"text": md, "readingLayout": "paired"}).json()
    aid = art["id"]
    job = app.state.job_runner.start_auto_layout(aid, run_async=False)
    assert job["status"] == "completed", job

    bundle = client.get(f"/api/articles/{aid}").json()
    nodes = bundle["document"]["content"]
    # 原有标题、代码块、引语与限定词均完整保留
    headings = [n for n in nodes if n["type"] == "bilingualHeading"]
    assert len(headings) == 1
    codes = [n for n in nodes if n["type"] == "protectedCodeBlock"]
    assert len(codes) == 1 and "P10086" in json.dumps(codes[0], ensure_ascii=False)
    doc_text = json.dumps(nodes, ensure_ascii=False)
    assert "先前空栏仍需人工核对" in doc_text
    assert "早上换过监护仪" in doc_text
    # 拆段后保留 originPairId 溯源与英译
    split_nodes = [n for n in nodes if n["type"] == "bilingualPair" and (n.get("attrs") or {}).get("originPairId")]
    assert len(split_nodes) == 1
    assert split_nodes[0]["attrs"]["enReady"] is True


def test_t11_legacy_db_upgrade_admin_override_conflicts_and_export(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """T11: 未升级旧库幂等迁移、管理员旧模板不覆盖且列出冲突键、旧任务 JSON 与文章导出/预检兼容。"""
    import sqlite3
    from app.db import Database

    # 1. 手工建一个缺少 visual_mode 列的旧库，验证重复 init_schema 幂等升级
    legacy_db_path = tmp_path / "legacy.db"
    raw_conn = sqlite3.connect(str(legacy_db_path))
    raw_conn.execute(
        """
        CREATE TABLE cards (
            id TEXT PRIMARY KEY,
            article_id TEXT NOT NULL,
            group_id TEXT,
            is_cover INTEGER NOT NULL DEFAULT 0,
            card_number INTEGER NOT NULL DEFAULT 0,
            card_type TEXT NOT NULL DEFAULT 'info',
            name TEXT NOT NULL DEFAULT '',
            summary TEXT NOT NULL DEFAULT '',
            caption_zh TEXT NOT NULL DEFAULT '',
            caption_en TEXT NOT NULL DEFAULT '',
            copy_json TEXT NOT NULL DEFAULT '[]',
            ref_ids_json TEXT NOT NULL DEFAULT '[]',
            ratio TEXT NOT NULL DEFAULT '2:3',
            prompt TEXT NOT NULL DEFAULT '',
            asset_id TEXT,
            state TEXT NOT NULL DEFAULT 'pending',
            source_revision INTEGER NOT NULL DEFAULT 1,
            plan_version INTEGER NOT NULL DEFAULT 1,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        )
        """
    )
    raw_conn.commit()
    raw_conn.close()

    db = Database(legacy_db_path)
    db.init_schema()  # 重复启动幂等
    conn = db.connect()
    try:
        cols = {str(r["name"]) for r in conn.execute("PRAGMA table_info(cards)").fetchall()}
        assert "visual_mode" in cols
    finally:
        conn.close()

    # 2. 管理员旧自定义模板（强制 2:3 竖版 & 机械切段 35～70）：不被覆盖，但明确报告冲突键
    def noop_handler(req: httpx.Request) -> httpx.Response:
        raise AssertionError("No AI call expected")

    monkeypatch.setenv("WORKBENCH_ADMIN_PASSCODE", "admin-v3-pass")
    client, app = _make_app(tmp_path, monkeypatch, noop_handler)
    assert client.post("/api/auth/admin/login", json={"passcode": "admin-v3-pass"}).status_code == 200
    with app.state.db.transaction() as c:
        c.execute(
            "INSERT INTO prompt_overrides(prompt_key, content, note, updated_at) VALUES (?, ?, ?, ?)",
            ("card_rule_info", "知识信息图：统一使用 2:3 竖版画幅，禁止横版。", "legacy portrait", "2026-01-01T00:00:00Z"),
        )
        c.execute(
            "INSERT INTO prompt_overrides(prompt_key, content, note, updated_at) VALUES (?, ?, ?, ?)",
            ("section_refine", "把长段机械切分为 35～70 字并全面改写润色。", "legacy split", "2026-01-01T00:00:00Z"),
        )

    prompts_resp = client.get("/api/admin/prompts")
    assert prompts_resp.status_code == 200
    pdata = prompts_resp.json()
    assert set(pdata["conflictKeys"]) >= {"card_rule_info", "section_refine"}
    # 验证未覆盖管理员模板内容
    info_item = next(it for it in pdata["items"] if it["key"] == "card_rule_info")
    assert info_item["isCustomized"] is True
    assert "统一使用 2:3 竖版" in info_item["currentContent"]

    # 3. 插入一条缺失新字段的旧任务 JSON，验证 get_job_status 兼容读取；且导出/预检正常
    art = client.post("/api/articles", json={"text": "# 旧稿兼容\n\n一段用于导出和预检的正文。\n"}).json()
    aid = art["id"]
    with app.state.db.transaction() as c:
        c.execute(
            """
            INSERT INTO jobs (id, article_id, base_revision, job_type, status, progress_json, error_code, error_message, invalidated, created_at, updated_at)
            VALUES ('job_legacy_01', ?, 1, 'auto_layout', 'completed', ?, '', '', 0, '2026-01-01T00:00:00Z', '2026-01-01T00:01:00Z')
            """,
            (aid, json.dumps({"stage": "done", "chunks": [], "cards": {}, "warnings": []})),
        )
    jresp = client.get("/api/jobs/job_legacy_01")
    assert jresp.status_code == 200
    assert jresp.json()["status"] == "completed"

    preview_resp = client.get(f"/api/articles/{aid}/preview")
    assert preview_resp.status_code == 200
    preflight_resp = client.post(f"/api/articles/{aid}/preflight")
    assert preflight_resp.status_code == 200
    export_resp = client.get(f"/api/articles/{aid}/export?format=clean_md")
    assert export_resp.status_code == 200

