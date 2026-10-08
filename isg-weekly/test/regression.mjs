#!/usr/bin/env node
'use strict';
/*
 * 一期回归测试（零依赖）。
 *   node test/regression.mjs        或    npm test
 *
 * 全程使用临时目录 + 随机端口 + 独立数据库，不接触真实 data/isg.db。
 * 覆盖：方案第 8 节验收场景中的 API 权限与校验、空白建周、有效事项过滤、
 * 排序、迁移幂等、跨年标签、空值百分比、类目只增不删等。
 */

import { spawn, execFileSync } from 'node:child_process';
import fs from 'node:fs';
import net from 'node:net';
import os from 'node:os';
import path from 'node:path';
import { DatabaseSync } from 'node:sqlite';
import { fileURLToPath } from 'node:url';
import { createWeek, mondayAnchor, currentAnchor } from '../src/weeks.js';
import { ensureSchema } from '../src/schema-upgrade.js';
import dbModule from '../src/db.js';

const { openDb } = dbModule;

const ROOT = path.join(path.dirname(fileURLToPath(import.meta.url)), '..');
const PORT = await new Promise(resolve => {
  const srv = net.createServer();
  srv.listen(0, '127.0.0.1', () => { const p = srv.address().port; srv.close(() => resolve(p)); });
});
const BASE = `http://127.0.0.1:${PORT}`;
const INITIAL_PWD = '0000';

let failed = 0, passed = 0;
const t = (name, cond, extra) => {
  if (cond) { passed++; console.log(`PASS  ${name}`); }
  else { failed++; console.log(`FAIL  ${name}${extra ? ' —— ' + extra : ''}`); }
};

const j = async (u, o = {}, cookie) => {
  const r = await fetch(BASE + u, {
    ...o,
    headers: { ...(o.headers || {}), ...(cookie ? { cookie } : {}), ...(o.body ? { 'Content-Type': 'application/json' } : {}) }
  });
  let b = null;
  try { b = await r.json(); } catch { /* 非 JSON */ }
  return { s: r.status, b, h: r.headers };
};
const post = (u, body, cookie) => j(u, { method: 'POST', body: JSON.stringify(body) }, cookie);
const put = (u, body, cookie) => j(u, { method: 'PUT', body: JSON.stringify(body) }, cookie);
const get = (u, cookie) => j(u, {}, cookie);

/* ============================================================
   A. API 回归（全新种子库 + 独立端口）
   ============================================================ */
const tmpDir = fs.mkdtempSync(path.join(os.tmpdir(), 'isg-test-'));
const dataDir = path.join(tmpDir, 'data');
fs.mkdirSync(dataDir, { recursive: true });
const cfgPath = path.join(tmpDir, 'config.json');
fs.writeFileSync(cfgPath, JSON.stringify({
  port: PORT, host: '127.0.0.1', dataDir,
  sessionDays: 30, weekAnchorDow: 1, initialPassword: INITIAL_PWD, includeDemoData: true,
  maintainers: ['文品'],
  minPasswordLength: 4, backupKeep: 3, backupHour: 3,
  loginMaxFails: 10, loginBlockMinutes: 15
}));

console.log(`\n--- A. API 回归（临时目录 ${tmpDir}，端口 ${PORT}）---`);
const server = spawn(process.execPath, [path.join(ROOT, 'server.js')], {
  cwd: ROOT, env: { ...process.env, ISG_CONFIG: cfgPath }, stdio: ['ignore', 'pipe', 'pipe']
});
let serverLog = '';
server.stdout.on('data', d => { serverLog += d; });
server.stderr.on('data', d => { serverLog += d; });

/* 等服务就绪（最多 15s） */
await new Promise((resolve, reject) => {
  const started = Date.now();
  const ping = async () => {
    try { const r = await fetch(`${BASE}/api/health`); if (r.ok) return resolve(); } catch { /* 未就绪 */ }
    if (Date.now() - started > 15000) return reject(new Error('服务未启动：\n' + serverLog));
    setTimeout(ping, 250);
  };
  ping();
});

