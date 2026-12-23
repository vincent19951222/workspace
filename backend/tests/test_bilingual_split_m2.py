"""M2 完整自动化测试：模板隔离、共享蓝图与双提示词校验、单语修订、分轨批量生图幂等、块补译与原图严格处置（全 mock，零真实 API 调用）。"""

from __future__ import annotations

import base64
import copy
import io
import json
from dataclasses import replace
from pathlib import Path
from typing import Any

import httpx
from fastapi.testclient import TestClient
from PIL import Image

from app.ai.client import OpenAIResponsesClient
from app.ai.prompts_loader import compose_instructions, load_split_prompt_instructions
from app.ai.split_spec import compute_list_source_hash, compute_table_source_hash
from app.config import load_settings
from app.main import create_app
from app.prompt_service import (
    list_admin_prompts,
    reset_admin_prompt,
    rollback_admin_prompt,
    update_admin_prompt,
)


def _make_png(color: tuple[int, int, int] = (20, 120, 180), size: tuple[int, int] = (120, 120)) -> bytes:
    img = Image.new("RGB", size, color)
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


class FakeTextClient:
    """可编程桩文本模型客户端，记录每次 call_json 入参并返回预设结果（零网络、零计费）。"""

    def __init__(self, handler: Any) -> None:
        self.is_configured = True
        self.is_image_configured = False
        self._handler = handler
        self.calls: list[dict[str, Any]] = []

    def call_json(
        self,
        *,
        instructions: str,
        payload: dict[str, Any],
        schema_name: str,
        json_schema: dict[str, Any] | None = None,
        max_output_tokens: int = 4096,
        retry_on_truncate: bool = False,
        **kwargs: Any,
    ) -> dict[str, Any]:
        call_rec = {
            "instructions": instructions,
            "payload": copy.deepcopy(payload),
            "schema_name": schema_name,
            "json_schema": json_schema,
        }
        self.calls.append(call_rec)
        return self._handler(call_rec)


class FakeWeChatAPI:
    def __init__(self) -> None:
        self.uploaded_body_calls = 0
        self.uploaded_cover_calls = 0
        self.drafts: dict[str, dict[str, Any]] = {}

    def upload_body_image(self, image: tuple[bytes, str]) -> str:
        self.uploaded_body_calls += 1
        return f"https://mmbiz.qpic.cn/mmbiz_png/body_{self.uploaded_body_calls}/0"

    def upload_cover(self, image: tuple[bytes, str]) -> str:
        self.uploaded_cover_calls += 1
        return f"thumb_media_{self.uploaded_cover_calls}"

    def add_draft(self, article: dict[str, Any]) -> str:
        mid = f"draft_media_{len(self.drafts) + 1}"
        self.drafts[mid] = dict(article)
        return mid

    def get_draft(self, media_id: str) -> dict[str, Any]:
        return {"news_item": [self.drafts[media_id]]}


def _make_client(
    tmp_path: Path,
    *,
    ai_client: Any | None = None,
    wechat_api: FakeWeChatAPI | None = None,
) -> tuple[TestClient, Any]:
    base = load_settings(data_dir_override=tmp_path / "data")
    settings = replace(
        base,
        team_passcode="",
        require_team_auth=False,
        admin_passcode="",
        ai_api_key="",
        ai_image_api_key_env="",
        text_profiles=(),
        image_config=None,
        wechat_app_id="",
        wechat_app_secret="",
    )
    app = create_app(
        settings_override=settings,
        ai_client_factory=(lambda _p=None: ai_client) if ai_client is not None else None,
        wechat_api_factory=(lambda: wechat_api) if wechat_api is not None else None,
    )
    return TestClient(app), app


def _valid_prepare_response(
    *,
    pair_id: str,
    card_type: str = "info",
    visual_mode: str | None = None,
    ratio: str = "2:3",
    ref_ids: list[str] | None = None,
) -> dict[str, Any]:
    rids = ref_ids or ["robot"]
    bp: dict[str, Any] = {
        "cardType": card_type,
        "visualMode": visual_mode,
        "ratio": ratio,
        "refIds": rids,
        "facts": [
            {
                "id": "F1",
                "sourcePairId": pair_id,
                "sourceQuote": "先查 MSH-9 超时是否达到 0.50 ms",
                "claimZh": "检查 MSH-9 耗时是否达到 0.50 ms",
                "claimEn": "Check whether MSH-9 latency reaches 0.50 ms",
                "quantities": [{"value": "0.50", "unit": "ms"}],
                "fieldNames": ["MSH-9"],
            },
            {
                "id": "F2",
                "sourcePairId": pair_id,
                "sourceQuote": "超过阈值则触发重试队列",
                "claimZh": "超过阈值后立即转入重试队列",
                "claimEn": "Route to retry queue once threshold is exceeded",
                "quantities": [],
                "fieldNames": [],
            },
        ],
        "steps": ["F1", "F2"],
        "exceptions": [{"whenId": "F1", "thenId": "F2"}],
        "panels": (
            [
                {"index": 1, "speaker": rids[0], "factIds": ["F1"]},
                {"index": 2, "speaker": "silent", "factIds": []},
                {"index": 3, "speaker": rids[-1], "factIds": ["F2"]},
                {"index": 4, "speaker": "silent", "factIds": []},
            ]
            if card_type == "comic"
            else []
        ),
    }
    copy_zh = [
        {"factId": "F1", "text": "查 MSH-9 耗时 0.50 ms"},
        {"factId": "F2", "text": "超阈值转重试队列"},
    ]
    copy_en = [
        {"factId": "F1", "text": "Check MSH-9 latency 0.50 ms"},
        {"factId": "F2", "text": "Route to retry queue on overflow"},
    ]
    zh_first = {
        "3:2": "画幅 3:2 横版",
        "1:1": "画幅 1:1 方形",
        "2:3": "画幅 2:3 竖版",
        "1024x2320": "画幅 1024x2320 单列四格",
    }[ratio]
    en_first = {
        "3:2": "Canvas 3:2 landscape",
        "1:1": "Canvas 1:1 square",
        "2:3": "Canvas 2:3 portrait",
        "1024x2320": "Canvas 1024x2320 four stacked panels",
    }[ratio]
    prompt_zh = (
        f"{zh_first}\n"
        "参考图1为小机器人，暖色手绘信息图，手机 350px 可读，区域1放第1句，区域2放第2句，不加水印。\n"
        f"文案={json.dumps([x['text'] for x in copy_zh], ensure_ascii=False)}"
    )
    prompt_en = (
        f"{en_first}\n"
        "Reference 1 is the small robot, warm editorial diagram readable at 350px width, area 1 shows line 1, area 2 shows line 2, no watermark.\n"
        f"Copy={json.dumps([x['text'] for x in copy_en], ensure_ascii=False)}"
    )
    return {
        "blueprint": bp,
        "copyZh": copy_zh,
        "copyEn": copy_en,
        "promptZh": prompt_zh,
        "promptEn": prompt_en,
    }


def _create_article_with_body_card(
    client: TestClient,
    *,
    card_type: str = "info",
    reading_layout: str | None = None,
) -> tuple[dict[str, Any], str, str]:
    md = (
        "# 接口超时排查 · Interface Timeout Debugging\n\n"
        "先查 `MSH-9` 超时是否达到 0.50 ms，超过阈值则触发重试队列。\n\n"
        "First check whether `MSH-9` latency reaches 0.50 ms; if exceeded, trigger the retry queue.\n"
    )
    body: dict[str, Any] = {"text": md, "sourceType": "md"}
    if reading_layout is not None:
        body["readingLayout"] = reading_layout
    art = client.post("/api/articles", json=body).json()
    pair_id = next(n["attrs"]["pairId"] for n in art["document"]["content"] if n.get("type") == "bilingualPair")
    grp_resp = client.post(
        f"/api/articles/{art['id']}/groups",
        json={"revision": art["revision"], "pairIds": [pair_id], "cardType": card_type, "note": ""},
    ).json()
    return grp_resp["article"], grp_resp["cardIds"][0], pair_id


def test_split_prompt_override_isolation_reset_and_rollback(tmp_path: Path) -> None:
    _client, app = _make_client(tmp_path)
    db = app.state.db

    catalog = list_admin_prompts(db)
    keys = {it["key"] for it in catalog["items"]}
    assert {"card_prompt_split", "card_revise_split"}.issubset(keys)

    orig_split_prep = load_split_prompt_instructions("card_prompt_split", db=db)
    orig_split_rev = load_split_prompt_instructions("card_revise_split", db=db)
    orig_legacy_card = compose_instructions("card_prompt.txt", card_type="comic", db=db)

    # 覆盖旧 system / card_prompt / card_revise / card_rule_comic，分区模板内容必须完全不受影响
    update_admin_prompt(db, "system", content="CUSTOM_SYSTEM_SENTINEL", note="test")
    update_admin_prompt(db, "card_prompt", content="CUSTOM_CARD_PROMPT_SENTINEL", note="test")
    update_admin_prompt(db, "card_revise", content="CUSTOM_CARD_REVISE_SENTINEL", note="test")
    update_admin_prompt(db, "card_rule_comic", content="CUSTOM_COMIC_RULE_SENTINEL", note="test")

    assert load_split_prompt_instructions("card_prompt_split", db=db) == orig_split_prep
    assert load_split_prompt_instructions("card_revise_split", db=db) == orig_split_rev
    assert "CUSTOM_SYSTEM_SENTINEL" not in load_split_prompt_instructions("card_prompt_split", db=db)
    assert "CUSTOM_COMIC_RULE_SENTINEL" not in load_split_prompt_instructions("card_revise_split", db=db)

    # 分别覆盖两个新 key，互不影响且不影响旧逐段
    upd_prep = update_admin_prompt(db, "card_prompt_split", content="CUSTOM_SPLIT_PREP_V1", note="v1")
    assert load_split_prompt_instructions("card_prompt_split", db=db) == "CUSTOM_SPLIT_PREP_V1"
    assert load_split_prompt_instructions("card_revise_split", db=db) == orig_split_rev

    update_admin_prompt(db, "card_revise_split", content="CUSTOM_SPLIT_REV_V1", note="v1")
    assert load_split_prompt_instructions("card_revise_split", db=db) == "CUSTOM_SPLIT_REV_V1"
    assert load_split_prompt_instructions("card_prompt_split", db=db) == "CUSTOM_SPLIT_PREP_V1"

    # 重置与回滚
    reset_admin_prompt(db, "card_prompt_split")
    assert load_split_prompt_instructions("card_prompt_split", db=db) == orig_split_prep
    v1_hist_id = upd_prep["history"][0]["id"]
    rollback_admin_prompt(db, "card_prompt_split", history_id=v1_hist_id)
    assert load_split_prompt_instructions("card_prompt_split", db=db) == "CUSTOM_SPLIT_PREP_V1"

    # 重置旧模板后旧逐段仍与原基线完全一致
    for k in ("system", "card_prompt", "card_revise", "card_rule_comic"):
        reset_admin_prompt(db, k)
    assert compose_instructions("card_prompt.txt", card_type="comic", db=db) == orig_legacy_card


