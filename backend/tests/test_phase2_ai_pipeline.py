"""Phase 2 OpenAI Responses API、无人值守流水线、中文文风检查与只读管理页验收测试（plan.md §5.3）。"""

from __future__ import annotations

import copy
import json
from pathlib import Path
from typing import Any, Callable

import httpx
import pytest
from fastapi.testclient import TestClient

from app.ai.client import OpenAIResponsesClient
from app.config import load_settings
from app.importers.parser import make_bilingual_pair, parse_inline_to_tiptap, recover_single_paragraph_breaks
from app.main import create_app
from app.prose.checker import check_chinese_nodes
from app.serializer.document import inline_nodes_to_markdown


def _responses_ok(obj: dict[str, Any]) -> httpx.Response:
    """构造标准 OpenAI Responses API (/v1/responses) 成功响应。"""
    return httpx.Response(
        200,
        json={
            "id": "resp_test_001",
            "status": "completed",
            "output": [
                {
                    "type": "message",
                    "role": "assistant",
                    "content": [
                        {
                            "type": "output_text",
                            "text": json.dumps(obj, ensure_ascii=False),
                        }
                    ],
                }
            ],
        },
    )


def _make_mock_env(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    handler: Callable[[httpx.Request], httpx.Response],
) -> tuple[TestClient, Any]:
    monkeypatch.setenv("WORKBENCH_TEAM_PASSCODE", "")
    monkeypatch.setenv("WORKBENCH_REQUIRE_AUTH", "0")
    monkeypatch.setenv("WORKBENCH_ADMIN_PASSCODE", "admin-phase2-secret")
    monkeypatch.setenv("AI_PROVIDER", "openai-responses")
    monkeypatch.setenv("AI_BASE_URL", "https://mock-openai.local/v1")
    monkeypatch.setenv("AI_MODEL", "gpt-5-mini-test")
    monkeypatch.setenv("AI_API_KEY", "sk-mock-secret-key-999")
    settings = load_settings(data_dir_override=tmp_path / "data")
    transport = httpx.MockTransport(handler)
    app = create_app(
        settings_override=settings,
        ai_client_factory=lambda: OpenAIResponsesClient(settings, transport=transport, sleep_fn=lambda _: None),
    )
    return TestClient(app), app


