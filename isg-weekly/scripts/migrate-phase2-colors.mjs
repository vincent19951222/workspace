#!/usr/bin/env node
'use strict';
/*
 * 二期类目配色迁移（默认 dry-run，--apply 才写库；可重复执行，幂等）
 *
 * 用法：
 *   node scripts/migrate-phase2-colors.mjs --db <数据库文件路径>                 # 只输出映射清单，不修改
 *   node scripts/migrate-phase2-colors.mjs --db <数据库文件路径> --apply          # 备份后执行
 *   node scripts/migrate-phase2-colors.mjs --db <数据库文件路径> --apply --json-out report.json
 *
 * 做什么：
 *   把 categories.color 的旧版高饱和彩虹色（一期 COLOR_POOL 的 12 色）改写为二期
 *   8 色低饱和色板（方案 §6.3）。颜色仅作展示，改写不影响任何统计口径。
 *
 * 映射与兜底：
 *   1. 旧 COLOR_POOL 的 12 色按色相一一映射到新色板（见 OLD_MAP）；
 *   2. 其余未映射颜色（含历史手工色值）：按色相就近匹配新色板；
 *   3. 映射后出现撞色且色板仍有空余时，顺延到最近的未占用色（保持类目间可区分）；
 *   4. 已是新色板成员的颜色不动，因此重复执行零改动（幂等）。
 *
 * 不做什么：不增删类目、不改类目名称与排序、不触碰事项数据。
 */

import { DatabaseSync } from 'node:sqlite';
import fs from 'node:fs';
import path from 'node:path';

const args = process.argv.slice(2);
function argOf(name) {
  const i = args.indexOf(name);
  return i >= 0 ? args[i + 1] : null;
}
const dbPath = argOf('--db');
const apply = args.includes('--apply');
const jsonOut = argOf('--json-out');

if (!dbPath) {
  console.error('用法：node scripts/migrate-phase2-colors.mjs --db <数据库文件> [--apply] [--json-out <文件>]');
  console.error('默认 dry-run 只输出映射清单；确认无误后加 --apply 执行（执行前自动再做一次快照备份）。');
  process.exit(2);
}
if (!fs.existsSync(dbPath)) {
  console.error(`数据库文件不存在：${dbPath}`);
  process.exit(2);
}

/* 二期 8 色低饱和色板（方案 §6.3，顺序即 COLOR_POOL 取色顺序） */
const NEW_POOL = ['#BE3455', '#C2610C', '#A16207', '#4D7C0F', '#0F766E', '#1D4ED8', '#6D28D9', '#52525B'];

/* 旧一期 COLOR_POOL 12 色 → 新色板（按色相就近） */
const OLD_MAP = {
  '#E11D48': '#BE3455', // 玫瑰
  '#DB2777': '#BE3455', // 品红 → 玫瑰
  '#F97316': '#C2610C', // 橙
  '#D97706': '#A16207', // 琥珀
  '#22C55E': '#4D7C0F', // 绿
  '#0D9488': '#0F766E', // 青
  '#14B8A6': '#0F766E', // 湖青 → 青
  '#2563EB': '#1D4ED8', // 蓝
  '#0EA5E9': '#1D4ED8', // 天蓝 → 蓝
  '#7C3AED': '#6D28D9', // 紫
  '#8B5CF6': '#6D28D9', // 浅紫 → 紫
  '#64748B': '#52525B'  // 灰
};

const pad = n => String(n).padStart(2, '0');
const now = new Date();
const ts = `${now.getFullYear()}${pad(now.getMonth() + 1)}${pad(now.getDate())}-${pad(now.getHours())}${pad(now.getMinutes())}${pad(now.getSeconds())}`;

const db = new DatabaseSync(dbPath);
const report = { db: path.resolve(dbPath), mode: apply ? 'apply' : 'dry-run', generated_at: new Date().toISOString(), steps: [], changes: [] };

/* ---------- 颜色工具 ---------- */
function hexToHsl(hex) {
  const m = /^#?([0-9a-f]{6})$/i.exec(String(hex || '').trim());
  if (!m) return null;
  const v = parseInt(m[1], 16);
  const r = ((v >> 16) & 255) / 255, g = ((v >> 8) & 255) / 255, b = (v & 255) / 255;
  const max = Math.max(r, g, b), min = Math.min(r, g, b);
  const l = (max + min) / 2;
  if (max === min) return { h: 0, s: 0, l };
  const d = max - min;
  const s = l > 0.5 ? d / (2 - max - min) : d / (max + min);
  let h;
  if (max === r) h = ((g - b) / d + (g < b ? 6 : 0)) / 6;
  else if (max === g) h = ((b - r) / d + 2) / 6;
  else h = ((r - g) / d + 4) / 6;
  return { h: h * 360, s, l };
}

