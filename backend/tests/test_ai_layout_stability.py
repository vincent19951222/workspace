"""AI 排版稳定性修复回归测试：单换行导入、自适应拆段、规划强校验、意外异常兜底与脱敏滚动日志。"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient

from app.ai.client import OpenAIResponsesClient
from app.ai.validators import (
    AIValidationError,
    max_splits_for_cjk,
    validate_full_plan,
    validate_section_refine,
)
from app.config import load_settings
from app.importers.parser import parse_markdown_text
from app.main import create_app
from app.serializer.document import inline_nodes_to_markdown

ICD10_SINGLE_NL_TEXT = """被鸭子打了，也有专属编码：ICD-10 的奇妙世界
医院里每一个诊断，最后都要变成一串编码，这就是 ICD-10，世界卫生组织制定的《国际疾病分类》。病历首页、医保结算、DRG/DIP 付费，全都靠它。
它的规则很简单：一个字母加几位数字。比如 J18 是肺炎，I21 是急性心肌梗死。字母就像图书馆的分区，J 区放呼吸系统，I 区放循环系统。
真正有趣的是美国的扩展版 ICD-10-CM。为了把“怎么受的伤”记清楚，它细到让人怀疑编码员在写段子：
W61.62：被鸭子撞击
W56.22：被虎鲸撞击
V97.33：被吸进喷气式发动机
W22.02：走路撞上路灯杆
Y92.253：事故发生地点：歌剧院
更好玩的是编码最后还能加一个字母，表示这是第几次因为这件事来看病：A 是首次就诊，D 是后续复诊，S 是后遗症。所以 V97.33XD 的意思是：被吸进喷气式发动机，这次是来复诊的。能来复诊，说明运气相当不错。
国内用的是国家临床版，没有细到“被鸭子打”这一级。不过道理是一样的：编码写得准，医院的数据才算数，医保结算也才对得上。编码错一位，结算金额可能就差一大截。
所以下次看到病案室的同事对着一串字母数字反复推敲，别觉得他们在发呆，他们是在给每一次生病找一个准确的位置。"""


def _responses_ok(obj: dict[str, Any]) -> httpx.Response:
    return httpx.Response(
        200,
        json={
            "id": "resp_test",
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


def _node_zh_text(node: dict[str, Any]) -> str:
    return inline_nodes_to_markdown(node["content"][0]["content"]).strip()


def _make_app(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, handler: Any) -> tuple[TestClient, Any]:
    monkeypatch.setenv("WORKBENCH_TEAM_PASSCODE", "")
    monkeypatch.setenv("WORKBENCH_ADMIN_PASSCODE", "admin-test-pass")
    monkeypatch.setenv("AI_API_KEY", "sk-super-secret-key-999")
    monkeypatch.setenv("AI_MODEL", "gpt-5-mini")
    monkeypatch.setenv("AI_JSON_MODE", "json_object")
    settings = load_settings(data_dir_override=tmp_path / "data")
    transport = httpx.MockTransport(handler)
    app = create_app(
        settings_override=settings,
        ai_client_factory=lambda: OpenAIResponsesClient(settings, transport=transport, sleep_fn=lambda _: None),
    )
    return TestClient(app), app


def test_single_newline_icd10_import_and_preserves_markdown_and_bilingual() -> None:
    imp = parse_markdown_text(ICD10_SINGLE_NL_TEXT)
    assert imp.title == "被鸭子打了，也有专属编码：ICD-10 的奇妙世界"
    blocks = imp.document["content"]
    assert len(blocks) == 7
    assert all(b["type"] == "bilingualPair" for b in blocks)
    assert _node_zh_text(blocks[0]).startswith("医院里每一个诊断")
    assert "被鸭子打了，也有专属编码" not in _node_zh_text(blocks[0])
    # 5 条编码清单保持成组在同一块内
    code_group = _node_zh_text(blocks[3])
    assert "W61.62：被鸭子撞击" in code_group
    assert "Y92.253：事故发生地点：歌剧院" in code_group
    assert len(code_group.splitlines()) == 5

    # Markdown 软换行（句中折行无句末标点）保持原行为，且不误删首句
    soft_wrapped = (
        "医院信息系统联调现场经常遇到接口明明返回成功\n"
        "但是医生工作站迟迟刷新不出最新检验报告的情况\n"
        "这类问题大多出在队列积压或者缓存失效策略上。"
    )
    soft_imp = parse_markdown_text(soft_wrapped)
    assert len(soft_imp.document["content"]) == 1
    assert "医院信息系统联调现场经常遇到" in _node_zh_text(soft_imp.document["content"][0])

    # 双语段落、列表、表格、代码块保持原行为
    md_doc = (
        "# 联调手记\n\n"
        "先查端口是否通畅。\n\n"
        "Check whether the port is reachable first.\n\n"
        "- 第一项\n- 第二项\n\n"
        "| 字段 | 说明 |\n| --- | --- |\n| MSH | 消息头 |\n\n"
        "```hl7\nMSH|^~\\&|LIS|HOSP|HIS|HOSP\n```\n"
    )
    md_imp = parse_markdown_text(md_doc)
    assert md_imp.title == "联调手记"
    types = [n["type"] for n in md_imp.document["content"]]
    assert types == ["bilingualPair", "bulletList", "protectedTable", "protectedCodeBlock"]
    assert md_imp.document["content"][0]["attrs"]["enReady"] is True


def test_adaptive_split_limit_passed_to_model_and_validator(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    assert max_splits_for_cjk(100) == 4
    assert max_splits_for_cjk(384) == 7
    assert max_splits_for_cjk(900) == 12

    seen_payloads: list[dict[str, Any]] = []
    refine_calls = {"n": 0}

    def handler(req: httpx.Request) -> httpx.Response:
        body = json.loads(req.content.decode("utf-8"))
        user_payload = json.loads(body["input"][0]["content"][0]["text"])
        if "blocks" in user_payload:
            seen_payloads.append(user_payload)
            refine_calls["n"] += 1
            sid = user_payload["blocks"][0]["id"]
            if refine_calls["n"] == 1:
                # 首次超上限（8 > 7）触发定向修正
                return _responses_ok(
                    {
                        "titleZh": "长段测试",
                        "titleEn": "Long Paragraph Test",
                        "blocks": [
                            {"sourceIds": [sid], "kind": "paragraph", "zh": f"第{i}段内容。", "en": f"Part {i}.", "translated": True}
                            for i in range(1, 9)
                        ],
                        "warnings": [],
                    }
                )
            # 第 2 次按上限 7 拆段通过
            return _responses_ok(
                {
                    "titleZh": "长段测试",
                    "titleEn": "Long Paragraph Test",
                    "blocks": [
                        {"sourceIds": [sid], "kind": "paragraph", "zh": f"第{i}段内容。", "en": f"Part {i}.", "translated": True}
                        for i in range(1, 8)
                    ],
                    "warnings": [],
                }
            )
        if "paragraphs" in user_payload:
            first_pid = user_payload["paragraphs"][0]["id"]
            return _responses_ok(
                {
                    "articleType": "科普",
                    "headingReason": "",
                    "headings": [],
                    "dividerBeforeIds": [],
                    "signatureId": "manuals",
                    "ratioReason": "短测试稿，保留主体文字。",
                    "cover": {"type": "cover", "goal": "封面", "roles": ["elder"], "copy": [["标题", "Title"]]},
                    "groups": [
                        {
                            "sourceIds": [first_pid],
                            "after": ["", ""],
                            "cards": [
                                {
                                    "type": "info",
                                    "name": "编码关系",
                                    "goal": "解释诊断编码与结算的关系",
                                    "roles": ["robot"],
                                    "copy": [["诊断编码", "Diagnosis code"]],
                                }
                            ],
                        }
                    ],
                    "warnings": [],
                }
            )
        is_cover = user_payload.get("card", {}).get("type") == "cover"
        return _responses_ok(
            {
                "summary": "封面图" if is_cover else "编码关系图",
                "captionZh": "封面" if is_cover else "编码关系",
                "captionEn": "Cover" if is_cover else "Coding relationship",
                "ratio": "2.35:1" if is_cover else "3:2",
                "refIds": ["elder"] if is_cover else ["robot"],
                "copy": [["标题", "Title"]] if is_cover else [["诊断编码", "Diagnosis code"]],
                "prompt": "完整封面生图提示词。" if is_cover else "3:2 横版手绘插画，小机器人指向诊断编码节点。",
                "splitNeeded": False,
                "splitReason": "",
                "warnings": [],
            }
        )

    client, app = _make_app(tmp_path, monkeypatch, handler)
    # 构造单个 384 汉字、无换行的超长段（上限应为 7）
    long_single_para = "医院信息系统里的诊断编码每天都在默默运转并直接关系到病历首页质量与医保结算准确度。" * 10
    art = client.post("/api/articles", json={"text": f"# 长段测试\n\n{long_single_para}", "readingLayout": "paired"}).json()

    st = app.state.job_runner.start_auto_layout(art["id"], run_async=False)
    assert st["status"] == "completed"
    assert refine_calls["n"] == 2
    assert seen_payloads[0]["blocks"][0]["maxSplits"] == 7
    fix_info = seen_payloads[1]["validationErrorToFix"]
    assert "7 段" in fix_info["reason"]


def test_full_plan_validation_flattened_cards_and_invalid_copy(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # 1. 类型前置校验（非法 zh/en、平铺 cards、非 dict card、非法 copy、非法 warnings、非 str sourceIds）
    with pytest.raises(AIValidationError) as exc1:
        validate_section_refine(
            {"titleZh": "t", "titleEn": "e", "blocks": [{"sourceIds": ["p1"], "kind": "paragraph", "zh": 123, "en": "a"}], "warnings": []},
            expected_ids=["p1"],
            protected_ids=set(),
        )
    assert exc1.value.field == "blocks.zh"

    with pytest.raises(AIValidationError) as exc2:
        validate_full_plan(
            {
                "cover": {"type": "cover", "goal": "封面", "roles": ["elder"], "copy": [{"zh": "错误格式"}]},
                "groups": [],
                "warnings": [],
            },
            ordered_pair_ids=["p1"],
            protected_ids=set(),
            available_roles={"elder", "robot"},
            doc_node_order=["p1"],
        )
    assert exc2.value.field == "cover.copy"

    with pytest.raises(AIValidationError) as exc3:
        validate_full_plan(
            {
                "cover": {"type": "cover", "goal": "封面", "roles": ["elder"], "copy": [["标", "Title"]]},
                "groups": [{"sourceIds": [{"bad": 1}], "after": ["", ""], "cards": []}],
                "warnings": [],
            },
            ordered_pair_ids=["p1"],
            protected_ids=set(),
            available_roles={"elder", "robot"},
            doc_node_order=["p1"],
        )
    assert exc3.value.field == "groups.sourceIds"

    with pytest.raises(AIValidationError) as exc4:
        validate_full_plan(
            {
                "cover": {"type": "cover", "goal": "封面", "roles": ["elder"], "copy": [["标", "Title"]]},
                "groups": [{"sourceIds": ["p1"], "after": ["", ""], "cards": ["not_a_dict"]}],
                "warnings": [],
            },
            ordered_pair_ids=["p1"],
            protected_ids=set(),
            available_roles={"elder", "robot"},
            doc_node_order=["p1"],
        )
    assert exc4.value.field == "groups.cards"

    # 2. 端到端：规划首次卡片平铺触发自动修正（记录 stageNotice），第 2 次仍返回非法 copy -> 仅修正 1 次即失败
    plan_calls = {"n": 0}
    observed_notices: list[str] = []

    def handler(req: httpx.Request) -> httpx.Response:
        body = json.loads(req.content.decode("utf-8"))
        user_payload = json.loads(body["input"][0]["content"][0]["text"])
        if "blocks" in user_payload:
            sid = user_payload["blocks"][0]["id"]
            return _responses_ok(
                {
                    "titleZh": "测试",
                    "titleEn": "Test",
                    "blocks": [{"sourceIds": [sid], "kind": "paragraph", "zh": "第一段中文。", "en": "First paragraph.", "translated": True}],
                    "warnings": [],
                }
            )
        plan_calls["n"] += 1
        pid = user_payload["paragraphs"][0]["id"]
        if plan_calls["n"] == 1:
            # 模拟 deepseek-flash 把卡片直接平铺进 groups（缺 cards）
            return _responses_ok(
                {
                    "articleType": "科普",
                    "headingReason": "",
                    "headings": [],
                    "dividerBeforeIds": [],
                    "signatureId": "manuals",
                    "ratioReason": "",
                    "cover": {"type": "cover", "goal": "封面", "roles": ["elder"], "copy": [["标", "Title"]]},
                    "groups": [{"type": "info", "name": "平铺卡", "sourceIds": [pid], "goal": "解释", "roles": ["robot"], "copy": [["文", "Text"]]}],
                    "warnings": [],
                }
            )
        # 检查阶段 2 重试时是否写入了 stageNotice
        cur_jobs = app.state.db.connect().execute("SELECT progress_json FROM jobs ORDER BY created_at DESC LIMIT 1").fetchone()
        if cur_jobs:
            observed_notices.append(json.loads(cur_jobs["progress_json"]).get("stageNotice", ""))
        # 第 2 次仍返回非法 copy（对象而非二元组），验证最多自动修正 1 次并转为 PLAN_FAILED
        return _responses_ok(
            {
                "articleType": "科普",
                "headingReason": "",
                "headings": [],
                "dividerBeforeIds": [],
                "signatureId": "manuals",
                "ratioReason": "",
                "cover": {"type": "cover", "goal": "封面", "roles": ["elder"], "copy": [["标", "Title"]]},
                "groups": [
                    {
                        "sourceIds": [pid],
                        "after": ["", ""],
                        "cards": [{"type": "info", "name": "卡", "goal": "解释", "roles": ["robot"], "copy": [{"zh": "错", "en": "bad"}]}],
                    }
                ],
                "warnings": [],
            }
        )

    client, app = _make_app(tmp_path, monkeypatch, handler)
    art = client.post("/api/articles", json={"text": "# 测试\n\n第一段中文。"}).json()
    st = app.state.job_runner.start_auto_layout(art["id"], run_async=False)
    assert plan_calls["n"] == 2
    assert "结构校验未通过，正在重试（2/2）" in observed_notices
    assert st["status"] == "partial_failed"
    assert st["errorCode"] == "PLAN_FAILED"
    assert "groups.cards.copy" in st["errorMessage"] or "二维" in st["errorMessage"] or "一对" in st["errorMessage"]
    assert st["stageNotice"] == ""


def test_unexpected_exception_marks_partial_failed_preserves_cancelled_and_safe_log(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    secret_marker = "sk-super-secret-key-999"
    body_marker = "医院机密隐私正文内容绝不可入日志"
    raw_exc_marker = "RAW_DB_INTERNAL_SECRET_DETAIL"

    def handler(req: httpx.Request) -> httpx.Response:
        body = json.loads(req.content.decode("utf-8"))
        user_payload = json.loads(body["input"][0]["content"][0]["text"])
        if "blocks" in user_payload:
            sid = user_payload["blocks"][0]["id"]
            return _responses_ok(
                {
                    "titleZh": "异常测试",
                    "titleEn": "Exception Test",
                    "blocks": [{"sourceIds": [sid], "kind": "paragraph", "zh": body_marker + "。", "en": "Body text.", "translated": True}],
                    "warnings": [],
                }
            )
        raise AssertionError("Should not reach stage 2 HTTP call because mocked below")

    client, app = _make_app(tmp_path, monkeypatch, handler)
    art = client.post("/api/articles", json={"text": f"# 异常测试\n\n{body_marker}。"}).json()

    # 1. 阶段 2 抛出意外异常，同时模拟日志写入失败不阻断状态更新
    def boom_plan(**_kwargs: Any) -> list[dict[str, Any]]:
        raise RuntimeError(f"{raw_exc_marker} {secret_marker}")

    monkeypatch.setattr(app.state.job_runner, "_run_full_plan_and_attach_groups", boom_plan)
    st = app.state.job_runner.start_auto_layout(art["id"], run_async=False)
    assert st["status"] == "partial_failed"
    assert st["errorCode"] == "UNEXPECTED_ERROR"
    assert st["id"] in st["errorMessage"]
    assert raw_exc_marker not in st["errorMessage"]
    assert secret_marker not in st["errorMessage"]
    # 已完成的阶段 1 章节被保留
    assert st["sectionsDone"] == 1

    # 校验滚动日志文件按任务 ID 可查，且不含正文、密钥或原始异常消息
    log_path = app.state.settings.logs_dir / "ai-pipeline.log"
    assert log_path.is_file()
    log_text = log_path.read_text(encoding="utf-8")
    assert st["id"] in log_text
    assert "RuntimeError" in log_text
    assert body_marker not in log_text
    assert secret_marker not in log_text
    assert raw_exc_marker not in log_text
    records = [json.loads(line) for line in log_text.splitlines() if line.strip()]
    job_records = [r for r in records if r.get("job_id") == st["id"]]
    assert any(r["event"] == "job_start" for r in job_records)
    assert any(r["event"] == "ai_call_done" and r.get("call_count") == 1 for r in job_records)
    assert any(r["event"] == "job_unexpected_error" and r.get("error_type") == "RuntimeError" for r in job_records)

    # 2. 即使日志写入异常，也不能阻断任务状态更新为 partial_failed
    def broken_emit(*_args: Any, **_kwargs: Any) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(app.state.job_runner.pipeline_logger, "_ensure_handler", broken_emit)
    st2 = app.state.job_runner.start_auto_layout(art["id"], run_async=False)
    assert st2["status"] == "partial_failed"
    assert st2["errorCode"] == "UNEXPECTED_ERROR"

    # 3. 已取消/失效的任务遭遇意外异常时，不能被覆盖为 partial_failed
    def cancel_then_boom(**kwargs: Any) -> list[dict[str, Any]]:
        jid = kwargs["job_id"]
        with app.state.db.transaction() as conn:
            conn.execute("UPDATE jobs SET invalidated = 1, status = 'cancelled' WHERE id = ?", (jid,))
        raise RuntimeError("boom after cancel")

    monkeypatch.setattr(app.state.job_runner, "_run_full_plan_and_attach_groups", cancel_then_boom)
    st3 = app.state.job_runner.start_auto_layout(art["id"], run_async=False)
    assert st3["status"] == "cancelled"
    assert st3["invalidated"] is True
