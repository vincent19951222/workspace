/* 最终回归测试：node test/regression.mjs（需服务已运行、数据库为全新种子状态；初始密码 = config.json 的 initialPassword） */
const base = 'http://127.0.0.1:3210';
const INITIAL_PWD = '0000';
const j = async (u, o) => {
  const r = await fetch(base + u, o);
  let b = null;
  try { b = await r.json(); } catch { /* 非 JSON */ }
  return { s: r.status, b, h: r.headers };
};
let failed = 0;
const t = (name, cond) => { console.log((cond ? 'PASS' : 'FAIL') + '  ' + name); if (!cond) failed++; };

/* --- 登录 --- */
let { s, b, h } = await j('/api/login', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ name: '刘志鹏', password: INITIAL_PWD }) });
t('登录', s === 200 && b.user.name === '刘志鹏');
t('must_change 初始为 true', b.user.mustChange === true);
const cookie = h.get('set-cookie').split(';')[0];
const ck = { cookie, 'Content-Type': 'application/json' };

/* --- bootstrap --- */
({ s, b } = await j('/api/bootstrap', { headers: { cookie } }));
t('bootstrap：4 成员 7 板块（含李晓风）', b.users.length === 4 && b.cats.length === 7);
t('bootstrap：周列表 9.28 + 8.25', b.weeks.map(w => w.label).join() === '9.28,8.25');
const curWeek = b.weeks[0].id, oldWeek = b.weeks[1].id;
t('bootstrap：focus 已导入', b.me.focus.includes('下半年工作重点方向'));

/* --- 9.28 骨架复制 --- */
({ s, b } = await j(`/api/weeks/${curWeek}/board`, { headers: { cookie } }));
let m = b.members.find(x => x.name === '刘志鹏');
t('9.28 骨架：14 项工作', m.items.length === 14);
t('9.28 骨架：done/updated 已清空', m.items.every(i => i.done === '' && i.updated === ''));
t('9.28 骨架：summary 复制', m.entry.summary.includes('工作聚焦'));
t('9.28 骨架：AI 模块复制', m.entry.ai_agent.includes('SQL智能体'));
t('9.28 骨架：宽卡标记保留', m.items.some(i => i.wide && i.title === '重点项目技术支持'));

/* --- 8.25 历史完整 --- */
({ s, b } = await j(`/api/weeks/${oldWeek}/board`, { headers: { cookie } }));
const om = b.members.find(x => x.name === '刘志鹏');
t('8.25 历史：14 项', om.items.length === 14);
t('8.25 历史：内容完整（急诊项目在）', om.items.some(i => (i.done || '').includes('江苏省人民医院')));

/* --- must_change 拦截 + 改密 --- */
({ s, b } = await j('/api/items', { method: 'POST', headers: ck, body: JSON.stringify({ weekId: curWeek, cat_id: 1, title: 'x', status: '进行中' }) }));
t('改密前写入被拦（403 must_change）', s === 403 && b.code === 'must_change');
({ s, b } = await j('/api/me/password', { method: 'POST', headers: ck, body: JSON.stringify({ oldPassword: INITIAL_PWD, newPassword: 'final123' }) }));
t('修改密码', s === 200);

/* --- 工作项 CRUD + 自动盖戳 --- */
({ s, b } = await j('/api/items', { method: 'POST', headers: ck, body: JSON.stringify({ weekId: curWeek, cat_id: 1, title: '回归测试项', status: '进行中', progress: 5, done: '测试' }) }));
t('新建工作项', s === 200 && b.id > 0);
const itemId = b.id;
({ s, b } = await j(`/api/items/${itemId}`, { method: 'PUT', headers: ck, body: JSON.stringify({ progress: 55 }) }));
t('更新工作项 + updated 盖戳', s === 200 && /^\d+\.\d+ \d{2}:\d{2}$/.test(b.updated));
({ s, b } = await j('/api/items/' + itemId, { method: 'DELETE', headers: { cookie } }));
t('删除工作项', s === 200);

/* --- 概述/AI 保存 --- */
({ s, b } = await j(`/api/weeks/${curWeek}/entry`, { method: 'PUT', headers: ck, body: JSON.stringify({ summary: '回归概述', ai_result: 'AI 提效测试' }) }));
t('概述 + AI 保存', s === 200);
({ s, b } = await j(`/api/weeks/${curWeek}/board`, { headers: { cookie } }));
m = b.members.find(x => x.name === '刘志鹏');
t('保存内容读回一致', m.entry.summary === '回归概述' && m.entry.ai_result === 'AI 提效测试');

/* --- 成员管理 --- */
({ s, b } = await j('/api/users', { method: 'POST', headers: ck, body: JSON.stringify({ name: '第四名成员', password: 'member4' }) }));
t('邀请新成员', s === 200 && b.id > 0);
const newUid = b.id;
({ s, b } = await j(`/api/users/${newUid}/reset-password`, { method: 'POST', headers: ck, body: JSON.stringify({ password: 'reset999' }) }));
t('重置他人密码', s === 200);
const lg = await j('/api/login', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ name: '第四名成员', password: 'reset999' }) });
t('新成员可登录且 must_change', lg.s === 200 && lg.b.user.mustChange === true);

/* --- 新成员懒创建 entry --- */
const ck4 = { cookie: lg.h.get('set-cookie').split(';')[0], 'Content-Type': 'application/json' };
await j('/api/me/password', { method: 'POST', headers: ck4, body: JSON.stringify({ oldPassword: 'reset999', newPassword: 'member4new' }) });
({ s, b } = await j(`/api/weeks/${curWeek}/entry`, { method: 'PUT', headers: ck4, body: JSON.stringify({ summary: '第四人概述' }) }));
t('新成员写入本周概述（懒建 entry）', s === 200);

/* --- 跨用户编辑拦截 --- */
({ s, b } = await j('/api/items', { method: 'POST', headers: ck4, body: JSON.stringify({ weekId: curWeek, cat_id: 1, title: '第四人的项', status: '进行中' }) }));
const item4 = b.id;
({ s, b } = await j(`/api/items/${item4}`, { method: 'PUT', headers: ck, body: JSON.stringify({ title: 'hack' }) }));
t('跨用户编辑被拦（403）', s === 403);
await j('/api/items/' + item4, { method: 'DELETE', headers: { cookie: lg.h.get('set-cookie').split(';')[0] } });

/* --- 板块管理 --- */
({ s, b } = await j('/api/cats', { method: 'POST', headers: ck, body: JSON.stringify({ name: '临时板块' }) }));
t('新增板块', s === 200);
const catId = b.id;
({ s, b } = await j('/api/cats/' + catId, { method: 'DELETE', headers: { cookie } }));
t('删除空板块', s === 200);

/* --- 导出 --- */
const ex = await fetch(base + '/api/export', { headers: { cookie } });
const exBody = await ex.text();
t('全量导出 JSON', ex.status === 200 && exBody.includes('"weeks"') && exBody.includes('回归概述'));

/* --- 登出失效 --- */
await j('/api/logout', { method: 'POST', headers: { cookie } });
({ s, b } = await j('/api/bootstrap', { headers: { cookie } }));
t('登出后会话失效', s === 401);

/* --- 登录限速 --- */
let blocked = false;
for (let i = 0; i < 14; i++) {
  const r = await j('/api/login', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ name: '刘志鹏', password: 'wrong' + i }) });
  if (r.s === 429) blocked = true;
}
t('登录失败限速（429）', blocked);

console.log(failed === 0 ? '\n全部通过 ✓' : `\n${failed} 项失败 ✗`);
process.exit(failed === 0 ? 0 : 1);