/* 色相环距离（饱和度极低的颜色按灰处理，直接归灰） */
function hueDistance(a, b) {
  const d = Math.abs(a.h - b.h) % 360;
  return Math.min(d, 360 - d);
}
function colorDistance(a, b) {
  if (a.s < 0.12 || b.s < 0.12) {
    // 至少一方接近灰：只看饱和度/明度差，灰与灰距离为 0
    return Math.abs(a.s - b.s) * 180 + Math.abs(a.l - b.l) * 120;
  }
  return hueDistance(a, b) + Math.abs(a.l - b.l) * 40;
}

function nearestPool(hex, candidates = NEW_POOL) {
  const hsl = hexToHsl(hex);
  if (!hsl) return null;
  let best = null, bestD = Infinity;
  for (const c of candidates) {
    const d = colorDistance(hsl, hexToHsl(c));
    if (d < bestD) { bestD = d; best = c; }
  }
  return best;
}

/* 目标色：显式映射 → 新色板原样 → 色相就近；撞色时顺延到最近未占用色 */
function resolveTarget(color, used) {
  const norm = String(color || '').trim().toUpperCase();
  if (NEW_POOL.includes(norm)) return norm;
  let target = OLD_MAP[norm] || nearestPool(norm) || '#52525B';
  if (!used.has(target)) return target;
  const free = NEW_POOL.filter(c => !used.has(c));
  if (!free.length) return target;
  return nearestPool(norm, free) || free[0];
}

/* ---------- 清单 ---------- */
function plan() {
  const cats = db.prepare('SELECT id, name, color FROM categories ORDER BY sort_order, id').all();
  const used = new Set();
  const out = [];
  for (const c of cats) {
    const from = String(c.color || '').trim().toUpperCase();
    const to = resolveTarget(from, used);
    used.add(to);
    out.push({ id: Number(c.id), name: c.name, from: c.color, to, changed: to !== c.color });
  }
  return out;
}

const changes = plan();
const touched = changes.filter(c => c.changed);

console.log(`\n===== 二期类目配色迁移（${apply ? 'APPLY' : 'DRY-RUN'}） =====`);
console.log(`类目共 ${changes.length} 个，需改写 ${touched.length} 个：`);
for (const c of changes) {
  console.log(`  #${c.id} ${c.name}：${c.from} → ${c.to}${c.changed ? '' : '（无需变更）'}`);
}
report.changes = touched.map(c => ({ id: c.id, name: c.name, from: c.from, to: c.to }));

if (!apply) {
  console.log('\n这是 dry-run 预览，未修改任何数据。确认清单无误后加 --apply 执行。');
} else {
  const backupDir = path.join(path.dirname(path.resolve(dbPath)), 'backups');
  fs.mkdirSync(backupDir, { recursive: true });
  const backupFile = (() => {
    let f = path.join(backupDir, `pre-phase2-colors-${ts}.db`);
    let n = 1;
    while (fs.existsSync(f)) f = path.join(backupDir, `pre-phase2-colors-${ts}-${n++}.db`);
    return f;
  })();
  db.prepare('VACUUM INTO ?').run(backupFile);
  console.log(`\n[迁移] 已创建迁移前快照：${backupFile}`);
  report.steps.push({ step: 'backup', file: backupFile });

  db.exec('BEGIN IMMEDIATE');
  try {
    const upd = db.prepare('UPDATE categories SET color = ? WHERE id = ?');
    /* 重新计算一遍（在事务内），避免清单与实际执行之间状态漂移 */
    const live = plan();
    let n = 0;
    for (const c of live) {
      if (c.changed) { upd.run(c.to, c.id); n++; }
    }
    db.exec('COMMIT');
    console.log(`[迁移] 已改写 ${n} 个类目颜色（二次执行将为 0，幂等）`);
    report.steps.push({ step: 'recolor', changes: n });
  } catch (e) {
    try { db.exec('ROLLBACK'); } catch { /* 忽略 */ }
    console.error(`[迁移] 失败已回滚：${e.message}`);
    process.exit(1);
  }

  const post = plan().filter(c => c.changed).length;
  console.log(`[复核] 迁移后仍需改写的类目：${post} 个（应为 0）`);
  report.steps.push({ step: 'recheck', remaining: post });
}

if (jsonOut) {
  fs.writeFileSync(jsonOut, JSON.stringify(report, null, 2));
  console.log(`\n清单已写入：${jsonOut}`);
}
db.close();
