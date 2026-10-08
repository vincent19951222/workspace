/* 发布工具回归：SQLite WAL 快照、源库保护、配置隔离、健康检查与副本启动。 */
import assert from 'node:assert/strict';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import http from 'node:http';
import { fileURLToPath } from 'node:url';
import { execFileSync } from 'node:child_process';
import { DatabaseSync } from 'node:sqlite';
import releaseTools from '../deploy/release.cjs';
import { openDb } from '../src/db.js';
import { seedIfEmpty } from '../src/seed.js';

const { parseArgs, snapshot, health, smoke, ecosystem, deploy } = releaseTools;
const project = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
const temporary = fs.mkdtempSync(path.join(os.tmpdir(), 'isg-deploy-test-'));
let source;
try {
  assert.equal(parseArgs(['v0.2.0', '--root', temporary]).tag, 'v0.2.0');
  assert.throws(() => parseArgs(['main']), /用法/);
  assert.throws(() => parseArgs(['v0.2.0', '--root']), /参数错误/);
  assert.throws(() => parseArgs(['v0.2.0', '--unknown', 'x']), /参数错误/);
  const config = JSON.parse(fs.readFileSync(path.join(project, 'config.json')));
  const sourceDir = path.join(temporary, 'source');
  source = openDb(sourceDir);
  seedIfEmpty(source, config);
  source.prepare('UPDATE users SET name=? WHERE id=1').run('部署回归成员');
  const original = source.prepare('SELECT * FROM users ORDER BY id').all();
  const sourceFile = path.join(sourceDir, 'isg.db');
  const target = path.join(temporary, 'snapshot.db');
  assert.equal(snapshot(path.join(temporary, 'missing.db'), target), false);
  assert.equal(snapshot(sourceFile, target), true);
  const copy = new DatabaseSync(target, { readOnly: true });
  try {
    assert.deepEqual(copy.prepare('SELECT * FROM users ORDER BY id').all(), original, '快照遗漏 WAL 中的写入');
    assert.equal(copy.prepare('PRAGMA integrity_check').get().integrity_check, 'ok');
  } finally { copy.close(); }
  assert.throws(() => snapshot(sourceFile, target), /already exists/);
  const pm2 = ecosystem(temporary, project).apps[0];
  assert.equal(pm2.env.ISG_CONFIG, path.join(temporary, 'shared/config.json'));
  assert.equal(pm2.cwd, project);
  assert.equal(pm2.instances, 1);
  const server = http.createServer((req, res) => {
    res.setHeader('Content-Type', 'application/json');
    res.end(JSON.stringify({ ok: true, version: '0.1.0' }));
  });
  await new Promise(resolve => server.listen(0, '127.0.0.1', resolve));
  try {
    await health(server.address().port, '0.1.0', 1);
    await assert.rejects(health(server.address().port, '0.2.0', 1), /健康检查失败/);
  } finally { await new Promise(resolve => server.close(resolve)); }
  assert.ok(fs.existsSync(path.join(project, 'web/dist/index.html')), '先执行 npm run build:web');
  await smoke(project, config, sourceFile);
  assert.deepEqual(source.prepare('SELECT * FROM users ORDER BY id').all(), original, '副本启动改变了源库');

  // 编排故障注入：不依赖真实 Git 远端或本机 PM2，不触碰实际部署。
  for (const failure of ['build', 'startup', 'snapshot', 'migration']) {
    const root = path.join(temporary, failure);
    const shared = path.join(root, 'shared');
    fs.mkdirSync(path.join(shared, 'data'), { recursive: true });
    fs.mkdirSync(path.join(root, 'repository.git'));
    const file = path.join(shared, 'config.json');
    fs.writeFileSync(file, JSON.stringify({ ...config, host: '127.0.0.1', port: 0, dataDir: path.join(shared, 'data') }));
    snapshot(sourceFile, path.join(shared, 'data/isg.db'));
    const calls = [];
    const command = (tool, args) => {
      calls.push([tool, ...args]);
      if (tool === 'git' && args.includes('rev-parse')) return 'a'.repeat(40);
      if (tool === 'git' && args.includes('archive')) {
        const archive = args.find(arg => arg.startsWith('--output=')).slice('--output='.length);
        const dir = path.dirname(archive);
        fs.writeFileSync(archive, 'test archive');
        fs.writeFileSync(path.join(dir, 'package.json'), '{"version":"0.1.0"}');
        fs.mkdirSync(path.join(dir, 'web/dist'), { recursive: true });
        fs.writeFileSync(path.join(dir, 'web/dist/index.html'), '<html></html>');
      }
      if (tool === 'npm' && args.includes('build:web') && failure === 'build') throw new Error('injected build failure');
      if (tool === 'pm2' && args[0] === 'jlist') return JSON.stringify([{ name: 'isg-weekly', pm2_env: { ISG_CONFIG: file } }]);
      if (tool === 'pm2' && args[0] === 'stop' && failure === 'snapshot') {
        fs.writeFileSync(path.join(shared, 'data/isg.db'), 'invalid database');
      }
      if (tool === process.execPath && args[0] === '-e') throw new Error('injected migration failure');
      return '';
    };
    await assert.rejects(deploy({ tag: 'v0.1.0', root }, {
      command, startupCheck: async () => {
        if (failure === 'startup') throw new Error('injected startup failure');
      }
    }));
    const stopped = calls.some(call => call[0] === 'pm2' && call[1] === 'stop');
    assert.equal(stopped, ['snapshot', 'migration'].includes(failure), `${failure}: 停服范围错误`);
    assert.equal(calls.some(call => call[1] === 'restart'), failure === 'snapshot', `${failure}: 旧版恢复范围错误`);
    assert.equal(fs.existsSync(path.join(root, '.deploy-lock')), false);
    assert.equal(fs.existsSync(path.join(root, 'current')), false, '失败发布更新了 current');
    if (failure === 'migration') {
      assert.equal(calls.some(call => call[1] === 'save' && call[2] === '--force'), true);
      const backups = fs.readdirSync(path.join(shared, 'release-backups'));
      assert.equal(backups.length, 1);
      const preserved = new DatabaseSync(path.join(shared, 'data/isg.db'), { readOnly: true });
      try { assert.deepEqual(preserved.prepare('SELECT * FROM users ORDER BY id').all(), original); }
      finally { preserved.close(); }
    }
  }
  // 首次发布的真实 init，不连接远端或启动 PM2；在健康检查处停止测试流程。
  const freshRoot = path.join(temporary, 'fresh');
  fs.mkdirSync(path.join(freshRoot, 'repository.git'), { recursive: true });
  let initialized = false;
  await assert.rejects(deploy({ tag: 'v0.1.0', root: freshRoot }, {
    command: (tool, args) => {
      if (tool === 'git' && args.includes('rev-parse')) return 'b'.repeat(40);
      if (tool === 'git' && args.includes('archive')) {
        assert.ok(!args.includes('data') && !args.includes('backup-pre-phase1'));
        const archive = args.find(arg => arg.startsWith('--output=')).slice('--output='.length);
        const dir = path.dirname(archive);
        fs.writeFileSync(archive, 'test archive');
        fs.writeFileSync(path.join(dir, 'package.json'), '{"version":"0.1.0"}');
        // 即使代码默认配置开启示例，发布生成的配置也必须关闭。
        fs.writeFileSync(path.join(dir, 'config.json'), JSON.stringify({ ...config, port: 0, includeDemoData: true }));
        fs.mkdirSync(path.join(dir, 'web/dist'), { recursive: true });
        fs.writeFileSync(path.join(dir, 'web/dist/index.html'), '<html></html>');
      }
      if (tool === 'pm2' && args[0] === 'jlist') return '[]';
      if (tool === process.execPath && args[0] === 'scripts/init-db.cjs') {
        execFileSync(process.execPath, [path.join(project, args[0]), ...args.slice(1)]);
        initialized = true;
      }
      return '';
    },
    startupCheck: async (release, freshConfig, database) => {
      assert.equal(freshConfig.includeDemoData, false);
      assert.notEqual(freshConfig.initialPassword, config.initialPassword);
      assert.equal(fs.existsSync(database), false);
    },
    versionCheck: async () => { throw new Error('end fresh initialization test'); }
  }), /end fresh initialization test/);
  assert.equal(initialized, true);
  const fresh = new DatabaseSync(path.join(freshRoot, 'shared/data/isg.db'), { readOnly: true });
  try {
    assert.equal(fresh.prepare('SELECT COUNT(*) AS n FROM users').get().n, 4);
    assert.equal(fresh.prepare('SELECT COUNT(*) AS n FROM weeks').get().n, 1);
    assert.equal(fresh.prepare('SELECT COUNT(*) AS n FROM items').get().n, 0);
    assert.equal(fresh.prepare('SELECT COUNT(*) AS n FROM entries').get().n, 0);
  } finally { fresh.close(); }
  console.log('PASS: 首次发布空库初始化、WAL 快照、配置隔离、版本检查、副本启动、源库保护及构建/启动/快照/迁移失败路径');
} finally {
  source?.close();
  fs.rmSync(temporary, { recursive: true, force: true });
}
