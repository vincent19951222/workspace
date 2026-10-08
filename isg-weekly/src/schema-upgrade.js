'use strict';
/*
 * 一期结构升级（幂等，可重复执行）：
 * 1. entries.updated_at / items.updated_at 补列（ISO 8601，旧行为 NULL，不伪造）
 * 2. items.progress 改为可空（去掉 NOT NULL DEFAULT 0，需重建表）
 * 3. meta 表（迁移版本记录）
 * 周标签补年份、历史 progress 0→NULL 等数据修订在 scripts/migrate-phase1.mjs。
 */

const NEED_INDEXES = [
  'CREATE INDEX IF NOT EXISTS idx_items_week_user ON items(week_id, user_id)',
  'CREATE INDEX IF NOT EXISTS idx_items_cat ON items(cat_id)',
  'CREATE UNIQUE INDEX IF NOT EXISTS idx_weeks_anchor ON weeks(date_anchor)'
];

function columnMap(db, table) {
  const cols = {};
  for (const c of db.prepare(`PRAGMA table_info(${table})`).all()) cols[c.name] = c;
  return cols;
}

function hasNotNullProgress(db) {
  const c = columnMap(db, 'items').progress;
  return !!(c && (c.notnull === 1 || c.dflt_value !== null));
}

/* 重建 items 表：仅当 progress 仍带 NOT NULL / DEFAULT 0 时执行（SQLite 官方 12 步流程的简化版） */
function rebuildItemsForNullableProgress(db) {
  db.exec('PRAGMA foreign_keys=OFF');
  db.exec('BEGIN IMMEDIATE');
  try {
    db.exec(`
      CREATE TABLE items_new(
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
      INSERT INTO items_new(id, week_id, user_id, cat_id, seq, title, status, progress,
                            done, block, next, owner, updated, note, is_ai, wide, sort_order, created_at, updated_at)
        SELECT id, week_id, user_id, cat_id, seq, title, status, progress,
               done, block, next, owner, updated, note, is_ai, wide, sort_order, created_at, updated_at FROM items;
      DROP TABLE items;
      ALTER TABLE items_new RENAME TO items;
    `);
    db.exec('COMMIT');
  } catch (e) {
    try { db.exec('ROLLBACK'); } catch { /* 忽略 */ }
    throw e;
  } finally {
    db.exec('PRAGMA foreign_keys=ON');
  }
}

/*
 * 升级结构，返回本次实际执行的步骤名数组（供迁移脚本/日志展示）。
 * 注意：unique index 若因历史重复 date_anchor 建不起来会抛错，由调用方处理。
 */
function ensureSchema(db) {
  const applied = [];
  db.exec(`CREATE TABLE IF NOT EXISTS meta(key TEXT PRIMARY KEY, value TEXT NOT NULL)`);

  const entriesCols = columnMap(db, 'entries');
  if (!entriesCols.updated_at) {
    db.exec('ALTER TABLE entries ADD COLUMN updated_at TEXT');
    applied.push('entries.updated_at');
  }
  const itemsCols = columnMap(db, 'items');
  if (!itemsCols.updated_at) {
    db.exec('ALTER TABLE items ADD COLUMN updated_at TEXT');
    applied.push('items.updated_at');
  }
  if (hasNotNullProgress(db)) {
    rebuildItemsForNullableProgress(db);
    applied.push('items.progress 可空（重建表）');
  }
  for (const sql of NEED_INDEXES) db.exec(sql);
  return applied;
}

/* 0.1.0：旧记录逐条建立身份，不按同名合并；整个迁移原子执行。 */
function ensureTaskSchema(db) {
  if (db.prepare("SELECT 1 FROM meta WHERE key='tasks_v010'").get()) return;
  db.exec('BEGIN IMMEDIATE');
  try {
    db.exec(`CREATE TABLE IF NOT EXISTS tasks(
      id INTEGER PRIMARY KEY AUTOINCREMENT,
      user_id INTEGER NOT NULL REFERENCES users(id),
      created_at TEXT NOT NULL DEFAULT (datetime('now','localtime'))
    )`);
    if (!columnMap(db, 'items').task_id) {
      db.exec('ALTER TABLE items ADD COLUMN task_id INTEGER REFERENCES tasks(id)');
    }
    const create = db.prepare('INSERT INTO tasks(user_id, created_at) VALUES(?,?)');
    const link = db.prepare('UPDATE items SET task_id=? WHERE id=?');
    for (const item of db.prepare('SELECT id,user_id,created_at FROM items WHERE task_id IS NULL ORDER BY id').all()) {
      link.run(create.run(item.user_id, item.created_at).lastInsertRowid, item.id);
    }
    db.exec('CREATE UNIQUE INDEX IF NOT EXISTS idx_items_task_week ON items(user_id, week_id, task_id)');
    db.prepare("INSERT INTO meta(key,value) VALUES('tasks_v010',?)").run(new Date().toISOString());
    db.exec('COMMIT');
  } catch (e) {
    db.exec('ROLLBACK');
    throw e;
  }
}

module.exports = { ensureSchema, ensureTaskSchema };
