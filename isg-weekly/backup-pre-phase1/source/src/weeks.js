'use strict';
/* 周业务逻辑：标签生成 / 建周（复制上周骨架）/ 每周锚点补齐 */

const { withTransaction, } = require('./db');
const { fmtDate } = require('./util');

/* 本周的锚点日（默认周一）0 点 */
function anchorOf(date, dow) {
  const d = new Date(date.getFullYear(), date.getMonth(), date.getDate());
  const diff = (d.getDay() - dow + 7) % 7;
  d.setDate(d.getDate() - diff);
  return d;
}

/* 周标签：'9.7' 风格（无前导零），与既有 8.25 / 9.1 一致 */
function labelFor(date) {
  return `${date.getMonth() + 1}.${date.getDate()}`;
}

/*
 * 建一个新周（date_anchor = anchorDate）：
 * 若存在更早的周，则把每位成员上一周的 summary / AI 模块原样复制、
 * 工作项骨架复制但清空 本周内容(done) / 卡点(block) / 最近更新(updated)。
 */
function createWeek(db, anchorDate) {
  const label = labelFor(anchorDate);
  const iso = fmtDate(anchorDate);
  const prev = db.prepare('SELECT * FROM weeks WHERE date_anchor < ? ORDER BY date_anchor DESC, id DESC LIMIT 1').get(iso);

  return withTransaction(db, () => {
    const r = db.prepare('INSERT INTO weeks(label, date_anchor) VALUES(?,?)').run(label, iso);
    const weekId = Number(r.lastInsertRowid);
    if (prev) {
      const users = db.prepare('SELECT * FROM users ORDER BY sort_order, id').all();
      const insEntry = db.prepare(`
        INSERT INTO entries(week_id, user_id, summary, ai_agent, ai_tool, ai_result, ai_next)
        VALUES(?,?,?,?,?,?,?)`);
      const selItems = db.prepare('SELECT * FROM items WHERE week_id=? AND user_id=? ORDER BY sort_order, id');
      const insItem = db.prepare(`
        INSERT INTO items(week_id, user_id, cat_id, seq, title, status, progress, done, block, next, owner, updated, note, is_ai, wide, sort_order)
        VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)`);
      for (const u of users) {
        const pe = db.prepare('SELECT * FROM entries WHERE week_id=? AND user_id=?').get(prev.id, u.id);
        insEntry.run(weekId, u.id,
          pe ? pe.summary : '', pe ? pe.ai_agent : '', pe ? pe.ai_tool : '',
          pe ? pe.ai_result : '', pe ? pe.ai_next : '');
        selItems.all(prev.id, u.id).forEach((it, i) => {
          insItem.run(weekId, u.id, it.cat_id, it.seq, it.title, it.status, it.progress,
            '', '', it.next, it.owner, '', it.note, it.is_ai, it.wide, i);
        });
      }
    }
    return weekId;
  });
}

/*
 * 补齐当前周：若不存在 date_anchor >= 本周锚点 的周，则创建本周。
 * 每小时调用一次 + 启动时调用，宕机跨周也能自动补上（只建当前周，不回填历史空周）。
 */
function ensureCurrentWeek(db, anchorDow) {
  const anchor = anchorOf(new Date(), anchorDow);
  const exists = db.prepare('SELECT id FROM weeks WHERE date_anchor >= ?').get(fmtDate(anchor));
  if (exists) return null;
  const id = createWeek(db, anchor);
  return db.prepare('SELECT * FROM weeks WHERE id=?').get(id);
}

/* 确保某周下每位成员都有 entry 行（后加入的成员懒创建） */
function ensureEntries(db, weekId) {
  const users = db.prepare('SELECT id FROM users').all();
  const has = db.prepare('SELECT 1 FROM entries WHERE week_id=? AND user_id=?');
  const ins = db.prepare('INSERT INTO entries(week_id, user_id) VALUES(?,?)');
  for (const u of users) {
    if (!has.get(weekId, u.id)) ins.run(weekId, u.id);
  }
}

module.exports = { anchorOf, labelFor, createWeek, ensureCurrentWeek, ensureEntries };