def test_prepare_split_prompts_success_idempotent_and_preserves_bilingual(tmp_path: Path) -> None:
    holder: dict[str, Any] = {}

    def _handler(call: dict[str, Any]) -> dict[str, Any]:
        assert call["schema_name"] == "card_prompt_split"
        return holder["resp"]

    fake_ai = FakeTextClient(_handler)
    client, _app = _make_client(tmp_path, ai_client=fake_ai)
    art, card_id, pair_id = _create_article_with_body_card(client, reading_layout="paired")

    # 先在 paired 下采用双语图，验证首次准备不会清空旧双语图
    bi_asset = client.post(
        f"/api/cards/{card_id}/assets",
        files={"file": ("bi.png", _make_png((30, 80, 160)), "image/png")},
    ).json()
    art = client.patch(
        f"/api/cards/{card_id}",
        json={"revision": art["revision"], "prompt": "LEGACY_BILINGUAL_PROMPT", "adoptAssetId": bi_asset["id"]},
    ).json()

    holder["resp"] = _valid_prepare_response(pair_id=pair_id)
    resp1 = client.post(
        f"/api/articles/{art['id']}/prepare-split-prompts",
        json={"revision": art["revision"], "cardIds": [card_id]},
    )
    assert resp1.status_code == 200
    body1 = resp1.json()
    assert body1["revision"] == art["revision"] + 1
    assert body1["items"][0]["status"] == "prepared"
    assert len(fake_ai.calls) == 1

    # 校验存储形态：copy_json 为 [[factId, text]]，双语主卡 assetId/prompt/state 无损
    refreshed = client.get(f"/api/articles/{art['id']}").json()
    card = next(c for c in refreshed["cards"] if c["id"] == card_id)
    assert card["assetId"] == bi_asset["id"]
    assert card["prompt"] == "LEGACY_BILINGUAL_PROMPT"
    assert card["state"] == "adopted"
    assert card["factManifest"]["schemaVersion"] == 1
    assert card["variants"]["zh"]["copyItems"] == [
        ["F1", "查 MSH-9 耗时 0.50 ms"],
        ["F2", "超阈值转重试队列"],
    ]
    assert card["variants"]["en"]["copyItems"] == [
        ["F1", "Check MSH-9 latency 0.50 ms"],
        ["F2", "Route to retry queue on overflow"],
    ]

    # 再次调用应返回 unchanged，0 次新模型调用且不增 revision
    resp2 = client.post(
        f"/api/articles/{art['id']}/prepare-split-prompts",
        json={"revision": refreshed["revision"], "cardIds": [card_id]},
    )
    assert resp2.status_code == 200
    assert resp2.json()["revision"] == refreshed["revision"]
    assert resp2.json()["items"][0]["status"] == "unchanged"
    assert len(fake_ai.calls) == 1


def test_prepare_split_prompts_rejects_manual_conflict_and_all_invalid_mutations(tmp_path: Path) -> None:
    holder: dict[str, Any] = {}
    fake_ai = FakeTextClient(lambda _c: holder["resp"])
    client, _app = _make_client(tmp_path, ai_client=fake_ai)

    # 1. M1 手工图冲突检测（不覆盖人工已有图或提示词）
    art_m, cid_m, pid_m = _create_article_with_body_card(client)
    art_m = client.patch(
        f"/api/articles/{art_m['id']}",
        json={"revision": art_m["revision"], "readingLayout": "zh_then_en"},
    ).json()
    art_m = client.patch(
        f"/api/cards/{cid_m}",
        json={"revision": art_m["revision"], "imageLanguage": "zh", "prompt": "人工手写的中文提示词"},
    ).json()
    conflict = client.post(
        f"/api/articles/{art_m['id']}/prepare-split-prompts",
        json={"revision": art_m["revision"], "cardIds": [cid_m]},
    )
    assert conflict.status_code == 409
    assert conflict.json()["detail"]["code"] == "MANUAL_VARIANT_CONFLICT"
    assert len(fake_ai.calls) == 0

    # 2. 遍历所有模型非法产物（必须全部 502 拒绝且不落库）
    art, cid, pid = _create_article_with_body_card(client)
    base_ok = _valid_prepare_response(pair_id=pid)

    def _mutate(fn: Any) -> dict[str, Any]:
        c = copy.deepcopy(base_ok)
        fn(c)
        return c

    bad_cases: list[tuple[str, dict[str, Any]]] = [
        ("unknown_root_key", _mutate(lambda d: d.__setitem__("splitNeeded", True))),
        ("reversed_copy_order", _mutate(lambda d: d["copyZh"].reverse())),
        ("fake_source_pair", _mutate(lambda d: d["blueprint"]["facts"][0].__setitem__("sourcePairId", "p_fake"))),
        ("fake_source_quote", _mutate(lambda d: d["blueprint"]["facts"][0].__setitem__("sourceQuote", "原文不存在的话"))),
        ("invented_field_name", _mutate(lambda d: d["blueprint"]["facts"][0]["fieldNames"].append("FAKE_FIELD"))),
        (
            "number_precision_drift_050_to_05",
            _mutate(
                lambda d: (
                    d["copyEn"][0].__setitem__("text", "Check MSH-9 latency 0.5 ms"),
                    d.__setitem__(
                        "promptEn",
                        d["promptEn"].replace("0.50 ms", "0.5 ms"),
                    ),
                )
            ),
        ),
        (
            "unit_conversion_ms_to_s",
            _mutate(
                lambda d: (
                    d["copyEn"][0].__setitem__("text", "Check MSH-9 latency 0.50 s"),
                    d.__setitem__(
                        "promptEn",
                        d["promptEn"].replace("0.50 ms", "0.50 s"),
                    ),
                )
            ),
        ),
        ("bad_exception_self_ref", _mutate(lambda d: d["blueprint"].__setitem__("exceptions", [{"whenId": "F1", "thenId": "F1"}]))),
        ("swapped_role", _mutate(lambda d: d["blueprint"].__setitem__("refIds", ["elder"]))),
        ("cjk_in_en_prompt", _mutate(lambda d: d.__setitem__("promptEn", d["promptEn"].replace("warm", "暖色")))),
        (
            "unlocked_latin_in_zh_copy",
            _mutate(
                lambda d: (
                    d["copyZh"][1].__setitem__("text", "超阈值转 RetryQueue"),
                    d.__setitem__("promptZh", d["promptZh"].replace("超阈值转重试队列", "超阈值转 RetryQueue")),
                )
            ),
        ),
        ("last_line_copy_mismatch", _mutate(lambda d: d.__setitem__("promptZh", d["promptZh"].replace("超阈值转重试队列", "改坏末行")))),
    ]

    for case_name, bad_payload in bad_cases:
        holder["resp"] = bad_payload
        r = client.post(
            f"/api/articles/{art['id']}/prepare-split-prompts",
            json={"revision": art["revision"], "cardIds": [cid]},
        )
        assert r.status_code == 502, f"Expected 502 for {case_name}, got {r.status_code}: {r.text}"

    # 额外校验 comic 5 格被拒
    art_c, cid_c, pid_c = _create_article_with_body_card(client, card_type="comic")
    comic_bad = _valid_prepare_response(pair_id=pid_c, card_type="comic", ratio="1024x2320", ref_ids=["elder", "robot"])
    comic_bad["blueprint"]["panels"].append({"index": 5, "speaker": "silent", "factIds": []})
    holder["resp"] = comic_bad
    r_comic = client.post(
        f"/api/articles/{art_c['id']}/prepare-split-prompts",
        json={"revision": art_c["revision"], "cardIds": [cid_c]},
    )
    assert r_comic.status_code == 502


def test_card_revise_split_isolated_unchanged_and_rejects_split_needed(tmp_path: Path) -> None:
    holder: dict[str, Any] = {}

    def _handler(call: dict[str, Any]) -> dict[str, Any]:
        return holder[call["schema_name"]]

    fake_ai = FakeTextClient(_handler)
    client, _app = _make_client(tmp_path, ai_client=fake_ai)
    art, cid, pid = _create_article_with_body_card(client)

    holder["card_prompt_split"] = _valid_prepare_response(pair_id=pid)
    prep = client.post(
        f"/api/articles/{art['id']}/prepare-split-prompts",
        json={"revision": art["revision"], "cardIds": [cid]},
    ).json()
    art = client.patch(
        f"/api/articles/{art['id']}",
        json={"revision": prep["revision"], "readingLayout": "zh_then_en"},
    ).json()
    orig_card = next(c for c in art["cards"] if c["id"] == cid)
    orig_zh_prompt = orig_card["variants"]["zh"]["prompt"]
    orig_en_prompt = orig_card["variants"]["en"]["prompt"]

    # 1. 模型越权返回 splitNeeded -> 502 拒绝
    holder["card_revise_split"] = {
        "cardId": cid,
        "imageLanguage": "en",
        "copy": [{"factId": "F1", "text": "Check MSH-9 latency 0.50 ms"}, {"factId": "F2", "text": "Route to retry queue on overflow"}],
        "prompt": orig_en_prompt,
        "splitNeeded": True,
    }
    r_bad = client.post(
        f"/api/cards/{cid}/suggest",
        json={"feedback": "拆成两张图", "imageLanguage": "en", "sharedPlanVersion": 1, "planVersion": 1},
    )
    assert r_bad.status_code == 502

    # 2. 原样返回 -> unchanged，不递增版本
    holder["card_revise_split"] = {
        "cardId": cid,
        "imageLanguage": "en",
        "copy": [{"factId": "F1", "text": "Check MSH-9 latency 0.50 ms"}, {"factId": "F2", "text": "Route to retry queue on overflow"}],
        "prompt": orig_en_prompt,
    }
    r_unchanged = client.post(
        f"/api/cards/{cid}/suggest",
        json={"feedback": "把阈值改成 1.0 ms", "imageLanguage": "en", "sharedPlanVersion": 1, "planVersion": 1},
    )
    assert r_unchanged.status_code == 200
    assert r_unchanged.json()["status"] == "unchanged"
    assert r_unchanged.json()["replacement"] is None

    # 3. 合法单语修订 en -> 应用后仅 en 变体更新且 planVersion+1，zh 与 bilingual 完全不受影响
    new_en_copy = [
        {"factId": "F1", "text": "Verify MSH-9 latency 0.50 ms"},
        {"factId": "F2", "text": "Send overflow to retry queue"},
    ]
    new_en_prompt = (
        "Canvas 2:3 portrait\n"
        "Reference 1 is the small robot, larger fonts and wider margins for 350px mobile screens, no watermark.\n"
        f"Copy={json.dumps([x['text'] for x in new_en_copy], ensure_ascii=False)}"
    )
    holder["card_revise_split"] = {
        "cardId": cid,
        "imageLanguage": "en",
        "copy": new_en_copy,
        "prompt": new_en_prompt,
    }
    r_ok = client.post(
        f"/api/cards/{cid}/suggest",
        json={"feedback": "Enlarge fonts and margins", "imageLanguage": "en", "sharedPlanVersion": 1, "planVersion": 1},
    )
    assert r_ok.status_code == 200
    rep = r_ok.json()["replacement"]
    assert rep["prompt"] == new_en_prompt

    art = client.patch(
        f"/api/cards/{cid}",
        json={"revision": art["revision"], "imageLanguage": "en", "copyItems": rep["copyItems"], "prompt": rep["prompt"]},
    ).json()
    card_now = next(c for c in art["cards"] if c["id"] == cid)
    assert card_now["variants"]["en"]["prompt"] == new_en_prompt
    assert card_now["variants"]["en"]["planVersion"] == 2
    assert card_now["variants"]["zh"]["prompt"] == orig_zh_prompt
    assert card_now["variants"]["zh"]["planVersion"] == 1


