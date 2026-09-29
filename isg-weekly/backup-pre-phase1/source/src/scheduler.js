'use strict';
/* 定时任务：每小时检查建周 + 每天 backupHour 点备份 + 会话清理 */

function start(db, cfg) {
  const { ensureCurrentWeek } = require('./weeks');
  const { backupDb } = require('./backup');
  const { pruneSessions } = require('./auth');

  let lastBackupDay = '';

  function tick() {
    try {
      const created = ensureCurrentWeek(db, cfg.weekAnchorDow);
      if (created) console.log(`[scheduler] 已自动创建新周：${created.label}（${created.date_anchor}）`);
    } catch (e) { console.error('[scheduler] 建周失败:', e.message); }
    try {
      const now = new Date();
      const dayKey = `${now.getFullYear()}-${now.getMonth()}-${now.getDate()}`;
      if (now.getHours() === cfg.backupHour && lastBackupDay !== dayKey) {
        lastBackupDay = dayKey;
        const name = backupDb(db, cfg.dataDir, cfg.backupKeep);
        console.log(`[scheduler] 已备份：${name}`);
      }
    } catch (e) { console.error('[scheduler] 备份失败:', e.message); }
    try { pruneSessions(db); } catch { /* 忽略 */ }
  }

  tick();
  const timer = setInterval(tick, 60 * 60 * 1000);
  timer.unref();
  return { stop: () => clearInterval(timer) };
}

module.exports = { start };
