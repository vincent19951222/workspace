"""查看首次粘贴/导入原文接口（GET /api/articles/{id}/raw-input）测试。"""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path

from fastapi.testclient import TestClient

from app.config import load_settings
from app.main import create_app


def _make_client(tmp_path: Path) -> TestClient:
    base = load_settings(data_dir_override=tmp_path)
    settings = replace(
        base,
        team_passcode="",
        require_team_auth=False,
        admin_passcode="admin-test",
    )
    return TestClient(create_app(settings))


def test_raw_input_preserves_exact_pasted_text_even_after_normalization_and_edits(tmp_path: Path) -> None:
    client = _make_client(tmp_path)

    # 包含粘连编号章节、TSV 表格与原始 HTML 标签的输入
    raw_paste = (
        "<!-- comment -->\n"
        "<section style=\"color:#222;\">\n"
        "第一期｜数据库原理\n\n"
        "先看场景。01｜为什么需要数据库？想象一下。\n\n"
        "列A\t列B\n"
        "值1\t值2\n"
        "</section>"
    )

    created = client.post(
        "/api/articles",
        json={"text": raw_paste, "filename": "colleague.md", "sourceType": "md"},
    )
    assert created.status_code == 201
    art = created.json()
    aid = art["id"]

    # 后续修改标题与正文，不影响只读原文留底
    patched = client.patch(
        f"/api/articles/{aid}",
        json={"revision": art["revision"], "title": "修改后的新标题"},
    )
    assert patched.status_code == 200

    res = client.get(f"/api/articles/{aid}/raw-input")
    assert res.status_code == 200
    body = res.json()
    assert body["articleId"] == aid
    assert body["title"] == "修改后的新标题"
    assert body["sourceType"] == "md"
    assert body["filename"] == "colleague.md"
    assert body["rawText"] == raw_paste
    assert body["charCount"] == len(raw_paste)
    assert body["lineCount"] == len(raw_paste.splitlines())
    assert isinstance(body["warnings"], list)
    assert body["createdAt"]


def test_raw_input_returns_404_for_missing_article(tmp_path: Path) -> None:
    client = _make_client(tmp_path)
    res = client.get("/api/articles/non-existent-id/raw-input")
    assert res.status_code == 404
    assert res.json()["detail"]["code"] == "ARTICLE_NOT_FOUND"