def test_split_batch_generate_idempotency_before_revision_concurrency_and_429_backoff(tmp_path: Path) -> None:
    holder: dict[str, Any] = {}
    fake_ai = FakeTextClient(lambda _c: holder["prep"])
    client, app = _make_client(tmp_path, ai_client=fake_ai)
    art, cid, pid = _create_article_with_body_card(client)

    holder["prep"] = _valid_prepare_response(pair_id=pid)
    prep = client.post(
        f"/api/articles/{art['id']}/prepare-split-prompts",
        json={"revision": art["revision"], "cardIds": [cid]},
    ).json()
    art = client.patch(
        f"/api/articles/{art['id']}",
        json={"revision": prep["revision"], "readingLayout": "zh_then_en"},
    ).json()

    class DummyImgClient:
        is_image_configured = True

        class _Cfg:
            image_model = "dummy-img"

        image_config = _Cfg()

    runner = app.state.image_gen_runner
    runner._custom_client_factory = lambda _p=None: DummyImgClient()
    submitted: list[str] = []
    runner._executor.submit = lambda fn, gid: submitted.append(gid)  # type: ignore[method-assign]

    # 1. 首次批量发起 zh -> 202，投递 1 次
    rev_before = art["revision"]
    r1 = client.post(
        f"/api/articles/{art['id']}/batch-generate-images",
        json={"revision": rev_before, "operationId": "batch-zh-001", "imageLanguage": "zh", "cardIds": [cid]},
    )
    assert r1.status_code == 202
    b1 = r1.json()
    assert len(b1["queued"]) == 1
    assert len(submitted) == 1

    # 2. 文章 revision 递增后，以相同 operationId + 相同载荷重放 -> 先查重再验 revision，直接重放原 202，0 次新投递
    art = client.patch(
        f"/api/articles/{art['id']}",
        json={"revision": art["revision"], "digest": "触发 revision 递增"},
    ).json()
    assert art["revision"] > rev_before

    r_replay = client.post(
        f"/api/articles/{art['id']}/batch-generate-images",
        json={"revision": rev_before, "operationId": "batch-zh-001", "imageLanguage": "zh", "cardIds": [cid]},
    )
    assert r_replay.status_code == 202
    assert r_replay.json() == b1
    assert len(submitted) == 1

    # 3. 相同 operationId + 不同载荷 -> 409 OPERATION_CONFLICT
    r_conflict = client.post(
        f"/api/articles/{art['id']}/batch-generate-images",
        json={"revision": art["revision"], "operationId": "batch-zh-001", "imageLanguage": "en", "cardIds": [cid]},
    )
    assert r_conflict.status_code == 409
    assert r_conflict.json()["detail"]["code"] == "OPERATION_CONFLICT"

    # 4. 新 operationId 对同轨 zh 再发 -> 全部跳过 (in_flight)，返回 200 且不投递
    r_skip = client.post(
        f"/api/articles/{art['id']}/batch-generate-images",
        json={"revision": art["revision"], "operationId": "batch-zh-002", "imageLanguage": "zh", "cardIds": [cid]},
    )
    assert r_skip.status_code == 200
    assert r_skip.json()["queued"] == []
    assert r_skip.json()["skipped"] == [{"cardId": cid, "reason": "in_flight"}]
    assert len(submitted) == 1

    # 5. 同时对 en 轨发起 -> 跨语言允许并发，202，投递第 2 个任务
    r_en = client.post(
        f"/api/articles/{art['id']}/batch-generate-images",
        json={"revision": art["revision"], "operationId": "batch-en-001", "imageLanguage": "en", "cardIds": [cid]},
    )
    assert r_en.status_code == 202
    assert len(r_en.json()["queued"]) == 1
    assert len(submitted) == 2

    # 6. 验证较新失败记录不覆盖早先有效 completed pending_adopt 候选
    en_asset = client.post(
        f"/api/cards/{cid}/assets",
        data={"imageLanguage": "en"},
        files={"file": ("en-cand.png", _make_png((40, 160, 80)), "image/png")},
    ).json()
    conn = app.state.db.connect()
    try:
        en_gen_id = r_en.json()["queued"][0]["generationId"]
        conn.execute(
            "UPDATE image_generations SET status = 'completed', asset_id = ? WHERE id = ?",
            (en_asset["id"], en_gen_id),
        )
        conn.execute(
            """
            INSERT INTO image_generations (
                id, article_id, card_id, image_language, shared_plan_version, plan_version,
                status, model, size, prompt, ref_ids_json, error_code, error_message, created_at, updated_at
            ) VALUES ('igen_later_fail', ?, ?, 'en', 1, 1, 'failed', 'dummy', '1024x1536', 'p', '[]', 'AI_RATE_LIMIT', '429', '2099-01-01T00:00:00.000+00:00', '2099-01-01T00:00:00.000+00:00')
            """,
            (art["id"], cid),
        )
        conn.commit()
    finally:
        conn.close()

    r_pending_skip = client.post(
        f"/api/articles/{art['id']}/batch-generate-images",
        json={"revision": art["revision"], "operationId": "batch-en-002", "imageLanguage": "en", "cardIds": [cid]},
    )
    assert r_pending_skip.status_code == 200
    assert r_pending_skip.json()["skipped"] == [{"cardId": cid, "reason": "pending_adopt"}]

    # 7. 验证 generate_image 429 指数退避（max_retries=2 -> sleep 4s, 8s）
    sleeps: list[float] = []
    attempts = {"n": 0}
    ok_b64 = base64.b64encode(_make_png((10, 20, 30))).decode("ascii")

    def _transport_handler(req: httpx.Request) -> httpx.Response:
        attempts["n"] += 1
        if attempts["n"] <= 2:
            return httpx.Response(429, json={"error": {"message": "rate limited"}})
        return httpx.Response(
            200,
            json={"status": "completed", "output": [{"type": "image_generation_call", "status": "completed", "result": ok_b64}]},
        )

    settings = load_settings(data_dir_override=tmp_path / "data_backoff")
    img_cfg = settings.effective_image_config()
    img_cfg = img_cfg.__class__(
        base_url="https://mock.local/v1",
        orchestrator_model="gpt-4.1",
        image_model="gpt-image-1",
        api_key="sk-test-dummy",
        quality="high",
        input_fidelity="high",
        timeout_seconds=30.0,
    )
    real_client = OpenAIResponsesClient(
        settings,
        image_config=img_cfg,
        transport=httpx.MockTransport(_transport_handler),
        sleep_fn=lambda sec: sleeps.append(sec),
    )
    gen_out = real_client.generate_image(prompt="Test prompt", size="1024x1536")
    assert gen_out["image_bytes"]
    assert attempts["n"] == 3
    assert sleeps == [4.0, 8.0]


def test_shared_invalidation_propagation_cannot_bypass_with_confirm_stale(tmp_path: Path) -> None:
    holder: dict[str, Any] = {}
    fake_ai = FakeTextClient(lambda _c: holder["prep"])
    client, _app = _make_client(tmp_path, ai_client=fake_ai)
    art, cid, pid = _create_article_with_body_card(client)

    cov = client.post(
        f"/api/cards/{art['coverCardId']}/assets",
        files={"file": ("cov.png", _make_png((10, 10, 10), (300, 150)), "image/png")},
    ).json()
    art = client.patch(f"/api/cards/{art['coverCardId']}", json={"revision": art["revision"], "adoptAssetId": cov["id"]}).json()
    art = client.patch(f"/api/articles/{art['id']}", json={"revision": art["revision"], "author": "瑞见 HIT", "digest": "摘要"}).json()

    holder["prep"] = _valid_prepare_response(pair_id=pid)
    prep = client.post(f"/api/articles/{art['id']}/prepare-split-prompts", json={"revision": art["revision"], "cardIds": [cid]}).json()
    art = client.patch(f"/api/articles/{art['id']}", json={"revision": prep["revision"], "readingLayout": "zh_then_en"}).json()

    # 采用 zh / en 图
    zh_a = client.post(f"/api/cards/{cid}/assets", data={"imageLanguage": "zh"}, files={"file": ("z.png", _make_png((200, 10, 10)), "image/png")}).json()
    art = client.patch(f"/api/cards/{cid}", json={"revision": art["revision"], "imageLanguage": "zh", "adoptAssetId": zh_a["id"]}).json()
    en_a = client.post(f"/api/cards/{cid}/assets", data={"imageLanguage": "en"}, files={"file": ("e.png", _make_png((10, 200, 10)), "image/png")}).json()
    art = client.patch(f"/api/cards/{cid}", json={"revision": art["revision"], "imageLanguage": "en", "adoptAssetId": en_a["id"]}).json()
    assert client.post(f"/api/articles/{art['id']}/preflight").json()["ready"] is True

    # 切回 paired 修改共享字段（ratio: 2:3 -> 3:2）-> shared_plan_version 升级且两侧变体均标 stale
    art = client.patch(f"/api/articles/{art['id']}", json={"revision": art["revision"], "readingLayout": "paired"}).json()
    art = client.patch(f"/api/cards/{cid}", json={"revision": art["revision"], "ratio": "3:2"}).json()
    art = client.patch(f"/api/articles/{art['id']}", json={"revision": art["revision"], "readingLayout": "zh_then_en"}).json()

    card = next(c for c in art["cards"] if c["id"] == cid)
    assert card["sharedPlanVersion"] == 2
    assert card["variants"]["zh"]["state"] == "stale"
    assert card["variants"]["en"]["state"] == "stale"
    assert client.post(f"/api/articles/{art['id']}/preflight").json()["ready"] is False

    # 即使显式传 confirmStaleImage=True，也不允许跨越 shared_plan_version 失效
    bypass_try = client.patch(
        f"/api/cards/{cid}",
        json={"revision": art["revision"], "imageLanguage": "zh", "adoptAssetId": zh_a["id"], "confirmStaleImage": True},
    )
    assert bypass_try.status_code == 409
    assert bypass_try.json()["detail"]["code"] == "STALE_ASSET_VERSION"


