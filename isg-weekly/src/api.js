'use strict';
/*
 * API 路由（一期）：
 * - 事项：明确保存，双层校验（前端即时提示 + API 约束），编辑按最终记录校验
 * - progress 可空：省略/传 null = 不使用百分比，0 = 明确的 0%；已完成且非空自动归一为 100
 * - 类目：全员可新增，一期不提供改名与删除
 * - 排序：本人、选定周，事务内整体写入，须恰好覆盖全部有效事项
 * - 看板：仅统计选定周的有效事项；历史无效记录保留在库但不进入标准视图
 */

const { Router, readBody, sendJson, httpError, fmtDateTime } = require('./util');
const {
  verifyPassword, makePasswordRecord, isSecureRequest,
  createSession, sessionCookie, clearCookie, requireUser,
  checkLoginAllowed, recordLoginFail, clearLoginFails
} = require('./auth');
const { withTransaction } = require('./db');
const { createWeek, ensureCurrentWeek } = require('./weeks');

const STATUS_OPTS = ['进行中', '已完成', '停滞'];
const ITEM_FIELDS = ['cat_id', 'title', 'done', 'status', 'block', 'next', 'progress'];
const LEGACY_ITEM_FIELDS = ['owner', 'note', 'seq', 'wide', 'is_ai'];
const ENTRY_FIELDS = ['summary'];
const LEGACY_ENTRY_FIELDS = ['ai_agent', 'ai_tool', 'ai_result', 'ai_next'];
/* 有效事项：类目存在，且标题、本周内容去空白后非空（与 JS trim 口径对齐） */
const VALID_SQL = "cat_id IN (SELECT id FROM categories) AND TRIM(title, ' ' || char(9) || char(10) || char(13)) <> '' AND TRIM(done, ' ' || char(9) || char(10) || char(13)) <> ''";
/* 二期低饱和类目色板（方案 §6.3，展示色，全组共享类目按序取用） */
const COLOR_POOL = ['#BE3455', '#C2610C', '#A16207', '#4D7C0F', '#0F766E', '#1D4ED8', '#6D28D9', '#52525B'];