try {
  /* --- 登录 + must_change --- */
  let r = await post('/api/login', { name: '刘志鹏', password: INITIAL_PWD });
  t('A1 登录成功且 mustChange', r.s === 200 && r.b.user.mustChange === true);
  const cookieLiu = r.h.get('set-cookie').split(';')[0];
  const rW = await post('/api/login', { name: '文品', password: INITIAL_PWD });
  const cookieWen = rW.h.get('set-cookie').split(';')[0];

  /* --- bootstrap --- */
  let boot = (await get('/api/bootstrap', cookieLiu)).b;
  t('A2 bootstrap：4 成员 7 类目', boot.users.length === 4 && boot.cats.length === 7);
  t('A3 种子周标签已带年份', boot.weeks.every(w => /^\d{4}\.\d{1,2}\.\d{1,2}$/.test(w.label)), JSON.stringify(boot.weeks.map(w => w.label)));
  t('A4 当前北京时间周一锚点已存在', boot.weeks.some(w => w.date_anchor === currentAnchor()));
  const weekCur = boot.weeks.find(w => w.date_anchor === currentAnchor());
  const weekOld = boot.weeks.find(w => w.label === '2026.8.25');
  t('A5 当前业务周及历史种子周均存在', !!weekCur && !!weekOld);

  /* --- must_change 拦截 + 改密 --- */
  r = await post('/api/items', { weekId: weekCur.id, cat_id: 3, title: 'x', done: 'y' }, cookieLiu);
  t('A6 改密前写入被拦（403 must_change）', r.s === 403 && r.b.code === 'must_change');
  r = await post('/api/me/password', { oldPassword: INITIAL_PWD, newPassword: 'liu-1234' }, cookieLiu);
  t('A7 修改密码', r.s === 200);
  r = await post('/api/me/password', { oldPassword: INITIAL_PWD, newPassword: 'wen-1234' }, cookieWen);
  t('A8 另一成员改密', r.s === 200);

  /* --- 新增校验（API 层） --- */
  const mk = body => post('/api/items', { weekId: weekCur.id, ...body }, cookieLiu);
  r = await mk({ cat_id: 999, title: 't', done: 'd' });
  t('A9 类目不存在 → 400', r.s === 400);
  r = await mk({ title: 't', done: 'd' });
  t('A10 缺类目 → 400', r.s === 400);
  r = await mk({ cat_id: 3, done: 'd' });
  t('A11 缺标题 → 400', r.s === 400);
  r = await mk({ cat_id: 3, title: '   ', done: 'd' });
  t('A12 标题纯空白 → 400', r.s === 400);
  r = await mk({ cat_id: 3, title: null, done: 'd' });
  t('A12b 标题 null → 400', r.s === 400);
  r = await mk({ cat_id: 3, title: 't' });
  t('A13 缺本周内容 → 400', r.s === 400);
  r = await mk({ cat_id: 3, title: 't', done: null });
  t('A13b 本周内容 null → 400', r.s === 400);
  r = await mk({ cat_id: 3, title: 't', done: 'd', owner: '张三' });
  t('A14 旧版字段 owner → 400', r.s === 400 && /旧版字段/.test(r.b.error));
  r = await mk({ cat_id: 3, title: 't', done: 'd', foo: 1 });
  t('A15 未知字段 → 400', r.s === 400 && /不支持的输入字段/.test(r.b.error));
  r = await mk({ cat_id: 3, title: 't', done: 'd', progress: 12.5 });
  t('A16 进度非整数 → 400', r.s === 400);
  r = await mk({ cat_id: 3, title: 't', done: 'd', progress: 101 });
  t('A17 进度超 100 → 400', r.s === 400);
  r = await mk({ cat_id: 3, title: 't', done: 'd', status: '停滞' });
  t('A18 停滞缺卡点 → 400', r.s === 400);
  r = await mk({ cat_id: 3, title: 't', done: 'd', status: '停滞', block: null });
  t('A18b 停滞卡点 null → 400', r.s === 400);
  r = await mk({ cat_id: 3, title: 't', done: 'd', status: '暂停中' });
  t('A19 非法状态 → 400', r.s === 400);
  r = await post('/api/items', { cat_id: 3, title: 't', done: 'd' }, cookieLiu);
  t('A20 缺 weekId → 400', r.s === 400);

  /* --- 有效新增 + 空值百分比 --- */
  r = await mk({ cat_id: 3, title: '事项一', done: '内容一', next: '计划一' });
  t('A21 新增成功（progress 省略）', r.s === 200 && r.b.id > 0);
  const id1 = r.b.id;
  t('A22 返回 ISO updated_at', typeof r.b.updated_at === 'string' && /Z$/.test(r.b.updated_at));
  let board = (await get(`/api/weeks/${weekCur.id}/board`, cookieLiu)).b;
  let mine = board.members.find(m => m.name === '刘志鹏');
  t('A23 看板可见且 progress 为 null', mine.items.length === 1 && mine.items[0].progress === null);
  t('A24 stats：1 人已填写 1 项', board.stats.filledMembers === 1 && board.stats.itemCount === 1);

  r = await mk({ cat_id: 6, title: '事项二', done: '内容二', progress: 0 });
  const id2 = r.b.id;
  board = (await get(`/api/weeks/${weekCur.id}/board`, cookieWen)).b;
  mine = board.members.find(m => m.name === '刘志鹏');
  const it2 = mine.items.find(i => i.id === id2);
  t('A25 明确 0% 保存为 0（与空区分）', it2 && it2.progress === 0);
  t('A26 其他成员可读本人事项', board.members.find(m => m.name === '刘志鹏').items.length === 2);

  r = await mk({ cat_id: 1, title: '事项三', done: '内容三', status: '已完成', progress: 30 });
  const id3 = r.b.id;
  board = (await get(`/api/weeks/${weekCur.id}/board`, cookieLiu)).b;
  t('A27 已完成 + 30% 由服务端归一为 100', board.members.find(m => m.name === '刘志鹏').items.find(i => i.id === id3).progress === 100);

  r = await mk({ cat_id: 1, title: '事项四', done: '内容四', status: '停滞', block: '等待上游接口' });
  const id4 = r.b.id;
  board = (await get(`/api/weeks/${weekCur.id}/board`, cookieLiu)).b;
  t('A28 停滞 + 卡点可保存', r.s === 200);
  t('A29 需关注列表收录且不重复', board.stats.attention.length === 1 && board.stats.attention[0].id === id4);
  t('A29b 需关注包含正确成员以供下钻',
    board.stats.attention[0].user_id === board.members.find(m => m.name === '刘志鹏').id &&
    board.stats.attention[0].user_name === '刘志鹏');
  t('A30 blockedCount=1', board.stats.blockedCount === 1);
  r = await put(`/api/items/${id4}`, { block: null }, cookieLiu);
  t('A30b 编辑停滞事项时卡点 null → 400', r.s === 400);

  /* --- 编辑：合并后校验、进度清空 --- */
  r = await put(`/api/items/${id1}`, { progress: null }, cookieLiu);
  t('A31 progress:null 合法（本来就空）', r.s === 200);
  r = await put(`/api/items/${id2}`, { progress: null }, cookieLiu);
  board = (await get(`/api/weeks/${weekCur.id}/board`, cookieLiu)).b;
  t('A32 progress:null 清空为 NULL', board.members.find(m => m.name === '刘志鹏').items.find(i => i.id === id2).progress === null);
  r = await put(`/api/items/${id2}`, { progress: 0 }, cookieLiu);
  board = (await get(`/api/weeks/${weekCur.id}/board`, cookieLiu)).b;
  t('A33 progress:0 明确保存 0%', board.members.find(m => m.name === '刘志鹏').items.find(i => i.id === id2).progress === 0);
  r = await put(`/api/items/${id4}`, { block: '' }, cookieLiu);
  t('A34 编辑后最终记录校验：停滞清卡点 → 400', r.s === 400);
  r = await put(`/api/items/${id4}`, { status: '进行中', block: '' }, cookieLiu);
  t('A35 改回进行中可清卡点', r.s === 200);
  r = await put(`/api/items/${id4}`, { status: '停滞' }, cookieLiu);
  t('A36 部分更新改停滞（原卡点已清）→ 400', r.s === 400);
  r = await put(`/api/items/${id1}`, { owner: 'x' }, cookieLiu);
  t('A37 编辑旧字段 → 400', r.s === 400);
  r = await put(`/api/items/${id1}`, {}, cookieLiu);
  t('A38 空更新 → 400', r.s === 400);

  /* --- 权限 --- */
  r = await post('/api/items', { weekId: weekCur.id, cat_id: 3, title: '文品的项', done: '文品内容' }, cookieWen);
  const idWen = r.b.id;
  r = await put(`/api/items/${idWen}`, { title: '篡改' }, cookieLiu);
  t('A39 跨用户编辑 → 403', r.s === 403);
  r = await put(`/api/items/${id1}`, { title: '本人可改' }, cookieWen);
  t('A40 编辑他人事项 → 403', r.s === 403);
  r = await put(`/api/items/${id1}`, { title: '本人改名' }, cookieLiu);
  t('A41 本人部分更新成功', r.s === 200);

  /* --- 排序 --- */
  r = await put(`/api/weeks/${weekCur.id}/items/order`, { ids: [id3, id1, id4, id2] }, cookieLiu);
  t('A42 排序成功', r.s === 200);
  board = (await get(`/api/weeks/${weekCur.id}/board`, cookieWen)).b;
  const liuItems = board.members.find(m => m.name === '刘志鹏').items;
  t('A43 其他成员看到相同顺序', JSON.stringify(liuItems.map(i => i.id)) === JSON.stringify([id3, id1, id4, id2]));
  r = await put(`/api/weeks/${weekCur.id}/items/order`, { ids: [id1, id1, id4, id2] }, cookieLiu);
  t('A44 重复 ID → 400', r.s === 400);
  r = await put(`/api/weeks/${weekCur.id}/items/order`, { ids: [id1, id4, id2] }, cookieLiu);
  t('A45 遗漏 ID → 400', r.s === 400);
  r = await put(`/api/weeks/${weekCur.id}/items/order`, { ids: [id1, id2, id3, id4, idWen] }, cookieLiu);
  t('A46 混入他人事项 → 400', r.s === 400);
  r = await put(`/api/weeks/${weekCur.id}/items/order`, { ids: [id1, id2, id3, id4] }, cookieWen);
  t('A47 用他人身份排本人列表 → 400（无本人有效事项）', r.s === 400);
  /* 恢复默认顺序供后续断言 */
  await put(`/api/weeks/${weekCur.id}/items/order`, { ids: [id1, id2, id3, id4] }, cookieLiu);

  /* --- 历史周可编辑 + 切周互不影响 --- */
  r = await post('/api/items', { weekId: weekOld.id, cat_id: 5, title: '历史周补录', done: '历史内容' }, cookieLiu);
  t('A48 历史周可新增（本人）', r.s === 200);
  const idOld = r.b.id;
  board = (await get(`/api/weeks/${weekCur.id}/board`, cookieLiu)).b;
  t('A49 切周不影响本周顺序', board.members.find(m => m.name === '刘志鹏').items.map(i => i.id).join() === [id1, id2, id3, id4].join());

  /* --- 总述 --- */
  r = await put(`/api/weeks/${weekCur.id}/entry`, { summary: '本周总述测试' }, cookieLiu);
  t('A50 总述保存', r.s === 200 && /Z$/.test(r.b.updated_at));
  r = await put(`/api/weeks/${weekCur.id}/entry`, { summary: 'x', ai_agent: 'y' }, cookieLiu);
  t('A51 总述带 AI 四格 → 400', r.s === 400 && /旧版字段/.test(r.b.error));
  r = await put(`/api/weeks/${weekOld.id}/entry`, { ai_next: 'y' }, cookieLiu);
  t('A52 纯 AI 字段 → 400', r.s === 400);
  board = (await get(`/api/weeks/${weekCur.id}/board`, cookieWen)).b;
  t('A53 总述对他人可见', board.members.find(m => m.name === '刘志鹏').summary === '本周总述测试');
  r = await put(`/api/weeks/${weekCur.id}/entry`, { summary: '文品总述' }, cookieWen);
  board = (await get(`/api/weeks/${weekCur.id}/board`, cookieLiu)).b;
  t('A54 各自总述互不覆盖', board.members.find(m => m.name === '文品').summary === '文品总述');

  /* --- 有效口径过滤（无效记录进库但不进看板/排序） --- */
  {
    board = (await get(`/api/weeks/${weekCur.id}/board`, cookieLiu)).b;
    const liuUid = board.members.find(m => m.name === '刘志鹏').id;
    const raw = new DatabaseSync(path.join(dataDir, 'isg.db'));
    raw.prepare("INSERT INTO items(week_id, user_id, cat_id, title, done, block, status, sort_order) VALUES(?,?,?,?,?,?,?,?)")
      .run(weekCur.id, liuUid, 3, '', '', '有卡点但无标题', '停滞', 99);
    raw.close();
  }
  board = (await get(`/api/weeks/${weekCur.id}/board`, cookieLiu)).b;
  mine = board.members.find(m => m.name === '刘志鹏');
  t('A55 无效记录不进标准视图', mine.items.length === 4 && mine.drafts.length === 1);
  t('A56 无效记录不进统计', board.stats.itemCount === 5 && board.stats.attention.every(a => a.id !== mine.drafts[0]?.id));
  r = await put(`/api/weeks/${weekCur.id}/items/order`, { ids: [id1, id2, id3, id4] }, cookieLiu);
  t('A57 排序不要求覆盖草稿', r.s === 200);
  r = await put(`/api/items/${mine.drafts[0].id}`, { title: '草稿补全', done: '草稿内容' }, cookieLiu);
  t('A58 草稿可完善为有效事项', r.s === 200);
  board = (await get(`/api/weeks/${weekCur.id}/board`, cookieLiu)).b;
  mine = board.members.find(m => m.name === '刘志鹏');
  t('A59 完善后进入标准视图', mine.items.length === 5 && mine.drafts.length === 0);

  /* --- 类目：只增不删 --- */
  r = await post('/api/cats', { name: '测试类目' }, cookieWen);
  t('A60 任一成员可新增类目', r.s === 200 && r.b.id > 0);
  const newCatId = r.b.id;
  const boot2 = (await get('/api/bootstrap', cookieLiu)).b;
  t('A61 新类目对全组可见', boot2.cats.some(c => c.id === newCatId));
  r = await j(`/api/cats/${newCatId}`, { method: 'DELETE' }, cookieLiu);
  t('A62 删除类目 → 405', r.s === 405);
  r = await j('/api/me/focus', { method: 'PUT', body: JSON.stringify({ focus: 'x' }) }, cookieLiu);
  t('A63 focus 编辑入口已移除', r.s === 404);

  /* --- 看板数字口径 --- */
  board = (await get(`/api/weeks/${weekCur.id}/board`, cookieLiu)).b;
  const sc = board.stats.statusCounts;
  t('A64 状态合计 = 事项总数', sc['进行中'] + sc['已完成'] + sc['停滞'] === board.stats.itemCount);

  t('维护者权限由服务端返回', (await get('/api/bootstrap', cookieWen)).b.me.canManageMembers === true && (await get('/api/bootstrap', cookieLiu)).b.me.canManageMembers === false);
  r = await post('/api/users', { name: '越权新增', password: 'test-1234' }, cookieLiu);
  t('普通成员不能直接调用新增成员接口', r.s === 403);
  r = await post(`/api/users/${boot.users.find(user => user.name === '文品').id}/reset-password`, { password: 'hijacked-1234' }, cookieLiu);
  t('普通成员不能直接调用重置密码接口', r.s === 403);
  t('越权操作未新增成员或更改他人密码', (await get('/api/bootstrap', cookieLiu)).b.users.length === 4 && (await post('/api/login', { name: '文品', password: 'wen-1234' })).s === 200);
  r = await post('/api/users', { name: '测试成员', password: 'test-1234' }, cookieWen);
  board = (await get(`/api/weeks/${weekCur.id}/board`, cookieLiu)).b;
  t('A64b 添加成员后看板返回更新后的总人数与成员入口',
    r.s === 200 && board.stats.totalMembers === 5 && board.members.some(m => m.name === '测试成员'));

  /* --- 导出保留原始字段 --- */
  const ex = await fetch(`${BASE}/api/export`, { headers: { cookie: cookieLiu } });
  const exBody = await ex.text();
  t('A65a 导出 200', ex.status === 200, '实际 ' + ex.status);
  t('A65b 导出含旧字段（seq/ai_agent）', exBody.includes('"seq"') && exBody.includes('"ai_agent"'));
  t('A65c 导出含全部记录（含由草稿完善的事项）', exBody.includes('草稿补全'));

  const managed = board.members.find(m => m.name === '测试成员');
  const managedLogin = await post('/api/login', { name: '测试成员', password: 'test-1234' });
  const managedCookie = managedLogin.h.get('set-cookie').split(';')[0];
  r = await post(`/api/users/${managed.id}/reset-password`, { password: 'reset-5678' }, cookieWen);
  t('维护者可重置密码且撤销原会话', r.s === 200 && (await get('/api/bootstrap', managedCookie)).s === 401);
  t('重置后旧密码不能登录', (await post('/api/login', { name: '测试成员', password: 'test-1234' })).s === 401);
  const resetLogin = await post('/api/login', { name: '测试成员', password: 'reset-5678' });
  t('重置后新密码可登录且必须改密', resetLogin.s === 200 && resetLogin.b.user.mustChange === true && resetLogin.b.user.canManageMembers === false);

  /* --- 登出 --- */
  await j('/api/logout', { method: 'POST' }, cookieLiu);
  r = await get('/api/bootstrap', cookieLiu);
  t('A66 登出后会话失效', r.s === 401);

  /* --- 空白建周 / 跨年标签（直连 weeks.js 单元口径） --- */
  {
    const raw = openDb(path.join(tmpDir, 'week-unit'));
    const nextMonday = mondayAnchor(2026, 10, 5);
    const id = createWeek(raw, nextMonday);
    const w = raw.prepare('SELECT * FROM weeks WHERE id=?').get(id);
    t('A67 新周标签 YYYY.M.D', w.label === '2026.10.5' && w.date_anchor === '2026-10-05');
    t('A68 新周为空白（无 entries/items）',
      raw.prepare('SELECT COUNT(*) c FROM entries WHERE week_id=?').get(id).c === 0 &&
      raw.prepare('SELECT COUNT(*) c FROM items WHERE week_id=?').get(id).c === 0);
    let threw = false;
    try { createWeek(raw, nextMonday); } catch { threw = true; }
    t('A69 同锚点重复建周 → 报错', threw);
    const cy = createWeek(raw, '2027-09-27');
    t('A70 跨年同月日标签不冲突', raw.prepare('SELECT label FROM weeks WHERE id=?').get(cy).label === '2027.9.27');
    t('A71 周一锚点计算（周二回退）', mondayAnchor(2026, 9, 29) === '2026-09-28');
    t('A72 周一锚点计算（周日归属上周）', mondayAnchor(2026, 10, 4) === '2026-09-28');
    t('A73 周一锚点计算（周一当天）', mondayAnchor(2026, 10, 5) === '2026-10-05');
    raw.close();
  }
} catch (e) {
  t('A 系列整体执行', false, e.message + '\n' + (e.stack || ''));
}