def test_translate_blocks_preserves_links_start_empty_cells_and_stale_detection(tmp_path: Path) -> None:
    holder: dict[str, Any] = {}

    def _handler(call: dict[str, Any]) -> dict[str, Any]:
        assert call["schema_name"] == "translate_blocks"
        if "custom" in holder:
            return holder["custom"]
        out_blocks = []
        for blk in call["payload"]["blocks"]:
            if blk["type"] == "protectedTable":
                out_blocks.append(
                    {
                        "id": blk["id"],
                        "type": "protectedTable",
                        "sourceHash": blk["sourceHash"],
                        "headersEn": ["Field", "Latency", "Note"],
                        "rowsEn": [["[[T0]]", "Under [[T0]]", ""]],
                    }
                )
            else:
                # 保留每个占位符与节点数量
                en_items = []
                for row in blk["items"]:
                    en_row = []
                    for seg in row:
                        if "[[T0]]" in seg and seg.strip() == "[[T0]]":
                            en_row.append("[[T0]]")
                        elif "[[T0]]" in seg:
                            en_row.append("Check [[T0]] now")
                        else:
                            en_row.append("Open docs")
                    en_items.append(en_row)
                out_blocks.append(
                    {
                        "id": blk["id"],
                        "type": blk["type"],
                        "sourceHash": blk["sourceHash"],
                        "start": blk["start"],
                        "enItems": en_items,
                    }
                )
        return {"blocks": out_blocks}

    fake_ai = FakeTextClient(_handler)
    client, _app = _make_client(tmp_path, ai_client=fake_ai)

    md = (
        "# 列表与表格测试 · List and Table Test\n\n"
        "查看以下配置项。\n\n"
        "Review the items below.\n\n"
        "3. 检查 `MSH-9` 并访问 [接口文档](https://docs.example.com/hl7)\n"
        "4. 确认超时小于 50ms\n\n"
        "| 字段 | 延迟 | 备注 |\n"
        "| --- | --- | --- |\n"
        "| MSH-9 | 小于 50ms |  |\n"
    )
    art = client.post("/api/articles", json={"text": md, "sourceType": "md"}).json()
    cov = client.post(
        f"/api/cards/{art['coverCardId']}/assets",
        files={"file": ("cov.png", _make_png((20, 40, 80), (300, 150)), "image/png")},
    ).json()
    art = client.patch(f"/api/cards/{art['coverCardId']}", json={"revision": art["revision"], "adoptAssetId": cov["id"]}).json()
    art = client.patch(
        f"/api/articles/{art['id']}",
        json={"revision": art["revision"], "author": "瑞见 HIT", "digest": "表格列表测试", "readingLayout": "zh_then_en"},
    ).json()

    list_node = next(n for n in art["document"]["content"] if n.get("type") == "orderedList")
    tbl_node = next(n for n in art["document"]["content"] if n.get("type") == "protectedTable")
    list_id = list_node["attrs"]["id"]
    tbl_id = tbl_node["attrs"]["id"]
    assert list_id.startswith("list_")
    assert tbl_id.startswith("tbl_")

    # 1. translate-blocks 返回校验并恢复 token 的草案，不写库不改 revision
    rev_before = art["revision"]
    tr = client.post(
        f"/api/articles/{art['id']}/translate-blocks",
        json={"revision": rev_before, "blockIds": [list_id, tbl_id]},
    )
    assert tr.status_code == 200
    tr_body = tr.json()
    assert tr_body["revision"] == rev_before
    tbl_draft = next(b for b in tr_body["blocks"] if b["id"] == tbl_id)
    list_draft = next(b for b in tr_body["blocks"] if b["id"] == list_id)
    assert tbl_draft["rowsEn"] == [["MSH-9", "Under 50ms", ""]]  # 空单元格保持空，占位符恢复原值
    assert list_draft["start"] == 3
    assert "MSH-9" in "".join(list_draft["enItems"][0])

    # 2. 模型篡改数字或起始序号 -> 502 BLOCK_TRANSLATION_INVALID
    holder["custom"] = {
        "blocks": [
            {
                "id": list_id,
                "type": "orderedList",
                "sourceHash": compute_list_source_hash(list_node),
                "start": 1,  # 篡改了 start=3
                "enItems": list_draft["enItems"],
            }
        ]
    }
    bad_start = client.post(
        f"/api/articles/{art['id']}/translate-blocks",
        json={"revision": rev_before, "blockIds": [list_id]},
    )
    assert bad_start.status_code == 502
    assert bad_start.json()["detail"]["code"] == "BLOCK_TRANSLATION_INVALID"
    del holder["custom"]

    # 3. 确认写回文档后 Preflight 通过，且英文区完整保留原始链接 href 与起始序号 3
    doc = copy.deepcopy(art["document"])
    for n in doc["content"]:
        if n.get("type") == "orderedList":
            n["attrs"]["enItems"] = list_draft["enItems"]
            n["attrs"]["enSourceHash"] = list_draft["sourceHash"]
            n["attrs"]["enNeedsReview"] = False
        elif n.get("type") == "protectedTable":
            n["attrs"]["headersEn"] = tbl_draft["headersEn"]
            n["attrs"]["rowsEn"] = tbl_draft["rowsEn"]
            n["attrs"]["enSourceHash"] = tbl_draft["sourceHash"]
            n["attrs"]["enNeedsReview"] = False

    art = client.patch(f"/api/articles/{art['id']}", json={"revision": art["revision"], "document": doc}).json()
    assert client.post(f"/api/articles/{art['id']}/preflight").json()["ready"] is True

    prev_html = client.get(f"/api/articles/{art['id']}/preview").json()["html"]
    en_html = prev_html.split("ENGLISH VERSION", 1)[1]
    assert "https://docs.example.com/hl7" in en_html
    assert 'start="3"' in en_html

    # 4. 纯切版（zh_then_en -> paired -> zh_then_en）保持块译文有效
    art = client.patch(f"/api/articles/{art['id']}", json={"revision": art["revision"], "readingLayout": "paired"}).json()
    art = client.patch(f"/api/articles/{art['id']}", json={"revision": art["revision"], "readingLayout": "zh_then_en"}).json()
    assert client.post(f"/api/articles/{art['id']}/preflight").json()["ready"] is True

    # 5. 修改列表链接 href -> 整块自动过期阻断，保留旧译供比较；尝试用旧 sourceHash 确认译文返回 409 BLOCK_SOURCE_CHANGED
    doc_mod = copy.deepcopy(art["document"])
    for n in doc_mod["content"]:
        if n.get("type") == "orderedList":
            for inl in n["content"][0]["content"][0]["content"]:
                for mk in (inl.get("marks") or []):
                    if mk.get("type") == "link":
                        mk["attrs"]["href"] = "https://docs.example.com/hl7-v2"
    art = client.patch(f"/api/articles/{art['id']}", json={"revision": art["revision"], "document": doc_mod}).json()
    pf_stale = client.post(f"/api/articles/{art['id']}/preflight").json()
    assert pf_stale["ready"] is False
    assert any(i.get("kind") == "list_en" for i in pf_stale["issues"])

    stale_confirm = copy.deepcopy(art["document"])
    for n in stale_confirm["content"]:
        if n.get("type") == "orderedList":
            n["attrs"]["enItems"] = [["Changed stale item"] + list_draft["enItems"][0][1:], list_draft["enItems"][1]]
            n["attrs"]["enSourceHash"] = list_draft["sourceHash"]  # 旧指纹
            n["attrs"]["enNeedsReview"] = False
    r_stale_409 = client.patch(
        f"/api/articles/{art['id']}",
        json={"revision": art["revision"], "document": stale_confirm},
    )
    assert r_stale_409.status_code == 409
    assert r_stale_409.json()["detail"]["code"] == "BLOCK_SOURCE_CHANGED"

    # 6. 多段列表项触发 UNSUPPORTED_LIST_SHAPE（严禁静默截断）
    doc_nested = copy.deepcopy(art["document"])
    for n in doc_nested["content"]:
        if n.get("type") == "orderedList":
            n["content"][0]["content"].append({"type": "paragraph", "content": [{"type": "text", "text": "第二段"}]})
    art = client.patch(f"/api/articles/{art['id']}", json={"revision": art["revision"], "document": doc_nested}).json()
    pf_nested = client.post(f"/api/articles/{art['id']}/preflight").json()
    assert pf_nested["ready"] is False
    assert any(i.get("code") == "UNSUPPORTED_LIST_SHAPE" for i in pf_nested["issues"])


