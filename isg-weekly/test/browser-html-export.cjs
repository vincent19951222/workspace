/* HTML 导出验收：模拟 API + 构建产物 + 临时文件，不读写真实成员数据。 */
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const os = require('node:os');
const http = require('node:http');
const { pathToFileURL } = require('node:url');
const { chromium } = require(process.env.ISG_PLAYWRIGHT_PATH || 'playwright');

(async () => {
  const dist = path.resolve(__dirname, '../web/dist');
  const temporary = fs.mkdtempSync(path.join(os.tmpdir(), 'isg-html-export-'));
  const week = { id: 2, label: '2026.9.28', date_anchor: '2026-09-28' };
  const newer = { id: 3, label: '2026.10.5', date_anchor: '2026-10-05' };
  const users = [{ id: 1, name: '李晓风' }, { id: 2, name: '文品' }, { id: 3, name: '刘志鹏' }, { id: 4, name: '陈珈佑' }];
  const cats = [{ id: 1, name: '质量&需求管理', color: '#BE3455' }, { id: 2, name: '技术支持', color: '#2563eb' }];
  const unsafe = `特殊字符 <>&"' </script><script>window.__injected = true</script><img src="https://example.invalid/x" onerror="window.__injected = true">`;
  const long = '完整进展第一行\n  保留缩进的第二行\n' + '长内容验收'.repeat(240) + '\n' + 'Unbroken'.repeat(80);
  const item = (id, user_id, extras) => ({ id, task_id: id, user_id, cat_id: 1, title: '验收事项', done: long, status: '进行中', progress: null, block: '', next: '', sort_order: id, updated_at: '2026-09-30T02:30:00Z', ...extras });
  const members = users.map(u => ({ ...u, summary: '', summary_updated_at: null, filled: false, count: 0, items: [] }));
  members[0].summary = '已保存总述';
  members[0].items = [item(11, 1, { title: unsafe, status: '停滞', block: '需要协助\n' + unsafe, next: '下周完成验证', progress: null }), item(12, 1, { title: '已完成但保留卡点', status: '已完成', block: '仍需关注的风险', progress: 100 })];
  members[0].drafts = [item(99, 1, { title: '禁止导出的历史草稿', done: '' })];
  members[1].items = [item(21, 2, { title: '零百分比事项', progress: 0, cat_id: 2 })];
  members[2].summary = '仅有总述的成员';
  for (const m of members) { m.count = m.items.length; m.filled = m.count > 0; }
  const attention = members[0].items.map(it => ({ id: it.id, user_id: 1, user_name: '李晓风', cat_id: 1, cat_name: cats[0].name, title: it.title, status: it.status, block: it.block }));
  const board = { week, cats, members, stats: { totalMembers: 4, filledMembers: 2, itemCount: 3, statusCounts: { 进行中: 1, 已完成: 1, 停滞: 1 }, blockedCount: 2, byCategory: cats.map((c, i) => ({ ...c, count: i ? 1 : 2 })), attention } };
  const emptyBoard = { week: newer, cats, members: users.map(u => ({ ...u, summary: '', items: [], count: 0, filled: false, summary_updated_at: null })), stats: { totalMembers: 4, filledMembers: 0, itemCount: 0, statusCounts: {}, blockedCount: 0, byCategory: [], attention: [] } };
  const contentTypes = { '.html': 'text/html', '.js': 'text/javascript', '.css': 'text/css', '.woff2': 'font/woff2' };
  const server = http.createServer((req, res) => {
    const url = new URL(req.url, 'http://localhost');
    const filename = url.pathname === '/report.html' ? path.join(temporary, 'report.html') : path.resolve(dist, '.' + decodeURIComponent(url.pathname === '/' ? '/index.html' : url.pathname));
    if (url.pathname !== '/report.html' && !filename.startsWith(dist + path.sep)) { res.writeHead(403); res.end(); return; }
    if (!fs.existsSync(filename) || !fs.statSync(filename).isFile()) { res.writeHead(404); res.end(); return; }
    res.writeHead(200, { 'Content-Type': `${contentTypes[path.extname(filename)] || 'application/octet-stream'}; charset=utf-8` });
    fs.createReadStream(filename).pipe(res);
  });
  await new Promise(resolve => server.listen(0, '127.0.0.1', resolve));
  const base = `http://127.0.0.1:${server.address().port}`;
  let browser;
  const checks = [];
  const pass = name => { checks.push(name); console.log('PASS ' + name); };
  try {
    browser = await chromium.launch({ channel: 'chrome', headless: true });
    const context = await browser.newContext({ acceptDownloads: true, viewport: { width: 1440, height: 1000 } });
    let page = await context.newPage();
    page.setDefaultTimeout(10000);
    const errors = []; page.on('pageerror', e => errors.push(String(e)));
    let calls = 0, failure = false, gate = null;
    await context.route('**/api/**', async route => {
      const pathname = new URL(route.request().url()).pathname;
      if (pathname === '/api/bootstrap') return route.fulfill({ json: { me: { ...users[0], mustChange: false, canManageMembers: true }, users, cats, weeks: [newer, week] } });
      calls++;
      if (gate) await gate.promise;
      if (failure) return route.fulfill({ status: 500, json: { error: '模拟数据读取失败' } });
      return route.fulfill({ json: pathname.includes('/3/') ? emptyBoard : board });
    });
    const exportButton = () => page.getByRole('button', { name: '导出', exact: true });
    const selectExport = async () => {
      await exportButton().click();
      await page.getByRole('menuitem', { name: '当前周完整汇报 HTML', exact: true }).click();
    };
    const downloadReport = async () => {
      const pending = page.waitForEvent('download');
      await selectExport();
      const download = await pending;
      const filename = path.join(temporary, 'report.html');
      await download.saveAs(filename);
      return { download, filename, html: fs.readFileSync(filename, 'utf8') };
    };
    await page.goto(`${base}/#/w/2/all`);
    await page.getByRole('heading', { name: '小组工作看板', exact: true }).waitFor();
    const overview = page.getByRole('region', { name: '成员周报', exact: true });
    assert.ok((await overview.innerText()).includes('已保存总述'));
    assert.deepEqual(await overview.getByRole('button').evaluateAll(nodes => nodes.map(node => node.getAttribute('aria-label'))), ['查看文品的周报', '查看刘志鹏的周报', '查看陈珈佑的周报', '查看李晓风的周报']);
    for (const width of [1440, 986, 390, 320]) {
      await page.setViewportSize({ width, height: 900 });
      const memberButton = overview.getByRole('button', { name: '查看文品的周报', exact: true });
      const bounds = await memberButton.boundingBox();
      assert.ok(bounds.x >= 0 && bounds.x + bounds.width <= width);
      await overview.screenshot({ path: path.join(temporary, `website-overview-${width}.png`) });
      await memberButton.click();
      assert.equal(new URL(page.url()).hash, '#/w/2/2');
      await page.getByRole('heading', { name: '文品', exact: true }).waitFor();
      await page.getByRole('navigation', { name: '周报视图' }).getByRole('button', { name: '小组看板', exact: true }).click();
      await overview.waitFor();
    }
    pass('网站成员概览独立于导出栏目，四种宽度点击均进入所选周的正确成员页面');
    board.members[1].items[0].done = '导出前刚保存的最新进展\n' + long;
    const initialCalls = calls;
    let result = await downloadReport();
    assert.equal(calls, initialCalls + 1);
    assert.equal(result.download.suggestedFilename(), '信息系统组周报-2026.9.28.html');
    assert.ok(result.html.includes('导出前刚保存的最新进展'));
    assert.ok(result.html.includes('data:font/woff2;base64,'));
    assert.equal((result.html.match(/data:font\/woff2;base64,/g) || []).length, 4);
    assert.ok(!result.html.includes('禁止导出的历史草稿'));
    assert.ok(!result.html.includes('/api/'));
    pass('历史周全员导出读取最新保存数据，内嵌四种字体，不导出草稿');

    await page.getByRole('navigation', { name: '周报视图' }).getByRole('button', { name: '李晓风' }).click();
    await page.getByRole('button', { name: '补录／修改', exact: true }).click();
    await page.getByLabel('本周总述', { exact: true }).fill('不能导出的未保存输入');
    assert.equal(await exportButton().count(), 1);
    result = await downloadReport();
    assert.ok(!result.html.includes('不能导出的未保存输入'));
    assert.equal(await page.getByLabel('本周总述', { exact: true }).inputValue(), '不能导出的未保存输入');
    assert.equal(await page.getByRole('alertdialog').count(), 0);
    pass('个人编辑页统一入口导出全员内容，保留未保存输入且不弹离开确认');

    let downloadCount = 0; page.on('download', () => downloadCount++);
    failure = true;
    await selectExport();
    await page.getByText('导出失败：模拟数据读取失败', { exact: true }).waitFor();
    assert.equal(downloadCount, 0);
    failure = false;
    const retryDownload = page.waitForEvent('download');
    await page.getByRole('button', { name: '重试', exact: true }).click();
    await (await retryDownload).saveAs(path.join(temporary, 'retry.html'));
    pass('API 失败不下载旧数据，提示重试并恢复成功');

    await context.clearCookies();
    await page.close();
    page = await context.newPage();
    page.setDefaultTimeout(10000);
    page.on('pageerror', e => errors.push(String(e)));
    page.on('download', () => downloadCount++);
    await page.goto(`${base}/#/w/2/all`);
    await page.getByRole('heading', { name: '小组工作看板', exact: true }).waitFor();
    let release; gate = { promise: new Promise(resolve => { release = resolve; }) };
    const lockedDownload = page.waitForEvent('download');
    await selectExport();
    assert.equal(await page.getByRole('button', { name: '导出中…', exact: true }).isDisabled(), true);
    const progressPanel = page.getByRole('region', { name: 'HTML 导出进度' });
    await progressPanel.getByText('正在读取全员最新已保存数据…', { exact: true }).waitFor();
    assert.equal(await progressPanel.getByRole('progressbar').getAttribute('value'), '0');
    for (const width of [1440, 986, 390, 320]) {
      await page.setViewportSize({ width, height: 900 });
      const bounds = await progressPanel.boundingBox();
      assert.ok(bounds.x >= 0 && bounds.x + bounds.width <= width);
      await page.screenshot({ path: path.join(temporary, `export-progress-${width}.png`) });
    }
    await page.getByRole('button', { name: '下一周', exact: true }).click();
    const previousCalls = calls;
    release(); gate = null;
    const locked = await lockedDownload;
    assert.equal(locked.suggestedFilename(), '信息系统组周报-2026.9.28.html');
    await progressPanel.getByText('HTML 已生成', { exact: true }).waitFor();
    assert.equal(await progressPanel.getByRole('progressbar').getAttribute('value'), '4');
    await page.getByRole('button', { name: '关闭导出进度', exact: true }).click();
    assert.equal(await progressPanel.count(), 0);
    assert.equal(calls, previousCalls);
    await page.getByRole('heading', { name: '小组工作看板', exact: true }).waitFor();
    pass('实际步骤进度面板适配四种宽度；导出禁止重复点击、锁定周次，成功可关闭');

    const empty = await downloadReport();
    assert.ok(empty.html.includes('本周暂无事项'));
    assert.ok(empty.html.includes('2026.10.5'));
    const emptyFilename = path.join(temporary, 'empty.html');
    await empty.download.saveAs(emptyFilename);
    // 后续独立文件验证使用含长文、风险和空成员的样例。
    fs.writeFileSync(path.join(temporary, 'report.html'), result.html);
    pass('空周导出保留全员与空状态');

    await context.route('**/fonts/*.woff2', route => route.fulfill({ status: 503, body: '字体暂不可用' }));
    const fontFailureDownloads = downloadCount;
    await selectExport();
    await page.getByText('导出失败：字体读取失败（503），请重试', { exact: true }).waitFor();
    assert.equal(downloadCount, fontFailureDownloads);
    await context.unroute('**/fonts/*.woff2');
    pass('字体加载失败不下载不完整文件');

    let releaseFont;
    const fontGate = new Promise(resolve => { releaseFont = resolve; });
    await context.route('**/fonts/*.woff2', async route => {
      if (route.request().url().includes('-700-')) await fontGate;
      await route.continue();
    });
    const fontDownload = page.waitForEvent('download');
    await selectExport();
    await progressPanel.getByText('正在嵌入字体（3 / 4）…', { exact: true }).waitFor();
    assert.equal(await progressPanel.getByRole('progressbar').getAttribute('value'), '1');
    releaseFont();
    await fontDownload;
    await progressPanel.getByText('HTML 已生成', { exact: true }).waitFor();
    await context.unroute('**/fonts/*.woff2');
    pass('字体阶段按实际嵌入数量推进，等待最后一种字体成功后才完成下载');

    for (const protocol of ['file', 'http']) {
      const offline = await browser.newContext({ viewport: { width: 1440, height: 1000 } });
      const report = await offline.newPage();
      const requests = [], reportErrors = [];
      report.on('request', req => requests.push(req.url()));
      report.on('pageerror', error => reportErrors.push(String(error)));
      const reportUrl = protocol === 'file' ? pathToFileURL(path.join(temporary, 'report.html')).href : `${base}/report.html`;
      if (protocol === 'file') await offline.setOffline(true);
      await report.goto(reportUrl);
      await offline.setOffline(true);
      await report.evaluate(() => document.fonts.ready);
      assert.equal(await report.evaluate(() => window.__injected), undefined);
      assert.equal(await report.locator('script').count(), 1);
      assert.equal(await report.locator('img').count(), 1);
      const logo = report.getByRole('img', { name: 'Mindray 迈瑞', exact: true });
      assert.ok((await logo.getAttribute('src')).startsWith('data:image/png;base64,'));
      assert.equal(await logo.evaluate(img => img.complete && img.naturalWidth > 0), true);
      assert.equal(await report.locator('article[id^="member-"]').count(), 4);
      assert.deepEqual(await report.locator('article[id^="member-"] > header h1').allTextContents(), ['文品', '刘志鹏', '陈珈佑', '李晓风']);
      assert.equal(await report.getByRole('heading', { name: '全员工作总结', exact: true }).count(), 0);
      assert.equal(await report.locator('#group-report').isVisible(), true);
      assert.equal(await report.locator('article[id^="member-"]').evaluateAll(nodes => nodes.filter(node => getComputedStyle(node).display !== 'none').length), 0);
      assert.equal(await report.locator('#item-11 h5').textContent(), cats[0].name + unsafe);
      assert.ok((await report.locator('#item-21').innerText()).includes(long));
      assert.ok((await report.locator('#item-21').innerText()).includes('0%'));
      assert.ok(!(await report.locator('#item-11').innerText()).includes('0%'));
      assert.ok((await report.locator('#item-12').innerText()).includes('100%'));
      assert.ok((await report.locator('#member-3').innerText()).includes('仅有总述的成员'));
      assert.ok((await report.locator('#member-4').innerText()).includes('本周尚无汇报事项'));
      assert.equal(await report.locator('#member-4').getByText('本周总述', { exact: true }).count(), 0);
      assert.equal(await report.getByRole('button').count(), 0);
      const fonts = await report.evaluate(() => [...document.fonts].map(f => ({ weight: f.weight, status: f.status })));
      assert.deepEqual(fonts.map(f => f.weight).sort(), ['400', '500', '600', '700']);
      assert.ok(fonts.every(f => f.status === 'loaded'));
      for (const member of users) {
        await report.getByRole('navigation', { name: '汇报目录' }).getByRole('link', { name: member.name, exact: true }).click();
        assert.equal(await report.locator(`#member-${member.id}`).isVisible(), true);
        assert.equal(await report.locator('#group-report').isVisible(), false);
        assert.equal(await report.locator('article[id^="member-"]').evaluateAll(nodes => nodes.filter(node => getComputedStyle(node).display !== 'none').length), 1);
        assert.equal(await report.getByRole('heading', { name: member.name, exact: true }).isVisible(), true);
      }
      await report.getByRole('navigation').getByRole('link', { name: '小组统计', exact: true }).click();
      for (const width of [1440, 986, 390, 320]) {
        await report.setViewportSize({ width, height: 900 });
        assert.ok(await report.evaluate(() => document.documentElement.scrollWidth <= innerWidth), `overflow at ${width}`);
        const summary = report.locator('#statistics summary');
        await summary.focus(); await report.keyboard.press('Enter');
        assert.equal(await report.locator('#statistics').evaluate(el => el.open), false);
        await report.keyboard.press('Enter');
        assert.equal(await report.locator('#statistics').evaluate(el => el.open), true);
        await report.getByRole('navigation', { name: '汇报目录' }).getByRole('link', { name: '李晓风', exact: true }).click();
        assert.equal(new URL(report.url()).hash, '#member-1');
        assert.equal(await report.locator('#group-report').isVisible(), false);
        await report.screenshot({ path: path.join(temporary, `${protocol}-member-${width}.png`) });
        await report.getByRole('navigation').getByRole('link', { name: '小组统计', exact: true }).click();
        await report.locator('#attention a').first().click();
        assert.equal(new URL(report.url()).hash, '#item-11');
        assert.equal(await report.locator('#member-1').isVisible(), true);
        assert.equal(await report.locator('#group-report').isVisible(), false);
        assert.equal(await report.getByRole('navigation').getByRole('link', { name: '李晓风', exact: true }).getAttribute('aria-current'), 'location');
        assert.equal(await report.evaluate(() => document.activeElement.id), 'item-11');
        await report.goBack();
        assert.equal(await report.locator('#group-report').isVisible(), true);
        await report.evaluate(() => { location.hash = ''; window.scrollTo(0, 0); });
        await report.screenshot({ path: path.join(temporary, `${protocol}-${width}.png`) });
      }
      assert.deepEqual(reportErrors, []);
      assert.deepEqual(requests.filter(url => !url.startsWith('data:')), [reportUrl]);
      await offline.close();
      pass(`${protocol} 断网分栏阅读：统计不汇总周报，姓名独立栏目、风险定位与返回、完整数据和字体、四种尺寸正常，无外部请求`);
    }
    const noJs = await browser.newContext({ javaScriptEnabled: false, offline: true });
    const staticPage = await noJs.newPage();
    await staticPage.goto(pathToFileURL(path.join(temporary, 'report.html')).href);
    assert.equal(await staticPage.locator('article[id^="member-"]').count(), 4);
    assert.equal(await staticPage.locator('#member-2').isVisible(), false);
    await staticPage.getByRole('navigation').getByRole('link', { name: '文品', exact: true }).click();
    assert.equal(new URL(staticPage.url()).hash, '#member-2');
    assert.equal(await staticPage.locator('#member-2').isVisible(), true);
    assert.equal(await staticPage.locator('#group-report').isVisible(), false);
    await staticPage.getByRole('navigation').getByRole('link', { name: '小组统计', exact: true }).click();
    await staticPage.locator('#statistics summary').click();
    assert.equal(await staticPage.locator('#statistics').evaluate(el => el.open), false);
    await noJs.close();
    pass('禁用 JS 仍能按姓名切换独立栏目、阅读完整内容与折叠统计');
    assert.deepEqual(errors, []);
    fs.writeFileSync(path.join(temporary, 'verification.json'), JSON.stringify({ checks, passed: true }, null, 2));
    console.log(`HTML 导出验收 ${checks.length} 项通过；文件与截图：${temporary}`);
  } finally {
    await browser?.close();
    await new Promise(resolve => server.close(resolve));
  }
})().catch(error => { console.error(error); process.exitCode = 1; });