def test_layout_recovers_author_line_breaks_before_translation(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    client, app = _make_mock_env(tmp_path, monkeypatch, lambda _: pytest.fail("不应调用真实模型"))
    runner = app.state.job_runner
    monkeypatch.setattr(runner._executor, "submit", lambda *args: None)
    lines = [
        "医院里的每一次诊断，最终都要变成一串编码。" * 3,
        "不同字母就像是图书馆里不同楼层的分区。" * 3,
        "下面我们再看看几个有趣的例子：",
        "W61.62：例子一", "W56.22：例子二",
        "说完例子，我们再回头看看实际使用的场景。" * 3,
        "最后还需要核对编码有没有写对。" * 3,
        "这就是为什么病案室的同事需要反复推敲。",
    ]
    # Markdown 一级标题后的单换行在导入时保存在同一个段落内。
    art = client.post("/api/articles", json={"text": "# 编码的故事\n\n" + "\n".join(lines)}).json()
    assert len(art["document"]["content"]) == 1
    aid = art["id"]
    job = client.post(f"/api/articles/{aid}/auto-layout").json()
    saved = client.get(f"/api/articles/{aid}").json()
    pairs = saved["document"]["content"]
    assert len(pairs) == 7
    assert job["baseRevision"] == saved["revision"]
    assert "7 个正文段落" in job["steps"][0]["resultText"]
    ids = [p["attrs"]["pairId"] for p in pairs]
    assert ids[0] == art["document"]["content"][0]["attrs"]["pairId"]
    assert len(set(ids)) == 7
    parts = [inline_nodes_to_markdown(p["content"][0]["content"]) for p in pairs]
    assert "\n".join(parts) == "\n".join(lines)
    assert parts[3] == "\n".join(lines[3:5])
    assert not recover_single_paragraph_breaks(saved["document"], saved["title"])


def test_layout_respects_existing_structure_and_only_removes_matching_title() -> None:
    title = "编码的故事"
    body = "每一条记录都要经过仔细核对，确保内容能够准确对应。"
    text = "\n".join([title, body, body, body])
    pair = make_bilingual_pair(parse_inline_to_tiptap(text))
    for existing_title, expected_count in [(title, 3), ("不同的标题", 4)]:
        doc = {"content": [copy.deepcopy(pair)]}
        assert recover_single_paragraph_breaks(doc, existing_title)
        assert len(doc["content"]) == expected_count

    edited = copy.deepcopy(pair)
    edited["attrs"]["userEdited"] = True
    for protected in [
        edited,
        make_bilingual_pair(parse_inline_to_tiptap(text), tag="blockquote"),
        make_bilingual_pair(parse_inline_to_tiptap(text), parse_inline_to_tiptap("English.")),
        make_bilingual_pair(parse_inline_to_tiptap(text.replace("记录", "**记录**"))),
        make_bilingual_pair(parse_inline_to_tiptap(text.replace("\n", ""))),
        make_bilingual_pair(parse_inline_to_tiptap(text.replace("。", "，"))),
    ]:
        doc = {"content": [protected]}
        before = copy.deepcopy(doc)
        assert not recover_single_paragraph_breaks(doc, title)
        assert doc == before


def test_prose_check_exempts_hit_whitelist_and_english_punctuation() -> None:
    """确认 HIT 术语白名单（医嘱闭环、字段对齐）与英文冒号/破折号不触发中文红线。"""
    report = check_chinese_nodes(
        [
            ("h1", "排查 `MSH-1` 与医嘱闭环"),
            ("p1", "核对字段对齐和危急值闭环状态，先看 `PID-3` 再查结果表。"),
            # 纯英文行无中文字符会被自动跳过，英文冒号与破折号不触发中文检查
            ("en1", "Dissecting PID: Empty Slots — Never Skip One."),
        ]
    )
    assert report.exit_code == 0
    assert not report.hard_issues


def test_full_pipeline_prose_single_fix_split_cap_and_card_revise(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """覆盖：Responses API 路径、AI 新增中文硬违规限一次修正、全文规划、拆图上限、单卡局部改图与管理测试。"""
    calls: list[dict[str, Any]] = []
    split_counter = {"count": 0}
    seen_schema_fallback = {"triggered": False}

    def handler(req: httpx.Request) -> httpx.Response:
        assert str(req.url) == "https://mock-openai.local/v1/responses"
        body = json.loads(req.content.decode("utf-8"))
        fmt = body["text"]["format"]
        schema_name = fmt.get("name", "json_object")
        payload = json.loads(body["input"][0]["content"][0]["text"])
        calls.append({"schema": schema_name, "payload": payload})

        # 验证健康探测 + 首次 json_schema 400 自动降级 json_object 兼容
        if payload.get("ping") is True:
            if not seen_schema_fallback["triggered"] and fmt["type"] == "json_schema":
                seen_schema_fallback["triggered"] = True
                return httpx.Response(400, text="json_schema unsupported on this gateway")
            return _responses_ok({"ok": True})

        # 阶段 1：章节整理与补译（故意在第一段引入一个 AI 提示冒号 + 踩雷词「说白了」，触发一次局部修正）
        if "chunkId" in payload:
            blocks_out = []
            for blk in payload["blocks"]:
                if blk["protected"]:
                    blocks_out.append(
                        {"sourceIds": [blk["id"]], "kind": "protected", "zh": "", "en": "", "translated": False}
                    )
                elif blk["kind"] == "heading":
                    blocks_out.append(
                        {
                            "sourceIds": [blk["id"]],
                            "kind": "heading",
                            "zh": blk["zh"],
                            "en": "Three Delimiters: One Grid — Guide",
                            "translated": True,
                        }
                    )
                else:
                    zh_text = blk["zh"]
                    if blk["id"] == payload["blocks"][0]["id"]:
                        zh_text = "说白了：医院日志就是没画边框的表格。"
                    blocks_out.append(
                        {
                            "sourceIds": [blk["id"]],
                            "kind": "paragraph",
                            "zh": zh_text,
                            "en": "Hospital logs are just borderless tables.",
                            "translated": True,
                        }
                    )
            return _responses_ok(
                {
                    "titleZh": payload["titleZh"],
                    "titleEn": "Read HL7 Logs in 1 Min",
                    "blocks": blocks_out,
                    "warnings": [],
                }
            )

        # 文风一次局部修正
        if "items" in payload and payload["items"] and "violations" in payload["items"][0]:
            fixed = [
                {
                    "id": it["id"],
                    "zh": "医院联调日志其实就是没画边框的纯文本表格。",
                    "en": "Hospital integration logs are plain-text tables without borders.",
                }
                for it in payload["items"]
            ]
            return _responses_ok({"items": fixed, "warnings": []})

        # 阶段 2：全文规划
        if "paragraphs" in payload and "protectedIds" in payload:
            pids = [p["id"] for p in payload["paragraphs"]]
            return _responses_ok(
                {
                    "signatureId": "field",
                    "cover": {
                        "type": "cover",
                        "goal": "从竖线日志引出三步速查",
                        "roles": ["elder", "robot"],
                        "copy": [["读懂 HL7 日志", "Read HL7 Logs"]],
                    },
                    "groups": [
                        {
                            "sourceIds": [pids[0]],
                            "after": ["保留原始日志便于核对。", "Keep the original log for reference."],
                            "cards": [
                                {
                                    "type": "info",
                                    "name": "空字段占位",
                                    "goal": "说明空位也占编号",
                                    "roles": ["robot"],
                                    "copy": [["空字段也占位", "Empty fields still count"], ["读懂结果", "Read values"]],
                                }
                            ],
                        }
                    ],
                    "warnings": [],
                }
            )

        # 阶段 3：逐卡生图提示词（非封面卡首次返回 splitNeeded=true，验证拆卡；再次正常返回）
        if "card" in payload and "ipRules" in payload:
            c = payload["card"]
            if c["type"] != "cover" and split_counter["count"] == 0:
                split_counter["count"] += 1
                return _responses_ok(
                    {
                        "summary": "文案过密需拆分",
                        "captionZh": "空字段占位",
                        "captionEn": "Empty fields",
                        "ratio": "2:3",
                        "refIds": ["robot"],
                        "copy": c["copy"],
                        "prompt": "",
                        "splitNeeded": True,
                        "splitReason": "双语标签过多，拆为两张卡更清晰",
                        "warnings": [],
                    }
                )
            return _responses_ok(
                {
                    "summary": f"{c['goal']} 图示",
                    "captionZh": "空字段也占位",
                    "captionEn": "Empty fields still count",
                    "ratio": "2.35:1" if c["type"] == "cover" else "2:3",
                    "refIds": ["robot"] if c["type"] != "cover" else ["elder", "robot"],
                    "copy": c["copy"],
                    "prompt": "暖色手绘双语知识卡，参考图 1 为小机器人，清晰标出三个字段单元格与空位高亮，无水印。",
                    "splitNeeded": False,
                    "splitReason": "",
                    "warnings": [],
                }
            )

        # 单卡局部改图
        if "targetId" in payload and "feedback" in payload:
            if "整篇" in payload["feedback"]:
                return _responses_ok(
                    {
                        "targetId": payload["targetId"],
                        "changeSummary": "该意见涉及扩大原文范围，请先恢复原文后重新框选连续段落。",
                        "replacement": None,
                        "warnings": ["不擅自改写其他段落"],
                    }
                )
            return _responses_ok(
                {
                    "targetId": payload["targetId"],
                    "changeSummary": "改为三个座位示意图并保留空位结论",
                    "replacement": {
                        "cardType": "info",
                        "summary": "三个座位中间留空，小机器人指向中间空位",
                        "captionZh": "空字段也占位",
                        "captionEn": "Empty fields still count",
                        "ratio": "2:3",
                        "refIds": ["robot"],
                        "copy": [["空字段也占位", "Empty fields still count"]],
                        "prompt": "绘制三个等宽座位，中间留空高亮，小机器人指向空位，文字清晰无水印。",
                        "splitNeeded": False,
                    },
                    "warnings": [],
                }
            )

        raise AssertionError(f"Unexpected mock payload: {payload}")

    client, app = _make_mock_env(tmp_path, monkeypatch, handler)

    # 1. 创建纯中文稿件
    md = """# 1 分钟看懂 HL7 日志

医院联调群里经常看到一串竖线日志，新手一眼容易发懵。

```hl7
MSH|^~\\&|LIS|HOSP|HIS|HOSP|20261201091500||ORU^R01|MSG001|P|2.4
```

## 认清三层符号

顺着竖线往右数，碰到空位也占编号。
"""
    art = client.post("/api/articles", json={"text": md, "readingLayout": "paired"}).json()
    aid = art["id"]

    # 2. 同步执行无人值守全流程
    job = app.state.job_runner.start_auto_layout(aid, run_async=False)
    assert job["status"] == "completed", job
    assert job["sectionsDone"] == job["sectionsTotal"]
    # 原本 1 张正文卡触发 splitNeeded 后拆成 2 张 + 1 张封面 = 3 张提示词全部就绪
    assert job["promptsTotal"] == 3
    assert job["promptsDone"] == 3

    updated = client.get(f"/api/articles/{aid}").json()
    assert updated["titleEn"] == "Read HL7 Logs in 1 Min"
    headings = [n for n in updated["document"]["content"] if n["type"] == "bilingualHeading"]
    assert len(headings) == 1
    assert headings[0]["content"][0]["content"][0]["text"] == "认清三层符号"
    assert updated["document"]["signatureId"] == "field"
    doc = {"type": "doc", "content": updated["document"]["content"]}
    updated = client.patch(f"/api/articles/{aid}", json={"revision": updated["revision"], "document": doc}).json()
    html = client.get(f"/api/articles/{aid}/preview").json()["html"]
    assert html.count("有些答案，只有现场才知道。") == 1
    assert html.count("Some answers are only found in the field.") == 1
    assert "聊聊说明书里没写的那半截。" not in html
    body_cards = [c for c in updated["cards"] if not c["isCover"]]
    assert len(body_cards) == 2
    assert all(c["prompt"] for c in body_cards)
    # 确认受保护 HL7 代码块原样保留
    code_nodes = [n for n in updated["document"]["content"] if n["type"] == "protectedCodeBlock"]
    assert len(code_nodes) == 1
    assert "MSH|^~\\&|LIS|HOSP|HIS|HOSP|20261201091500||ORU^R01|MSG001|P|2.4" in code_nodes[0]["content"][0]["text"]

    # 3. 确认单卡局部修改只影响目标卡；越界范围建议返回 replacement=None
    target_card = body_cards[0]
    sug = client.post(f"/api/cards/{target_card['id']}/suggest", json={"feedback": "画成三个座位中间留空"}).json()
    assert sug["targetId"] == target_card["id"]
    assert sug["replacement"] is not None
    assert "三个等宽座位" in sug["replacement"]["prompt"]

    rescope = client.post(f"/api/cards/{target_card['id']}/suggest", json={"feedback": "把整篇其他段落也合进来"}).json()
    assert rescope["replacement"] is None

    # 4. 管理页测试连接：未登录 403 -> 管理员登录 -> 测试 AI 连接（验证 schema 降级兼容 + 密钥脱敏）
    assert client.post("/api/admin/test", json={"target": "ai"}).status_code == 403
    assert client.post("/api/auth/admin/login", json={"passcode": "admin-phase2-secret"}).status_code == 200
    t_res = client.post("/api/admin/test", json={"target": "ai"})
    assert t_res.status_code == 200
    assert t_res.json()["ok"] is True
    assert seen_schema_fallback["triggered"] is True
    assert "sk-mock-secret-key-999" not in t_res.text


def test_section_failure_single_retry_user_edit_guard_and_restore_invalidation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """模拟：第 2 节失败只重试第 2 节、用户抢先改稿不被覆盖、整稿恢复后旧任务失效禁止重试。"""
    chunk_calls: list[str] = []
    fail_sec2 = {"should_fail": True}

    def handler(req: httpx.Request) -> httpx.Response:
        body = json.loads(req.content.decode("utf-8"))
        payload = json.loads(body["input"][0]["content"][0]["text"])

        if "chunkId" in payload:
            cid = payload["chunkId"]
            chunk_calls.append(cid)
            if cid == "sec_2" and fail_sec2["should_fail"]:
                return httpx.Response(504, text="Gateway Timeout")
            blocks_out = [
                {
                    "sourceIds": [b["id"]],
                    "kind": "protected" if b["protected"] else b["kind"],
                    "zh": "" if b["protected"] else f"{b['zh']}（AI整理）",
                    "en": "" if b["protected"] else "Translated sentence.",
                    "translated": not b["protected"],
                }
                for b in payload["blocks"]
            ]
            return _responses_ok({"titleZh": payload["titleZh"], "titleEn": "Demo EN", "blocks": blocks_out, "warnings": []})

        if "paragraphs" in payload and "protectedIds" in payload:
            first_pid = payload["paragraphs"][0]["id"]
            return _responses_ok(
                {
                    "cover": {"type": "cover", "goal": "封面", "roles": ["elder"], "copy": [["标题", "Title"]]},
                    "groups": [
                        {
                            "sourceIds": [first_pid],
                            "after": ["", ""],
                            "cards": [
                                {
                                    "type": "info",
                                    "name": "第一节要点",
                                    "goal": "说明第一节内容",
                                    "roles": ["robot"],
                                    "copy": [["要点", "Key point"]],
                                }
                            ],
                        }
                    ],
                    "warnings": [],
                }
            )

        if "card" in payload:
            is_cover = payload["card"]["type"] == "cover"
            return _responses_ok(
                {
                    "summary": "封面提示词" if is_cover else "第一节要点图",
                    "captionZh": "标题" if is_cover else "要点",
                    "captionEn": "Title" if is_cover else "Key point",
                    "ratio": "2.35:1" if is_cover else "3:2",
                    "refIds": ["elder"] if is_cover else ["robot"],
                    "copy": [["标题", "Title"]] if is_cover else [["要点", "Key point"]],
                    "prompt": "2.35:1 暖色手绘封面，老师傅在医院信息科工作台前微笑，无水印。"
                    if is_cover
                    else "3:2 横版信息图，小机器人指向核心要点。",
                    "splitNeeded": False,
                    "splitReason": "",
                    "warnings": [],
                }
            )
        raise AssertionError(f"Unexpected payload: {payload}")

    client, app = _make_mock_env(tmp_path, monkeypatch, handler)

    md = """# 分节重试与抢先改稿测试

## 第一节

第一节正文内容。

## 第二节

第二节原始中文内容。
"""
    art = client.post("/api/articles", json={"text": md, "readingLayout": "paired"}).json()
    aid = art["id"]

    # 第 2 节首次 504 失败 -> 第 1 节成功落盘，任务暂停在 partial_failed，不启动全文规划
    job = app.state.job_runner.start_auto_layout(aid, run_async=False)
    assert job["status"] == "partial_failed"
    assert job["sectionsDone"] == 1
    assert job["sectionsTotal"] == 2
    assert job["promptsTotal"] == 0

    # 在重试第 2 节前，作者抢先修改了第 2 节正文！
    latest = client.get(f"/api/articles/{aid}").json()
    doc = latest["document"]
    sec2_pair = [n for n in doc["content"] if n["type"] == "bilingualPair"][-1]
    sec2_pair_id = sec2_pair["attrs"]["pairId"]
    sec2_pair["content"][0]["content"] = [{"type": "text", "text": "作者刚刚手动改写的第二节正文。"}]
    sec2_pair["attrs"]["userEdited"] = True
    latest = client.patch(f"/api/articles/{aid}", json={"revision": latest["revision"], "document": doc}).json()

    # 放开第 2 节并仅重试 sec_2：确认 sec_1 不会被重复调用，且作者手动修改绝不被覆盖！
    fail_sec2["should_fail"] = False
    before_sec1_calls = chunk_calls.count("sec_1")
    job2 = app.state.job_runner.retry_job(job["id"], target_type="chunk", target_id="sec_2", run_async=False)
    assert job2["status"] == "completed"
    assert chunk_calls.count("sec_1") == before_sec1_calls  # 未重跑已成功的 sec_1

    after_art = client.get(f"/api/articles/{aid}").json()
    target_node = next(
        n for n in after_art["document"]["content"] if n.get("type") == "bilingualPair" and n["attrs"]["pairId"] == sec2_pair_id
    )
    assert target_node["content"][0]["content"][0]["text"] == "作者刚刚手动改写的第二节正文。"
    assert target_node["attrs"]["proseNote"]["level"] == "conflict"

    # 新建一个失败任务，然后执行整稿恢复 -> 旧任务立即失效，禁止重试（409）
    fail_sec2["should_fail"] = True
    job3 = app.state.job_runner.start_auto_layout(aid, run_async=False)
    assert job3["status"] == "partial_failed"
    cur_art = client.get(f"/api/articles/{aid}").json()
    client.post(f"/api/articles/{aid}/restore", json={"revision": cur_art["revision"], "targetType": "raw_input"})
    retry_after_restore = client.post(f"/api/jobs/{job3['id']}/retry", json={})
    assert retry_after_restore.status_code == 409
    assert retry_after_restore.json()["detail"]["code"] == "JOB_INVALIDATED"


def test_review_regressions_validator_merge_auto_snapshot_and_upload_cap(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """回归覆盖：禁止 section_refine 多 ID 合并、普通编辑自动合并留点、超限上传 413 截断与运行中防重入。"""
    from app.ai.validators import AIValidationError, validate_section_refine

    # 1. 禁止 section_refine 合并多个 sourceIds（防段落重复写回）
    with pytest.raises(AIValidationError):
        validate_section_refine(
            {
                "titleZh": "t",
                "titleEn": "e",
                "blocks": [{"sourceIds": ["p1", "p2"], "kind": "paragraph", "zh": "合并", "en": "merged", "translated": True}],
                "warnings": [],
            },
            expected_ids=["p1", "p2"],
            protected_ids=set(),
        )

    client, app = _make_mock_env(tmp_path, monkeypatch, lambda req: _responses_ok({"ok": True}))

    # 2. 普通正文编辑自动触发 120s 合并恢复点
    art = client.post("/api/articles", json={"text": "# 自动留点测试\n\n第一版正文。"}).json()
    aid = art["id"]
    doc = art["document"]
    doc["content"][0]["content"][0]["content"] = [{"type": "text", "text": "第二版正文。"}]
    art = client.patch(f"/api/articles/{aid}", json={"revision": art["revision"], "document": doc}).json()
    doc["content"][0]["content"][0]["content"] = [{"type": "text", "text": "第三版正文。"}]
    art = client.patch(f"/api/articles/{aid}", json={"revision": art["revision"], "document": doc}).json()
    rec = client.get(f"/api/articles/{aid}/recovery").json()
    # 120 秒内连续两次自动编辑合并为 1 个自动恢复点，不刷爆 5 个名额
    assert len(rec["snapshots"]) == 1
    assert rec["snapshots"][0]["label"] == "自动保存留点"

    # 3. 文本导入超 2MB 上限时流式截断并返回 413
    oversized = b"a" * (2 * 1024 * 1024 + 128)
    up_res = client.post("/api/articles/import", files={"file": ("big.md", oversized, "text/markdown")})
    assert up_res.status_code == 413
    assert up_res.json()["detail"]["code"] == "FILE_TOO_LARGE"


def test_article_diff_compare_before_and_after(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """验证只读首次原稿 vs 当前稿的差异对照接口：中文润色字级 diff、英文补译、整段转图映射。"""
    client, _ = _make_mock_env(tmp_path, monkeypatch, lambda req: _responses_ok({"ok": True}))

    md = "# 联调笔记\n\n第一段原始中文内容。\n\n第二段准备转为配图。\n"
    art = client.post("/api/articles", json={"text": md}).json()
    aid = art["id"]

    # 1. 润色第一段中文并补译英文
    doc = art["document"]
    p1 = doc["content"][0]
    p2 = doc["content"][1]
    p1["content"][0]["content"] = [{"type": "text", "text": "第一段润色后的中文内容。"}]
    p1["content"][1]["content"] = [{"type": "text", "text": "First polished paragraph."}]
    p1["attrs"]["enReady"] = True
    art = client.patch(
        f"/api/articles/{aid}",
        json={"revision": art["revision"], "titleEn": "Integration Notes", "document": doc},
    ).json()

    # 2. 将第二段转为配图组
    conv = client.post(
        f"/api/articles/{aid}/groups",
        json={"revision": art["revision"], "pairIds": [p2["attrs"]["pairId"]], "cardType": "comic", "note": "画成四格"},
    ).json()
    group_id = conv["groupId"]

    # 3. 调用 GET /api/articles/{aid}/diff 校验统计与行级 diff
    diff_res = client.get(f"/api/articles/{aid}/diff")
    assert diff_res.status_code == 200
    diff = diff_res.json()
    assert diff["stats"]["polishedCount"] == 1
    assert diff["stats"]["translatedCount"] == 1
    assert diff["stats"]["convertedParagraphs"] == 1
    assert diff["stats"]["bodyCardCount"] == 1
    assert diff["titleDiff"]["afterEn"] == "Integration Notes"

    by_status = {r["status"]: r for r in diff["rows"]}
    assert "polished" in by_status
    assert any(op["op"] == "insert" and "润色后" in op["text"] for op in by_status["polished"]["zhDiffOps"])
    assert by_status["polished"]["afterEn"] == "First polished paragraph."

    assert "converted" in by_status
    assert by_status["converted"]["convertedTo"]["groupId"] == group_id
    assert len(by_status["converted"]["convertedTo"]["cards"]) == 1


@pytest.mark.parametrize("with_heading", [False, True])
def test_long_paragraph_split_and_ratio_guardrail(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, with_heading: bool,
) -> None:
    """验证：阶段 1 长段拆短段（含 diff 聚合、禁止拆标题）与阶段 2 五五开字数护栏自动重试。"""
    from app.ai.validators import AIValidationError, validate_full_plan, validate_section_refine

    # 1. 校验器允许长正文连续拆分，拒绝拆标题或非连续穿插拆分
    ok_split = validate_section_refine(
        {
            "titleZh": "t",
            "titleEn": "e",
            "blocks": [
                {"sourceIds": ["h1"], "kind": "heading", "zh": "小标题", "en": "Heading", "translated": True},
                {"sourceIds": ["p1"], "kind": "paragraph", "zh": "前半段。", "en": "First half.", "translated": True},
                {"sourceIds": ["p1"], "kind": "paragraph", "zh": "后半段。", "en": "Second half.", "translated": True},
                {"sourceIds": ["p2"], "kind": "paragraph", "zh": "第二段。", "en": "Second para.", "translated": True},
            ],
            "warnings": [],
        },
        expected_ids=["h1", "p1", "p2"],
        protected_ids=set(),
    )
    assert len(ok_split["blocks"]) == 4

    with pytest.raises(AIValidationError):
        validate_section_refine(
            {
                "titleZh": "t",
                "titleEn": "e",
                "blocks": [
                    {"sourceIds": ["h1"], "kind": "heading", "zh": "标一", "en": "H1", "translated": True},
                    {"sourceIds": ["h1"], "kind": "heading", "zh": "标二", "en": "H2", "translated": True},
                ],
                "warnings": [],
            },
            expected_ids=["h1"],
            protected_ids=set(),
        )

    with pytest.raises(AIValidationError):
        validate_section_refine(
            {
                "titleZh": "t",
                "titleEn": "e",
                "blocks": [
                    {"sourceIds": ["p1"], "kind": "paragraph", "zh": "甲", "en": "A", "translated": True},
                    {"sourceIds": ["p2"], "kind": "paragraph", "zh": "乙", "en": "B", "translated": True},
                    {"sourceIds": ["p1"], "kind": "paragraph", "zh": "丙", "en": "C", "translated": True},
                ],
                "warnings": [],
            },
            expected_ids=["p1", "p2"],
            protected_ids=set(),
        )

    # 2. 校验器按篇幅下限校验图数（600 字分档最少 2 张）：零图拒绝、少图无理由拒绝、高占比不触发重试
    cjk_map = {"p1": 120, "p2": 120, "p3": 120, "p4": 120, "p5": 120}
    base_cover = {"type": "cover", "goal": "封面", "roles": ["elder"], "copy": [["标题", "Title"]]}
    one_card = [{"type": "info", "name": "卡片", "goal": "讲解", "roles": ["robot"], "copy": [["结论", "Point"]]}]

    with pytest.raises(AIValidationError, match="不能规划 0 张"):
        validate_full_plan(
            {"cover": base_cover, "groups": [], "ratioReason": "试图零图", "warnings": []},
            ordered_pair_ids=list(cjk_map.keys()),
            protected_ids=set(),
            available_roles={"elder", "robot"},
            doc_node_order=list(cjk_map.keys()),
            pair_cjk_map=cjk_map,
        )

    with pytest.raises(AIValidationError, match="低于篇幅下限"):
        validate_full_plan(
            {"cover": base_cover, "groups": [{"sourceIds": ["p1"], "after": ["承接", "Next"], "cards": one_card}], "warnings": []},
            ordered_pair_ids=list(cjk_map.keys()),
            protected_ids=set(),
            available_roles={"elder", "robot"},
            doc_node_order=list(cjk_map.keys()),
            pair_cjk_map=cjk_map,
        )

    high_ratio_ok = validate_full_plan(
        {
            "cover": base_cover,
            "groups": [
                {"sourceIds": ["p1", "p2"], "after": ["承接", "Next"], "cards": one_card},
                {"sourceIds": ["p3", "p4"], "after": ["", ""], "cards": one_card},
            ],
            "warnings": [],
        },
        ordered_pair_ids=list(cjk_map.keys()),
        protected_ids=set(),
        available_roles={"elder", "robot"},
        doc_node_order=list(cjk_map.keys()),
        pair_cjk_map=cjk_map,
    )
    assert len(high_ratio_ok["groups"]) == 2

    # 3. 端到端验证：阶段 1 拆段 + 阶段 2 首次少图无理由被拦截后定向重试收敛 + diff 正确归组
    plan_attempts = {"n": 0}
    seen_budget: dict[str, Any] = {}
    chapters = []

    def handler(req: httpx.Request) -> httpx.Response:
        body = json.loads(req.content.decode("utf-8"))
        payload = json.loads(body["input"][0]["content"][0]["text"])

        if "chunkId" in payload:
            blocks_out = []
            for idx, blk in enumerate(payload["blocks"]):
                if blk["protected"]:
                    blocks_out.append({"sourceIds": [blk["id"]], "kind": "protected", "zh": "", "en": "", "translated": False})
                elif idx == 0:
                    # 模拟把超长第一段拆成 2 个短段
                    mid = len(blk["zh"]) // 2
                    blocks_out.append(
                        {"sourceIds": [blk["id"]], "kind": "paragraph", "zh": blk["zh"][:mid], "en": "First split half.", "translated": True}
                    )
                    blocks_out.append(
                        {"sourceIds": [blk["id"]], "kind": "paragraph", "zh": blk["zh"][mid:], "en": "Second split half.", "translated": True}
                    )
                else:
                    blocks_out.append(
                        {"sourceIds": [blk["id"]], "kind": blk["kind"], "zh": blk["zh"], "en": "Translated body.", "translated": True}
                    )
            return _responses_ok({"titleZh": payload["titleZh"], "titleEn": "Split & Ratio Demo", "blocks": blocks_out, "warnings": []})

        if "paragraphs" in payload and "budget" in payload:
            seen_budget.update(payload["budget"])
            plan_attempts["n"] += 1
            pids = [p["id"] for p in payload["paragraphs"]]
            if plan_attempts["n"] == 1:
                # 首次仅给 1 张图且不填 ratioReason，触发少图护栏定向重试
                return _responses_ok(
                    {
                        "cover": base_cover,
                        "articleType": "技术复盘",
                        "headings": [],
                        "headingReason": "",
                        "dividerBeforeIds": [],
                        "ratioReason": "",
                        "groups": [{"sourceIds": pids[:2], "after": ["图后承接。", "Transition."], "cards": one_card}],
                        "warnings": [],
                    }
                )
            # 重试后给出少图说明并定位在联调章节
            chosen = pids[2:4]
            return _responses_ok(
                {
                    "cover": base_cover,
                    "articleType": "技术复盘",
                    "headings": [] if not with_heading else [
                        {"beforeId": pids[2], "zh": "联调现场的两个难题", "en": "Two Integration Challenges"}
                    ],
                    "headingReason": "",
                    "dividerBeforeIds": [pids[4]] if with_heading else [],
                    "ratioReason": "其余段落用文字更简明清晰。",
                    "groups": [{"sourceIds": chosen, "after": ["图后承接。", "Transition."], "cards": one_card}],
                    "warnings": [],
                }
            )

        if "card" in payload:
            c = payload["card"]
            if c["type"] != "cover":
                chapters.append(payload["context"]["chapter"])
            return _responses_ok(
                {
                    "summary": c["goal"],
                    "captionZh": "要点",
                    "captionEn": "Key point",
                    "ratio": "2.35:1" if c["type"] == "cover" else "2:3",
                    "refIds": ["elder"] if c["type"] == "cover" else ["robot"],
                    "copy": c["copy"],
                    "prompt": "暖色手绘双语插画卡片，文字清晰无水印。",
                    "splitNeeded": False,
                    "splitReason": "",
                    "warnings": [],
                }
            )
        raise AssertionError(f"Unexpected payload: {payload}")

    client, app = _make_mock_env(tmp_path, monkeypatch, handler)
    para_a = "医院机房联调的时候常常遇到床旁监护仪网线插得好好的但中央站一直拉不出实时波形的情况这背后往往涉及跨网段策略与双网卡绑定问题。" * 2
    para_b = "接口平台为了扛住门诊早高峰并发普遍采用异步入库模式先写入收件表再返回成功回执后台消费线程随后才把检验报告落进业务查询表。" * 2
    para_c = "医院纯内网离线环境既没有外网软件源也经常缺少常用命令行排障工具现场工程师需要提前把诊断脚本与离线安装包过完杀毒机再导入。" * 2
    para_d = "医疗大模型落地到电子病历质控和临床科研取数时最容易在口径去重与退费过滤上踩坑必须由工程师把表结构约束和边界条件补齐进去。" * 2
    md = f"# 拆段与五五开配图测试\n\n{para_a}\n\n{para_b}\n\n{para_c}\n\n{para_d}\n"
    art = client.post("/api/articles", json={"text": md, "readingLayout": "paired"}).json()
    aid = art["id"]

    job = app.state.job_runner.start_auto_layout(aid, run_async=False)
    assert job["status"] == "completed", job
    assert plan_attempts["n"] == 2
    assert seen_budget["totalCjk"] >= 400
    if with_heading:
        assert chapters == [["联调现场的两个难题", "Two Integration Challenges"]]
        preview = client.get(f"/api/articles/{aid}/preview").json()["html"]
        assert preview.count("联调现场的两个难题") == preview.count("Two Integration Challenges") == 1
        nodes = client.get(f"/api/articles/{aid}").json()["document"]["content"]
        assert [n["type"] for n in nodes] == [
            "bilingualPair", "bilingualPair", "bilingualHeading", "figureGroupSlot", "horizontalRule", "bilingualPair"
        ]

    # 原始 4 段 -> 第一段被拆为 2 短段（共 5 段）-> 阶段 2 将第 3~4 段合并转为 1 个图组，剩余 3 个正文段
    updated = client.get(f"/api/articles/{aid}").json()
    pairs = [n for n in updated["document"]["content"] if n["type"] == "bilingualPair"]
    slots = [n for n in updated["document"]["content"] if n["type"] == "figureGroupSlot"]
    assert len(pairs) == 3
    assert len(slots) == 1
    assert pairs[0]["attrs"]["originPairId"] == pairs[1]["attrs"]["originPairId"]

    # 验证 diff 接口不会把拆出的第二短段误判为多余的 "added" 行
    diff = client.get(f"/api/articles/{aid}/diff").json()
    assert [r["afterZh"] for r in diff["rows"] if r["status"] == "added"] == (
        ["联调现场的两个难题"] if with_heading else []
    )
    assert diff["stats"]["convertedParagraphs"] == 2


def test_card_suggest_switches_card_rule_for_comic_feedback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """当 info 卡片收到「换成四格漫画」反馈时，后端应注入 comic 图型规则（1024×2320 单列四格）。"""
    captured_instructions: list[str] = []

    def handler(req: httpx.Request) -> httpx.Response:
        body = json.loads(req.content.decode("utf-8"))
        captured_instructions.append(str(body.get("instructions") or ""))
        payload = json.loads(body["input"][0]["content"][0]["text"])
        return _responses_ok(
            {
                "targetId": payload["targetId"],
                "changeSummary": "改为单列四格漫画，文字放入对话气泡",
                "replacement": {
                    "cardType": "comic",
                    "summary": "四格漫画机房问答",
                    "captionZh": "机房四格漫画",
                    "captionEn": "Four-panel server room comic",
                    "ratio": "1024x2320",
                    "refIds": ["elder", "robot"],
                    "copy": [["先看接口", "Check interfaces first"]],
                    "prompt": "单列四格 1024x2320 漫画，老师傅和小机器人机房对话。",
                    "splitNeeded": False,
                },
                "warnings": [],
            }
        )

    client, _app = _make_mock_env(tmp_path, monkeypatch, handler)
    art = client.post("/api/articles", json={"text": "# 机房排障\n\n机房接口、存储、离线工具和安全红线。\n", "readingLayout": "paired"}).json()
    aid = art["id"]
    pair_id = art["document"]["content"][0]["attrs"]["pairId"]
    grp_res = client.post(
        f"/api/articles/{aid}/groups",
        json={"revision": art["revision"], "pairIds": [pair_id], "cardType": "info", "note": "信息图"},
    ).json()
    card_id = grp_res["cardIds"][0]

    res = client.post(
        f"/api/cards/{card_id}/suggest",
        json={"feedback": "换成四格漫画，把文字放进对话气泡"},
    )
    assert res.status_code == 200, res.text
    assert captured_instructions
    assert "【本卡图型规则（comic）】" in captured_instructions[0]
    assert "1024×2320" in captured_instructions[0]
    assert res.json()["replacement"]["cardType"] == "comic"
    assert res.json()["replacement"]["ratio"] == "1024x2320"





def test_layout_explained_ratio_and_bilingual_after() -> None:
    from app.ai.validators import AIValidationError, validate_full_plan

    ids = ["p1", "p2", "p3", "p4", "p5"]
    group = {"sourceIds": ["p2"], "after": ["核对回执。", "Check the receipt."],
             "cards": [{"type": "flow", "roles": ["robot"]}]}
    plan = {"cover": {"type": "cover"}, "groups": [group], "warnings": [],
            "ratioReason": "其余段落为保留的原始操作说明。"}

    def validate():
        return validate_full_plan(plan, ordered_pair_ids=ids, protected_ids=set(),
                                  available_roles={"robot"}, doc_node_order=ids,
                                  pair_cjk_map=dict.fromkeys(ids, 100))

    assert any("少图依据" in w for w in validate()["warnings"])
    assert plan["signatureId"] == "manuals"
    plan["signatureId"] = "unknown"
    with pytest.raises(AIValidationError, match="落款"):
        validate()
    plan["signatureId"] = "craft"
    group["after"] = ["核对回执。", ""]
    with pytest.raises(AIValidationError, match="图后说明"):
        validate()
    group["after"] = ["", ""]
    group["sourceIds"] = ["p1", "p3"]
    with pytest.raises(AIValidationError, match="连续"):
        validate()


def test_structure_boundaries_and_unsectioned_reason() -> None:
    from app.ai.validators import AIValidationError, validate_full_plan

    ids = ["intro", "a", "b", "end"]
    structure = [{"id": sid, "kind": "p"} for sid in ids]
    one_group = [{"sourceIds": ["a"], "after": ["", ""], "cards": [{"type": "info"}]}]
    plan = {"cover": {"type": "cover"}, "groups": one_group, "warnings": [], "ratioReason": "保留完整操作流程"}

    def validate():
        return validate_full_plan(plan, ordered_pair_ids=ids, protected_ids=set(), available_roles=set(),
                                  doc_node_order=ids, pair_cjk_map=dict.fromkeys(ids, 150), structure=structure)

    with pytest.raises(AIValidationError, match="headingReason"):
        validate()
    plan["headingReason"] = "单一知识点"
    assert "未分节：单一知识点" in validate()["warnings"]
    heading = {"beforeId": "b", "zh": "回执去哪了？", "en": "Where Is the Acknowledgment?"}
    for bad in ({"beforeId": "intro"}, {"beforeId": "unknown"}, {"en": ""}, {"zh": "01 回执"}):
        plan["headings"] = [{**heading, **bad}]
        with pytest.raises(AIValidationError, match="标题"):
            validate()
    plan["headings"] = [heading]
    plan["dividerBeforeIds"] = ["b"]
    with pytest.raises(AIValidationError, match="分隔线"):
        validate()
    plan["dividerBeforeIds"] = []
    plan["groups"] = [{"sourceIds": ["a", "b"], "cards": [{"type": "info"}]}]
    with pytest.raises(AIValidationError, match="跨越新章节"):
        validate()
    plan["groups"] = one_group
    structure.insert(2, {"id": "h", "kind": "bilingualHeading", "zh": heading["zh"]})
    with pytest.raises(AIValidationError, match="紧接标题"):
        validate()
    heading["beforeId"] = "end"
    with pytest.raises(AIValidationError, match="重复已有"):
        validate()