def test_original_image_strict_en_resolution_and_wechat_push_no_duplicate_image_for_steps(tmp_path: Path) -> None:
    fake_wx = FakeWeChatAPI()
    client, _app = _make_client(tmp_path, wechat_api=fake_wx)
    md = (
        "# 界面排障截图 · UI Troubleshooting Screenshot\n\n"
        "查看以下界面配置。\n\n"
        "Check the UI settings below.\n\n"
        "![配置界面 // Settings UI](ui.png)\n"
    )
    art = client.post("/api/articles", json={"text": md, "sourceType": "md"}).json()
    cov = client.post(
        f"/api/cards/{art['coverCardId']}/assets",
        files={"file": ("cov.png", _make_png((30, 30, 120), (300, 150)), "image/png")},
    ).json()
    art = client.patch(f"/api/cards/{art['coverCardId']}", json={"revision": art["revision"], "adoptAssetId": cov["id"]}).json()
    art = client.patch(
        f"/api/articles/{art['id']}",
        json={"revision": art["revision"], "author": "瑞见 HIT", "digest": "原图处置测试", "readingLayout": "zh_then_en"},
    ).json()

    orig_id = next(n["attrs"]["id"] for n in art["document"]["content"] if n.get("type") == "originalImage")
    zh_bytes = _make_png((111, 111, 111))
    art = client.post(
        f"/api/articles/{art['id']}/original-images/{orig_id}/upload",
        data={"revision": str(art["revision"]), "imageLanguage": "zh"},
        files={"file": ("ui-zh.png", zh_bytes, "image/png")},
    ).json()["article"]

    # 1. 新入口选择 neutral_reuse 未传 confirmNeutral=true -> 422
    r_no_confirm = client.post(
        f"/api/articles/{art['id']}/original-image/en-resolution",
        data={"revision": str(art["revision"]), "nodeId": orig_id, "enPolicy": "neutral_reuse"},
    )
    assert r_no_confirm.status_code == 422
    assert r_no_confirm.json()["detail"]["code"] == "CONFIRM_NEUTRAL_REQUIRED"

    # 2. 标记为 zh_ui 后，尝试 neutral_reuse 或改回 neutral 全部 422 拒绝
    r_zh_ui = client.post(
        f"/api/articles/{art['id']}/original-image/en-resolution",
        data={"revision": str(art["revision"]), "nodeId": orig_id, "enPolicy": "pending", "sourceLanguage": "zh_ui"},
    )
    assert r_zh_ui.status_code == 200
    rev = r_zh_ui.json()["revision"]

    r_neutral_blocked = client.post(
        f"/api/articles/{art['id']}/original-image/en-resolution",
        data={"revision": str(rev), "nodeId": orig_id, "enPolicy": "neutral_reuse", "confirmNeutral": "true"},
    )
    assert r_neutral_blocked.status_code == 422
    assert r_neutral_blocked.json()["detail"]["code"] == "ORIGINAL_IMAGE_EN_REQUIRED"

    # 3. 上传与中文原图相同字节的英文截图 -> 422 DUPLICATE_SOURCE_IMAGE_BYTES
    r_dup_bytes = client.post(
        f"/api/articles/{art['id']}/original-image/en-resolution",
        data={"revision": str(rev), "nodeId": orig_id, "enPolicy": "en_screenshot"},
        files={"file": ("fake-en.png", zh_bytes, "image/png")},
    )
    assert r_dup_bytes.status_code == 422
    assert r_dup_bytes.json()["detail"]["code"] == "DUPLICATE_SOURCE_IMAGE_BYTES"

    # 4. en_steps 仅填链接或仅填图注 -> 422 EN_STEPS_INVALID
    r_url_steps = client.post(
        f"/api/articles/{art['id']}/original-image/en-resolution",
        data={"revision": str(rev), "nodeId": orig_id, "enPolicy": "en_steps", "enSteps": "https://example.com"},
    )
    assert r_url_steps.status_code == 422

    # 5. 上传合格独立英文截图 -> Preflight 放行；更换中文源图后自动失效回 pending 再次阻断
    en_bytes = _make_png((20, 180, 90))
    r_en_shot = client.post(
        f"/api/articles/{art['id']}/original-image/en-resolution",
        data={"revision": str(rev), "nodeId": orig_id, "enPolicy": "en_screenshot", "captionEn": "Settings UI"},
        files={"file": ("ui-en.png", en_bytes, "image/png")},
    )
    assert r_en_shot.status_code == 200
    rev = r_en_shot.json()["revision"]
    assert client.post(f"/api/articles/{art['id']}/preflight").json()["ready"] is True

    # 更换中文原图 -> 强制回到 pending，阻断分区送稿
    art = client.post(
        f"/api/articles/{art['id']}/original-images/{orig_id}/upload",
        data={"revision": str(rev), "imageLanguage": "zh"},
        files={"file": ("ui-zh-v2.png", _make_png((150, 50, 50)), "image/png")},
    ).json()["article"]
    assert client.post(f"/api/articles/{art['id']}/preflight").json()["ready"] is False

    # 6. 改用合格英文文字步骤 -> 放行并推稿验证英文区不出重复原图（正文仅传 1 次源图 + 1 次落款 = 2 次）
    r_steps_ok = client.post(
        f"/api/articles/{art['id']}/original-image/en-resolution",
        data={
            "revision": str(art["revision"]),
            "nodeId": orig_id,
            "enPolicy": "en_steps",
            "enSteps": "1. Open Interface Settings.\n2. Verify port 6661 and save.",
            "captionEn": "Settings Steps",
        },
    )
    assert r_steps_ok.status_code == 200
    rev = r_steps_ok.json()["revision"]
    assert client.post(f"/api/articles/{art['id']}/preflight").json()["ready"] is True

    push = client.post(
        f"/api/articles/{art['id']}/drafts",
        json={"revision": rev, "operationId": "op_orig_steps_m2_001"},
    ).json()
    assert push["status"] == "verified"
    assert fake_wx.uploaded_body_calls == 2  # 源图(1) + 落款(1)，英文步骤不重复出图


def test_reprepare_after_shared_version_upgrade_preserves_old_asset_and_no_double_bump(tmp_path: Path) -> None:
    """P0-1：已有合法旧蓝图但共享字段升级后，允许重新 prepare-split-prompts，写回同一新 shared_plan_version 且保留旧图供核对。"""
    holder: dict[str, Any] = {}
    fake_ai = FakeTextClient(lambda _c: holder["prep"])
    client, _app = _make_client(tmp_path, ai_client=fake_ai)
    art, cid, pid = _create_article_with_body_card(client)

    # 1. 首次准备成功并采用 v1 的 zh/en 图
    holder["prep"] = _valid_prepare_response(pair_id=pid, ref_ids=["robot"])
    p1 = client.post(
        f"/api/articles/{art['id']}/prepare-split-prompts",
        json={"revision": art["revision"], "cardIds": [cid]},
    )
    assert p1.status_code == 200
    assert p1.json()["items"][0]["sharedPlanVersion"] == 1
    art = client.patch(
        f"/api/articles/{art['id']}",
        json={"revision": p1.json()["revision"], "readingLayout": "zh_then_en"},
    ).json()

    zh_v1 = client.post(
        f"/api/cards/{cid}/assets",
        data={"imageLanguage": "zh"},
        files={"file": ("zh1.png", _make_png((20, 120, 60)), "image/png")},
    ).json()
    art = client.patch(
        f"/api/cards/{cid}",
        json={"revision": art["revision"], "imageLanguage": "zh", "adoptAssetId": zh_v1["id"]},
    ).json()
    en_v1 = client.post(
        f"/api/cards/{cid}/assets",
        data={"imageLanguage": "en"},
        files={"file": ("en1.png", _make_png((40, 80, 180)), "image/png")},
    ).json()
    art = client.patch(
        f"/api/cards/{cid}",
        json={"revision": art["revision"], "imageLanguage": "en", "adoptAssetId": en_v1["id"]},
    ).json()

    # 2. 变更共享字段 refIds -> shared_plan_version 升至 2，sourceHash 变更
    art = client.patch(
        f"/api/cards/{cid}",
        json={"revision": art["revision"], "imageLanguage": "zh", "refIds": ["elder", "robot"]},
    ).json()
    card_after_mut = next(c for c in art["cards"] if c["id"] == cid)
    assert card_after_mut["sharedPlanVersion"] == 2

    # 3. 再次 prepare-split-prompts：必须成功（不得误报 409 MANUAL_VARIANT_CONFLICT），不二次递增 shared_plan_version，旧图保留且为 stale
    holder["prep"] = _valid_prepare_response(pair_id=pid, ref_ids=["elder", "robot"])
    calls_before = len(fake_ai.calls)
    p2 = client.post(
        f"/api/articles/{art['id']}/prepare-split-prompts",
        json={"revision": art["revision"], "cardIds": [cid]},
    )
    assert p2.status_code == 200, p2.json()
    p2_body = p2.json()
    assert len(fake_ai.calls) == calls_before + 1
    assert p2_body["items"][0]["status"] == "prepared"
    assert p2_body["items"][0]["sharedPlanVersion"] == 2

    art_after_reprep = client.get(f"/api/articles/{art['id']}").json()
    card_v2 = next(c for c in art_after_reprep["cards"] if c["id"] == cid)
    assert card_v2["sharedPlanVersion"] == 2  # 不二次递增
    assert card_v2["variants"]["zh"]["sharedPlanVersion"] == 2
    assert card_v2["variants"]["en"]["sharedPlanVersion"] == 2
    assert card_v2["variants"]["zh"]["assetId"] == zh_v1["id"]
    assert card_v2["variants"]["en"]["assetId"] == en_v1["id"]
    assert card_v2["variants"]["zh"]["state"] == "stale"
    assert card_v2["variants"]["en"]["state"] == "stale"

    # 4. 无变更再次准备 -> 幂等 unchanged，不再调模型
    p3 = client.post(
        f"/api/articles/{art['id']}/prepare-split-prompts",
        json={"revision": art_after_reprep["revision"], "cardIds": [cid]},
    )
    assert p3.status_code == 200
    assert p3.json()["items"][0]["status"] == "unchanged"
    assert len(fake_ai.calls) == calls_before + 1


