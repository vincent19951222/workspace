#!/usr/bin/env node
'use strict';
/*
 * 一期数据迁移脚本（默认 dry-run，--apply 才写库；可重复执行，幂等）
 *
 * 用法：
 *   node scripts/migrate-phase1.mjs --db <数据库文件路径>                 # 只输出清单，不修改
 *   node scripts/migrate-phase1.mjs --db <数据库文件路径> --apply          # 备份后执行迁移
 *   node scripts/migrate-phase1.mjs --db <数据库文件路径> --apply --json-out report.json
 *
 * 做什么：
 *   1. 结构升级（幂等）：updated_at 补列、progress 可空（重建表）、date_anchor 唯一索引、meta 表
 *   2. 旧周标签补年份：'8.25' → '2026.8.25'（年份取自 date_anchor；新标签 YYYY.M.D 不动）
 *   3. 历史 progress=0 → NULL（仅限新系统上线前从未编辑过的旧记录 updated_at IS NULL；
 *      并以 meta.phase1_migration_v1 版本标记整体兜底，二次执行不再触碰任何数据）
 *   4. 输出每周×每人的有效/无效事项清单（无效记录保留在库，仅不进标准视图，供人工复核）
 *
 * 不做什么：不删除任何记录、不修改历史 date_anchor、不伪造时间戳。
 */

import { DatabaseSync } from 'node:sqlite';
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { ensureSchema } from '../src/schema-upgrade.js';

const args = process.argv.slice(2);
function argOf(name) {
  const i = args.indexOf(name);
  return i >= 0 ? args[i + 1] : null;
}
const dbPath = argOf('--db');
const apply = args.includes('--apply');
const jsonOut = argOf('--json-out');

if (!dbPath) {
  console.error('用法：node scripts/migrate-phase1.mjs --db <数据库文件> [--apply] [--json-out <文件>]');
  console.error('默认 dry-run 只输出清单；确认无误后加 --apply 执行（执行前自动再做一次快照备份）。');
  process.exit(2);
}
if (!fs.existsSync(dbPath)) {
  console.error(`数据库文件不存在：${dbPath}`);
  process.exit(2);
}

const pad = n => String(n).padStart(2, '0');
const now = new Date();
const ts = `${now.getFullYear()}${pad(now.getMonth() + 1)}${pad(now.getDate())}-${pad(now.getHours())}${pad(now.getMinutes())}${pad(now.getSeconds())}`;
const OLD_LABEL = /^\d{1,2}\.\d{1,2}$/;

const db = new DatabaseSync(dbPath);
const report = { db: path.resolve(dbPath), mode: apply ? 'apply' : 'dry-run', generated_at: new Date().toISOString(), steps: [], warnings: [] };

/* ---------- 口径工具 ---------- */
function itemReasons(it, catIds) {
  const reasons = [];
  if (!catIds.has(Number(it.cat_id))) reasons.push('类目不存在');
  if (String(it.title || '').trim() === '') reasons.push('标题为空');
  if (String(it.done || '').trim() === '') reasons.push('缺本周内容');
  return reasons;
}
function validOf(it, catIds) {
  return itemReasons(it, catIds).length === 0;
}

function collectState() {
  const catIds = new Set(db.prepare('SELECT id FROM categories').all().map(r => Number(r.id)));
  const users = new Map(db.prepare('SELECT id, name FROM users').all().map(r => [Number(r.id), r.name]));
  const weeks = db.prepare('SELECT * FROM weeks ORDER BY date_anchor, id').all();
  const items = db.prepare('SELECT * FROM items ORDER BY week_id, user_id, sort_order, id').all();
  const cols = new Set(db.prepare('PRAGMA table_info(items)').all().map(c => c.name));
  const perWeekUser = [];
  const invalidItems = [];
  for (const w of weeks) {
    const forWeek = items.filter(i => Number(i.week_id) === Number(w.id));
    for (const [uid, uname] of users) {
      const own = forWeek.filter(i => Number(i.user_id) === Number(uid));
      const valid = own.filter(i => validOf(i, catIds));
      const invalid = own.filter(i => !validOf(i, catIds));
      if (!own.length) continue;
      perWeekUser.push({
        week_label: w.label, week_anchor: w.date_anchor, user: uname,
        total: own.length, valid: valid.length, invalid: invalid.length,
        progress_zero: own.filter(i => i.progress != null && Number(i.progress) === 0).length
      });
      for (const it of invalid) {
        invalidItems.push({
          id: Number(it.id), week: w.label, user: uname,
          title_first_line: String(it.title || '').split('\n')[0] || '（无标题）',
          reasons: itemReasons(it, catIds).join('、')
        });
      }
    }
  }
  return { weeks, items, catIds, perWeekUser, invalidItems, hasUpdatedAt: cols.has('updated_at') };
}

function printState(st, title) {
  console.log(`\n===== ${title} =====`);
  console.log('周列表：');
  for (const w of st.weeks) {
    const target = OLD_LABEL.test(w.label)
      ? `${String(w.date_anchor).split('-')[0]}.${w.label}`
      : w.label;
    console.log(`  #${w.id} ${w.label}（${w.date_anchor}）${target !== w.label ? ` → 将改为 ${target}` : '（标签已含年份）'}`);
  }
  console.log('每周×每人事项计数（仅显示有事项的组合）：');
  for (const r of st.perWeekUser) {
    console.log(`  ${r.week_label}周 · ${r.user}：共 ${r.total}，有效 ${r.valid}，不计入标准视图 ${r.invalid}，progress=0 ${r.progress_zero}`);
  }
  if (st.invalidItems.length) {
    console.log(`待复核的历史无效记录（${st.invalidItems.length} 条，保留在库，不删除）：`);
    for (const it of st.invalidItems) {
      console.log(`  #${it.id} [${it.week}周·${it.user}] ${it.title_first_line}（${it.reasons}）`);
    }
  } else {
    console.log('无历史无效记录。');
  }
  const zeroCount = st.items.filter(i => i.progress != null && Number(i.progress) === 0 &&
    (!st.hasUpdatedAt || i.updated_at == null)).length;
  console.log(`历史 progress=0 待转为空值：${zeroCount} 条${st.hasUpdatedAt ? '（仅限 updated_at 为空的旧记录）' : '（尚未升级结构，按全部旧记录计）'}`);
}

