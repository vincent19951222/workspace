'use strict';
/* 首次启动：默认只建成员与类目；历史示例仅供显式开启的本地测试。 */

const { makePasswordRecord } = require('./auth');
const { withTransaction } = require('./db');

function seedIfEmpty(db, cfg) {
  const count = db.prepare('SELECT COUNT(*) AS c FROM users').get().c;
  if (count > 0) return false;

  const data = cfg.includeDemoData === true ? require('./initial-data') : require('./bootstrap-data');
  withTransaction(db, () => {
    const insUser = db.prepare('INSERT INTO users(name, password_hash, salt, must_change, focus, sort_order) VALUES(?,?,?,?,?,?)');
    data.members.forEach((name, i) => {
      const rec = makePasswordRecord(cfg.initialPassword);
      insUser.run(name, rec.password_hash, rec.salt, 1, data.focus[name] || '', i);
    });
    const insCat = db.prepare('INSERT INTO categories(name, color, sort_order) VALUES(?,?,?)');
    data.categories.forEach((c, i) => insCat.run(c.name, c.color, i));

    for (const w of data.weeks) {
      /* 一期周标签带年份（YYYY.M.D），由日期推导 */
      const [yy, mm, dd] = w.date.split('-').map(Number);
      const label = `${yy}.${mm}.${dd}`;
      const r = db.prepare('INSERT INTO weeks(label, date_anchor) VALUES(?,?)').run(label, w.date);
      const weekId = Number(r.lastInsertRowid);
      const catIds = {};
      db.prepare('SELECT id, name FROM categories').all().forEach(c => { catIds[c.name] = c.id; });
      const userIds = {};
      db.prepare('SELECT id, name FROM users').all().forEach(u => { userIds[u.name] = u.id; });

      for (const [memberName, entry] of Object.entries(w.entries)) {
        const uid = userIds[memberName];
        if (!uid) continue;
        db.prepare(`INSERT INTO entries(week_id, user_id, summary, ai_agent, ai_tool, ai_result, ai_next)
                    VALUES(?,?,?,?,?,?,?)`)
          .run(weekId, uid, entry.summary || '',
            entry.ai.ai_agent || '', entry.ai.ai_tool || '',
            entry.ai.ai_result || '', entry.ai.ai_next || '');
        const insItem = db.prepare(`
          INSERT INTO items(week_id, user_id, cat_id, seq, title, status, progress, done, block, next, owner, updated, note, is_ai, wide, sort_order, task_id)
          VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)`);
        entry.items.forEach((it, i) => {
          insItem.run(weekId, uid, catIds[it.cat], it.seq || '', it.title || '',
            it.status || '进行中', it.progress == null ? null : it.progress, it.done || '', it.block || '',
            it.next || '', it.owner || '', it.updated || '', it.note || '',
            it.is_ai ? 1 : 0, it.wide ? 1 : 0, i,
            db.prepare('INSERT INTO tasks(user_id) VALUES(?)').run(uid).lastInsertRowid);
        });
      }
    }
  });
  console.log(`[seed] 已导入初始数据：${data.members.length} 名成员、${data.categories.length} 个板块、${data.weeks.length} 周`);
  return true;
}

module.exports = { seedIfEmpty };
