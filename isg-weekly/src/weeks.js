'use strict';
/*
 * 周业务逻辑（一期）：
 * - 按北京时间（Asia/Shanghai）每周一 00:00 进入新周
 * - 新周一律空白：不复制上周事项、总述或任何成员内容
 * - 周标签带年份（YYYY.M.D）；建周判断 = 当前北京时间周一日期是否已存在
 */

const TZ = 'Asia/Shanghai';

/* 取某时刻在指定时区的年月日时分秒（h23 避免凌晨 24 点） */
function zonedParts(date = new Date(), tz = TZ) {
  const fmt = new Intl.DateTimeFormat('en-CA', {
    timeZone: tz, year: 'numeric', month: '2-digit', day: '2-digit',
    hour: '2-digit', minute: '2-digit', second: '2-digit', hourCycle: 'h23'
  });
  const out = {};
  for (const p of fmt.formatToParts(date)) out[p.type] = p.value;
  return { year: +out.year, month: +out.month, day: +out.day, hour: +out.hour, minute: +out.minute, second: +out.second };
}

/* 该北京日期所在周的周一（纯日期运算，不做时区回转），返回 'YYYY-MM-DD' */
function mondayAnchor(year, month, day) {
  const utc = Date.UTC(year, month - 1, day);
  const dow = new Date(utc).getUTCDay();          // 0=周日
  const monday = new Date(utc - ((dow + 6) % 7) * 86400000);
  const p = n => String(n).padStart(2, '0');
  return `${monday.getUTCFullYear()}-${p(monday.getUTCMonth() + 1)}-${p(monday.getUTCDate())}`;
}

/* 当前时刻对应的北京时间周一锚点日期 */
function currentAnchor() {
  const t = zonedParts(new Date());
  return mondayAnchor(t.year, t.month, t.day);
}

/* 周标签：'2026.9.28' 风格（年份 + 无前导零月日） */
function labelForAnchor(anchorDate) {
  const [y, m, d] = String(anchorDate).split('-').map(Number);
  return `${y}.${m}.${d}`;
}

/*
 * 建一个空白新周（date_anchor = 'YYYY-MM-DD'）。
 * 若存在更早的周也不复制任何内容；同锚点或同标签冲突时抛错。
 */
function createWeek(db, anchorDate) {
  const label = labelForAnchor(anchorDate);
  const dup = db.prepare('SELECT id, label FROM weeks WHERE date_anchor = ? OR label = ?').get(anchorDate, label);
  if (dup) throw new Error(`周已存在：${dup.label}（${anchorDate}）`);
  const r = db.prepare('INSERT INTO weeks(label, date_anchor) VALUES(?,?)').run(label, anchorDate);
  return Number(r.lastInsertRowid);
}

/*
 * 补齐当前周：检查"当前北京时间周一日期"是否已存在，
 * 不存在才建空白周（宕机跨周也能补上，只建当前周，不回填历史空周）。
 */
function ensureCurrentWeek(db) {
  const anchor = currentAnchor();
  const exists = db.prepare('SELECT id FROM weeks WHERE date_anchor = ?').get(anchor);
  if (exists) return null;
  const id = createWeek(db, anchor);
  return db.prepare('SELECT * FROM weeks WHERE id=?').get(id);
}

/* 确保某周下每位成员都有 entry 行（后加入的成员懒创建；summary 行与事项无关） */
function ensureEntries(db, weekId) {
  const users = db.prepare('SELECT id FROM users').all();
  const has = db.prepare('SELECT 1 FROM entries WHERE week_id=? AND user_id=?');
  const ins = db.prepare('INSERT INTO entries(week_id, user_id) VALUES(?,?)');
  for (const u of users) {
    if (!has.get(weekId, u.id)) ins.run(weekId, u.id);
  }
}

module.exports = { TZ, zonedParts, mondayAnchor, currentAnchor, labelForAnchor, createWeek, ensureCurrentWeek, ensureEntries };
