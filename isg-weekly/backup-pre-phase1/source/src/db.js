'use strict';
/* SQLite（node:sqlite 内置）连接与建表 */

const fs = require('node:fs');
const path = require('node:path');
const { DatabaseSync } = require('node:sqlite');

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
  progress INTEGER NOT NULL DEFAULT 0,
  done TEXT NOT NULL DEFAULT '',
  block TEXT NOT NULL DEFAULT '',
  next TEXT NOT NULL DEFAULT '',
  owner TEXT NOT NULL DEFAULT '',
  updated TEXT NOT NULL DEFAULT '',
  note TEXT NOT NULL DEFAULT '',
  is_ai INTEGER NOT NULL DEFAULT 0,
  wide INTEGER NOT NULL DEFAULT 0,
  sort_order INTEGER NOT NULL DEFAULT 0,
  created_at TEXT NOT NULL DEFAULT (datetime('now','localtime'))
);
CREATE INDEX IF NOT EXISTS idx_items_week_user ON items(week_id, user_id);
CREATE INDEX IF NOT EXISTS idx_items_cat ON items(cat_id);
`;

function openDb(dataDir) {
  fs.mkdirSync(dataDir, { recursive: true });
  fs.mkdirSync(path.join(dataDir, 'backups'), { recursive: true });
  const db = new DatabaseSync(path.join(dataDir, 'isg.db'));
  db.exec('PRAGMA journal_mode=WAL;');
  db.exec('PRAGMA foreign_keys=ON;');
  db.exec(SCHEMA);
  return db;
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