server.kill();
await new Promise(r => setTimeout(r, 300));

/* ============================================================
   B. 迁移回归（旧结构库夹具 → apply → apply 幂等）
   ============================================================ */
console.log('\n--- B. 迁移回归 ---');
try {
  const migDir = fs.mkdtempSync(path.join(os.tmpdir(), 'isg-mig-test-'));
  const dbFile = path.join(migDir, 'isg.db');
  buildOldFixture(dbFile);
  let refusedOldDb = false;
  try { openDb(migDir).close(); }
  catch (e) { refusedOldDb = /尚未完成一期迁移/.test(e.message); }
  let oldDb = new DatabaseSync(dbFile, { readOnly: true });
  t('B0 服务拒绝未迁移旧库且不修改其结构', refusedOldDb &&
    oldDb.prepare('PRAGMA table_info(items)').all().find(c => c.name === 'progress').notnull === 1 &&
    !oldDb.prepare("SELECT 1 FROM sqlite_master WHERE type='table' AND name='meta'").get());
  oldDb.close();
  const runMig = (...extra) => execFileSync(process.execPath,
    [path.join(ROOT, 'scripts', 'migrate-phase1.mjs'), '--db', dbFile, ...extra],
    { cwd: ROOT, encoding: 'utf8' });

  runMig('--apply');
  let db = new DatabaseSync(dbFile, { readOnly: true });
  t('B1 旧标签补年份', JSON.stringify(db.prepare('SELECT label FROM weeks ORDER BY id').all().map(r => r.label)) === '["2026.8.25","2026.9.28"]');
  t('B2 历史 progress=0 全部转 NULL', db.prepare('SELECT COUNT(*) c FROM items WHERE progress IS NULL').get().c === 3);
  t('B3 progress 可空（无 NOT NULL/DEFAULT）', db.prepare('PRAGMA table_info(items)').all().filter(c => c.name === 'progress')[0].notnull === 0);
  t('B4 updated_at 列已加', db.prepare('PRAGMA table_info(items)').all().some(c => c.name === 'updated_at'));
  t('B5 date_anchor 唯一索引存在', db.prepare("SELECT COUNT(*) c FROM sqlite_master WHERE type='index' AND name='idx_weeks_anchor'").get().c === 1);
  t('B6 版本标记已写入', !!db.prepare("SELECT value FROM meta WHERE key='phase1_migration_v1'").get());
  t('B7 无效记录保留在库（不物理删除）', db.prepare('SELECT COUNT(*) c FROM items').get().c === 3);
  db.close();
  let opensMigratedDb = true;
  try { openDb(migDir).close(); } catch { opensMigratedDb = false; }
  t('B7b 已迁移库可正常启动', opensMigratedDb);

  /* 二次迁移：先模拟成员明确填写 0%，再执行 */
  db = new DatabaseSync(dbFile);
  db.prepare("UPDATE items SET progress = 0, updated_at = ? WHERE id = 1").run(new Date().toISOString());
  db.close();
  const dumpBefore = dump(dbFile);
  runMig('--apply');
  const dumpAfter = dump(dbFile);
  t('B8 二次迁移零改动（幂等）', dumpBefore === dumpAfter);
  db = new DatabaseSync(dbFile, { readOnly: true });
  t('B9 新填的 0% 未被二次迁移清掉', db.prepare('SELECT progress FROM items WHERE id=1').get().progress === 0);
  db.close();

  /* 兼容此前已单独升级结构、但尚未运行数据迁移的库：
     首次数据迁移只能动 updated_at IS NULL 的旧记录。 */
  const dbFile2 = path.join(migDir, 'fixture2.db');
  buildOldFixture(dbFile2);
  const late = new DatabaseSync(dbFile2);
  ensureSchema(late);
  late.prepare("UPDATE items SET progress = 0, updated_at = ? WHERE id = 1").run(new Date().toISOString());
  late.prepare("INSERT INTO items(week_id, user_id, cat_id, title, status, progress, done, sort_order, updated_at) VALUES(1,1,1,'新填事项','进行中',0,'新内容',9,?)")
    .run(new Date().toISOString());
  late.close();
  execFileSync(process.execPath,
    [path.join(ROOT, 'scripts', 'migrate-phase1.mjs'), '--db', dbFile2, '--apply'],
    { cwd: ROOT, encoding: 'utf8' });
  db = new DatabaseSync(dbFile2, { readOnly: true });
  t('B10 迟到的迁移仍保留新填 0%（updated_at 守卫）',
    db.prepare('SELECT COUNT(*) c FROM items WHERE progress = 0').get().c === 2 &&
    db.prepare('SELECT COUNT(*) c FROM items WHERE progress IS NULL').get().c === 2);
  db.close();

  /* dry-run 不改数据 */
  const dumpBeforeDry = dump(dbFile);
  runMig();
  t('B11 dry-run 零改动', dumpBeforeDry === dump(dbFile));

  const freshDir = path.join(migDir, 'fresh');
  let reopensFreshDb = true;
  try { openDb(freshDir).close(); openDb(freshDir).close(); }
  catch { reopensFreshDb = false; }
  t('B12 全新库写入迁移版本并可再次启动', reopensFreshDb);

  fs.rmSync(migDir, { recursive: true, force: true });
} catch (e) {
  t('B 系列整体执行', false, e.message + '\n' + (e.stack || ''));
}