def test_table_and_list_omitting_en_source_hash_cannot_bypass_stale_check(tmp_path: Path) -> None:
    """P1-1：修改表格/列表源内容并省略 enSourceHash 时，绝不能静默刷写新 hash 并标 enNeedsReview=False。"""
    client, _app = _make_client(tmp_path)
    md = (
        "# 防绕过测试 · Bypass Guard Test\n\n"
        "核对配置。\n\n"
        "Verify configuration.\n\n"
        "- 检查端口 6661\n"
        "- 检查日志目录\n\n"
        "| 字段 | 阈值 |\n"
        "| --- | --- |\n"
        "| MSH-9 | 50ms |\n"
    )
    art = client.post("/api/articles", json={"text": md, "sourceType": "md"}).json()
    cov = client.post(
        f"/api/cards/{art['coverCardId']}/assets",
        files={"file": ("cov.png", _make_png((20, 40, 80), (300, 150)), "image/png")},
    ).json()
    art = client.patch(f"/api/cards/{art['coverCardId']}", json={"revision": art["revision"], "adoptAssetId": cov["id"]}).json()
    art = client.patch(
        f"/api/articles/{art['id']}",
        json={"revision": art["revision"], "author": "瑞见 HIT", "digest": "摘要", "readingLayout": "zh_then_en"},
    ).json()

    # 初次写入合法英译
    doc = copy.deepcopy(art["document"])
    for n in doc["content"]:
        if n.get("type") == "bulletList":
            n["attrs"]["enItems"] = [["Check port 6661"], ["Check log dir"]]
        elif n.get("type") == "protectedTable":
            n["attrs"]["headersEn"] = ["Field", "Threshold"]
            n["attrs"]["rowsEn"] = [["MSH-9", "50ms"]]
    art = client.patch(f"/api/articles/{art['id']}", json={"revision": art["revision"], "document": doc}).json()
    assert client.post(f"/api/articles/{art['id']}/preflight").json()["ready"] is True

    orig_tbl_hash = next(n["attrs"]["enSourceHash"] for n in art["document"]["content"] if n.get("type") == "protectedTable")
    orig_list_hash = next(n["attrs"]["enSourceHash"] for n in art["document"]["content"] if n.get("type") == "bulletList")

    # 1. 同请求修改源表/源列表，同时删除 enSourceHash 且传 enNeedsReview=False（译文未变）-> 必须保持过期并阻断
    doc_omit = copy.deepcopy(art["document"])
    for n in doc_omit["content"]:
        if n.get("type") == "protectedTable":
            n["attrs"]["rows"] = [["MSH-9", "80ms"]]
            n["attrs"].pop("enSourceHash", None)
            n["attrs"]["enNeedsReview"] = False
        elif n.get("type") == "bulletList":
            n["content"][0]["content"][0]["content"][0]["text"] = "检查端口 7777"
            n["attrs"].pop("enSourceHash", None)
            n["attrs"]["enNeedsReview"] = False
    art = client.patch(f"/api/articles/{art['id']}", json={"revision": art["revision"], "document": doc_omit}).json()
    tbl_after = next(n for n in art["document"]["content"] if n.get("type") == "protectedTable")
    list_after = next(n for n in art["document"]["content"] if n.get("type") == "bulletList")
    assert tbl_after["attrs"]["enNeedsReview"] is True
    assert tbl_after["attrs"]["enSourceHash"] == orig_tbl_hash
    assert list_after["attrs"]["enNeedsReview"] is True
    assert list_after["attrs"]["enSourceHash"] == orig_list_hash
    pf_stale = client.post(f"/api/articles/{art['id']}/preflight").json()
    assert pf_stale["ready"] is False
    assert {"table_en", "list_en"}.issubset({i["kind"] for i in pf_stale["issues"]})

    # 2. 再次 PATCH 保持旧译文不变，仅省略 enSourceHash 并置 enNeedsReview=False -> 仍不得绕过
    doc_bypass = copy.deepcopy(art["document"])
    for n in doc_bypass["content"]:
        if n.get("type") in {"protectedTable", "bulletList"}:
            n["attrs"].pop("enSourceHash", None)
            n["attrs"]["enNeedsReview"] = False
    art = client.patch(f"/api/articles/{art['id']}", json={"revision": art["revision"], "document": doc_bypass}).json()
    assert client.post(f"/api/articles/{art['id']}/preflight").json()["ready"] is False

    # 3. 源内容变化同时改动译文但省略 enSourceHash 且 enNeedsReview=False -> 409 BLOCK_SOURCE_CHANGED
    doc_race = copy.deepcopy(art["document"])
    for n in doc_race["content"]:
        if n.get("type") == "protectedTable":
            n["attrs"]["rows"] = [["MSH-9", "90ms"]]
            n["attrs"]["rowsEn"] = [["MSH-9", "80ms"]]
            n["attrs"].pop("enSourceHash", None)
            n["attrs"]["enNeedsReview"] = False
    r_race = client.patch(f"/api/articles/{art['id']}", json={"revision": art["revision"], "document": doc_race})
    assert r_race.status_code == 409
    assert r_race.json()["detail"]["code"] == "BLOCK_SOURCE_CHANGED"

    # 4. 在当前已保存源内容上人工更新译文（删除旧 enSourceHash + enNeedsReview=False）-> 合法人工确认通过
    doc_confirm = copy.deepcopy(art["document"])
    for n in doc_confirm["content"]:
        if n.get("type") == "protectedTable":
            n["attrs"]["rowsEn"] = [["MSH-9", "80ms"]]
            n["attrs"].pop("enSourceHash", None)
            n["attrs"]["enNeedsReview"] = False
        elif n.get("type") == "bulletList":
            n["attrs"]["enItems"] = [["Check port 7777"], ["Check log dir"]]
            n["attrs"].pop("enSourceHash", None)
            n["attrs"]["enNeedsReview"] = False
    art = client.patch(f"/api/articles/{art['id']}", json={"revision": art["revision"], "document": doc_confirm}).json()
    assert client.post(f"/api/articles/{art['id']}/preflight").json()["ready"] is True


def test_article_patch_and_legacy_patch_enforce_original_image_strict_policy(tmp_path: Path) -> None:
    """P1-2：文章 PATCH 与旧 PATCH 原图入口均严格校验 neutral_reuse、en_steps 与 en_screenshot 资产约束。"""
    client, _app = _make_client(tmp_path)
    md = (
        "# 原图严格防绕过 · Original Image Policy Guard\n\n"
        "看下面的系统截图。\n\n"
        "See the UI screenshot below.\n\n"
        "![系统截图 // System Screenshot](ui.png)\n"
    )
    art = client.post("/api/articles", json={"text": md, "sourceType": "md"}).json()
    orig_id = next(n["attrs"]["id"] for n in art["document"]["content"] if n.get("type") == "originalImage")
    art = client.post(
        f"/api/articles/{art['id']}/original-images/{orig_id}/upload",
        data={"revision": str(art["revision"]), "imageLanguage": "zh"},
        files={"file": ("ui-zh.png", _make_png((80, 90, 100)), "image/png")},
    ).json()["article"]
    src_aid = next(n["attrs"]["assetId"] for n in art["document"]["content"] if n.get("type") == "originalImage")

    # 1. 旧 PATCH /original-images/{node_id} 选择 neutral_reuse 未传 confirmNeutral=True -> 422
    r_old_no_confirm = client.patch(
        f"/api/articles/{art['id']}/original-images/{orig_id}",
        json={"revision": art["revision"], "enPolicy": "neutral_reuse"},
    )
    assert r_old_no_confirm.status_code == 422
    assert r_old_no_confirm.json()["detail"]["code"] == "CONFIRM_NEUTRAL_REQUIRED"

    # 2. 文章 PATCH 企图直接改写 enPolicy="neutral_reuse" -> 422
    doc_neutral = copy.deepcopy(art["document"])
    for n in doc_neutral["content"]:
        if n.get("type") == "originalImage":
            n["attrs"]["enPolicy"] = "neutral_reuse"
    r_patch_neutral = client.patch(f"/api/articles/{art['id']}", json={"revision": art["revision"], "document": doc_neutral})
    assert r_patch_neutral.status_code == 422
    assert r_patch_neutral.json()["detail"]["code"] == "CONFIRM_NEUTRAL_REQUIRED"

    # 3. 文章 PATCH 企图直接改写 enPolicy="en_steps" 但填纯链接 -> 422 EN_STEPS_INVALID
    doc_bad_steps = copy.deepcopy(art["document"])
    for n in doc_bad_steps["content"]:
        if n.get("type") == "originalImage":
            n["attrs"]["enPolicy"] = "en_steps"
            n["attrs"]["enSteps"] = "https://example.com/only-link"
    r_patch_steps = client.patch(f"/api/articles/{art['id']}", json={"revision": art["revision"], "document": doc_bad_steps})
    assert r_patch_steps.status_code == 422
    assert r_patch_steps.json()["detail"]["code"] == "EN_STEPS_INVALID"

    # 4. 文章 PATCH 企图将 enAssetId 指向中文原图或其他卡片资产 -> 422 INVALID_EN_SCREENSHOT_ASSET
    doc_bad_asset = copy.deepcopy(art["document"])
    for n in doc_bad_asset["content"]:
        if n.get("type") == "originalImage":
            n["attrs"]["enPolicy"] = "en_screenshot"
            n["attrs"]["enAssetId"] = src_aid
    r_patch_src = client.patch(f"/api/articles/{art['id']}", json={"revision": art["revision"], "document": doc_bad_asset})
    assert r_patch_src.status_code == 422
    assert r_patch_src.json()["detail"]["code"] == "INVALID_EN_SCREENSHOT_ASSET"

    cov_asset = client.post(
        f"/api/cards/{art['coverCardId']}/assets",
        files={"file": ("cov.png", _make_png((10, 20, 30), (300, 150)), "image/png")},
    ).json()
    doc_cov_asset = copy.deepcopy(art["document"])
    for n in doc_cov_asset["content"]:
        if n.get("type") == "originalImage":
            n["attrs"]["enPolicy"] = "en_screenshot"
            n["attrs"]["enAssetId"] = cov_asset["id"]
    r_patch_cov = client.patch(f"/api/articles/{art['id']}", json={"revision": art["revision"], "document": doc_cov_asset})
    assert r_patch_cov.status_code == 422
    assert r_patch_cov.json()["detail"]["code"] == "INVALID_EN_SCREENSHOT_ASSET"


