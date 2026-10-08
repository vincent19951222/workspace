#!/usr/bin/env node
'use strict';

// Linux VPS 发布：不可变标签代码 + 独立配置/数据 + 副本启动检查。
const fs = require('node:fs');
const path = require('node:path');
const os = require('node:os');
const net = require('node:net');
const crypto = require('node:crypto');
const { spawn, spawnSync } = require('node:child_process');
const { DatabaseSync } = require('node:sqlite');

function run(command, args, options = {}) {
  const result = spawnSync(command, args, { stdio: 'inherit', ...options });
  if (result.error) throw result.error;
  if (result.status !== 0) throw new Error(`${command} 执行失败（${result.status}）`);
  return options.stdio === 'pipe' ? result.stdout.toString().trim() : '';
}

function snapshot(source, target) {
  if (!fs.existsSync(source)) return false;
  const db = new DatabaseSync(source, { readOnly: true });
  try { db.prepare('VACUUM INTO ?').run(target); }
  finally { db.close(); }
  return true;
}

async function health(port, version, attempts = 30) {
  for (let i = 0; i < attempts; i++) {
    try {
      const response = await fetch(`http://127.0.0.1:${port}/api/health`, { signal: AbortSignal.timeout(1000) });
      const body = await response.json();
      if (response.ok && body.ok && body.version === version) return;
    } catch { /* 启动期间允许连接尚未就绪，最终失败必须上报。 */ }
    await new Promise(resolve => setTimeout(resolve, 1000));
  }
  throw new Error(`健康检查失败：期望版本 ${version}，端口 ${port}`);
}

async function freePort(requested = 0) {
  const server = net.createServer();
  await new Promise((resolve, reject) => {
    server.once('error', reject);
    server.listen(requested, '127.0.0.1', resolve);
  });
  const port = server.address().port;
  await new Promise(resolve => server.close(resolve));
  return port;
}

async function smoke(release, config, database) {
  const temporary = fs.mkdtempSync(path.join(os.tmpdir(), 'isg-release-'));
  let child;
  let exited;
  try {
    const dataDir = path.join(temporary, 'data');
    fs.mkdirSync(dataDir);
    snapshot(database, path.join(dataDir, 'isg.db'));
    const port = await freePort();
    const file = path.join(temporary, 'config.json');
    fs.writeFileSync(file, JSON.stringify({ ...config, dataDir, host: '127.0.0.1', port, backupHour: -1 }));
    child = spawn(process.execPath, ['server.js'], {
      cwd: release, env: { ...process.env, ISG_CONFIG: file, TZ: 'Asia/Shanghai' }, stdio: 'inherit'
    });
    exited = new Promise(resolve => { child.once('exit', resolve); child.once('error', resolve); });
    await health(port, JSON.parse(fs.readFileSync(path.join(release, 'package.json'))).version);
    if (child.exitCode !== null || child.signalCode !== null) throw new Error('副本服务已经退出');
    const response = await fetch(`http://127.0.0.1:${port}/`, { signal: AbortSignal.timeout(3000) });
    if (!response.ok || !(await response.text()).includes('<html')) throw new Error('前端页面启动检查失败');
  } finally {
    if (child && child.exitCode === null && child.signalCode === null) child.kill('SIGTERM');
    if (exited) await exited;
    fs.rmSync(temporary, { recursive: true, force: true });
  }
}

function ecosystem(root, release) {
  return { apps: [{
    name: 'isg-weekly', script: path.join(release, 'server.js'), cwd: release,
    interpreter: process.execPath, instances: 1, autorestart: true,
    max_memory_restart: '300M',
    env: { NODE_ENV: 'production', TZ: 'Asia/Shanghai', ISG_CONFIG: path.join(root, 'shared/config.json') },
    out_file: path.join(root, 'shared/logs/out.log'), error_file: path.join(root, 'shared/logs/error.log'), time: true
  }] };
}

function parseArgs(args) {
  const tag = args.shift();
  if (!/^v\d+\.\d+\.\d+$/.test(tag || '')) throw new Error('用法：node deploy/release.cjs v0.1.0 [--repo <Git地址>] [--root <部署目录>]');
  const options = { tag, root: path.join(os.homedir(), 'apps/isg-weekly') };
  while (args.length) {
    const flag = args.shift();
    const value = args.shift();
    if (!['--repo', '--root'].includes(flag) || !value || value.startsWith('--')) throw new Error(`参数错误：${flag}`);
    options[flag.slice(2)] = value;
  }
  options.root = path.resolve(options.root);
  return options;
}