function dump(dbFile) {
  const d = new DatabaseSync(dbFile, { readOnly: true });
  const out = JSON.stringify({
    weeks: d.prepare('SELECT * FROM weeks ORDER BY id').all(),
    items: d.prepare('SELECT * FROM items ORDER BY id').all(),
    entries: d.prepare('SELECT * FROM entries ORDER BY week_id, user_id').all(),
    cats: d.prepare('SELECT * FROM categories ORDER BY id').all(),
    users: d.prepare('SELECT id, name FROM users ORDER BY id').all(),
    meta: d.prepare('SELECT * FROM meta ORDER BY key').all()
  });
  d.close();
  return out;
}

/* 旧结构 + 旧数据夹具（复刻一期前的 db.js SCHEMA） */
function buildOldFixture(dbFile) {
  const db = new DatabaseSync(dbFile);
  db.exec(`
    CREATE TABLE users(id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL UNIQUE, password_hash TEXT NOT NULL, salt TEXT NOT NULL, must_change INTEGER NOT NULL DEFAULT 1, focus TEXT NOT NULL DEFAULT '', sort_order INTEGER NOT NULL DEFAULT 0, created_at TEXT NOT NULL DEFAULT (datetime('now','localtime')));
    CREATE TABLE sessions(token TEXT PRIMARY KEY, user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE, created_at TEXT NOT NULL DEFAULT (datetime('now','localtime')), expires_at TEXT NOT NULL);
    CREATE TABLE categories(id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL UNIQUE, color TEXT NOT NULL, sort_order INTEGER NOT NULL DEFAULT 0);
    CREATE TABLE weeks(id INTEGER PRIMARY KEY AUTOINCREMENT, label TEXT NOT NULL UNIQUE, date_anchor TEXT NOT NULL, created_at TEXT NOT NULL DEFAULT (datetime('now','localtime')));
    CREATE TABLE entries(week_id INTEGER NOT NULL REFERENCES weeks(id), user_id INTEGER NOT NULL REFERENCES users(id), summary TEXT NOT NULL DEFAULT '', ai_agent TEXT NOT NULL DEFAULT '', ai_tool TEXT NOT NULL DEFAULT '', ai_result TEXT NOT NULL DEFAULT '', ai_next TEXT NOT NULL DEFAULT '', PRIMARY KEY(week_id, user_id));
    CREATE TABLE items(id INTEGER PRIMARY KEY AUTOINCREMENT, week_id INTEGER NOT NULL REFERENCES weeks(id), user_id INTEGER NOT NULL REFERENCES users(id), cat_id INTEGER NOT NULL REFERENCES categories(id), seq TEXT NOT NULL DEFAULT '', title TEXT NOT NULL DEFAULT '', status TEXT NOT NULL DEFAULT '进行中', progress INTEGER NOT NULL DEFAULT 0, done TEXT NOT NULL DEFAULT '', block TEXT NOT NULL DEFAULT '', next TEXT NOT NULL DEFAULT '', owner TEXT NOT NULL DEFAULT '', updated TEXT NOT NULL DEFAULT '', note TEXT NOT NULL DEFAULT '', is_ai INTEGER NOT NULL DEFAULT 0, wide INTEGER NOT NULL DEFAULT 0, sort_order INTEGER NOT NULL DEFAULT 0, created_at TEXT NOT NULL DEFAULT (datetime('now','localtime')));
  `);
  db.prepare("INSERT INTO users(name, password_hash, salt, must_change) VALUES('甲','x','y',1)").run();
  db.prepare("INSERT INTO users(name, password_hash, salt, must_change) VALUES('乙','x','y',1)").run();
  db.prepare("INSERT INTO categories(name, color) VALUES('开发','#123456')").run();
  db.prepare("INSERT INTO weeks(label, date_anchor) VALUES('8.25','2026-08-25')").run();
  db.prepare("INSERT INTO weeks(label, date_anchor) VALUES('9.28','2026-09-28')").run();
  const ins = db.prepare(`INSERT INTO items(week_id, user_id, cat_id, seq, title, status, progress, done, block, next, owner, updated, note, is_ai, wide, sort_order)
    VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)`);
  ins.run(1, 1, 1, '1', '历史有效事项', '进行中', 0, '历史内容', '', '', '', '', '', 0, 0, 0);   // id1 旧 0% → NULL
  ins.run(2, 1, 1, '2', '复制空骨架', '进行中', 0, '', '', '', '', '', '', 0, 0, 0);             // id2 无效 + 0% → NULL
  ins.run(2, 1, 1, '3', '明确 0% 的事项', '进行中', 0, '内容', '', '', '', '9.28 10:00', '', 0, 0, 1); // id3 updated 有值 → 保留 0（模拟新口径下明确填写）
  db.close();
}

/* 清理临时目录 */
try { fs.rmSync(tmpDir, { recursive: true, force: true }); } catch { /* Windows 句柄延迟，忽略 */ }

console.log(`\n${failed === 0 ? '全部通过 ✓' : failed + ' 项失败 ✗'}（共 ${passed + failed} 项）`);
process.exit(failed === 0 ? 0 : 1);
