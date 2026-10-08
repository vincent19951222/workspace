/* 0.1.0 行为回归：临时 SQLite / 两个独立会话 / 服务重启。 */
import assert from 'node:assert/strict';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import net from 'node:net';
import { spawn } from 'node:child_process';
import { once } from 'node:events';
import { DatabaseSync } from 'node:sqlite';
import { fileURLToPath } from 'node:url';
import { openDb } from '../src/db.js';
import { createWeek } from '../src/weeks.js';

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
const temporary = fs.mkdtempSync(path.join(os.tmpdir(), 'isg-v010-'));
let passed = 0;
function check(name, fn) { fn(); passed++; console.log(`PASS ${name}`); }

// 模拟已经完成一期迁移、尚无 task_id 的库。
const legacyDir = path.join(temporary, 'legacy');
let db = openDb(legacyDir);
db.prepare("INSERT INTO users(name,password_hash,salt,must_change) VALUES('测试成员','hash','salt',0)").run();
db.prepare("INSERT INTO categories(name,color) VALUES('测试类目','#111111')").run();
const oldWeek = { id: createWeek(db, '2020-01-06') };
db.exec('DROP INDEX idx_items_task_week; ALTER TABLE items DROP COLUMN task_id; DROP TABLE tasks;');
db.prepare("DELETE FROM meta WHERE key='tasks_v010'").run();
const insertOld = db.prepare('INSERT INTO items(week_id,user_id,cat_id,title,done,created_at,updated_at) VALUES(?,1,1,?,?,?,?)');
insertOld.run(oldWeek.id, '同名工作', '旧内容\n第二行', '2020-01-07 12:00:00', '2020-01-07T04:00:00.000Z');
insertOld.run(oldWeek.id, '同名工作', '', '2020-01-08 12:00:00', null);
const before = db.prepare('SELECT * FROM items ORDER BY id').all().map(row => ({ ...row }));
db.close();
db = openDb(legacyDir);
const after = db.prepare('SELECT * FROM items ORDER BY id').all();
check('迁移保留 ID、内容、时间和无效历史记录', () => assert.deepEqual(after.map(({ task_id, ...row }) => row), before));
check('同名旧记录逐条建立独立身份', () => { assert.ok(after.every(row => row.task_id)); assert.notEqual(after[0].task_id, after[1].task_id); });
check('身份归属及创建时间完整', () => assert.deepEqual(db.prepare('SELECT user_id,created_at FROM tasks ORDER BY id').all().map(row => ({ ...row })), before.map(row => ({ user_id: row.user_id, created_at: row.created_at }))));
check('迁移后外键完整', () => assert.deepEqual(db.prepare('PRAGMA foreign_key_check').all(), []));
db.close();
db = openDb(legacyDir);
check('重复启动迁移幂等', () => assert.deepEqual(db.prepare('SELECT * FROM items ORDER BY id').all(), after));
db.close();

// 不合法的旧外键使迁移失败时，新增表、列和版本标记全部回滚。
const brokenDir = path.join(temporary, 'rollback');
db = openDb(brokenDir);
db.exec("DROP INDEX idx_items_task_week; ALTER TABLE items DROP COLUMN task_id; DROP TABLE tasks; DELETE FROM meta WHERE key='tasks_v010'; PRAGMA foreign_keys=OFF;");
db.prepare("INSERT INTO items(week_id,user_id,cat_id,title,done) VALUES(999,999,999,'旧坏数据','原内容')").run();
db.close();
check('迁移遇到坏外键明确失败', () => assert.throws(() => openDb(brokenDir), /FOREIGN KEY/));
db = new DatabaseSync(path.join(brokenDir, 'isg.db'));
check('失败迁移原子回滚结构和版本标记', () => {
  assert.ok(!db.prepare('PRAGMA table_info(items)').all().some(col => col.name === 'task_id'));
  assert.ok(!db.prepare("SELECT 1 FROM sqlite_master WHERE name='tasks'").get());
  assert.ok(!db.prepare("SELECT 1 FROM meta WHERE key='tasks_v010'").get());
  assert.equal(db.prepare('SELECT done FROM items').get().done, '原内容');
});
db.close();