async function deploy({ tag, root, repo }, { command = run, startupCheck = smoke, versionCheck = health } = {}) {
  const run = command;
  fs.mkdirSync(root, { recursive: true, mode: 0o700 });
  const lock = path.join(root, '.deploy-lock');
  fs.mkdirSync(lock); // 同一目录不允许同时发布；异常中断留下锁供人工检查。
  const shared = path.join(root, 'shared');
  const current = path.join(root, 'current');
  const pm2file = path.join(root, 'ecosystem.config.json');
  let stopped = false;
  let migrationStarted = false;
  let previous;
  let backup;
  try {
    for (const dir of ['releases', 'shared/data', 'shared/logs', 'shared/release-backups']) fs.mkdirSync(path.join(root, dir), { recursive: true });
    const repository = path.join(root, 'repository.git');
    if (!fs.existsSync(repository)) {
      if (!repo) throw new Error('首次部署需要 --repo <Git地址>');
      run('git', ['clone', '--bare', '--', repo, repository]);
    }
    run('git', ['--git-dir', repository, 'fetch', 'origin', `refs/tags/${tag}:refs/tags/${tag}`]);
    const commit = run('git', ['--git-dir', repository, 'rev-parse', `refs/tags/${tag}^{commit}`], { stdio: 'pipe' });
    const release = path.join(root, 'releases', `${tag}-${commit.slice(0, 12)}-${Date.now()}`);
    fs.mkdirSync(release);
    const archive = path.join(release, 'source.tar');
    // 仅发布应用文件，不导出仓库中的真实库、历史备份或截图。
    run('git', ['--git-dir', repository, 'archive', '--format=tar', `--output=${archive}`, `${commit}:isg-weekly`,
      'server.js', 'package.json', 'config.json', 'src', 'public', 'web', 'scripts', 'deploy', 'test']);
    run('tar', ['-xf', archive, '-C', release]);
    fs.unlinkSync(archive);
    const version = JSON.parse(fs.readFileSync(path.join(release, 'package.json'))).version;
    if (`v${version}` !== tag) throw new Error(`标签 ${tag} 与 package.json 版本 ${version} 不一致`);
    run('npm', ['--prefix', 'web', 'ci'], { cwd: release });
    run('npm', ['test'], { cwd: release });
    run('npm', ['run', 'typecheck:web'], { cwd: release });
    run('npm', ['run', 'build:web'], { cwd: release });
    if (!fs.existsSync(path.join(release, 'web/dist/index.html'))) throw new Error('缺少前端构建产物');

    const configPath = path.join(shared, 'config.json');
    if (!fs.existsSync(configPath)) {
      const defaults = JSON.parse(fs.readFileSync(path.join(release, 'config.json')));
      fs.writeFileSync(configPath, JSON.stringify({ ...defaults, host: '127.0.0.1',
        dataDir: path.join(shared, 'data'), webDir: 'web/dist',
        includeDemoData: false, initialPassword: crypto.randomBytes(12).toString('base64url') }, null, 2) + '\n', { mode: 0o600 });
      console.log(`已生成独立配置；初始密码请在 ${configPath} 中查看。`);
    }
    const config = JSON.parse(fs.readFileSync(configPath));
    if (config.dataDir !== path.join(shared, 'data') || config.host !== '127.0.0.1' || config.webDir !== 'web/dist') {
      throw new Error('部署配置要求 dataDir 为 shared/data 的绝对路径、host 为 127.0.0.1、webDir 为 web/dist');
    }
    const database = path.join(shared, 'data/isg.db');
    const apps = JSON.parse(run('pm2', ['jlist'], { stdio: 'pipe' }));
    const app = apps.find(item => item.name === 'isg-weekly');
    if (app && app.pm2_env.ISG_CONFIG !== configPath) throw new Error('已有同名 PM2 服务使用其他配置，请先人工迁移该实例');
    if (fs.existsSync(current)) previous = fs.realpathSync(current);
    console.log('在临时数据库副本上启动检查；当前服务继续运行。');
    await startupCheck(release, config, database);
    if (app) { run('pm2', ['stop', 'isg-weekly']); stopped = true; }
    await freePort(config.port);
    backup = path.join(shared, 'release-backups', `${tag}-${Date.now()}.db`);
    if (!snapshot(database, backup)) backup = undefined;
    // 停服后再取最新快照，避免遗漏构建期间同事保存的内容。
    // 真库迁移失败不自动恢复快照，避免覆盖已写入数据或猜测旧版兼容性。
    migrationStarted = true;
    if (fs.existsSync(database)) {
      run(process.execPath, ['-e', "const db=require('./src/db').openDb(process.argv[1]); db.close();", config.dataDir], { cwd: release });
    } else {
      run(process.execPath, ['scripts/init-db.cjs', '--config', configPath], { cwd: release });
    }
    fs.writeFileSync(pm2file, JSON.stringify(ecosystem(root, release), null, 2));
    run('pm2', ['startOrRestart', pm2file, '--only', 'isg-weekly', '--update-env']);
    await versionCheck(config.port, version);
    const running = JSON.parse(run('pm2', ['jlist'], { stdio: 'pipe' })).find(item => item.name === 'isg-weekly');
    if (!running || running.pm2_env.status !== 'online' || running.pm2_env.pm_exec_path !== path.join(release, 'server.js')) {
      throw new Error('PM2 未运行目标版本的入口文件');
    }
    const next = path.join(root, 'current.next');
    fs.symlinkSync(release, next, 'dir');
    fs.renameSync(next, current);
    run('pm2', ['save']);
    fs.writeFileSync(path.join(root, 'release.json'), JSON.stringify({ tag, commit, release, previous, backup, deployedAt: new Date().toISOString() }, null, 2));
    console.log(`发布成功：${tag}\n当前代码：${release}\n数据目录：${config.dataDir}`);
  } catch (error) {
    if (migrationStarted) {
      try {
        run('pm2', ['stop', 'isg-weekly']);
        run('pm2', ['save', '--force']);
      } catch { /* 原始错误保留并上报。 */ }
      console.error(`切换失败，服务已尝试停止。请检查 shared/logs；数据没有自动回滚。\n升级前快照：${backup || '首次初始化，无旧库'}\n上一版：${previous || '无'}`);
    } else if (stopped) {
      run('pm2', ['restart', 'isg-weekly']);
    }
    throw error;
  } finally { fs.rmdirSync(lock); }
}

if (require.main === module) {
  Promise.resolve().then(() => {
    if (process.platform !== 'linux') throw new Error('发布命令在 Linux VPS 执行；本地只需提交代码并推送版本标签。');
    return deploy(parseArgs(process.argv.slice(2)));
  }).catch(error => { console.error(error.message); process.exitCode = 1; });
}

module.exports = { parseArgs, snapshot, health, smoke, ecosystem, deploy };
