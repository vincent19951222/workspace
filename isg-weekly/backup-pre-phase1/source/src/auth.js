'use strict';
/* 账号体系：scrypt 密码哈希 / 会话 / 登录限速 */

const crypto = require('node:crypto');
const { parseCookies, httpError, fmtDateTime } = require('./util');

function hashPassword(password, salt) {
  return crypto.scryptSync(String(password), salt, 64).toString('hex');
}

function makePasswordRecord(password) {
  const salt = crypto.randomBytes(16).toString('hex');
  return { salt, password_hash: hashPassword(password, salt) };
}

function verifyPassword(password, salt, expectedHash) {
  try {
    const actual = Buffer.from(hashPassword(password, salt), 'hex');
    const expected = Buffer.from(expectedHash, 'hex');
    return actual.length === expected.length && crypto.timingSafeEqual(actual, expected);
  } catch {
    return false;
  }
}

function isSecureRequest(req) {
  return req.socket && req.socket.encrypted === true ||
    String(req.headers['x-forwarded-proto'] || '').split(',')[0].trim() === 'https';
}

function createSession(db, userId, sessionDays) {
  const token = crypto.randomBytes(32).toString('hex');
  const expires = new Date(Date.now() + sessionDays * 86400 * 1000);
  db.prepare('INSERT INTO sessions(token, user_id, expires_at) VALUES(?,?,?)')
    .run(token, userId, fmtDateTime(expires));
  return { token, maxAge: sessionDays * 86400 };
}

function sessionCookie(token, maxAge, secure) {
  const parts = [`sid=${token}`, 'Path=/', 'HttpOnly', 'SameSite=Lax', `Max-Age=${maxAge}`];
  if (secure) parts.push('Secure');
  return parts.join('; ');
}

function clearCookie() {
  return 'sid=; Path=/; HttpOnly; SameSite=Lax; Max-Age=0';
}

/* 从请求解析当前登录用户；未登录返回 null */
function getSessionUser(db, req) {
  const sid = parseCookies(req).sid;
  if (!sid) return null;
  const row = db.prepare(`
    SELECT u.id, u.name, u.must_change, u.focus, u.sort_order, s.token, s.expires_at
    FROM sessions s JOIN users u ON u.id = s.user_id
    WHERE s.token = ?`).get(sid);
  if (!row) return null;
  if (row.expires_at <= fmtDateTime(new Date())) {
    db.prepare('DELETE FROM sessions WHERE token = ?').run(sid);
    return null;
  }
  return { id: row.id, name: row.name, mustChange: !!row.must_change, focus: row.focus, sortOrder: row.sort_order };
}

/* 路由用：要求已登录；未改初始密码时除白名单外一律拦截 */
const MUST_CHANGE_ALLOW = ['/api/me/password', '/api/logout', '/api/me'];
function requireUser(ctx) {
  const user = getSessionUser(ctx.db, ctx.req);
  if (!user) throw httpError(401, '未登录或会话已过期', 'unauthorized');
  const p = ctx.url.pathname;
  if (user.mustChange && ctx.req.method !== 'GET' && !MUST_CHANGE_ALLOW.includes(p)) {
    throw httpError(403, '首次登录请先修改密码', 'must_change');
  }
  return user;
}

/* 登录失败限速（内存态，按 IP） */
const failMap = new Map();
function checkLoginAllowed(ip, cfg) {
  const rec = failMap.get(ip);
  if (!rec) return true;
  if (rec.until && Date.now() < rec.until) return false;
  if (rec.until && Date.now() >= rec.until) { failMap.delete(ip); return true; }
  return true;
}
function recordLoginFail(ip, cfg) {
  const rec = failMap.get(ip) || { fails: 0, until: 0 };
  rec.fails += 1;
  if (rec.fails >= cfg.loginMaxFails) {
    rec.until = Date.now() + cfg.loginBlockMinutes * 60 * 1000;
    rec.fails = 0;
  }
  failMap.set(ip, rec);
}
function clearLoginFails(ip) { failMap.delete(ip); }

function pruneSessions(db) {
  db.prepare("DELETE FROM sessions WHERE expires_at < ?").run(fmtDateTime(new Date()));
}

module.exports = {
  makePasswordRecord, verifyPassword, isSecureRequest,
  createSession, sessionCookie, clearCookie, getSessionUser, requireUser,
  checkLoginAllowed, recordLoginFail, clearLoginFails, pruneSessions
};