def test_legacy_document_missing_and_duplicate_block_ids_persisted_on_read_and_translate(tmp_path: Path) -> None:
    """P1-3：旧文档缺失或重复的表格/列表 ID 在 GET 读取与 translate-blocks 时一次性修复并写回 DB 持久化。"""
    def _tr_handler(call: dict[str, Any]) -> dict[str, Any]:
        out = []
        for blk in call["payload"]["blocks"]:
            if blk["type"] == "protectedTable":
                out.append(
                    {
                        "id": blk["id"],
                        "type": "protectedTable",
                        "sourceHash": blk["sourceHash"],
                        "headersEn": ["Field"],
                        "rowsEn": [["[[T0]]"]],
                    }
                )
            else:
                out.append(
                    {
                        "id": blk["id"],
                        "type": blk["type"],
                        "sourceHash": blk["sourceHash"],
                        "start": blk["start"],
                        "enItems": [["Check item"] for _ in blk["items"]],
                    }
                )
        return {"blocks": out}

    client, app = _make_client(tmp_path, ai_client=FakeTextClient(_tr_handler))
    md = (
        "# 旧文档 ID 修复 · Legacy ID Repair\n\n"
        "正文。\n\n"
        "Body.\n\n"
        "- 第一列表\n\n"
        "中间段落。\n\n"
        "Middle paragraph.\n\n"
        "- 第二列表\n\n"
        "| 字段 |\n"
        "| --- |\n"
        "| MSH-9 |\n"
    )
    art = client.post("/api/articles", json={"text": md, "sourceType": "md"}).json()
    rev_orig = art["revision"]

    # 直接在 DB 中构造旧数据：表格缺 id，两个列表重复使用同一 id="list_dup"
    with app.state.db.transaction() as tx:
        row = tx.execute("SELECT document_json FROM articles WHERE id = ?", (art["id"],)).fetchone()
        doc_legacy = json.loads(row["document_json"])
        for n in doc_legacy["content"]:
            if n.get("type") == "protectedTable":
                n["attrs"].pop("id", None)
            elif n.get("type") == "bulletList":
                n.setdefault("attrs", {})["id"] = "list_dup"
        tx.execute(
            "UPDATE articles SET document_json = ? WHERE id = ?",
            (json.dumps(doc_legacy, ensure_ascii=False), art["id"]),
        )

    # 1. 首次 GET 修复并持久化，且保留首个合法 list_dup、不改变 revision
    g1 = client.get(f"/api/articles/{art['id']}").json()
    assert g1["revision"] == rev_orig
    ids_1 = [
        n["attrs"]["id"]
        for n in g1["document"]["content"]
        if n.get("type") in {"protectedTable", "bulletList"}
    ]
    assert len(ids_1) == 3 and len(set(ids_1)) == 3
    assert ids_1[0] == "list_dup"

    # 2. 二次 GET 返回完全一致的稳定 ID
    g2 = client.get(f"/api/articles/{art['id']}").json()
    ids_2 = [
        n["attrs"]["id"]
        for n in g2["document"]["content"]
        if n.get("type") in {"protectedTable", "bulletList"}
    ]
    assert ids_2 == ids_1

    # 3. 直接对持久化后的全部 ID 发起 translate-blocks -> 200 成功
    tr_ok = client.post(
        f"/api/articles/{art['id']}/translate-blocks",
        json={"revision": rev_orig, "blockIds": ids_1},
    )
    assert tr_ok.status_code == 200, tr_ok.json()
    assert [b["id"] for b in tr_ok.json()["blocks"]] == ids_1

    # 4. 未先 GET 的情况下，若同文档另有一块缺 ID，translate-blocks 对合法块 ID 也能自动持久化修复并成功
    with app.state.db.transaction() as tx:
        row = tx.execute("SELECT document_json FROM articles WHERE id = ?", (art["id"],)).fetchone()
        doc_legacy2 = json.loads(row["document_json"])
        for n in doc_legacy2["content"]:
            if n.get("type") == "protectedTable":
                n["attrs"].pop("id", None)
        tx.execute(
            "UPDATE articles SET document_json = ? WHERE id = ?",
            (json.dumps(doc_legacy2, ensure_ascii=False), art["id"]),
        )
    tr_direct = client.post(
        f"/api/articles/{art['id']}/translate-blocks",
        json={"revision": rev_orig, "blockIds": ["list_dup"]},
    )
    assert tr_direct.status_code == 200, tr_direct.json()


def test_legacy_generate_images_rejected_in_zh_then_en_and_allowed_in_paired(tmp_path: Path) -> None:
    """P1-4：zh_then_en 模式下拒绝旧 POST /generate-images 绕过批次幂等，paired 模式保持兼容。"""
    client, _app = _make_client(tmp_path)
    art, _cid, _pid = _create_article_with_body_card(client)

    # zh_then_en 下旧批量接口被 422 明确拒绝
    art = client.patch(
        f"/api/articles/{art['id']}",
        json={"revision": art["revision"], "readingLayout": "zh_then_en"},
    ).json()
    r_split = client.post(f"/api/articles/{art['id']}/generate-images", json={"imageLanguage": "zh"})
    assert r_split.status_code == 422
    assert r_split.json()["detail"]["code"] == "USE_SPLIT_BATCH_ENDPOINT"

    # 切回 paired 后允许继续走旧入口（未配置生图时返回 503 AI_IMAGE_NOT_CONFIGURED，而非 422）
    art = client.patch(
        f"/api/articles/{art['id']}",
        json={"revision": art["revision"], "readingLayout": "paired"},
    ).json()
    r_paired = client.post(f"/api/articles/{art['id']}/generate-images")
    assert r_paired.status_code == 503
    assert r_paired.json()["detail"]["code"] == "AI_IMAGE_NOT_CONFIGURED"


def test_1d_en_items_rejected_for_list_with_links_or_marks_and_allowed_for_plain_list(tmp_path: Path) -> None:
    """P1-5：含链接/行内格式的列表严禁接受一维 enItems（防止静默丢链接），纯文本单节点列表兼容一维。"""
    client, _app = _make_client(tmp_path)
    md = (
        "# 列表链接保真 · List Link Guard\n\n"
        "查看两段列表。\n\n"
        "Check both lists.\n\n"
        "- 访问 [接口文档](https://docs.example.com/hl7)\n\n"
        "纯文本列表：\n\n"
        "Plain list:\n\n"
        "- 第一条纯文本\n"
    )
    art = client.post("/api/articles", json={"text": md, "sourceType": "md"}).json()
    cov = client.post(
        f"/api/cards/{art['coverCardId']}/assets",
        files={"file": ("cov.png", _make_png((20, 40, 80), (300, 150)), "image/png")},
    ).json()
    art = client.patch(f"/api/cards/{art['coverCardId']}", json={"revision": art["revision"], "adoptAssetId": cov["id"]}).json()
    art = client.patch(
        f"/api/articles/{art['id']}",
        json={"revision": art["revision"], "author": "瑞见 HIT", "digest": "列表检查", "readingLayout": "zh_then_en"},
    ).json()

    # 两个列表都传 1D enItems：含链接的列表必须被拒绝（enNeedsReview=True 且 Preflight 阻断），纯文本列表通过
    doc = copy.deepcopy(art["document"])
    bullet_nodes = [n for n in doc["content"] if n.get("type") == "bulletList"]
    assert len(bullet_nodes) == 2
    link_list_id = bullet_nodes[0]["attrs"]["id"]
    plain_list_id = bullet_nodes[1]["attrs"]["id"]
    bullet_nodes[0]["attrs"]["enItems"] = ["Open interface docs"]  # 1D 企图静默丢链接
    bullet_nodes[1]["attrs"]["enItems"] = ["First plain item"]     # 纯文本 1D 允许

    art = client.patch(f"/api/articles/{art['id']}", json={"revision": art["revision"], "document": doc}).json()
    pf = client.post(f"/api/articles/{art['id']}/preflight").json()
    assert pf["ready"] is False
    list_issues = [i for i in pf["issues"] if i.get("kind") == "list_en"]
    assert any(i.get("nodeId") == link_list_id for i in list_issues)
    assert not any(i.get("nodeId") == plain_list_id for i in list_issues)

    # 改为 2D matrix 后，链接完整保留且 Preflight 通过
    doc2 = copy.deepcopy(art["document"])
    for n in doc2["content"]:
        if n.get("type") == "bulletList" and n["attrs"]["id"] == link_list_id:
            n["attrs"]["enItems"] = [["Visit ", "Interface Docs"]]
            n["attrs"]["enNeedsReview"] = False
    art = client.patch(f"/api/articles/{art['id']}", json={"revision": art["revision"], "document": doc2}).json()
    assert client.post(f"/api/articles/{art['id']}/preflight").json()["ready"] is True
    prev_en = client.get(f"/api/articles/{art['id']}/preview").json()["html"].split("ENGLISH VERSION", 1)[1]
    assert "https://docs.example.com/hl7" in prev_en


def test_translate_blocks_rejects_cjk_leakage_but_preserves_protected_cjk_code(tmp_path: Path) -> None:
    """P1-6：translate-blocks 拒绝未翻译中文泄漏，但不误伤受保护行内代码中的中文标识符。"""
    holder: dict[str, Any] = {}
    client, _app = _make_client(tmp_path, ai_client=FakeTextClient(lambda _c: holder["resp"]))
    md = (
        "# 语言纯净度 · Language Purity\n\n"
        "说明。\n\n"
        "Note.\n\n"
        "- 检查 `状态码` 是否超时\n\n"
        "| 字段 | 说明 |\n"
        "| --- | --- |\n"
        "| MSH-9 | 消息类型 |\n"
    )
    art = client.post("/api/articles", json={"text": md, "sourceType": "md"}).json()
    list_node = next(n for n in art["document"]["content"] if n.get("type") == "bulletList")
    tbl_node = next(n for n in art["document"]["content"] if n.get("type") == "protectedTable")

    # 1. 表格返回中文 -> 502 BLOCK_TRANSLATION_INVALID
    holder["resp"] = {
        "blocks": [
            {
                "id": tbl_node["attrs"]["id"],
                "type": "protectedTable",
                "sourceHash": compute_table_source_hash(tbl_node),
                "headersEn": ["Field", "说明未翻译"],
                "rowsEn": [["[[T0]]", "Message type"]],
            }
        ]
    }
    r_cjk = client.post(
        f"/api/articles/{art['id']}/translate-blocks",
        json={"revision": art["revision"], "blockIds": [tbl_node["attrs"]["id"]]},
    )
    assert r_cjk.status_code == 502
    assert r_cjk.json()["detail"]["code"] == "BLOCK_TRANSLATION_INVALID"

    # 2. 受保护行内代码 `状态码` 通过 [[T0]] 原样保留，周围为纯英文 -> 200 通过且正确还原
    holder["resp"] = {
        "blocks": [
            {
                "id": list_node["attrs"]["id"],
                "type": "bulletList",
                "sourceHash": compute_list_source_hash(list_node),
                "start": None,
                "enItems": [["Check ", "[[T0]]", " for timeout"]],
            }
        ]
    }
    r_ok = client.post(
        f"/api/articles/{art['id']}/translate-blocks",
        json={"revision": art["revision"], "blockIds": [list_node["attrs"]["id"]]},
    )
    assert r_ok.status_code == 200, r_ok.json()
    assert r_ok.json()["blocks"][0]["enItems"] == [["Check ", "状态码", " for timeout"]]


