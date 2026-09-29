'use strict';
/* 一期改造前备份：在线快照 + 原始 JSON 导出 + 迁移前清单 + 旧版源码副本 */
const { DatabaseSync } = require('node:sqlite');
const fs = require('node:fs');
const path = require('node:path');

const ROOT = path.join(__dirname, '..');
const p = n => String(n).padStart(2, '0');
const now = new Date();
const ts = `${now.getFullYear()}${p(now.getMonth() + 1)}${p(now.getDate())}-${p(now.getHours())}${p(now.getMinutes())}${p(now.getSeconds())}`;
const dir = path.join(ROOT, 'backup-pre-phase1');
fs.mkdirSync(dir, { recursive: true });
fs.mkdirSync(path.join(dir, 'source'), { recursive: true });

const live = new DatabaseSync(path.join(ROOT, 'data', 'isg.db'), { readOnly: true });
const snapName = `isg-pre-phase1-${ts}.db`;
live.prepare('VACUUM INTO ?').run(path.join(dir, snapName));
live.close();

const snap = new DatabaseSync(path.join(dir, snapName), { readOnly: true });
const dump = {
  exported_at: new Date().toISOString(),
  note: '一期改造前全量导出（原始字段完整保留）',
  users: snap.prepare('SELECT * FROM users ORDER BY id').all(),
  categories: snap.prepare('SELECT * FROM categories ORDER BY id').all(),
  weeks: snap.prepare('SELECT * FROM weeks ORDER BY id').all(),
  entries: snap.prepare('SELECT * FROM entries').all(),
  items: snap.prepare('SELECT * FROM items ORDER BY id').all(),
  session_count: snap.prepare('SELECT COUNT(*) c FROM sessions').get().c
};
const jsonName = `export-pre-phase1-${ts}.json`;
fs.writeFileSync(path.join(dir, jsonName), JSON.stringify(dump, null, 2));

const validExpr = "TRIM(COALESCE(title,''))<>'' AND TRIM(COALESCE(done,''))<>''";
const hasItem = 'i.id IS NOT NULL';
const list = snap.prepare(`
  SELECT w.label, w.date_anchor, u.name,
    COUNT(i.id) AS total,
    SUM(CASE WHEN ${hasItem} AND ${validExpr} THEN 1 ELSE 0 END) AS valid,
    SUM(CASE WHEN ${hasItem} AND NOT(${validExpr}) THEN 1 ELSE 0 END) AS invalid,
    SUM(CASE WHEN ${hasItem} AND i.progress = 0 THEN 1 ELSE 0 END) AS progress_zero
  FROM weeks w CROSS JOIN users u
  LEFT JOIN items i ON i.week_id = w.id AND i.user_id = u.id
  GROUP BY w.id, u.id ORDER BY w.date_anchor, u.id`).all();
const invalid = snap.prepare(`SELECT id, week_id, user_id, cat_id, title, done FROM items WHERE NOT(${validExpr}) ORDER BY id`).all();
const report = {
  generated_at: new Date().toISOString(),
  snapshot: snapName,
  per_week_user: list,
  invalid_items: invalid.map(i => ({
    id: i.id, week: i.week_id, user: i.user_id,
    title_first_line: String(i.title || '').split('\n')[0],
    has_done: !!i.done
  }))
};
fs.writeFileSync(path.join(dir, 'migration-pre-check.json'), JSON.stringify(report, null, 2));
console.log('每周×每人事项计数：');
for (const r of list) console.log(`  ${r.label}周(${r.date_anchor}) ${r.name}: 共${r.total} 有效${r.valid} 无效${r.invalid} progress0=${r.progress_zero}`);
console.log('无效事项 id:', invalid.map(i => i.id).join(',') || '无');
snap.close();

for (const f of ['server.js', 'config.json', 'package.json', 'README.md', 'src', 'public', 'test', 'deploy']) {
  fs.cpSync(path.join(ROOT, f), path.join(dir, 'source', f), { recursive: true });
}
fs.writeFileSync(path.join(dir, 'source', 'NOTE.txt'),
  `一期改造前源码快照 ${new Date().toISOString()}\n数据库快照: ${snapName}\nJSON 导出: ${jsonName}\n`);
console.log('BACKUP DONE ->', dir);
