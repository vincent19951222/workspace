#!/usr/bin/env node
'use strict';
/* 只初始化不存在的数据库，不提供覆盖或清空已有数据的选项。 */
const fs = require('node:fs');
const path = require('node:path');
const { openDb } = require('../src/db');
const { seedIfEmpty } = require('../src/seed');
const { ensureCurrentWeek } = require('../src/weeks');

function initialize(configFile) {
  const project = path.resolve(__dirname, '..');
  const cfg = JSON.parse(fs.readFileSync(configFile, 'utf8'));
  if (typeof cfg.dataDir !== 'string' || !cfg.dataDir.trim()) throw new Error('配置缺少 dataDir');
  if (typeof cfg.initialPassword !== 'string' || !cfg.initialPassword.trim()) throw new Error('配置缺少 initialPassword');
  if (cfg.includeDemoData === true) throw new Error('空库初始化要求 includeDemoData 为 false，请修改配置后重试');
  const dataDir = path.resolve(project, cfg.dataDir);
  const database = path.join(dataDir, 'isg.db');
  for (const suffix of ['', '-wal', '-shm']) {
    if (fs.existsSync(database + suffix)) throw new Error(`数据库或关联文件已存在，拒绝初始化：${database + suffix}`);
  }
  fs.mkdirSync(dataDir, { recursive: true, mode: 0o700 });
  // 排他创建，防止两个 init 同时通过存在性检查；不删除初始化失败留下的文件。
  fs.closeSync(fs.openSync(database, 'wx', 0o600));
  const db = openDb(dataDir);
  try {
    seedIfEmpty(db, cfg);
    ensureCurrentWeek(db);
    console.log(`空白周报库已初始化：${database}\n已创建初始账号、类目与当前空白周，无历史周报；初始密码见指定配置，首次登录须修改。`);
  } finally { db.close(); }
}

if (require.main === module) {
  try {
    const args = process.argv.slice(2);
    if (args.length !== 2 || args[0] !== '--config' || args[1].startsWith('--')) {
      throw new Error('用法：npm run init -- --config <配置文件路径>（仅创建新库，不会清空已有库）');
    }
    initialize(path.resolve(args[1]));
  } catch (error) { console.error(error.message); process.exitCode = 1; }
}

module.exports = { initialize };