def test_late_generation_stale_version_discarded_and_duplicate_en_screenshot_writes_no_disk_file(tmp_path: Path) -> None:
    """P2-2 & P2-3：迟到生图版本已落后时标失败且不写孤儿资产；同字节英文截图在落盘前即拒绝对磁盘零污染。"""
    holder: dict[str, Any] = {}
    client, app = _make_client(tmp_path, ai_client=FakeTextClient(lambda _c: holder["prep"]))
    md = (
        "# 并发与落盘守卫 · Concurrency and Disk Guard\n\n"
        "先查 `MSH-9` 超时是否达到 0.50 ms，超过阈值则触发重试队列。\n\n"
        "First check whether `MSH-9` latency reaches 0.50 ms; if exceeded, trigger the retry queue.\n\n"
        "![配置图 // Config UI](cfg.png)\n"
    )
    art = client.post("/api/articles", json={"text": md, "sourceType": "md"}).json()
    pid = next(n["attrs"]["pairId"] for n in art["document"]["content"] if n.get("type") == "bilingualPair")
    grp = client.post(
        f"/api/articles/{art['id']}/groups",
        json={"revision": art["revision"], "pairIds": [pid], "cardType": "info", "note": ""},
    ).json()
    art, cid = grp["article"], grp["cardIds"][0]

    # P2-3：上传中文原图后，记录磁盘文件集合；同字节上传到两个英文接口均 422 且不增加任何磁盘文件
    orig_id = next(n["attrs"]["id"] for n in art["document"]["content"] if n.get("type") == "originalImage")
    zh_bytes = _make_png((111, 22, 33))
    art = client.post(
        f"/api/articles/{art['id']}/original-images/{orig_id}/upload",
        data={"revision": str(art["revision"]), "imageLanguage": "zh"},
        files={"file": ("cfg-zh.png", zh_bytes, "image/png")},
    ).json()["article"]
    art_dir = app.state.settings.assets_dir / art["id"]
    files_before_dup = sorted(p.name for p in art_dir.iterdir())

    r_dup1 = client.post(
        f"/api/articles/{art['id']}/original-image/en-resolution",
        data={"revision": str(art["revision"]), "nodeId": orig_id, "enPolicy": "en_screenshot"},
        files={"file": ("dup1.png", zh_bytes, "image/png")},
    )
    assert r_dup1.status_code == 422
    assert r_dup1.json()["detail"]["code"] == "DUPLICATE_SOURCE_IMAGE_BYTES"
    assert sorted(p.name for p in art_dir.iterdir()) == files_before_dup

    r_dup2 = client.post(
        f"/api/articles/{art['id']}/original-images/{orig_id}/upload",
        data={"revision": str(art["revision"]), "imageLanguage": "en"},
        files={"file": ("dup2.png", zh_bytes, "image/png")},
    )
    assert r_dup2.status_code == 422
    assert r_dup2.json()["detail"]["code"] == "DUPLICATE_SOURCE_IMAGE_BYTES"
    assert sorted(p.name for p in art_dir.iterdir()) == files_before_dup

    # P2-2：准备分区提示词 -> 启动 zh 生图任务（拦截异步执行）-> 在执行前将 shared_plan_version 升至 2 -> 执行 _run_generation
    holder["prep"] = _valid_prepare_response(pair_id=pid)
    prep = client.post(
        f"/api/articles/{art['id']}/prepare-split-prompts",
        json={"revision": art["revision"], "cardIds": [cid]},
    ).json()
    art = client.patch(
        f"/api/articles/{art['id']}",
        json={"revision": prep["revision"], "readingLayout": "zh_then_en"},
    ).json()

    class StubImgClient:
        is_image_configured = True

        class _Cfg:
            image_model = "stub-img"

        image_config = _Cfg()

        def generate_image(self, *, prompt: str, reference_images: Any, size: str) -> dict[str, Any]:
            # 模拟生图外部网络调用期间，用户编辑提示词导致该变体 plan_version 升级（任务仍处于 running，尚未提交结果）
            client.patch(
                f"/api/cards/{cid}",
                json={"revision": art["revision"], "imageLanguage": "zh", "prompt": "画幅 2:3 竖版\n修改后的中文提示词\n文案=[\"已变更\"]"},
            )
            return {"image_bytes": _make_png((55, 155, 255)), "model": "stub-img", "size": size, "revised_prompt": ""}

    runner = app.state.image_gen_runner
    runner._custom_client_factory = lambda: StubImgClient()
    queued_gids: list[str] = []
    runner._executor.submit = lambda fn, gid: queued_gids.append(gid)  # type: ignore[method-assign]

    b = client.post(
        f"/api/articles/{art['id']}/batch-generate-images",
        json={"revision": art["revision"], "operationId": "op_stale_gen_001", "imageLanguage": "zh", "cardIds": [cid]},
    )
    assert b.status_code == 202
    gen_id = queued_gids[0]
    files_before_late = sorted(p.name for p in art_dir.iterdir())

    # 迟到结果返回：必须标为 failed (STALE_GENERATION_VERSION)，且不写入任何孤儿资产或文件
    runner._run_generation(gen_id)
    gen_state = client.get(f"/api/image-generations/{gen_id}").json()
    assert gen_state["status"] == "failed"
    assert gen_state["errorCode"] == "STALE_GENERATION_VERSION"
    assert gen_state["assetId"] is None
    assert sorted(p.name for p in art_dir.iterdir()) == files_before_late


def test_split_update_card_ratio_shared_propagation_and_bilingual_stale_blocking(tmp_path: Path) -> None:
    """终验收口：zh_then_en 下改共享字段（含 ratio）同步更新 cards.ratio、shared_plan_version +1、
    双侧变体失效、同步将已采用 bilingual 图置 stale（保留 asset/prompt），切回 paired 时 Preflight 阻断。"""
    holder: dict[str, Any] = {}
    fake_ai = FakeTextClient(lambda _c: holder["prep"])
    client, _app = _make_client(tmp_path, ai_client=fake_ai)
    art, cid, pid = _create_article_with_body_card(client, reading_layout="paired")

    # 1. 先在 paired 模式下准备封面 + 采用一张 bilingual 正文图，确认 paired Preflight 通过
    cov = client.post(
        f"/api/cards/{art['coverCardId']}/assets",
        files={"file": ("cov.png", _make_png((20, 30, 40), (300, 150)), "image/png")},
    ).json()
    art = client.patch(
        f"/api/cards/{art['coverCardId']}",
        json={"revision": art["revision"], "adoptAssetId": cov["id"]},
    ).json()
    bi_asset = client.post(
        f"/api/cards/{cid}/assets",
        files={"file": ("bi.png", _make_png((10, 90, 170)), "image/png")},
    ).json()
    art = client.patch(
        f"/api/cards/{cid}",
        json={"revision": art["revision"], "prompt": "KEEP_BILINGUAL_PROMPT", "adoptAssetId": bi_asset["id"]},
    ).json()
    art = client.patch(
        f"/api/articles/{art['id']}",
        json={"revision": art["revision"], "author": "瑞见 HIT", "digest": "画幅共享传播测试"},
    ).json()
    assert client.post(f"/api/articles/{art['id']}/preflight").json()["ready"] is True

    # 2. 准备中英分区提示词（默认 ratio=2:3），切至 zh_then_en 并采用 zh/en 图
    holder["prep"] = _valid_prepare_response(pair_id=pid, ratio="2:3")
    prep1 = client.post(
        f"/api/articles/{art['id']}/prepare-split-prompts",
        json={"revision": art["revision"], "cardIds": [cid]},
    )
    assert prep1.status_code == 200
    art = client.patch(
        f"/api/articles/{art['id']}",
        json={"revision": prep1.json()["revision"], "readingLayout": "zh_then_en"},
    ).json()

    zh_a = client.post(
        f"/api/cards/{cid}/assets",
        data={"imageLanguage": "zh"},
        files={"file": ("zh.png", _make_png((20, 140, 80)), "image/png")},
    ).json()
    art = client.patch(
        f"/api/cards/{cid}",
        json={"revision": art["revision"], "imageLanguage": "zh", "adoptAssetId": zh_a["id"]},
    ).json()
    en_a = client.post(
        f"/api/cards/{cid}/assets",
        data={"imageLanguage": "en"},
        files={"file": ("en.png", _make_png((60, 100, 200)), "image/png")},
    ).json()
    art = client.patch(
        f"/api/cards/{cid}",
        json={"revision": art["revision"], "imageLanguage": "en", "adoptAssetId": en_a["id"]},
    ).json()
    assert client.post(f"/api/articles/{art['id']}/preflight").json()["ready"] is True

    # 3. 在 zh_then_en 下仅通过 imageLanguage="zh" 修改共享字段 ratio="3:2"
    art = client.patch(
        f"/api/cards/{cid}",
        json={"revision": art["revision"], "imageLanguage": "zh", "ratio": "3:2"},
    ).json()
    card_now = next(c for c in art["cards"] if c["id"] == cid)
    assert card_now["ratio"] == "3:2"
    assert card_now["sharedPlanVersion"] == 2  # 仅递增一次
    # 两侧变体画幅同步且均置 stale（旧资产保留供核对）
    assert card_now["variants"]["zh"]["ratio"] == "3:2"
    assert card_now["variants"]["en"]["ratio"] == "3:2"
    assert card_now["variants"]["zh"]["state"] == "stale"
    assert card_now["variants"]["en"]["state"] == "stale"
    assert card_now["variants"]["zh"]["assetId"] == zh_a["id"]
    assert card_now["variants"]["en"]["assetId"] == en_a["id"]
    # bilingual 主卡同步置 stale，同时保留原双语 assetId 与 prompt 不清空
    assert card_now["state"] == "stale"
    assert card_now["assetId"] == bi_asset["id"]
    assert card_now["prompt"] == "KEEP_BILINGUAL_PROMPT"

    # 4. 后续 prepare-split-prompts 读取最新共享 cards.ratio="3:2" 且不二次递增 sharedPlanVersion
    holder["prep"] = _valid_prepare_response(pair_id=pid, ratio="3:2")
    prep2 = client.post(
        f"/api/articles/{art['id']}/prepare-split-prompts",
        json={"revision": art["revision"], "cardIds": [cid]},
    )
    assert prep2.status_code == 200, prep2.json()
    assert prep2.json()["items"][0]["sharedPlanVersion"] == 2
    assert fake_ai.calls[-1]["payload"]["locks"]["ratio"] == "3:2"

    # 5. 切回 paired 模式：因 bilingual 图已同步置 stale，Preflight 必须阻断旧双语图
    art = client.patch(
        f"/api/articles/{art['id']}",
        json={"revision": prep2.json()["revision"], "readingLayout": "paired"},
    ).json()
    pf_paired = client.post(f"/api/articles/{art['id']}/preflight").json()
    assert pf_paired["ready"] is False
    assert any(i.get("cardId") == cid and i.get("kind") == "card" and i.get("state") == "stale" for i in pf_paired["issues"])