function buildRouter(db, cfg) {
  const router = new Router();
  const PWD_MIN = cfg.minPasswordLength || 4;

  const maintainers = cfg.maintainers ?? [];
  if (!Array.isArray(maintainers) || maintainers.some(name => typeof name !== 'string' || !name.trim())) {
    throw new Error('maintainers 必须是登录姓名数组');
  }
  const canManageMembers = u => maintainers.includes(u.name);
  const publicUser = u => ({ id: u.id, name: u.name, mustChange: !!(u.mustChange ?? u.must_change), canManageMembers: canManageMembers(u) });
  const requireMaintainer = ctx => {
    const user = requireUser(ctx);
    if (!canManageMembers(user)) throw httpError(403, '仅维护者可管理成员，请联系维护者');
    return user;
  };
  const nowIso = () => new Date().toISOString();

  function assertNoUnknownFields(body, allowed) {
    const unknown = Object.keys(body).filter(k => !allowed.includes(k));
    if (!unknown.length) return;
    const legacy = unknown.filter(k => LEGACY_ITEM_FIELDS.includes(k) || LEGACY_ENTRY_FIELDS.includes(k));
    if (legacy.length) throw httpError(400, `一期已停用旧版字段：${legacy.join('、')}，不再接受录入`);
    throw httpError(400, `不支持的输入字段：${unknown.join('、')}`);
  }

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

  /* ---------- 元数据（成员 / 类目 / 周列表） ---------- */
  router.get('/api/bootstrap', ctx => {
    const user = requireUser(ctx);
    ensureCurrentWeek(db);
    const users = db.prepare('SELECT id, name FROM users ORDER BY sort_order, id').all();
    const cats = db.prepare('SELECT id, name, color FROM categories ORDER BY sort_order, id').all();
    const weeks = db.prepare('SELECT id, label, date_anchor FROM weeks ORDER BY date_anchor DESC, id DESC').all();
    sendJson(ctx.res, 200, { me: publicUser(user), users, cats, weeks });
  });

  /* ---------- 有效事项输出 ---------- */
  function itemOut(it) {
    return {
      id: Number(it.id),
      task_id: it.task_id == null ? null : Number(it.task_id),
      user_id: Number(it.user_id),
      cat_id: it.cat_id,
      title: it.title,
      status: STATUS_OPTS.includes(it.status) ? it.status : '进行中',
      progress: it.progress == null ? null : Number(it.progress),
      done: it.done,
      block: it.block,
      next: it.next,
      sort_order: it.sort_order,
      updated_at: it.updated_at || null
    };
  }

  function getWeekOr404(id) {
    const week = db.prepare('SELECT * FROM weeks WHERE id=?').get(id);
    if (!week) throw httpError(404, '周不存在');
    return week;
  }

  /* ---------- 周看板（全员可读，统计仅基于有效事项） ---------- */
  router.get('/api/weeks/:id/board', ctx => {
    const user = requireUser(ctx);
    const week = getWeekOr404(ctx.params.id);
    const users = db.prepare('SELECT id, name FROM users ORDER BY sort_order, id').all();
    const cats = db.prepare('SELECT id, name, color FROM categories ORDER BY sort_order, id').all();
    const catName = new Map(cats.map(c => [c.id, c.name]));
    const selEntry = db.prepare('SELECT summary, updated_at FROM entries WHERE week_id=? AND user_id=?');
    const selValid = db.prepare(`SELECT * FROM items WHERE week_id=? AND user_id=? AND ${VALID_SQL} ORDER BY sort_order, id`);
    const selDraft = db.prepare(`SELECT * FROM items WHERE week_id=? AND user_id=? AND NOT(${VALID_SQL}) ORDER BY sort_order, id`);

    const members = users.map(u => {
      const e = selEntry.get(week.id, u.id);
      const items = selValid.all(week.id, u.id).map(itemOut);
      const m = {
        id: u.id,
        name: u.name,
        filled: items.length > 0,
        count: items.length,
        summary: e ? e.summary : '',
        summary_updated_at: e && e.updated_at ? e.updated_at : null,
        items
      };
      /* 请求者本人的历史草稿（不满足有效口径的旧记录），供本人完善或清理 */
      if (u.id === user.id) m.drafts = selDraft.all(week.id, u.id).map(itemOut);
      return m;
    });

    const allValid = members.flatMap(m => m.items);
    const statusCounts = { '进行中': 0, '已完成': 0, '停滞': 0 };
    let blockedCount = 0;
    const catCounts = new Map();
    const attention = [];
    for (const it of allValid) {
      if (statusCounts[it.status] !== undefined) statusCounts[it.status]++;
      const owner = members.find(m => m.id === it.user_id) || { name: '' };
      if (String(it.block || '').trim() !== '') blockedCount++;
      catCounts.set(it.cat_id, (catCounts.get(it.cat_id) || 0) + 1);
      if (it.status === '停滞' || String(it.block || '').trim() !== '') {
        attention.push({
          id: it.id, user_id: it.user_id, user_name: owner.name,
          cat_id: it.cat_id, cat_name: catName.get(it.cat_id) || '未分类',
          title: it.title, status: it.status, block: it.block
        });
      }
    }

    sendJson(ctx.res, 200, {
      week: { id: week.id, label: week.label, date_anchor: week.date_anchor },
      cats,
      stats: {
        totalMembers: users.length,
        filledMembers: members.filter(m => m.filled).length,
        itemCount: allValid.length,
        statusCounts,
        blockedCount,
        byCategory: cats
          .filter(c => catCounts.get(c.id))
          .map(c => ({ id: c.id, name: c.name, color: c.color, count: catCounts.get(c.id) })),
        attention
      },
      members
    });
  });

  /* 最新状态按业务周确定；补改早期记录不会覆盖后续周的状态。 */
  router.get('/api/weeks/:id/continuations', ctx => {
    const user = requireUser(ctx);
    const week = getWeekOr404(ctx.params.id);
    const rows = db.prepare(`SELECT i.*, w.label AS week_label, w.date_anchor,
      w.id AS source_week_id FROM items i JOIN weeks w ON w.id=i.week_id
      WHERE i.user_id=? AND w.date_anchor<=? AND i.task_id IS NOT NULL
      AND ${VALID_SQL} ORDER BY w.date_anchor DESC, i.id DESC`).all(user.id, week.date_anchor);
    const seen = new Set();
    const current = db.prepare('SELECT id FROM items WHERE user_id=? AND week_id=? AND task_id=?');
    const tasks = [];
    for (const row of rows) {
      if (seen.has(row.task_id)) continue;
      seen.add(row.task_id);
      if (row.status === '已完成') continue;
      tasks.push({ task_id: row.task_id,
        source_week: { id: row.source_week_id, label: row.week_label, date_anchor: row.date_anchor },
        source_item: itemOut(row),
        current_item_id: current.get(user.id, week.id, row.task_id)?.id ?? null });
    }
    sendJson(ctx.res, 200, { tasks });
  });

  /* ---------- 个人周总述（仅本人，仅 summary） ---------- */
  router.put('/api/weeks/:id/entry', async ctx => {
    const user = requireUser(ctx);
    const week = getWeekOr404(ctx.params.id);
    const body = await readBody(ctx.req);
    assertNoUnknownFields(body, ENTRY_FIELDS);
    if (!('summary' in body)) throw httpError(400, '缺少 summary 字段');
    const summary = String(body.summary == null ? '' : body.summary).slice(0, 20000);
    const stamp = nowIso();
    const exist = db.prepare('SELECT week_id FROM entries WHERE week_id=? AND user_id=?').get(week.id, user.id);
    if (exist) {
      db.prepare('UPDATE entries SET summary=?, updated_at=? WHERE week_id=? AND user_id=?')
        .run(summary, stamp, week.id, user.id);
    } else {
      db.prepare('INSERT INTO entries(week_id, user_id, summary, updated_at) VALUES(?,?,?,?)')
        .run(week.id, user.id, summary, stamp);
    }
    sendJson(ctx.res, 200, { ok: true, updated_at: stamp });
  });

  /* ---------- 工作事项（增改删均仅本人） ---------- */
  function ownItem(user, id) {
    const it = db.prepare('SELECT * FROM items WHERE id=?').get(id);
    if (!it) throw httpError(404, '工作事项不存在');
    if (it.user_id !== user.id) throw httpError(403, '只能编辑自己的工作事项');
    return it;
  }

  function parseCatId(v) {
    const id = Number(v);
    if (!Number.isInteger(id)) throw httpError(400, '请选择工作类目');
    const cat = db.prepare('SELECT id FROM categories WHERE id=?').get(id);
    if (!cat) throw httpError(400, '工作类目不存在，请重新选择');
    return id;
  }

  function normalizeProgress(v) {
    if (v === undefined || v === null || v === '') return null;   // 未使用百分比
    const n = Number(v);
    if (!Number.isInteger(n) || n < 0 || n > 100) throw httpError(400, '进度百分比须为 0–100 的整数，留空表示不使用');
    return n;
  }

  function normalizeStatus(v) {
    if (!STATUS_OPTS.includes(v)) throw httpError(400, '状态须为：进行中 / 已完成 / 停滞');
    return v;
  }

  /* 对合并后的最终记录执行完整校验（新增与编辑共用） */
  function validateFinalItem(f) {
    if (String(f.title).trim() === '') throw httpError(400, '请填写标题');
    if (String(f.done).trim() === '') throw httpError(400, '请填写本周工作内容和进展');
    if (f.status === '停滞' && String(f.block).trim() === '') throw httpError(400, '状态为「停滞」时必须填写卡点和风险');
  }

  /* 读取 body 中出现的合法字段；未出现的字段不产生键（编辑时以原记录补全） */
  function collectItemInput(body) {
    const out = {};
    if (body.cat_id !== undefined) out.cat_id = parseCatId(body.cat_id);
    const textField = (value, label) => {
      if (typeof value !== 'string') throw httpError(400, `${label}必须是文本`);
      return value.slice(0, 20000);
    };
    if (body.title !== undefined) out.title = textField(body.title, '标题');
    if (body.done !== undefined) out.done = textField(body.done, '本周工作内容和进展');
    if (body.status !== undefined) out.status = normalizeStatus(body.status);
    if (body.block !== undefined) out.block = textField(body.block, '卡点和风险');
    if (body.next !== undefined) out.next = textField(body.next, '下周工作计划');
    if (body.progress !== undefined) out.progress = normalizeProgress(body.progress);
    return out;
  }

  router.post('/api/items', async ctx => {
    const user = requireUser(ctx);
    const body = await readBody(ctx.req);
    assertNoUnknownFields(body, ['weekId', 'task_id', ...ITEM_FIELDS]);
    if (!Number.isInteger(Number(body.weekId))) throw httpError(400, '缺少或非法的 weekId');
    const week = getWeekOr404(Number(body.weekId));
    const input = collectItemInput(body);
    if (input.cat_id === undefined) throw httpError(400, '请选择工作类目');
    const f = {
      cat_id: input.cat_id,               // 新增必填，parseCatId 已保证存在
      title: input.title ?? '',
      done: input.done ?? '',
      status: input.status ?? '进行中',    // 默认进行中
      block: input.block ?? '',
      next: input.next ?? '',
      progress: input.progress !== undefined ? input.progress : null
    };
    validateFinalItem(f);
    if (f.status === '已完成' && f.progress !== null) f.progress = 100;
    const stamp = nowIso();
    const result = withTransaction(db, () => {
      let taskId;
      if (body.task_id !== undefined) {
        if (!Number.isInteger(body.task_id) || body.task_id <= 0) throw httpError(400, '非法的 task_id');
        const task = db.prepare('SELECT * FROM tasks WHERE id=?').get(body.task_id);
        if (!task) throw httpError(404, '事项身份不存在');
        if (task.user_id !== user.id) throw httpError(403, '只能续写自己的事项');
        taskId = task.id;
        const existing = db.prepare('SELECT id FROM items WHERE task_id=? AND week_id=? AND user_id=?').get(taskId, week.id, user.id);
        if (existing) {
          const error = httpError(409, '本周已有该事项，请打开已有记录');
          error.existing_item_id = Number(existing.id);
          throw error;
        }
      } else {
        taskId = Number(db.prepare('INSERT INTO tasks(user_id,created_at) VALUES(?,?)').run(user.id, stamp).lastInsertRowid);
      }
      const maxSort = db.prepare('SELECT COALESCE(MAX(sort_order),-1) AS m FROM items WHERE week_id=? AND user_id=?').get(week.id, user.id).m;
      const r = db.prepare(`INSERT INTO items(week_id,user_id,task_id,cat_id,title,status,progress,done,block,next,sort_order,updated_at)
        VALUES(?,?,?,?,?,?,?,?,?,?,?,?)`).run(week.id,user.id,taskId,f.cat_id,f.title,f.status,f.progress,f.done,f.block,f.next,maxSort+1,stamp);
      return { id: Number(r.lastInsertRowid), task_id: taskId, updated_at: stamp };
    });
    sendJson(ctx.res, 200, result);
  });

  router.put('/api/items/:id', async ctx => {
    const user = requireUser(ctx);
    const it = ownItem(user, ctx.params.id);
    const body = await readBody(ctx.req);
    assertNoUnknownFields(body, ITEM_FIELDS);
    const input = collectItemInput(body);
    if (!Object.keys(input).length) throw httpError(400, '没有可更新字段');
    /* 省略 = 保留原值；合并出最终记录后整体校验 */
    const f = {
      cat_id: input.cat_id !== undefined ? input.cat_id : it.cat_id,
      title: input.title !== undefined ? input.title : it.title,
      done: input.done !== undefined ? input.done : it.done,
      status: input.status !== undefined ? input.status : (STATUS_OPTS.includes(it.status) ? it.status : '进行中'),
      block: input.block !== undefined ? input.block : it.block,
      next: input.next !== undefined ? input.next : it.next,
      progress: input.progress !== undefined ? input.progress : (it.progress == null ? null : Number(it.progress))
    };
    validateFinalItem(f);
    if (f.status === '已完成' && f.progress !== null) f.progress = 100;
    const stamp = nowIso();
    withTransaction(db, () => {
      const taskId = it.task_id ?? Number(db.prepare('INSERT INTO tasks(user_id,created_at) VALUES(?,?)').run(user.id,it.created_at).lastInsertRowid);
      db.prepare(`UPDATE items SET task_id=?, cat_id=?, title=?, status=?, progress=?, done=?, block=?, next=?, updated_at=? WHERE id=?`)
        .run(taskId, f.cat_id, f.title, f.status, f.progress, f.done, f.block, f.next, stamp, it.id);
    });
    sendJson(ctx.res, 200, { ok: true, updated_at: stamp });
  });

  router.delete('/api/items/:id', ctx => {
    const user = requireUser(ctx);
    const it = ownItem(user, ctx.params.id);
    db.prepare('DELETE FROM items WHERE id=?').run(it.id);
    sendJson(ctx.res, 200, { ok: true });
  });

  /* ---------- 排序（本人、选定周；恰好覆盖全部有效事项） ---------- */
  router.put('/api/weeks/:id/items/order', async ctx => {
    const user = requireUser(ctx);
    const week = getWeekOr404(ctx.params.id);
    const body = await readBody(ctx.req);
    const ids = body.ids;
    if (!Array.isArray(ids) || !ids.length || ids.some(n => !Number.isInteger(n))) {
      throw httpError(400, 'ids 必须为非空的整数数组');
    }
    if (new Set(ids).size !== ids.length) throw httpError(400, '排序列表存在重复 ID');
    const validIds = db.prepare(`SELECT id FROM items WHERE week_id=? AND user_id=? AND ${VALID_SQL} ORDER BY sort_order, id`)
      .all(week.id, user.id).map(r => Number(r.id));
    if (ids.length !== validIds.length || !validIds.every(id => ids.includes(id))) {
      throw httpError(400, '排序列表必须恰好包含本周你自己的全部有效事项（不能遗漏、多出或包含他人事项）');
    }
    withTransaction(db, () => {
      const upd = db.prepare('UPDATE items SET sort_order=? WHERE id=? AND week_id=? AND user_id=?');
      ids.forEach((id, i) => upd.run(i, id, week.id, user.id));
    });
    sendJson(ctx.res, 200, { ok: true });
  });

  /* ---------- 工作类目（全组共享，一期只增不删不改名） ---------- */
  router.get('/api/cats', ctx => {
    requireUser(ctx);
    sendJson(ctx.res, 200, { cats: db.prepare('SELECT id, name, color FROM categories ORDER BY sort_order, id').all() });
  });

  router.post('/api/cats', async ctx => {
    requireUser(ctx);
    const body = await readBody(ctx.req);
    const name = String(body.name || '').trim();
    if (!name) throw httpError(400, '请输入类目名称');
    if (name.length > 30) throw httpError(400, '类目名称过长（≤30 字）');
    if (db.prepare('SELECT 1 FROM categories WHERE name=?').get(name)) throw httpError(400, '该类目已存在');
    const used = db.prepare('SELECT color FROM categories').all().map(r => r.color);
    const color = String(body.color || '') || COLOR_POOL.find(c => !used.includes(c)) || '#E60012';
    const maxSort = db.prepare('SELECT COALESCE(MAX(sort_order),-1) AS m FROM categories').get().m;
    const r = db.prepare('INSERT INTO categories(name, color, sort_order) VALUES(?,?,?)').run(name, color, maxSort + 1);
    sendJson(ctx.res, 200, { id: Number(r.lastInsertRowid) });
  });

  router.delete('/api/cats/:id', ctx => {
    requireUser(ctx);
    throw httpError(405, '一期不允许删除工作类目（保护历史周报分类）');
  });

  /* ---------- 成员管理（仅配置中的维护者） ---------- */
  router.post('/api/users', async ctx => {
    requireMaintainer(ctx);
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
    requireMaintainer(ctx);
    const target = db.prepare('SELECT * FROM users WHERE id=?').get(ctx.params.id);
    if (!target) throw httpError(404, '成员不存在');
    const body = await readBody(ctx.req);
    const password = String(body.password || '');
    if (password.length < PWD_MIN) throw httpError(400, `新密码至少 ${PWD_MIN} 位`);
    const rec = makePasswordRecord(password);
    withTransaction(db, () => {
      db.prepare('UPDATE users SET password_hash=?, salt=?, must_change=1 WHERE id=?')
        .run(rec.password_hash, rec.salt, target.id);
      db.prepare('DELETE FROM sessions WHERE user_id=?').run(target.id);
    });
    sendJson(ctx.res, 200, { ok: true });
  });

  /* ---------- 全量导出（原始字段完整保留，含历史无效记录与旧字段） ---------- */
  router.get('/api/export', ctx => {
    requireUser(ctx);
    const dump = {
      exported_at: fmtDateTime(new Date()),
      users: db.prepare('SELECT id, name, focus, sort_order, created_at FROM users ORDER BY sort_order, id').all(),
      categories: db.prepare('SELECT id, name, color, sort_order FROM categories ORDER BY sort_order, id').all(),
      weeks: db.prepare('SELECT id, label, date_anchor, created_at FROM weeks ORDER BY date_anchor').all(),
      entries: db.prepare('SELECT * FROM entries').all(),
      tasks: db.prepare('SELECT * FROM tasks ORDER BY id').all(),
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

module.exports = { buildRouter, VALID_SQL };
