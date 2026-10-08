/* 新部署初始化回归：只用临时库，验证空白数据、登录和防覆盖。 */
import assert from 'node:assert/strict';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { spawnSync } from 'node:child_process';
import { fileURLToPath } from 'node:url';
import { DatabaseSync } from 'node:sqlite';
import { openDb } from '../src/db.js';
import { seedIfEmpty } from '../src/seed.js';
import { currentAnchor } from '../src/weeks.js';
import { verifyPassword } from '../src/auth.js';

const project = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
const temporary = fs.mkdtempSync(path.join(os.tmpdir(), 'isg-init-'));
const script = path.join(project, 'scripts/init-db.cjs');
let db;
let passed = 0;
function check(name, fn) { fn(); passed++; console.log(`PASS ${name}`); }
try {
  const configFile = path.join(temporary, 'config.json');
  const cfg = { dataDir: path.join(temporary, 'data'), initialPassword: 'init-test-only' };
  fs.writeFileSync(configFile, JSON.stringify(cfg));
  const run = (...args) => spawnSync(process.execPath, [script, ...args], { cwd: os.tmpdir(), encoding: 'utf8' });
  check('init 必须明确指定配置', () => assert.notEqual(run().status, 0));
  check('init 可从其他目录执行', () => assert.equal(run('--config', configFile).status, 0));
  const database = path.join(cfg.dataDir, 'isg.db');
  db = new DatabaseSync(database);
  check('创建 4 个可登录账号且首次必须改密', () => {
    const users = db.prepare('SELECT * FROM users').all();
    assert.equal(users.length, 4);
    assert.ok(users.every(user => user.must_change === 1 && verifyPassword(cfg.initialPassword, user.salt, user.password_hash)));
    assert.ok(users.every(user => user.focus === ''));
  });
  check('仅创建类目与当前空白周，无历史、总述、事项或会话', () => {
    assert.equal(db.prepare('SELECT COUNT(*) AS n FROM categories').get().n, 7);
    assert.deepEqual(db.prepare('SELECT date_anchor FROM weeks').all().map(row => row.date_anchor), [currentAnchor()]);
    for (const table of ['entries', 'items', 'tasks', 'sessions']) assert.equal(db.prepare(`SELECT COUNT(*) AS n FROM ${table}`).get().n, 0);
    assert.deepEqual(db.prepare('PRAGMA foreign_key_check').all(), []);
  });
  db.prepare("UPDATE users SET focus='上线后填写的数据' WHERE id=1").run();
  db.close(); db = null;
  const before = fs.readFileSync(database);
  check('重复 init 拒绝执行，已有数据逐字节保持', () => {
    const result = run('--config', configFile);
    assert.notEqual(result.status, 0);
    assert.match(result.stderr, /已存在/);
    assert.deepEqual(fs.readFileSync(database), before);
  });
  db = openDb(cfg.dataDir);
  check('服务再次启动不重新播种或重置账号', () => {
    assert.equal(seedIfEmpty(db, { ...cfg, includeDemoData: true }), false);
    assert.equal(db.prepare('SELECT focus FROM users WHERE id=1').get().focus, '上线后填写的数据');
    assert.equal(db.prepare('SELECT COUNT(*) AS n FROM weeks').get().n, 1);
  });
  db.close(); db = null;
  const demoDir = path.join(temporary, 'demo');
  fs.writeFileSync(configFile, JSON.stringify({ ...cfg, dataDir: demoDir, includeDemoData: true }));
  check('空库 init 拒绝导入示例数据且不创建数据库', () => {
    assert.notEqual(run('--config', configFile).status, 0);
    assert.equal(fs.existsSync(path.join(demoDir, 'isg.db')), false);
  });
  const orphanDir = path.join(temporary, 'orphan');
  fs.mkdirSync(orphanDir);
  fs.writeFileSync(path.join(orphanDir, 'isg.db-wal'), '保留的 WAL');
  fs.writeFileSync(configFile, JSON.stringify({ ...cfg, dataDir: orphanDir }));
  check('关联 WAL 存在时也拒绝新建，不覆盖遗留文件', () => {
    assert.notEqual(run('--config', configFile).status, 0);
    assert.equal(fs.existsSync(path.join(orphanDir, 'isg.db')), false);
    assert.equal(fs.readFileSync(path.join(orphanDir, 'isg.db-wal'), 'utf8'), '保留的 WAL');
  });
  const automaticDir = path.join(temporary, 'automatic');
  db = openDb(automaticDir);
  check('未手动 init 的全新库也默认不导入历史示例', () => {
    assert.equal(seedIfEmpty(db, cfg), true);
    assert.equal(db.prepare('SELECT COUNT(*) AS n FROM users').get().n, 4);
    assert.equal(db.prepare('SELECT COUNT(*) AS n FROM items').get().n, 0);
    assert.equal(db.prepare('SELECT COUNT(*) AS n FROM weeks').get().n, 0);
  });
  console.log(`初始化检查 ${passed} 项通过`);
} finally {
  db?.close();
  fs.rmSync(temporary, { recursive: true, force: true });
}