const port = await new Promise(resolve => {
  const listener = net.createServer();
  listener.listen(0, '127.0.0.1', () => { const result = listener.address().port; listener.close(() => resolve(result)); });
});
const config = path.join(temporary, 'config.json');
const dataDir = path.join(temporary, 'data');
fs.writeFileSync(config, JSON.stringify({ port, host: '127.0.0.1', dataDir, initialPassword: '0000', sessionDays: 30, backupKeep: 3, backupHour: 3, minPasswordLength: 4, loginMaxFails: 10, loginBlockMinutes: 15 }));
let server;
let log = '';
async function start() {
  server = spawn(process.execPath, [path.join(root, 'server.js')], { cwd: root, env: { ...process.env, ISG_CONFIG: config }, stdio: ['ignore', 'pipe', 'pipe'] });
  server.stdout.on('data', data => { log += data }); server.stderr.on('data', data => { log += data });
  for (let i = 0; i < 100; i++) {
    try { if ((await fetch(`http://127.0.0.1:${port}/api/health`)).ok) return; } catch {}
    if (server.exitCode !== null) throw new Error(log);
    await new Promise(resolve => setTimeout(resolve, 100));
  }
  throw new Error('服务未就绪：' + log);
}
async function stop() {
  if (server && server.exitCode === null) { const exited = once(server, 'exit'); server.kill(); await exited; }
}
async function request(url, cookie, method = 'GET', body) {
  const response = await fetch(`http://127.0.0.1:${port}${url}`, { method, headers: { ...(cookie ? { cookie } : {}), ...(body ? { 'Content-Type': 'application/json' } : {}) }, ...(body ? { body: JSON.stringify(body) } : {}) });
  return { status: response.status, body: await response.json(), headers: response.headers };
}
try {
  await start();
  const a = await request('/api/login', null, 'POST', { name: '刘志鹏', password: '0000' });
  const b = await request('/api/login', null, 'POST', { name: '文品', password: '0000' });
  const cookieA = a.headers.get('set-cookie').split(';')[0];
  const cookieB = b.headers.get('set-cookie').split(';')[0];
  await request('/api/me/password', cookieA, 'POST', { oldPassword: '0000', newPassword: 'test-a-1234' });
  await request('/api/me/password', cookieB, 'POST', { oldPassword: '0000', newPassword: 'test-b-1234' });
  const bootstrap = (await request('/api/bootstrap', cookieA)).body;
  const cat = bootstrap.cats[0].id;
  db = openDb(dataDir);
  check('新库种子记录全部有身份', () => assert.equal(db.prepare('SELECT COUNT(*) n FROM items WHERE task_id IS NULL').get().n, 0));
  const weeks = ['2030-01-07', '2030-01-14', '2030-01-21', '2030-01-28', '2030-02-04'].map(date => ({ id: createWeek(db, date) }));
  const getBoard = async (week, cookie = cookieB) => (await request(`/api/weeks/${week.id}/board`, cookie)).body;
  const candidates = async week => (await request(`/api/weeks/${week.id}/continuations`, cookieA)).body.tasks;
  const create = (week, fields = {}, cookie = cookieA) => request('/api/items', cookie, 'POST', { weekId: week.id, cat_id: cat, title: '跨周项目', done: '本周新进展', ...fields });
  const one = await create(weeks[0], { progress: 20 });
  check('新增身份与周记录一起保存', () => { assert.equal(one.status, 200); assert.ok(one.body.task_id); });
  const task = one.body.task_id;
  const firstBoard = await getBoard(weeks[0]);
  check('B 刷新读取 A 的最新记录与统一统计', () => { assert.equal(firstBoard.stats.itemCount, 1); assert.equal(firstBoard.members.find(m => m.id === a.body.user.id).items[0].task_id, task); });
  const firstCandidates = await candidates(weeks[1]);
  check('未保存候选不进入本周统计', () => assert.ok(firstCandidates.some(row => row.task_id === task && row.current_item_id === null)));
  check('空白新周不复制进展', () => assert.equal(db.prepare('SELECT COUNT(*) n FROM items WHERE week_id=?').get(weeks[1].id).n, 0));
  const two = await create(weeks[1], { task_id: task, progress: 60, done: '第二周进展' });
  const duplicate = await create(weeks[1], { task_id: task });
  check('本周重复续写返回 409 和已有 ID', () => { assert.equal(duplicate.status, 409); assert.equal(duplicate.body.existing_item_id, two.body.id); });
  const taskCount = db.prepare('SELECT COUNT(*) n FROM tasks').get().n;
  const invalid = await create(weeks[1], { done: '' });
  check('失败的新增不会遗留任务身份', () => { assert.equal(invalid.status, 400); assert.equal(db.prepare('SELECT COUNT(*) n FROM tasks').get().n, taskCount); });
  const secondCandidates = await candidates(weeks[1]);
  check('候选提示已有本周记录', () => assert.equal(secondCandidates.find(row => row.task_id === task).current_item_id, two.body.id));
  const foreign = await create(weeks[2], { task_id: task }, cookieB);
  check('跨用户续写返回 403', () => assert.equal(foreign.status, 403));
  const changeIdentity = await request(`/api/items/${two.body.id}`, cookieA, 'PUT', { task_id: task + 1 });
  check('修改已有记录不接受 task_id', () => assert.equal(changeIdentity.status, 400));
  const three = await create(weeks[2], { task_id: task, status: '已完成', progress: 90, done: '第三周完成' });
  check('连续三周复用身份并保留各周内容', () => { assert.equal(three.status, 200); const records = db.prepare('SELECT task_id,done,progress,status FROM items WHERE task_id=? ORDER BY week_id').all(task); assert.deepEqual(records.map(row => row.progress), [20, 60, 100]); assert.equal(records[0].done, '本周新进展'); });
  const finishedCandidates = await candidates(weeks[3]);
  check('完成后候选列表排除该身份', () => assert.ok(!finishedCandidates.some(row => row.task_id === task)));
  await request(`/api/items/${one.body.id}`, cookieA, 'PUT', { status: '停滞', block: '历史补改' });
  const afterCorrection = await candidates(weeks[3]);
  check('补改早期周报不改变后续完成状态', () => assert.ok(!afterCorrection.some(row => row.task_id === task)));
  const asOfSecond = await candidates(weeks[1]);
  check('历史候选不受未来周完成影响', () => assert.equal(asOfSecond.find(row => row.task_id === task).source_item.done, '第二周进展'));
  const gap = await create(weeks[0], { title: '间隔续写' });
  const gapTask = gap.body.task_id;
  const gapCandidates = await candidates(weeks[2]);
  check('中间跳过一周仍可续写', () => assert.equal(gapCandidates.find(row => row.task_id === gapTask).source_week.id, weeks[0].id));
  await create(weeks[2], { task_id: gapTask, title: '间隔续写', done: '跨过空白周的新进展' });
  const reopened = await create(weeks[3], { task_id: task, status: '进行中', done: '主动重新继续已完成事项' });
  check('已完成事项可以主动继续且不修改旧记录', () => { assert.equal(reopened.status, 200); assert.equal(db.prepare('SELECT status FROM items WHERE id=?').get(three.body.id).status, '已完成'); });
  const denied = await request(`/api/items/${one.body.id}`, cookieB, 'DELETE');
  check('B 无法删除 A 的记录', () => assert.equal(denied.status, 403));
  const edited = await request(`/api/items/${gap.body.id}`, cookieA, 'PUT', { title: '修改后的标题' });
  assert.equal(edited.status, 200);
  const ordered = await request(`/api/weeks/${weeks[0].id}/items/order`, cookieA, 'PUT', { ids: [gap.body.id, one.body.id] });
  const sorted = await getBoard(weeks[0]);
  check('排序后 B 获取最新顺序与修改内容', () => { assert.equal(ordered.status, 200); const items = sorted.members.find(m => m.id === a.body.user.id).items; assert.deepEqual(items.map(row => row.id), [gap.body.id, one.body.id]); assert.equal(items[0].title, '修改后的标题'); });
  await request(`/api/items/${gap.body.id}`, cookieA, 'DELETE');
  const removed = await getBoard(weeks[0]);
  check('删除后 B 获取最新统计', () => assert.equal(removed.stats.itemCount, 1));
  await request(`/api/weeks/${weeks[1].id}/entry`, cookieA, 'PUT', { summary: '第二周总述' });
  await request(`/api/weeks/${weeks[0].id}/entry`, cookieA, 'PUT', { summary: '历史补录总述' });
  check('补录总述各周互不覆盖', () => assert.equal(db.prepare('SELECT summary FROM entries WHERE week_id=? AND user_id=?').get(weeks[1].id, a.body.user.id).summary, '第二周总述'));
  check('数据库防止同周身份重复', () => assert.throws(() => db.prepare('INSERT INTO items(week_id,user_id,cat_id,task_id) VALUES(?,?,?,?)').run(weeks[1].id, a.body.user.id, cat, task), /UNIQUE/));
  check('数据库拒绝不存在的事项身份', () => assert.throws(() => db.prepare('INSERT INTO items(week_id,user_id,cat_id,task_id) VALUES(?,?,?,?)').run(weeks[4].id, a.body.user.id, cat, 999999), /FOREIGN KEY/));
  const exported = await request('/api/export', cookieA);
  check('JSON 导出同时保留身份、关联及旧字段', () => { assert.ok(exported.body.tasks.some(row => row.id === task)); assert.ok(exported.body.items.every(row => 'task_id' in row && 'seq' in row)); });
  const boardResponse = await request(`/api/weeks/${weeks[1].id}/board`, cookieB);
  check('看板响应禁止缓存', () => assert.equal(boardResponse.headers.get('cache-control'), 'no-store'));
  const durable = await getBoard(weeks[1]);
  db.close(); db = null;
  await stop(); await start();
  const restarted = await getBoard(weeks[1]);
  check('服务重启后历史内容完整', () => assert.deepEqual(restarted, durable));
  console.log(`0.1.0 回归全部通过（${passed} 项）`);
} finally {
  db?.close();
  await stop();
}
