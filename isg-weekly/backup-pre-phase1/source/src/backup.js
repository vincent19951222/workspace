'use strict';
/* 备份：VACUUM INTO 快照到 data/backups/，保留最近 N 份 */

const fs = require('node:fs');
const path = require('node:path');

function backupDb(db, dataDir, keep) {
  const dir = path.join(dataDir, 'backups');
  fs.mkdirSync(dir, { recursive: true });
  const now = new Date();
  const p = n => String(n).padStart(2, '0');
  const name = `isg-${now.getFullYear()}${p(now.getMonth() + 1)}${p(now.getDate())}-${p(now.getHours())}${p(now.getMinutes())}${p(now.getSeconds())}.db`;
  const file = path.join(dir, name);
  db.prepare(`VACUUM INTO ?`).run(file);
  // 清理超出保留数量的旧备份
  const files = fs.readdirSync(dir).filter(f => f.startsWith('isg-') && f.endsWith('.db')).sort();
  while (files.length > keep) {
    fs.unlinkSync(path.join(dir, files.shift()));
  }
  return name;
}

module.exports = { backupDb };
