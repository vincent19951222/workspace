/* 在 SQLite 一致性副本上演练 0.1.0 升级，源库只读；不启动播种或调度器。 */
import assert from 'node:assert/strict';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { createHash } from 'node:crypto';
import { DatabaseSync } from 'node:sqlite';
import { openDb } from '../src/db.js';

if (!process.argv[2]) throw new Error('用法：node test/migration-copy-v010.mjs <源数据库路径>');
const sourcePath = path.resolve(process.argv[2]);
const temporary = fs.mkdtempSync(path.join(os.tmpdir(), 'isg-migration-v010-'));
const source = new DatabaseSync(sourcePath, { readOnly: true });
try { source.prepare('VACUUM INTO ?').run(path.join(temporary, 'isg.db')); }
finally { source.close(); }
const tables = ['users', 'categories', 'weeks', 'entries', 'items', 'sessions'];
let db = new DatabaseSync(path.join(temporary, 'isg.db'), { readOnly: true });
const columns = Object.fromEntries(tables.map(table => [table, db.prepare(`PRAGMA table_info(${table})`).all().map(col => col.name)]));
function contents(connection) {
  return Object.fromEntries(tables.map(table => [table, connection.prepare(`SELECT ${columns[table].join(',')} FROM ${table} ORDER BY rowid`).all()]));
}
const before = contents(db);
db.close();
db = openDb(temporary);
try {
  assert.deepEqual(contents(db), before, '迁移改变了原有内容');
  assert.deepEqual(db.prepare('PRAGMA foreign_key_check').all(), []);
  assert.equal(db.prepare('SELECT COUNT(*) n FROM items WHERE task_id IS NULL').get().n, 0);
  assert.equal(db.prepare('SELECT COUNT(*) n FROM items i JOIN tasks t ON i.task_id=t.id WHERE i.user_id<>t.user_id').get().n, 0);
  const tasks = db.prepare('SELECT * FROM tasks ORDER BY id').all();
  db.close(); db = openDb(temporary);
  assert.deepEqual(contents(db), before, '重复迁移改变了原有内容');
  assert.deepEqual(db.prepare('SELECT * FROM tasks ORDER BY id').all(), tasks, '重复迁移改变了身份');
  const report = { passed: true, source: sourcePath, temporary,
    counts: Object.fromEntries(tables.map(table => [table, before[table].length])), tasks: tasks.length,
    originalContentSHA256: createHash('sha256').update(JSON.stringify(before)).digest('hex') };
  fs.writeFileSync(path.join(temporary, 'verification.json'), JSON.stringify(report, null, 2));
  console.log(JSON.stringify(report, null, 2));
} finally { db.close(); }
