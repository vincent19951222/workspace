'use strict';
/* SQLite（node:sqlite 内置）连接、建表与已迁移库的结构检查 */

const fs = require('node:fs');
const path = require('node:path');
const { DatabaseSync } = require('node:sqlite');
const { ensureSchema, ensureTaskSchema } = require('./schema-upgrade');

/*
 * 一期后的表结构。旧库须先经 migrate-phase1.mjs 备份并迁移；
 * 正常启动仅对全新库或已迁移库执行 ensureSchema：
 * - items.progress 允许为 NULL（未使用百分比），去掉 NOT NULL DEFAULT 0
 * - items.updated_at / entries.updated_at：ISO 8601 时间戳（新写入使用）
 * - weeks.date_anchor 唯一
 * - meta：键值表，记录迁移版本
 */
const SCHEMA = `
CREATE TABLE IF NOT EXISTS users(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  name TEXT NOT NULL UNIQUE,
  password_hash TEXT NOT NULL,
  salt TEXT NOT NULL,
  must_change INTEGER NOT NULL DEFAULT 1,
  focus TEXT NOT NULL DEFAULT '',
  sort_order INTEGER NOT NULL DEFAULT 0,
  created_at TEXT NOT NULL DEFAULT (datetime('now','localtime'))
);
CREATE TABLE IF NOT EXISTS sessions(
  token TEXT PRIMARY KEY,
  user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  created_at TEXT NOT NULL DEFAULT (datetime('now','localtime')),
  expires_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS categories(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  name TEXT NOT NULL UNIQUE,
  color TEXT NOT NULL,
  sort_order INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS weeks(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  label TEXT NOT NULL UNIQUE,
  date_anchor TEXT NOT NULL,
  created_at TEXT NOT NULL DEFAULT (datetime('now','localtime'))
);
CREATE TABLE IF NOT EXISTS entries(
  week_id INTEGER NOT NULL REFERENCES weeks(id),
  user_id INTEGER NOT NULL REFERENCES users(id),
  summary TEXT NOT NULL DEFAULT '',
  ai_agent TEXT NOT NULL DEFAULT '',
  ai_tool TEXT NOT NULL DEFAULT '',
  ai_result TEXT NOT NULL DEFAULT '',
  ai_next TEXT NOT NULL DEFAULT '',
  updated_at TEXT,
  PRIMARY KEY(week_id, user_id)
);
CREATE TABLE IF NOT EXISTS items(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  week_id INTEGER NOT NULL REFERENCES weeks(id),
  user_id INTEGER NOT NULL REFERENCES users(id),
  cat_id INTEGER NOT NULL REFERENCES categories(id),
  seq TEXT NOT NULL DEFAULT '',
  title TEXT NOT NULL DEFAULT '',
  status TEXT NOT NULL DEFAULT '进行中',
  progress INTEGER,
  done TEXT NOT NULL DEFAULT '',
  block TEXT NOT NULL DEFAULT '',
  next TEXT NOT NULL DEFAULT '',
  owner TEXT NOT NULL DEFAULT '',
  updated TEXT NOT NULL DEFAULT '',
  note TEXT NOT NULL DEFAULT '',
  is_ai INTEGER NOT NULL DEFAULT 0,
  wide INTEGER NOT NULL DEFAULT 0,
  sort_order INTEGER NOT NULL DEFAULT 0,
  created_at TEXT NOT NULL DEFAULT (datetime('now','localtime')),
  updated_at TEXT
);
CREATE TABLE IF NOT EXISTS meta(
  key TEXT PRIMARY KEY,
  value TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_items_week_user ON items(week_id, user_id);
CREATE INDEX IF NOT EXISTS idx_items_cat ON items(cat_id);
CREATE UNIQUE INDEX IF NOT EXISTS idx_weeks_anchor ON weeks(date_anchor);
`;

function openDb(dataDir) {
  fs.mkdirSync(dataDir, { recursive: true });
  const db = new DatabaseSync(path.join(dataDir, 'isg.db'));
  try {
    // 先只读元数据；不能让服务启动绕过迁移脚本的迁移前快照。
    const hasSchema = db.prepare("SELECT COUNT(*) AS n FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'").get().n > 0;
    const hasMeta = db.prepare("SELECT 1 FROM sqlite_master WHERE type='table' AND name='meta'").get();
    const migrated = hasMeta && db.prepare("SELECT 1 FROM meta WHERE key='phase1_migration_v1'").get();
    if (hasSchema && !migrated) {
      throw new Error('检测到尚未完成一期迁移的数据库；请先备份，并运行 scripts/migrate-phase1.mjs --db <数据库路径> --apply，再启动服务');
    }

    fs.mkdirSync(path.join(dataDir, 'backups'), { recursive: true });
    db.exec('PRAGMA journal_mode=WAL;');
    db.exec('PRAGMA foreign_keys=ON;');
    db.exec(SCHEMA);
    ensureSchema(db);
    ensureTaskSchema(db);
    if (!hasSchema) {
      db.prepare("INSERT INTO meta(key, value) VALUES('phase1_migration_v1', ?)").run(new Date().toISOString());
    }
    return db;
  } catch (e) {
    db.close();
    throw e;
  }
}

/* 事务包装：handler 抛错自动回滚 */
function withTransaction(db, handler) {
  db.exec('BEGIN IMMEDIATE');
  try {
    const result = handler();
    db.exec('COMMIT');
    return result;
  } catch (e) {
    try { db.exec('ROLLBACK'); } catch { /* 忽略 */ }
    throw e;
  }
}

module.exports = { openDb, withTransaction };
