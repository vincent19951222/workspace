/* 可选浏览器验收。需 Playwright 和本机 Chrome；所有写入仅在临时库。 */
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const os = require('node:os');
const net = require('node:net');
const { spawn } = require('node:child_process');
const { once } = require('node:events');
const { chromium } = require(process.env.ISG_PLAYWRIGHT_PATH || 'playwright');
const { openDb } = require('../src/db');
const { makePasswordRecord } = require('../src/auth');
const { createWeek, currentAnchor } = require('../src/weeks');

(async () => {
  const root = path.resolve(__dirname, '..');
  const temporary = fs.mkdtempSync(path.join(os.tmpdir(), 'isg-browser-v010-'));
  const db = openDb(temporary);
  const password = 'browser-test-only';
  for (const name of ['测试成员A', '测试成员B']) {
    const record = makePasswordRecord(password);
    db.prepare('INSERT INTO users(name,password_hash,salt,must_change) VALUES(?,?,?,0)').run(name, record.password_hash, record.salt);
  }
  db.prepare("INSERT INTO categories(name,color) VALUES('测试工作','#BE3455')").run();
  const monday = currentAnchor();
  const weeks = [-21, -14, -7, 0].map(offset => {
    const date = new Date(monday + 'T00:00:00Z'); date.setUTCDate(date.getUTCDate() + offset);
    const anchor = date.toISOString().slice(0, 10);
    const id = createWeek(db, anchor);
    return db.prepare('SELECT id,label,date_anchor FROM weeks WHERE id=?').get(id);
  });
  const current = weeks[3];
  const taskId = Number(db.prepare('INSERT INTO tasks(user_id) VALUES(1)').run().lastInsertRowid);
  const sourceId = Number(db.prepare('INSERT INTO items(week_id,user_id,cat_id,task_id,title,done,next,progress) VALUES(?,1,1,?,?,?,?,25)').run(weeks[0].id, taskId, '跨周验收事项', '上次进展，必须保留', '上次的后续计划').lastInsertRowid);
  const port = await new Promise(resolve => {
    const listener = net.createServer(); listener.listen(0, '127.0.0.1', () => { const result = listener.address().port; listener.close(() => resolve(result)); });
  });
  const base = `http://127.0.0.1:${port}`;
  const config = path.join(temporary, 'config.json');
  fs.writeFileSync(config, JSON.stringify({ port, host: '127.0.0.1', dataDir: temporary, webDir: path.join(root, 'web/dist'), sessionDays: 30, maintainers: ['测试成员A'], initialPassword: '0000', backupKeep: 3, backupHour: 3, loginMaxFails: 10, loginBlockMinutes: 15 }));
  const server = spawn(process.execPath, [path.join(root, 'server.js')], { cwd: root, env: { ...process.env, ISG_CONFIG: config }, stdio: ['ignore', 'pipe', 'pipe'] });
  let log = ''; server.stdout.on('data', data => { log += data }); server.stderr.on('data', data => { log += data });
  let browser;
  const checks = [];
  const passed = name => { checks.push(name); console.log('PASS ' + name); };
  try {
    for (let i = 0; i < 100; i++) {
      try { if ((await fetch(base + '/api/health')).ok) break; } catch {}
      if (server.exitCode !== null || i === 99) throw new Error(log);
      await new Promise(resolve => setTimeout(resolve, 100));
    }
    browser = await chromium.launch({ channel: 'chrome', headless: true });
    const contextA = await browser.newContext({ viewport: { width: 1440, height: 1000 }, permissions: ['clipboard-read', 'clipboard-write'] });
    const contextB = await browser.newContext({ viewport: { width: 390, height: 844 } });
    const a = await contextA.newPage(); const b = await contextB.newPage();
    a.setDefaultTimeout(10000); b.setDefaultTimeout(10000);
    a.setDefaultNavigationTimeout(10000); b.setDefaultNavigationTimeout(10000);
    const errors = [];
    a.on('pageerror', e => errors.push(String(e))); b.on('pageerror', e => errors.push(String(e)));
    const button = (page, name) => page.getByRole('button', { name, exact: true });
    const alert = () => a.getByRole('alertdialog');
    const waitReport = async (page, week) => {
      await page.locator('h1').filter({ hasText: '测试成员A' }).waitFor();
      await page.getByText(`${week.label} 周 · ${week.id === current.id ? '本周' : '历史周报'}`, { exact: true }).waitFor();
    };
    const entryContext = await browser.newContext({ viewport: { width: 1440, height: 1000 } });
    const entry = await entryContext.newPage();
    entry.on('pageerror', e => errors.push(String(e)));
    await entry.goto(base);
    await entry.getByLabel('姓名', { exact: true }).fill('测试成员A');
    await entry.getByLabel('密码', { exact: true }).fill(password);
    await entry.getByRole('button', { name: '登 录' }).click();
    await waitReport(entry, current);
    await button(entry, '新增事项').waitFor();
    assert.equal(new URL(entry.url()).hash, `#/w/${current.id}/1`);
    assert.equal(await entry.getByLabel('本周总述', { exact: true }).count(), 0);
    await button(entry, '添加本周概述（选填）').waitFor();
    await entry.screenshot({ path: path.join(temporary, 'default-edit-desktop.png'), fullPage: true });
    passed('普通登录直接进入我的本周编辑页，空总述默认收起');
    await entry.getByRole('button', { name: '测试成员A的账户菜单' }).click();
    await entry.getByRole('menuitem', { name: '成员管理', exact: true }).waitFor();
    await entry.keyboard.press('Escape');
    await button(entry, '新增事项').click();
    await entry.locator('#item-title').waitFor();
    assert.equal(await entry.locator('#item-progress').count(), 0);
    assert.equal(await entry.locator('#item-block').count(), 0);
    assert.equal(await entry.getByLabel('新增类目名称').count(), 0);
    await entry.setViewportSize({ width: 390, height: 844 });
    await entry.screenshot({ path: path.join(temporary, 'item-simple-mobile.png') });
    await entry.setViewportSize({ width: 1440, height: 1000 });
    await button(entry, '更多选项（进度百分比）').click();
    await entry.locator('#item-progress').fill('0');
    await button(entry, '收起更多选项').click();
    await button(entry, '更多选项（进度百分比）').click();
    assert.equal(await entry.locator('#item-progress').inputValue(), '0');
    await entry.locator('#item-status').click();
    await entry.getByRole('option', { name: '停滞', exact: true }).click();
    await entry.locator('#item-block').waitFor();
    await entry.locator('#item-title').fill('停滞事项校验');
    await entry.locator('#item-done').fill('需要协助');
    await button(entry, '保存').click();
    await entry.getByRole('alert').filter({ hasText: '必须填写卡点和风险' }).waitFor();
    await button(entry, '新增类目').click();
    await entry.getByLabel('新增类目名称').waitFor();
    for (const width of [320, 390, 768, 1440]) {
      await entry.setViewportSize({ width, height: 900 });
      assert.ok(await entry.evaluate(() => document.documentElement.scrollWidth <= document.documentElement.clientWidth), `form overflow at ${width}`);
      assert.ok(await entry.getByRole('dialog').evaluate(el => el.scrollWidth <= el.clientWidth), `dialog overflow at ${width}`);
    }
    await entry.setViewportSize({ width: 390, height: 844 });
    await entry.screenshot({ path: path.join(temporary, 'item-mobile.png'), fullPage: true });
    await button(entry, '取消').click();
    await entry.getByRole('alertdialog').getByRole('button', { name: '放弃修改', exact: true }).click();
    assert.equal(db.prepare('SELECT COUNT(*) n FROM items WHERE week_id=?').get(current.id).n, 0);
    passed('折叠字段保留输入、停滞自动展开风险且校验，表单多尺寸无横向溢出');
    await entryContext.close();
    await a.goto(`${base}/#/w/${weeks[0].id}/1`);
    await a.getByLabel('姓名', { exact: true }).fill('测试成员A');
    await a.getByLabel('密码', { exact: true }).fill(password);
    await a.getByRole('button', { name: '登 录' }).click();
    await waitReport(a, weeks[0]);
    assert.equal(new URL(a.url()).hash, `#/w/${weeks[0].id}/1`);
    assert.equal(await button(a, '补录／修改').count(), 1);
    assert.equal(await a.locator('textarea').count(), 0);
    passed('未登录分享链接登录后保留成员和历史周；历史默认阅读');
    await button(a, '导出').click();
    const download = a.waitForEvent('download');
    await a.getByRole('menuitem', { name: '当前周完整汇报 HTML', exact: true }).click();
    const reportDownload = await download;
    assert.equal(reportDownload.suggestedFilename(), `信息系统组周报-${weeks[0].label}.html`);
    const reportPath = path.join(temporary, 'weekly-report.html');
    await reportDownload.saveAs(reportPath);
    const reportHtml = fs.readFileSync(reportPath, 'utf8');
    assert.ok(reportHtml.includes('跨周验收事项'));
    assert.ok(reportHtml.includes('测试成员B'));
    assert.ok(reportHtml.includes('data:font/woff2;base64,'));
    await button(a, '关闭导出进度').click();
    passed('顶部统一导出菜单下载所选历史周的全员独立 HTML');

    await button(a, '小组看板').click();
    await button(a, '写我的本周周报').click();
    await waitReport(a, current);
    assert.equal(new URL(a.url()).hash, `#/w/${current.id}/1`);
    const summary = a.getByPlaceholder('这周主要推进什么（选填，不替代事项中的具体进展）');
    await button(a, '添加本周概述（选填）').click();
    await summary.fill('仅总述验收');
    await button(a, '返回阅读').click();
    await alert().waitFor();
    await alert().getByRole('button', { name: '继续编辑', exact: true }).click();
    assert.equal(await summary.inputValue(), '仅总述验收');
    await button(a, '返回阅读').click();
    await alert().getByRole('button', { name: '保存并返回', exact: true }).click();
    await button(a, '编辑周报').waitFor();
    assert.equal(db.prepare('SELECT summary FROM entries WHERE week_id=? AND user_id=1').get(current.id).summary, '仅总述验收');
    passed('本周填写入口与总述保存并返回／继续编辑保护');

    await contextB.request.post(base + '/api/login', { data: { name: '测试成员B', password } });
    await b.goto(`${base}/#/w/${current.id}/all`);
    await b.getByRole('heading', { name: '小组工作看板', exact: true }).waitFor();
    await b.getByText('仅总述', { exact: true }).first().waitFor();
    assert.equal(await b.locator('details').evaluate(el => el.open), true);
    assert.equal(await b.getByRole('heading', { name: '工作类目分布', exact: true }).isVisible(), true);
    await b.getByRole('button', { name: '测试成员B的账户菜单' }).click();
    assert.equal(await b.getByRole('menuitem', { name: '成员管理', exact: true }).count(), 0);
    await b.keyboard.press('Escape');
    await b.locator('summary').filter({ hasText: '查看事项统计与分布' }).focus();
    await b.keyboard.press('Enter');
    assert.equal(await b.locator('details').evaluate(el => el.open), false);
    await b.keyboard.press('Enter');
    await b.getByRole('heading', { name: '工作类目分布', exact: true }).waitFor();
    await b.evaluate(() => window.scrollTo(0, 0));
    await b.screenshot({ path: path.join(temporary, 'board-mobile.png'), fullPage: true });
    passed('看板统计默认展开且可用键盘收起，普通成员无管理入口');
    assert.ok((await b.locator('main').innerText()).includes('仅总述验收'));
    const overview = b.getByRole('region', { name: '成员周报', exact: true });
    await overview.getByRole('button', { name: '查看测试成员A的周报', exact: true }).focus();
    await b.keyboard.press('Enter');
    assert.equal(new URL(b.url()).hash, `#/w/${current.id}/1`);
    await b.getByText('仅总述验收', { exact: true }).waitFor();
    assert.equal(await button(b, '编辑周报').count(), 0);
    await button(b, '小组看板').click();
    passed('网站成员概览展示总述，支持键盘进入对应成员的所选周只读周报');

    await button(a, '编辑周报').click();
    await summary.fill('待放弃的总述');
    await button(a, '小组看板').click();
    await alert().getByRole('button', { name: '放弃修改', exact: true }).click();
    await button(a, '写我的本周周报').click();
    await waitReport(a, current);
    assert.equal(await summary.inputValue(), '仅总述验收');
    passed('成员切换放弃修改后恢复保存内容');

    await button(a, '新增事项').click();
    await a.getByLabel('标题', { exact: false }).fill('未保存的标题');
    await a.keyboard.press('Escape');
    await alert().waitFor();
    await alert().getByRole('button', { name: '继续编辑', exact: true }).click();
    assert.equal(await a.locator('#item-title').inputValue(), '未保存的标题');
    await a.keyboard.press('Escape');
    await alert().getByRole('button', { name: '放弃修改', exact: true }).click();
    await a.getByRole('dialog').waitFor({ state: 'hidden' });
    assert.equal(db.prepare('SELECT COUNT(*) n FROM items WHERE week_id=?').get(current.id).n, 0);
    passed('事项弹窗 Escape 提醒未保存，未保存不进入统计');

    await button(a, '继续已有事项').click();
    await a.getByRole('button', { name: /跨周验收事项/ }).click();
    await a.locator('#item-title').waitFor();
    assert.equal(await a.locator('#item-title').inputValue(), '跨周验收事项');
    assert.equal(await a.locator('#item-progress').inputValue(), '25');
    for (const field of ['done', 'next']) assert.equal(await a.locator('#item-' + field).inputValue(), '');
    assert.equal(await a.locator('#item-block').count(), 0);
    await button(a, '添加卡点和风险').click();
    assert.equal(await a.locator('#item-block').inputValue(), '');
    await a.locator('summary').filter({ hasText: '只读参考' }).click();
    assert.ok((await a.getByRole('dialog').innerText()).includes('上次进展，必须保留'));
    await a.locator('#item-done').fill('本周续写的进展');
    await a.route('**/api/items', route => route.request().method() === 'POST' ? route.fulfill({ status: 500, contentType: 'application/json', body: JSON.stringify({ error: '模拟保存失败' }) }) : route.continue());
    await button(a, '保存').click();
    await a.getByText('模拟保存失败', { exact: true }).waitFor();
    assert.equal(await a.locator('#item-done').inputValue(), '本周续写的进展');
    await a.unroute('**/api/items');
    await button(a, '保存').click();
    await a.getByRole('dialog').waitFor({ state: 'hidden' });
    await a.locator('.entry').filter({ hasText: '本周续写的进展' }).waitFor();
    assert.equal(db.prepare('SELECT done FROM items WHERE id=?').get(sourceId).done, '上次进展，必须保留');
    passed('跨周候选带入字段和只读参考，保存失败保留输入并可重试');
    assert.ok(!(await b.locator('main').innerText()).includes('跨周验收事项'));
    await button(b, '刷新').click();
    await b.getByText('本周事项', { exact: true }).locator('..').getByText('1', { exact: true }).waitFor();
    const latest = await (await contextB.request.get(`${base}/api/weeks/${current.id}/board`)).json();
    assert.equal(latest.stats.itemCount, 1);
    await button(b, '测试成员A').click();
    await waitReport(b, current);
    await b.locator('.entry').filter({ hasText: '跨周验收事项' }).waitFor();
    assert.equal(await button(b, '编辑周报').count(), 0);
    assert.equal(await b.locator('textarea').count(), 0);
    passed('两个独立会话：A 保存后 B 手动刷新可见，B 只读');

    await button(a, '继续已有事项').click();
    await a.getByRole('button', { name: /打开本周记录/ }).click();
    assert.equal(await a.locator('#item-done').inputValue(), '本周续写的进展');
    await button(a, '取消').click();
    await a.getByRole('dialog').waitFor({ state: 'hidden' });
    assert.equal(db.prepare('SELECT COUNT(*) n FROM items WHERE week_id=? AND task_id=?').get(current.id, taskId).n, 1);
    passed('已续写候选打开本周记录，不产生重复');

    await button(a, '新增事项').click();
    await a.locator('#item-title').fill('刷新失败验收');
    await a.locator('#item-done').fill('已保存不能提示失败未保存');
    await a.route(`**/api/weeks/${current.id}/board`, route => route.fulfill({ status: 500, contentType: 'application/json', body: JSON.stringify({ error: '模拟刷新失败' }) }));
    await button(a, '保存').click();
    await a.getByText('已保存，页面刷新失败，请点击刷新重试', { exact: true }).waitFor();
    assert.equal(db.prepare('SELECT COUNT(*) n FROM items WHERE week_id=?').get(current.id).n, 2);
    await a.unroute(`**/api/weeks/${current.id}/board`);
    await button(a, '重试刷新').click();
    await a.locator('.entry').filter({ hasText: '刷新失败验收' }).waitFor();
    passed('保存成功但刷新失败明确提示，重试刷新可恢复');

    await summary.fill('浏览器导航保护');
    await a.evaluate(id => { location.hash = `#/w/${id}/1` }, weeks[0].id);
    await alert().waitFor();
    await alert().getByRole('button', { name: '继续编辑', exact: true }).click();
    assert.equal(new URL(a.url()).hash, `#/w/${current.id}/1`);
    assert.equal(await summary.inputValue(), '浏览器导航保护');
    await button(a, '返回阅读').click();
    await alert().getByRole('button', { name: '放弃修改', exact: true }).click();
    passed('地址导航不静默丢输入，取消后保留当前周');

    // 候选加载后另一会话已经续写：接口冲突应引导打开已有记录。
    const raceResponse = await contextA.request.post(base + '/api/items', { data: { weekId: weeks[0].id, cat_id: 1, title: '冲突续写验收', done: '旧周来源' } });
    const raceSource = await raceResponse.json();
    await button(a, '编辑周报').click();
    await button(a, '继续已有事项').click();
    await a.getByRole('button', { name: /冲突续写验收/ }).click();
    await a.locator('#item-done').fill('这个会话的输入');
    const existingResponse = await contextA.request.post(base + '/api/items', { data: { weekId: current.id, task_id: raceSource.task_id, cat_id: 1, title: '冲突续写验收', done: '另一个会话已保存' } });
    assert.equal(existingResponse.status(), 200);
    await button(a, '保存').click();
    await button(a, '打开已有记录').waitFor();
    assert.equal(await a.locator('#item-done').inputValue(), '这个会话的输入');
    await button(a, '打开已有记录').click();
    await alert().getByRole('button', { name: '放弃修改', exact: true }).click();
    await a.locator('#item-done').waitFor();
    assert.equal(await a.locator('#item-done').inputValue(), '另一个会话已保存');
    await button(a, '取消').click();
    assert.equal(db.prepare('SELECT COUNT(*) n FROM items WHERE week_id=? AND task_id=?').get(current.id, raceSource.task_id).n, 1);
    await button(a, '刷新').click();
    await a.locator('.entry').filter({ hasText: '另一个会话已保存' }).waitFor();
    await button(a, '返回阅读').click();
    passed('续写 409 保留输入并能打开已有记录');

    await a.route(`**/api/weeks/${weeks[0].id}/board`, async route => { await new Promise(resolve => setTimeout(resolve, 500)); await route.continue(); });
    await a.evaluate(id => { location.hash = `#/w/${id}/1` }, weeks[0].id);
    await a.waitForRequest(request => request.url().endsWith(`/api/weeks/${weeks[0].id}/board`));
    await a.evaluate(id => { location.hash = `#/w/${id}/1` }, current.id);
    await waitReport(a, current);
    await a.waitForTimeout(650);
    assert.ok((await a.locator('main').innerText()).includes('本周续写的进展'));
    assert.ok(!(await a.locator('main').innerText()).includes('上次进展，必须保留'));
    await a.unroute(`**/api/weeks/${weeks[0].id}/board`);
    passed('快速切周乱序响应不会覆盖当前周');

    await button(a, '复制链接').click();
    assert.equal(await a.evaluate(() => navigator.clipboard.readText()), a.url());
    passed('复制链接保留周次和成员');
    await a.screenshot({ path: path.join(temporary, 'member-desktop.png'), fullPage: true });
    for (const width of [320, 390, 768, 1440]) {
      await b.setViewportSize({ width, height: 900 });
      assert.ok(await b.evaluate(() => document.documentElement.scrollWidth <= document.documentElement.clientWidth), `overflow at ${width}`);
    }
    await b.setViewportSize({ width: 390, height: 844 });
    await b.screenshot({ path: path.join(temporary, 'member-mobile.png'), fullPage: true });
    passed('桌面及 320/390/768/1440 宽度阅读无横向溢出');
    await button(a, '编辑周报').click();
    await Promise.all([
      a.waitForResponse(response => response.url().endsWith(`/api/weeks/${current.id}/board`) && response.ok()),
      a.locator('.entry').first().getByTitle('下移', { exact: true }).click(),
    ]);
    await button(b, '刷新').click();
    await b.locator('.entry').filter({ hasText: '另一个会话已保存' }).waitFor();
    assert.deepEqual(await a.locator('.entry h3').allTextContents(), await b.locator('.entry h3').allTextContents());
    passed('A 自动保存排序后 B 刷新读取相同顺序');
    await button(a, '新增事项').click();
    await a.locator('#item-title').focus();
    await a.keyboard.type('键盘输入验收');
    await a.keyboard.press('Tab');
    assert.equal(await a.evaluate(() => document.activeElement.id), 'item-done');
    await a.keyboard.press('Escape');
    await alert().getByRole('button', { name: '放弃修改', exact: true }).click();
    passed('事项字段有可访问标签并支持键盘填写、退出');

    await summary.fill('浏览器离开前的未保存内容');
    let unloadPrompt = false;
    a.once('dialog', dialog => { unloadPrompt = dialog.type() === 'beforeunload'; void dialog.dismiss() });
    await a.reload().catch(error => { assert.ok(String(error).includes('ERR_ABORTED') || String(error).includes('Timeout')); });
    assert.equal(unloadPrompt, true);
    assert.equal(await summary.inputValue(), '浏览器离开前的未保存内容');
    await button(a, '返回阅读').click();
    await alert().getByRole('button', { name: '放弃修改', exact: true }).click();
    await a.evaluate(() => history.back());
    await waitReport(a, weeks[0]);
    await a.evaluate(() => history.forward());
    await waitReport(a, current);
    await button(a, '编辑周报').click();
    passed('浏览器原生离开提示保护输入，前进后退定位正确');

    await summary.fill('会话过期仍保留输入');
    db.prepare('DELETE FROM sessions WHERE user_id=1').run();
    await button(a, '保存总述').click();
    await a.getByLabel('姓名', { exact: true }).waitFor();
    assert.equal(new URL(a.url()).hash, `#/w/${current.id}/1`);
    await a.getByLabel('姓名', { exact: true }).fill('测试成员A');
    await a.getByLabel('密码', { exact: true }).fill(password);
    await a.getByRole('button', { name: '登 录' }).click();
    await summary.waitFor();
    assert.equal(await summary.inputValue(), '会话过期仍保留输入');
    await button(a, '保存总述').click();
    await a.getByText('总述已保存', { exact: true }).waitFor();
    passed('会话过期重新登录保留目标地址及当前总述输入');

    await button(a, '新增事项').click();
    await a.locator('#item-title').fill('会话过期事项验收');
    await a.locator('#item-done').fill('重新登录后不能丢的事项内容');
    db.prepare('DELETE FROM sessions WHERE user_id=1').run();
    await button(a, '保存').click();
    await a.getByLabel('姓名', { exact: true }).fill('测试成员A');
    await a.getByLabel('密码', { exact: true }).fill(password);
    await a.getByRole('button', { name: '登 录' }).click();
    await a.locator('#item-done').waitFor();
    assert.equal(await a.locator('#item-done').inputValue(), '重新登录后不能丢的事项内容');
    await button(a, '保存').click();
    await a.getByRole('dialog').waitFor({ state: 'hidden' });
    passed('会话过期重新登录保留事项弹窗输入并可保存');
    assert.deepEqual(errors, []);
    passed('浏览器无运行时错误');
    fs.writeFileSync(path.join(temporary, 'verification.json'), JSON.stringify({ passed: true, checks }, null, 2));
    console.log(`浏览器验收 ${checks.length} 项通过；截图及报告：${temporary}`);
  } catch (error) {
    if (browser) for (const context of browser.contexts()) for (const page of context.pages()) {
      console.log('失败页面', page.url(), (await page.locator('body').innerText()).slice(-5000));
      await page.screenshot({ path: path.join(temporary, `failure-${browser.contexts().indexOf(context)}.png`), fullPage: true }).catch(() => {});
    }
    throw error;
  } finally {
    await browser?.close();
    db.close();
    if (server.exitCode === null) { const exited = once(server, 'exit'); server.kill(); await exited; }
  }
})().catch(error => { console.error(error); process.exitCode = 1 });
