"""稿件删除（级联清理、磁盘资产清理、运行中任务保护）测试。"""

from __future__ import annotations

import io
from dataclasses import replace
from pathlib import Path

from fastapi.testclient import TestClient
from PIL import Image

from app.config import load_settings
from app.db import Database, utc_now
from app.main import create_app


def _make_png() -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (64, 64), (15, 110, 94)).save(buf, format="PNG")
    return buf.getvalue()


def _make_client(tmp_path: Path):
    base = load_settings(data_dir_override=tmp_path)
    settings = replace(
        base,
        team_passcode="",
        require_team_auth=False,
        admin_passcode="admin-test",
    )
    app = create_app(settings)
    return TestClient(app), settings


def test_delete_article_cascades_db_and_removes_assets_dir(tmp_path: Path):
    client, settings = _make_client(tmp_path)

    # 创建稿件并上传封面图，确认磁盘目录存在
    created = client.post("/api/articles", json={"text": "# 测试待删除废稿\n\n随便写一段测试正文。\n"})
    assert created.status_code == 201
    art = created.json()
    aid = art["id"]
    cover_card_id = art["coverCardId"]

    up = client.post(
        f"/api/cards/{cover_card_id}/assets",
        files={"file": ("cover.png", _make_png(), "image/png")},
    )
    assert up.status_code == 201
    article_assets_dir = settings.assets_dir / aid
    assert article_assets_dir.is_dir() and any(article_assets_dir.iterdir())

    # 删除稿件
    deleted = client.delete(f"/api/articles/{aid}")
    assert deleted.status_code == 200
    assert deleted.json()["ok"] is True
    assert deleted.json()["deletedId"] == aid

    # 列表和详情均不可再查到，磁盘资产目录已清理
    assert client.get(f"/api/articles/{aid}").status_code == 404
    assert all(it["id"] != aid for it in client.get("/api/articles").json()["items"])
    assert not article_assets_dir.exists()

    # 重复删除返回 404
    assert client.delete(f"/api/articles/{aid}").status_code == 404


def test_delete_article_blocks_while_job_running(tmp_path: Path):
    client, settings = _make_client(tmp_path)
    created = client.post("/api/articles", json={"text": "# 排版进行中稿件\n\n一段正文。\n"})
    assert created.status_code == 201
    aid = created.json()["id"]

    # 插入一条运行中的后台任务记录
    db = Database(settings.db_path)
    now = utc_now()
    with db.transaction() as conn:
        conn.execute(
            """
            INSERT INTO jobs (id, article_id, base_revision, job_type, status, progress_json, created_at, updated_at)
            VALUES ('job_busy_1', ?, 1, 'auto_layout', 'running', '{}', ?, ?)
            """,
            (aid, now, now),
        )

    blocked = client.delete(f"/api/articles/{aid}")
    assert blocked.status_code == 409
    assert blocked.json()["detail"]["code"] == "ARTICLE_BUSY"

    # 任务结束后可正常删除
    with db.transaction() as conn:
        conn.execute("UPDATE jobs SET status = 'completed' WHERE id = 'job_busy_1'")

    ok = client.delete(f"/api/articles/{aid}")
    assert ok.status_code == 200