/* ---------- 报告（两种模式都执行） ---------- */
const pre = collectState();
report.before = { per_week_user: pre.perWeekUser, invalid_items: pre.invalidItems, weeks: pre.weeks.map(w => ({ id: Number(w.id), label: w.label, date_anchor: w.date_anchor })) };
printState(pre, `迁移前状态（${apply ? 'APPLY' : 'DRY-RUN'}）`);

function getMigrated() {
  try { return db.prepare("SELECT value FROM meta WHERE key='phase1_migration_v1'").get(); }
  catch { return null; }  // meta 表尚不存在 = 未迁移过
}
const migrated = getMigrated();

if (migrated) {
  console.log('\n[迁移] 检测到 meta.phase1_migration_v1，本库已完成过一期迁移：数据步骤将跳过（结构检查仍会执行）。');
  report.steps.push({ step: 'already_migrated', value: migrated.value });
}

if (!apply) {
  console.log('\n这是 dry-run 预览，未修改任何数据。确认清单无误后加 --apply 执行。');
} else {
  /* 1. 迁移前快照备份（即使之前备份过也再做一次，落到同目录 backups/） */
  const backupDir = path.join(path.dirname(path.resolve(dbPath)), 'backups');
  fs.mkdirSync(backupDir, { recursive: true });
  const backupFile = (() => {
    let f = path.join(backupDir, `pre-phase1-${ts}.db`);
    let n = 1;
    while (fs.existsSync(f)) f = path.join(backupDir, `pre-phase1-${ts}-${n++}.db`);
    return f;
  })();
  db.prepare('VACUUM INTO ?').run(backupFile);
  console.log(`\n[迁移] 已创建迁移前快照：${backupFile}`);
  report.steps.push({ step: 'backup', file: backupFile });

  /* 2. 结构升级（自身幂等；内部自管事务，须在数据事务之外执行） */
  const applied = ensureSchema(db);
  console.log(`[迁移] 结构升级：${applied.length ? applied.join('；') : '无需变更（已是新结构）'}`);
  report.steps.push({ step: 'ensure_schema', applied });

  if (migrated) {
    console.log('[迁移] 数据步骤跳过（已迁移过）。');
  } else {
    db.exec('BEGIN IMMEDIATE');
    try {
      /* 3. 旧周标签补年份（先整体检查冲突，再逐条改） */
      const renames = [];
      for (const w of pre.weeks) {
        if (!OLD_LABEL.test(w.label)) continue;
        const target = `${String(w.date_anchor).split('-')[0]}.${w.label}`;
        renames.push({ id: Number(w.id), from: w.label, to: target });
      }
      for (const r of renames) {
        const dup = db.prepare('SELECT id FROM weeks WHERE label = ? AND id != ?').get(r.to, r.id);
        if (dup) throw new Error(`周标签冲突：${r.to} 已被周 #${dup.id} 占用，请先人工处理`);
      }
      for (const r of renames) {
        db.prepare('UPDATE weeks SET label = ? WHERE id = ?').run(r.to, r.id);
      }
      console.log(`[迁移] 周标签补年份：${renames.length ? renames.map(r => `${r.from}→${r.to}`).join('，') : '无需变更'}`);
      report.steps.push({ step: 'labels', renames });

      /* 4. 历史 progress=0 → 空值。updated_at IS NULL 保证只影响新系统上线前的旧记录；
            加上 meta 版本标记，之后成员明确填写的 0% 永远不会被改。 */
      const r = db.prepare("UPDATE items SET progress = NULL WHERE progress = 0 AND updated_at IS NULL").run();
      console.log(`[迁移] 历史 progress=0 → NULL：${r.changes} 条`);
      report.steps.push({ step: 'progress_null', changes: Number(r.changes) });

      db.prepare("INSERT INTO meta(key, value) VALUES('phase1_migration_v1', ?)").run(new Date().toISOString());
      db.exec('COMMIT');
      report.steps.push({ step: 'mark_version' });
    } catch (e) {
      try { db.exec('ROLLBACK'); } catch { /* 忽略 */ }
      console.error(`[迁移] 失败已回滚：${e.message}`);
      process.exit(1);
    }
  }

  /* 5. 迁移后复核输出 */
  const post = collectState();
  report.after = { per_week_user: post.perWeekUser, invalid_items: post.invalidItems, weeks: post.weeks.map(w => ({ id: Number(w.id), label: w.label, date_anchor: w.date_anchor })) };
  printState(post, '迁移后状态');
  const postZero = post.items.filter(i => i.progress != null && Number(i.progress) === 0).length;
  console.log(`\n[复核] 全库剩余 progress=0：${postZero} 条（迁移后新填写的 0% 会保留，属正常）`);
}

if (jsonOut) {
  fs.writeFileSync(jsonOut, JSON.stringify(report, null, 2));
  console.log(`\n清单已写入：${jsonOut}`);
}
db.close();
