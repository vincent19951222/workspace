'use strict';
/* 信息系统组周报看板服务 · 入口（零依赖，Node >= 22.13） */

const http = require('node:http');
const path = require('node:path');
const fs = require('node:fs');

const cfg = JSON.parse(fs.readFileSync(process.env.ISG_CONFIG || path.join(__dirname, 'config.json'), 'utf8'));
const { openDb } = require('./src/db');
const { seedIfEmpty } = require('./src/seed');
const { buildRouter } = require('./src/api');
const { serveStatic, sendJson, parseCookies } = require('./src/util');
const scheduler = require('./src/scheduler');

const db = openDb(path.resolve(__dirname, cfg.dataDir));
seedIfEmpty(db, cfg);
const router = buildRouter(db, cfg);
scheduler.start(db, cfg);

/* 静态目录：优先 config.webDir（二期 React 构建产物）；目录或其 index.html 缺失时回退 public/（一期旧前端，可随时回退） */
const webDirCfg = cfg.webDir ? path.resolve(__dirname, cfg.webDir) : null;
const PUBLIC_DIR = (webDirCfg && fs.existsSync(path.join(webDirCfg, 'index.html')))
  ? webDirCfg
  : path.join(__dirname, 'public');

const server = http.createServer(async (req, res) => {
  const url = new URL(req.url, 'http://localhost');
  const started = Date.now();
  const ctx = {
    req, res, url, db,
    params: {},
    cookies: parseCookies(req),
    ip: (req.headers['x-forwarded-for'] || '').split(',')[0].trim() || req.socket.remoteAddress || '?'
  };

  try {
    if (url.pathname === '/api/health') {
      sendJson(res, 200, { ok: true, version: require('./package.json').version, time: new Date().toISOString() });
      return;
    }
    if (url.pathname.startsWith('/api/')) {
      const matched = router.match(req.method, url.pathname);
      if (!matched) throw Object.assign(new Error('接口不存在'), { statusCode: 404 });
      ctx.params = matched.params;
      await matched.handler(ctx);
      return;
    }
    if (req.method === 'GET' && serveStatic(req, res, PUBLIC_DIR, url.pathname)) return;
    res.writeHead(404, { 'Content-Type': 'text/plain; charset=utf-8' });
    res.end('Not Found');
  } catch (err) {
    const status = err.statusCode || 500;
    if (status >= 500) console.error(`[${req.method} ${url.pathname}]`, err);
    if (!res.headersSent) {
      sendJson(res, status, { error: err.message || '服务器内部错误', code: err.code, existing_item_id: err.existing_item_id });
    } else {
      res.end();
    }
  } finally {
    console.log(`${new Date().toISOString()} ${ctx.ip} ${req.method} ${url.pathname} ${res.statusCode} ${Date.now() - started}ms`);
  }
});

server.listen(cfg.port, cfg.host, () => {
  console.log(`信息系统组周报看板已启动：http://${cfg.host}:${cfg.port} （数据目录 ${path.resolve(__dirname, cfg.dataDir)}/）`);
  console.log(`初始账号：李晓风 / 文品 / 刘志鹏 / 陈珈佑，初始密码见 config.json（首次登录强制修改）`);
});

process.on('SIGINT', () => { console.log('收到 SIGINT，退出'); process.exit(0); });
process.on('SIGTERM', () => { console.log('收到 SIGTERM，退出'); process.exit(0); });
