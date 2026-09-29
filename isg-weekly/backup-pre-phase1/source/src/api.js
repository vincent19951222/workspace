'use strict';
/* API 路由：登录 / 看板数据 / 工作项 / 板块 / 成员管理 / 导出 */

const crypto = require('node:crypto');
const { Router, readBody, sendJson, httpError, fmtDateTime } = require('./util');
const {
  verifyPassword, makePasswordRecord, isSecureRequest,
  createSession, sessionCookie, clearCookie, requireUser,
  checkLoginAllowed, recordLoginFail, clearLoginFails
} = require('./auth');
const { ensureEntries } = require('./weeks');

const STATUS_OPTS = ['进行中', '已完成', '停滞'];
const ITEM_TEXT_FIELDS = ['title', 'done', 'block', 'next', 'owner', 'note', 'seq'];
const ENTRY_FIELDS = ['summary', 'ai_agent', 'ai_tool', 'ai_result', 'ai_next'];
const COLOR_POOL = ['#E11D48', '#7C3AED', '#2563EB', '#D97706', '#0D9488', '#DB2777', '#64748B', '#0EA5E9', '#22C55E', '#F97316', '#8B5CF6', '#14B8A6'];

function buildRouter(db, cfg) {
  const router = new Router();
  const PWD_MIN = cfg.minPasswordLength || 4;

  const publicUser = u => ({ id: u.id, name: u.name, mustChange: !!(u.mustChange ?? u.must_change), focus: u.focus });
  const nowStamp = () => {
    const d = new Date();
    const p = n => String(n).padStart(2, '0');
    return `${d.getMonth() + 1}.${d.getDate()} ${p(d.getHours())}:${p(d.getMinutes())}`;
  };

  /* ---------- 登录 / 会话 ---------- */
  router.post('/api/login', async ctx => {
    const body = await readBody(ctx.req);
    const name = String(body.name || '').trim();
    const password = String(body.password || '');
    if (!name || !password) throw httpError(400, '请输入姓名和密码');
    if (!checkLoginAllowed(ctx.ip, cfg)) {
      throw httpError(429, `失败次数过多，请 ${cfg.loginBlockMinutes} 分钟后再试`);
    }
    const user = db.prepare('SELECT * FROM users WHERE name = ?').get(name);
    if (!user || !verifyPassword(password, user.salt, user.password_hash)) {
      recordLoginFail(ctx.ip, cfg);
      throw httpError(401, '姓名或密码不正确');
    }
    clearLoginFails(ctx.ip);
    const s = createSession(db, user.id, cfg.sessionDays);
    sendJson(ctx.res, 200, { user: publicUser(user) }, {
      'Set-Cookie': sessionCookie(s.token, s.maxAge, isSecureRequest(ctx.req))
    });
  });

  router.post('/api/logout', async ctx => {
    const sid = (ctx.cookies || {}).sid;
    if (sid) db.prepare('DELETE FROM sessions WHERE token = ?').run(sid);
    sendJson(ctx.res, 200, { ok: true }, { 'Set-Cookie': clearCookie() });
  });

  router.get('/api/me', ctx => {
    const user = requireUser(ctx);
    sendJson(ctx.res, 200, { user: publicUser(user) });
  });

  router.post('/api/me/password', async ctx => {
    const user = requireUser(ctx);
    const body = await readBody(ctx.req);
    const oldPassword = String(body.oldPassword || '');
    const newPassword = String(body.newPassword || '');
    if (newPassword.length < PWD_MIN) throw httpError(400, `新密码至少 ${PWD_MIN} 位`);
    const row = db.prepare('SELECT * FROM users WHERE id = ?').get(user.id);
    if (!verifyPassword(oldPassword, row.salt, row.password_hash)) throw httpError(400, '当前密码不正确');
    const rec = makePasswordRecord(newPassword);
    db.prepare('UPDATE users SET password_hash=?, salt=?, must_change=0 WHERE id=?')
      .run(rec.password_hash, rec.salt, user.id);
    sendJson(ctx.res, 200, { ok: true });
  });

  router.put('/api/me/focus', async ctx => {
    const user = requireUser(ctx);
    const body = await readBody(ctx.req);
    db.prepare('UPDATE users SET focus=? WHERE id=?').run(String(body.focus || ''), user.id);
    sendJson(ctx.res, 200, { ok: true });
  });

  /* ---------- 元数据（成员 / 板块 / 周列表） ---------- */
  router.get('/api/bootstrap', ctx => {
    const user = requireUser(ctx);
    const users = db.prepare('SELECT id, name FROM users ORDER BY sort_order, id').all();
    const cats = db.prepare('SELECT id, name, color FROM categories ORDER BY sort_order, id').all();
    const weeks = db.prepare('SELECT id, label, date_anchor FROM weeks ORDER BY date_anchor DESC, id DESC').all();
    sendJson(ctx.res, 200, { me: publicUser(user), users, cats, weeks });
  });

  /* ---------- 周看板（全员可读） ---------- */
  router.get('/api/weeks/:id/board', ctx => {
    requireUser(ctx);
    const week = db.prepare('SELECT * FROM weeks WHERE id=?').get(ctx.params.id);
    if (!week) throw httpError(404, '周不存在');
    ensureEntries(db, week.id);
    const users = db.prepare('SELECT * FROM users ORDER BY sort_order, id').all();
    const selEntry = db.prepare('SELECT * FROM entries WHERE week_id=? AND user_id=?');
    const selItems = db.prepare('SELECT * FROM items WHERE week_id=? AND user_id=? ORDER BY sort_order, id');
    const members = users.map(u => {
      const e = selEntry.get(week.id, u.id);
      return {
        id: u.id,
        name: u.name,
        focus: u.focus,
        entry: {
          summary: e ? e.summary : '',
          ai_agent: e ? e.ai_agent : '',
          ai_tool: e ? e.ai_tool : '',
          ai_result: e ? e.ai_result : '',
          ai_next: e ? e.ai_next : ''
        },
        items: selItems.all(week.id, u.id).map(it => ({
          id: it.id,
          cat_id: it.cat_id,
          seq: it.seq,
          title: it.title,
          status: it.status,
          progress: it.progress,
          done: it.done,
          block: it.block,
          next: it.next,
          owner: it.owner,
          updated: it.updated,
          note: it.note,
          is_ai: !!it.is_ai,
          wide: !!it.wide
        }))
      };
    });
    const cats = db.prepare('SELECT id, name, color FROM categories ORDER BY sort_order, id').all();
    sendJson(ctx.res, 200, { week: { id: week.id, label: week.label, date_anchor: week.date_anchor }, members, cats });
  });

  /* ---------- 概述 + AI 模块（仅本人） ---------- */
  router.put('/api/weeks/:id/entry', async ctx => {
    const user = requireUser(ctx);
    const week = db.prepare('SELECT id FROM weeks WHERE id=?').get(ctx.params.id);
    if (!week) throw httpError(404, '周不存在');
    ensureEntries(db, week.id);
    const body = await readBody(ctx.req);
    const sets = [];
    const vals = [];
    ENTRY_FIELDS.forEach(f => {
      if (body[f] !== undefined) { sets.push(`${f}=?`); vals.push(String(body[f]).slice(0, 20000)); }
    });
    if (!sets.length) throw httpError(400, '没有可更新字段');
    vals.push(week.id, user.id);
    db.prepare(`UPDATE entries SET ${sets.join(',')} WHERE week_id=? AND user_id=?`).run(...vals);
    sendJson(ctx.res, 200, { ok: true });
  });

  /* ---------- 工作项（增改删均仅本人） ---------- */
  function ownItem(user, id) {
    const it = db.prepare('SELECT * FROM items WHERE id=?').get(id);
    if (!it) throw httpError(404, '工作项不存在');
    if (it.user_id !== user.id) throw httpError(403, '只能编辑自己的工作项');
    return it;
  }

  function readItemBody(body, partial) {
    const out = {};
    if (!partial || body.cat_id !== undefined) {
      const cat = db.prepare('SELECT id FROM categories WHERE id=?').get(body.cat_id);
      if (!cat) throw httpError(400, '工作大类不存在');
      out.cat_id = cat.id;
    }
    if (!partial || body.status !== undefined) {
      if (!STATUS_OPTS.includes(body.status)) throw httpError(400, '状态不合法');
      out.status = body.status;
    }
    if (!partial || body.progress !== undefined) {
      let v = Number(body.progress);
      if (!Number.isFinite(v)) v = 0;
      out.progress = Math.max(0, Math.min(100, Math.round(v)));
    }
    ITEM_TEXT_FIELDS.forEach(f => {
      if (!partial || body[f] !== undefined) out[f] = String(body[f] == null ? '' : body[f]).slice(0, 20000);
    });
    if (!partial || body.is_ai !== undefined) out.is_ai = body.is_ai ? 1 : 0;
    if (!partial || body.wide !== undefined) out.wide = body.wide ? 1 : 0;
    return out;
  }

  router.post('/api/items', async ctx => {
    const user = requireUser(ctx);
    const body = await readBody(ctx.req);
    const week = db.prepare('SELECT id FROM weeks WHERE id=?').get(body.weekId);
    if (!week) throw httpError(404, '周不存在');
    const f = readItemBody(body, false);
    const maxSort = db.prepare('SELECT COALESCE(MAX(sort_order),-1) AS m FROM items WHERE week_id=? AND user_id=?').get(week.id, user.id).m;
    const r = db.prepare(`
      INSERT INTO items(week_id, user_id, cat_id, seq, title, status, progress, done, block, next, owner, updated, note, is_ai, wide, sort_order)
      VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)`)
      .run(week.id, user.id, f.cat_id, f.seq, f.title, f.status, f.progress,
        f.done, f.block, f.next, f.owner, nowStamp(), f.note, f.is_ai, f.wide, maxSort + 1);
    sendJson(ctx.res, 200, { id: Number(r.lastInsertRowid) });
  });

  router.put('/api/items/:id', async ctx => {
    const user = requireUser(ctx);
    const it = ownItem(user, ctx.params.id);
    const body = await readBody(ctx.req);
    const f = readItemBody(body, true);
    const keys = Object.keys(f);
    if (!keys.length) throw httpError(400, '没有可更新字段');
    keys.push('updated');
    f.updated = nowStamp();
    const sets = keys.map(k => `${k}=?`).join(',');
    db.prepare(`UPDATE items SET ${sets} WHERE id=?`).run(...keys.map(k => f[k]), it.id);
    sendJson(ctx.res, 200, { ok: true, updated: f.updated });
  });

  router.delete('/api/items/:id', ctx => {
    const user = requireUser(ctx);
    const it = ownItem(user, ctx.params.id);
    db.prepare('DELETE FROM items WHERE id=?').run(it.id);
    sendJson(ctx.res, 200, { ok: true });
  });

  /* ---------- 板块（全员可管，互信模式） ---------- */
  router.get('/api/cats', ctx => {
    requireUser(ctx);
    sendJson(ctx.res, 200, { cats: db.prepare('SELECT id, name, color FROM categories ORDER BY sort_order, id').all() });
  });

  router.post('/api/cats', async ctx => {
    requireUser(ctx);
    const body = await readBody(ctx.req);
    const name = String(body.name || '').trim();
    if (!name) throw httpError(400, '请输入板块名称');
    if (db.prepare('SELECT 1 FROM categories WHERE name=?').get(name)) throw httpError(400, '该板块已存在');
    const used = db.prepare('SELECT color FROM categories').all().map(r => r.color);
    const color = String(body.color || '') || COLOR_POOL.find(c => !used.includes(c)) || '#E60012';
    const maxSort = db.prepare('SELECT COALESCE(MAX(sort_order),-1) AS m FROM categories').get().m;
    const r = db.prepare('INSERT INTO categories(name, color, sort_order) VALUES(?,?,?)').run(name, color, maxSort + 1);
    sendJson(ctx.res, 200, { id: Number(r.lastInsertRowid) });
  });

  router.delete('/api/cats/:id', ctx => {
    requireUser(ctx);
    const cat = db.prepare('SELECT * FROM categories WHERE id=?').get(ctx.params.id);
    if (!cat) throw httpError(404, '板块不存在');
    const n = db.prepare('SELECT COUNT(*) AS c FROM items WHERE cat_id=?').get(cat.id).c;
    if (n > 0 && String(ctx.req.headers['x-confirm-delete'] || '') !== 'yes') {
      throw httpError(409, `该板块下还有 ${n} 个工作项（所有成员所有周），确认删除请重试`, 'confirm_delete');
    }
    db.prepare('DELETE FROM items WHERE cat_id=?').run(cat.id);
    db.prepare('DELETE FROM categories WHERE id=?').run(cat.id);
    sendJson(ctx.res, 200, { ok: true });
  });

  /* ---------- 成员管理（互信模式：任一成员可加人/重置密码） ---------- */
  router.post('/api/users', async ctx => {
    requireUser(ctx);
    const body = await readBody(ctx.req);
    const name = String(body.name || '').trim();
    const password = String(body.password || '');
    if (!name) throw httpError(400, '请输入姓名');
    if (password.length < PWD_MIN) throw httpError(400, `初始密码至少 ${PWD_MIN} 位`);
    if (db.prepare('SELECT 1 FROM users WHERE name=?').get(name)) throw httpError(400, '该姓名已存在');
    const rec = makePasswordRecord(password);
    const maxSort = db.prepare('SELECT COALESCE(MAX(sort_order),-1) AS m FROM users').get().m;
    const r = db.prepare('INSERT INTO users(name, password_hash, salt, must_change, sort_order) VALUES(?,?,?,1,?)')
      .run(name, rec.password_hash, rec.salt, maxSort + 1);
    sendJson(ctx.res, 200, { id: Number(r.lastInsertRowid) });
  });

  router.post('/api/users/:id/reset-password', async ctx => {
    requireUser(ctx);
    const target = db.prepare('SELECT * FROM users WHERE id=?').get(ctx.params.id);
    if (!target) throw httpError(404, '成员不存在');
    const body = await readBody(ctx.req);
    const password = String(body.password || '');
    if (password.length < PWD_MIN) throw httpError(400, `新密码至少 ${PWD_MIN} 位`);
    const rec = makePasswordRecord(password);
    db.prepare('UPDATE users SET password_hash=?, salt=?, must_change=1 WHERE id=?')
      .run(rec.password_hash, rec.salt, target.id);
    sendJson(ctx.res, 200, { ok: true });
  });

  /* ---------- 全量导出 ---------- */
  router.get('/api/export', ctx => {
    requireUser(ctx);
    const dump = {
      exported_at: fmtDateTime(new Date()),
      users: db.prepare('SELECT id, name, focus, sort_order, created_at FROM users ORDER BY sort_order, id').all(),
      categories: db.prepare('SELECT id, name, color, sort_order FROM categories ORDER BY sort_order, id').all(),
      weeks: db.prepare('SELECT id, label, date_anchor, created_at FROM weeks ORDER BY date_anchor').all(),
      entries: db.prepare('SELECT * FROM entries').all(),
      items: db.prepare('SELECT * FROM items ORDER BY week_id, user_id, sort_order, id').all()
    };
    const body = JSON.stringify(dump, null, 2);
    ctx.res.writeHead(200, {
      'Content-Type': 'application/json; charset=utf-8',
      'Content-Disposition': `attachment; filename="isg-weekly-export-${Date.now()}.json"`,
      'Cache-Control': 'no-store'
    });
    ctx.res.end(body);
  });

  return router;
}

module.exports = { buildRouter };
