"""SQLite WAL 持久层与数据表初始化。"""

from __future__ import annotations

import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterator

SCHEMA_SQL = """
PRAGMA journal_mode = WAL;
PRAGMA foreign_keys = ON;
PRAGMA busy_timeout = 5000;

CREATE TABLE IF NOT EXISTS articles (
    id TEXT PRIMARY KEY,
    slug TEXT NOT NULL,
    revision INTEGER NOT NULL DEFAULT 1,
    title TEXT NOT NULL,
    title_en TEXT NOT NULL DEFAULT '',
    author TEXT NOT NULL DEFAULT 'HIT 扫地僧',
    digest TEXT NOT NULL DEFAULT '',
    document_json TEXT NOT NULL,
    cover_card_id TEXT,
    status TEXT NOT NULL DEFAULT 'editing',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS raw_inputs (
    article_id TEXT PRIMARY KEY REFERENCES articles(id) ON DELETE CASCADE,
    source_type TEXT NOT NULL,
    filename TEXT NOT NULL DEFAULT '',
    raw_text TEXT NOT NULL,
    warnings_json TEXT NOT NULL DEFAULT '[]',
    missing_images_json TEXT NOT NULL DEFAULT '[]',
    document_json TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS recovery_snapshots (
    id TEXT PRIMARY KEY,
    article_id TEXT NOT NULL REFERENCES articles(id) ON DELETE CASCADE,
    revision INTEGER NOT NULL,
    reason TEXT NOT NULL,
    trigger_kind TEXT NOT NULL DEFAULT 'auto',
    title TEXT NOT NULL,
    title_en TEXT NOT NULL DEFAULT '',
    author TEXT NOT NULL DEFAULT 'HIT 扫地僧',
    digest TEXT NOT NULL DEFAULT '',
    document_json TEXT NOT NULL,
    groups_json TEXT NOT NULL,
    cards_json TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_snapshots_article_created
    ON recovery_snapshots(article_id, created_at DESC);

CREATE TABLE IF NOT EXISTS figure_groups (
    id TEXT PRIMARY KEY,
    article_id TEXT NOT NULL REFERENCES articles(id) ON DELETE CASCADE,
    source_pair_ids_json TEXT NOT NULL,
    source_nodes_json TEXT NOT NULL,
    after_zh TEXT NOT NULL DEFAULT '',
    after_en TEXT NOT NULL DEFAULT '',
    card_ids_json TEXT NOT NULL DEFAULT '[]',
    restored INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_groups_article ON figure_groups(article_id);

CREATE TABLE IF NOT EXISTS cards (
    id TEXT PRIMARY KEY,
    article_id TEXT NOT NULL REFERENCES articles(id) ON DELETE CASCADE,
    group_id TEXT REFERENCES figure_groups(id) ON DELETE SET NULL,
    is_cover INTEGER NOT NULL DEFAULT 0,
    card_number INTEGER NOT NULL DEFAULT 0,
    card_type TEXT NOT NULL DEFAULT 'info',
    visual_mode TEXT,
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
);

CREATE INDEX IF NOT EXISTS idx_cards_article ON cards(article_id, card_number);

CREATE TABLE IF NOT EXISTS assets (
    id TEXT PRIMARY KEY,
    article_id TEXT NOT NULL REFERENCES articles(id) ON DELETE CASCADE,
    card_id TEXT,
    plan_version INTEGER NOT NULL DEFAULT 1,
    kind TEXT NOT NULL DEFAULT 'card_image',
    mime_type TEXT NOT NULL,
    width INTEGER NOT NULL,
    height INTEGER NOT NULL,
    orig_size INTEGER NOT NULL,
    compressed_size INTEGER NOT NULL,
    sha256 TEXT NOT NULL,
    orig_rel_path TEXT NOT NULL,
    compressed_rel_path TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_assets_article ON assets(article_id);

CREATE TABLE IF NOT EXISTS jobs (
    id TEXT PRIMARY KEY,
    article_id TEXT NOT NULL REFERENCES articles(id) ON DELETE CASCADE,
    base_revision INTEGER NOT NULL DEFAULT 1,
    job_type TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'queued',
    progress_json TEXT NOT NULL DEFAULT '{}',
    error_code TEXT NOT NULL DEFAULT '',
    error_message TEXT NOT NULL DEFAULT '',
    invalidated INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_jobs_article ON jobs(article_id, created_at DESC);

CREATE TABLE IF NOT EXISTS pushes (
    id TEXT PRIMARY KEY,
    operation_id TEXT NOT NULL UNIQUE,
    article_id TEXT NOT NULL REFERENCES articles(id) ON DELETE CASCADE,
    article_revision INTEGER NOT NULL,
    stage TEXT NOT NULL DEFAULT 'preflight',
    status TEXT NOT NULL DEFAULT 'pending',
    wechat_media_id TEXT NOT NULL DEFAULT '',
    readback_status TEXT NOT NULL DEFAULT '',
    error_message TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_pushes_article ON pushes(article_id, created_at DESC);

CREATE TABLE IF NOT EXISTS prompt_overrides (
    prompt_key TEXT PRIMARY KEY,
    content TEXT NOT NULL,
    note TEXT NOT NULL DEFAULT '',
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS prompt_history (
    id TEXT PRIMARY KEY,
    prompt_key TEXT NOT NULL,
    action TEXT NOT NULL,
    content TEXT NOT NULL,
    note TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_prompt_history_key_created
    ON prompt_history(prompt_key, created_at DESC);

CREATE TABLE IF NOT EXISTS image_generations (
    id TEXT PRIMARY KEY,
    article_id TEXT NOT NULL REFERENCES articles(id) ON DELETE CASCADE,
    card_id TEXT NOT NULL REFERENCES cards(id) ON DELETE CASCADE,
    plan_version INTEGER NOT NULL DEFAULT 1,
    status TEXT NOT NULL DEFAULT 'queued',
    model TEXT NOT NULL DEFAULT '',
    size TEXT NOT NULL DEFAULT '',
    prompt TEXT NOT NULL DEFAULT '',
    ref_ids_json TEXT NOT NULL DEFAULT '[]',
    asset_id TEXT,
    revised_prompt TEXT NOT NULL DEFAULT '',
    error_code TEXT NOT NULL DEFAULT '',
    error_message TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_image_gen_card_created
    ON image_generations(card_id, created_at DESC);

CREATE INDEX IF NOT EXISTS idx_image_gen_article_created
    ON image_generations(article_id, created_at DESC);

CREATE TABLE IF NOT EXISTS app_settings (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
"""


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


class Database:
    def __init__(self, db_path: Path) -> None:
        self.db_path = db_path
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.init_schema()

    def connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path), timeout=10.0, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        conn.execute("PRAGMA busy_timeout = 5000")
        return conn

    def init_schema(self) -> None:
        conn = self.connect()
        try:
            conn.executescript(SCHEMA_SQL)
            card_cols = {str(r["name"]) for r in conn.execute("PRAGMA table_info(cards)").fetchall()}
            if "visual_mode" not in card_cols:
                conn.execute("ALTER TABLE cards ADD COLUMN visual_mode TEXT")
            conn.commit()
        finally:
            conn.close()

    @contextmanager
    def transaction(self) -> Iterator[sqlite3.Connection]:
        conn = self.connect()
        try:
            conn.execute("BEGIN IMMEDIATE")
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()
