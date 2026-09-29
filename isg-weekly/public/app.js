'use strict';
/* ============================================================
   信息系统组 · 周报看板 —— 前端（一期：零依赖原生 JS）
   小组看板 = 选定周统计（有效事项口径）；个人页 = 总述 + 按汇报顺序全文展示
   编辑 = 明确保存；排序 = 拖拽 / 上下移，自动保存
   ============================================================ */

/* ---------- 基础工具 ---------- */
const $ = s => document.querySelector(s);
const esc = s => String(s == null ? '' : s)
  .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
  .replace(/"/g, '&quot;');
const nl2br = s => esc(s).replace(/\n/g, '<br>');
const firstLine = s => String(s == null ? '' : s).split('\n')[0];

let toastTimer = null;
function toast(msg) {
  const t = $('#toast');
  t.textContent = msg;
  t.classList.add('show');
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => t.classList.remove('show'), 2200);
}

async function api(path, options) {
  const opt = Object.assign({ headers: {} }, options);
  if (opt.body !== undefined && typeof opt.body !== 'string') {
    opt.body = JSON.stringify(opt.body);
    opt.headers['Content-Type'] = 'application/json';
  }
  const res = await fetch(path, opt);
  let data = {};
  try { data = await res.json(); } catch { /* 空响应 */ }
  if (!res.ok) {
    const err = new Error(data.error || `请求失败（${res.status}）`);
    err.status = res.status;
    err.code = data.code;
    throw err;
  }
  return data;
}

/* ISO 时间 → 北京时间 'YYYY-MM-DD HH:mm'（旧数据无时间戳返回 ''，不伪造） */
function fmtBeijing(iso, withDate = true) {
  if (!iso) return '';
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return '';
  const p = n => String(n).padStart(2, '0');
  const parts = new Intl.DateTimeFormat('en-CA', {
    timeZone: 'Asia/Shanghai', year: 'numeric', month: '2-digit', day: '2-digit',
    hour: '2-digit', minute: '2-digit', hourCycle: 'h23'
  }).formatToParts(d);
  const g = t => parts.find(x => x.type === t)?.value || '';
  return withDate ? `${g('year')}-${g('month')}-${g('day')} ${g('hour')}:${g('minute')}` : `${g('hour')}:${g('minute')}`;
}

/* ---------- 全局状态 ---------- */
const state = {
  me: null, users: [], cats: [], weeks: [],
  weekId: null,      // 当前周
  view: 'all',       // 'all' | userId
  board: null,       // 当前周看板数据
  editMode: false,   // 个人页编辑模式（仅本人页有效）
  userMenuOpen: false
};

const STATUS_OPTS = ['进行中', '已完成', '停滞'];
const STATUS_PILL = { '进行中': 'pill-prog', '已完成': 'pill-done', '停滞': 'pill-stop' };
const pill = st => `<span class="pill ${STATUS_PILL[st] || 'pill-prog'}">${esc(st || '进行中')}</span>`;

/* ---------- 启动 ---------- */
async function boot() {
  try {
    const b = await api('/api/bootstrap');
    state.me = b.me; state.users = b.users; state.cats = b.cats; state.weeks = b.weeks;
    applyHash();
    if (!window._hashBound) { window.addEventListener('hashchange', applyHash); window._hashBound = true; }
    if (state.me.mustChange) openPasswordModal(true);
  } catch (e) {
    if (e.status === 401) { renderLogin(); return; }
    $('#app').innerHTML = `<div class="loading">服务异常：${esc(e.message)}</div>`;
  }
}

function applyHash() {
  const m = /^#\/w\/(\d+)\/(\d+|all)$/.exec(location.hash || '');
  if (m) {
    state.weekId = +m[1];
    state.view = m[2] === 'all' ? 'all' : +m[2];
  } else {
    state.weekId = state.weeks[0] ? state.weeks[0].id : null;
    state.view = 'all';
  }
  if (!state.weeks.some(w => w.id === state.weekId) && state.weeks.length) {
    state.weekId = state.weeks[0].id;
  }
  state.editMode = false;
  renderShell();
  loadBoard();
}

function setRoute(weekId, view) {
  location.hash = `#/w/${weekId}/${view === 'all' ? 'all' : view}`;
}

/* ---------- 登录页 ---------- */
function renderLogin(errorMsg) {
  document.title = '登录 · 信息系统组周报看板';
  $('#app').innerHTML = `
  <div class="login-wrap">
    <div class="login-card">
      <div class="mark">周</div>
      <h1>信息系统组 · 周报看板</h1>
      <div class="sub">请登录后继续</div>
      ${errorMsg ? `<div class="err">${esc(errorMsg)}</div>` : ''}
      <form id="loginForm">
        <div style="margin-bottom:14px;">
          <label class="f">姓名</label>
          <input type="text" id="lgName" autocomplete="username" placeholder="输入你的姓名">
        </div>
        <div style="margin-bottom:6px;">
          <label class="f">密码</label>
          <input type="password" id="lgPwd" autocomplete="current-password" placeholder="输入密码">
        </div>
        <button class="btn btn-pri" type="submit">登 录</button>
      </form>
      <div class="login-foot">内部工具 · 平等互信 · 首次登录请修改初始密码</div>
    </div>
  </div>`;
  $('#loginForm').addEventListener('submit', e => { e.preventDefault(); doLogin(); });
  $('#lgPwd').addEventListener('keydown', e => {
    if (e.key === 'Enter') { e.preventDefault(); doLogin(); }
  });
  async function doLogin() {
    const name = $('#lgName').value.trim();
    const password = $('#lgPwd').value;
    if (!name || !password) { renderLogin('请输入姓名和密码'); return; }
    try {
      await api('/api/login', { method: 'POST', body: { name, password } });
      location.hash = '';
      boot();
    } catch (err) {
      renderLogin(err.message);
    }
  }
  $('#lgName').focus();
}

/* ---------- 页面骨架 ---------- */
function renderShell() {
  const week = state.weeks.find(w => w.id === state.weekId);
  document.title = `${week ? week.label + ' 周' : '周报'} · 信息系统组周报看板`;
  $('#app').innerHTML = `
  <div class="topbar no-print">
    <div class="topbar-in">
      <div class="brand">
        <div class="mark">周</div>
        <div class="t1">信息系统组</div>
        <div class="t2">周报看板</div>
      </div>
      <div class="spacer"></div>
      <div class="week-stepper" id="weekStepper"></div>
      <div class="user-area" id="userArea"></div>
    </div>
  </div>
  <div class="tabsbar no-print">
    <div class="tabsbar-in" id="tabsRow"></div>
  </div>
  <div class="main" id="main"><div class="loading">加载中</div></div>`;
  renderWeekStepper();
  renderUserArea();
  renderTabs();
}

function renderWeekStepper() {
  const el = $('#weekStepper');
  if (!el) return;
  const idx = state.weeks.findIndex(w => w.id === state.weekId);
  if (idx < 0) { el.innerHTML = ''; return; }
  el.innerHTML = `
    <button class="wk-arrow" id="wkPrev" ${idx >= state.weeks.length - 1 ? 'disabled' : ''} title="上一周">‹</button>
    <div class="wk-label" title="切换周">${esc(state.weeks[idx].label)}<small>周</small>${idx === 0 ? '<span class="wk-latest">最新</span>' : ''}</div>
    <button class="wk-arrow" id="wkNext" ${idx <= 0 ? 'disabled' : ''} title="下一周">›</button>`;
  $('#wkPrev').onclick = () => setRoute(state.weeks[idx + 1].id, state.view);
  $('#wkNext').onclick = () => setRoute(state.weeks[idx - 1].id, state.view);
  const label = $('.wk-label');
  label.style.cursor = 'pointer';
  label.onclick = e => {
    e.stopPropagation();
    closePops();
    const pop = document.createElement('div');
    pop.className = 'pop';
    pop.style.position = 'fixed';
    pop.style.maxHeight = '320px'; pop.style.overflowY = 'auto'; pop.style.width = '150px';
    pop.innerHTML = state.weeks.map(w =>
      `<div class="pi" data-w="${w.id}">${esc(w.label)} 周</div>`).join('');
    document.body.appendChild(pop);
    const rect = e.currentTarget.getBoundingClientRect();
    pop.style.left = Math.max(8, rect.left - 40) + 'px';
    pop.style.top = (rect.bottom + 6) + 'px';
    pop.querySelectorAll('.pi').forEach(pi => pi.onclick = () => {
      setRoute(+pi.dataset.w, state.view);
      closePops();
    });
    setTimeout(() => document.addEventListener('click', closePops, { once: true }), 0);
  };
}

function closePops() {
  document.querySelectorAll('.pop').forEach(p => p.remove());
  state.userMenuOpen = false;
}

function renderUserArea() {
  const el = $('#userArea');
  if (!el) return;
  el.innerHTML = `<div class="avatar" id="avatarBtn" title="${esc(state.me.name)}">${esc(state.me.name.slice(0, 1))}</div>`;
  $('#avatarBtn').onclick = e => {
    e.stopPropagation();
    if (state.userMenuOpen) { closePops(); return; }
    closePops();
    state.userMenuOpen = true;
    const pop = document.createElement('div');
    pop.className = 'pop';
    pop.innerHTML = `
      <div class="pi" data-a="pwd">修改密码</div>
      <div class="pi" data-a="members">成员管理<span>互信</span></div>
      <div class="pi" data-a="cats">工作类目</div>
      <div class="hr"></div>
      <div class="pi" data-a="export">导出全部数据<span>JSON</span></div>
      <div class="pi" data-a="logout">退出登录</div>`;
    $('#avatarBtn').appendChild(pop);
    setTimeout(() => document.addEventListener('click', closePops, { once: true }), 0);
    pop.querySelectorAll('.pi').forEach(pi => pi.onclick = async ev => {
      ev.stopPropagation();
      closePops();
      const a = pi.dataset.a;
      if (a === 'pwd') openPasswordModal();
      else if (a === 'members') openMembersModal();
      else if (a === 'cats') openCatsModal();
      else if (a === 'export') { location.href = '/api/export'; toast('已开始下载全量数据'); }
      else if (a === 'logout') {
        await api('/api/logout', { method: 'POST' });
        location.hash = '';
        renderLogin();
      }
    });
  };
}

function renderTabs() {
  const el = $('#tabsRow');
  if (!el) return;
  let html = `<button class="tab ${state.view === 'all' ? 'on' : ''}" data-v="all">小组看板</button>`;
  html += state.users.map(u => {
    const on = state.view === u.id ? 'on' : '';
    const mine = u.id === state.me.id ? '<span class="tab-me">我</span>' : '';
    return `<button class="tab ${on}" data-v="${u.id}">${esc(u.name)}${mine}</button>`;
  }).join('');
  el.innerHTML = html;
  el.querySelectorAll('.tab').forEach(t => t.onclick = () => setRoute(state.weekId, t.dataset.v));
}

/* ---------- 看板数据 ---------- */
async function loadBoard() {
  const main = $('#main');
  try {
    state.board = await api(`/api/weeks/${state.weekId}/board`);
    renderMain();
  } catch (e) {
    main.innerHTML = `<div class="loading">${esc(e.message)}</div>`;
  }
}

async function refreshBoard() {
  try {
    state.board = await api(`/api/weeks/${state.weekId}/board`);
    renderMain();
  } catch (e) { toast('刷新失败：' + e.message); }
}

function renderMain() {
  if (state.view === 'all') renderDashboard();
  else renderMemberPage(+state.view);
}

function meData() { return state.board.members.find(m => m.id === state.me.id); }
function viewMember() { return state.board.members.find(m => m.id === +state.view); }
function catById(id) {
  return state.board.cats.find(c => c.id === id) || { name: '未分类', color: '#9DA1A8' };
}
function lastUpdated(m) {
  const stamps = m.items.map(i => i.updated_at).filter(Boolean);
  if (m.summary_updated_at) stamps.push(m.summary_updated_at);
  if (!stamps.length) return '';
  return stamps.sort().pop();
}

/* ============================================================
   小组看板（选定周）
   ============================================================ */
function renderDashboard() {
  const main = $('#main');
  const { week, stats } = state.board;
  document.title = `小组看板 · ${week.label} 周`;
  const sc = stats.statusCounts;
  const notFilled = stats.totalMembers - stats.filledMembers;

  const kpi = `
    <div class="kpi-cards">
      <div class="kpi-card"><div class="n num">${stats.itemCount}</div><div class="l">本周事项</div></div>
      <div class="kpi-card done"><div class="n num">${sc['已完成']}</div><div class="l">已完成</div></div>
      <div class="kpi-card prog"><div class="n num">${sc['进行中']}</div><div class="l">进行中</div></div>
      <div class="kpi-card stop"><div class="n num">${sc['停滞']}</div><div class="l">停滞</div></div>
      <div class="kpi-card warn"><div class="n num">${stats.blockedCount}</div><div class="l">有卡点</div></div>
      <div class="kpi-card fill ${notFilled ? 'lack' : ''}"><div class="n num">${stats.filledMembers}<span class="d"> / ${stats.totalMembers}</span></div><div class="l">人已填写</div></div>
    </div>`;

  /* 类目分布（横向条） */
  const maxCat = Math.max(1, ...stats.byCategory.map(c => c.count));
  const catDist = stats.byCategory.length ? stats.byCategory.map(c => `
    <div class="bar-row">
      <div class="bar-name">${esc(c.name)}</div>
      <div class="bar-track"><div class="bar-fill" style="width:${Math.round(c.count / maxCat * 100)}%;background:${esc(c.color)}"></div></div>
      <div class="bar-n num">${c.count}</div>
    </div>`).join('') : `<div class="mini-empty">本周暂无事项</div>`;

  /* 成员事项分布（堆积条：已完成 / 进行中 / 停滞） */
  const memberDist = state.board.members.map(m => {
    const c = st => m.items.filter(i => i.status === st).length;
    const total = m.items.length || 0;
    const seg = total ? `
      <div class="seg">
        <span class="seg-done" style="flex:${c('已完成')}"></span>
        <span class="seg-prog" style="flex:${c('进行中')}"></span>
        <span class="seg-stop" style="flex:${c('停滞')}"></span>
      </div>` : `<div class="seg empty"></div>`;
    return `
    <a class="mdist-row ${total ? '' : 'dim'}" href="javascript:void(0)" data-m="${m.id}">
      <div class="bar-name">${esc(m.name)}</div>
      ${seg}
      <div class="bar-n num">${total || '—'}</div>
    </a>`;
  }).join('');

  /* 本周需关注：停滞 或 有卡点（服务端已去重） */
  const attention = stats.attention.length ? `
    <div class="att-list">${stats.attention.map(a => `
      <div class="att-row" data-m="${a.user_id}">
        <div class="att-main">
          ${pill(a.status)}
          <div class="att-title">${esc(firstLine(a.title))}</div>
          <span class="cat-chip" style="--c:${esc(catById(a.cat_id).color)}">${esc(a.cat_name)}</span>
        </div>
        <div class="att-sub">
          <span class="att-member">${esc(a.user_name)}</span>
          ${a.block ? `<span class="att-block" title="${esc(a.block)}">卡点：${esc(firstLine(a.block))}</span>` : ''}
          <span class="att-go">查看周报 →</span>
        </div>
      </div>`).join('')}
    </div>` : `<div class="mini-empty ok">本周没有停滞或有卡点的事项</div>`;

  /* 成员入口 */
  const cards = state.board.members.map(m => {
    const top = m.items.slice(0, 3);
    const more = m.items.length > 3 ? `<div class="ov-item more">… 共 ${m.items.length} 项</div>` : '';
    const body = m.filled ? `
      ${m.summary ? `<div class="ov-sum">${nl2br(m.summary)}</div>` : ''}
      <div class="ov-items">${top.map(i => `
        <div class="ov-item"><span class="st-dot ${STATUS_PILL[i.status] || 'pill-prog'}"></span><div class="t">${esc(firstLine(i.title))}</div></div>`).join('')}${more}</div>`
      : `<div class="ov-empty">${m.id === state.me.id ? '本周还没有汇报事项，去填写你的周报 →' : '本周尚无汇报事项'}${m.summary ? '<div class="ov-empty-sub">已写总述，但有效事项为 0，不计入已填写</div>' : ''}</div>`;
    return `
    <div class="ov-card ${m.filled ? '' : 'unfilled'}" data-m="${m.id}">
      <div class="name-row">
        <div class="n">${esc(m.name)}${m.id === state.me.id ? ' <span class="me-badge">我</span>' : ''}</div>
        <div class="go">${m.filled ? `${m.items.length} 项 · 查看周报 →` : '查看 →'}</div>
      </div>
      ${body}
    </div>`;
  }).join('');

  main.innerHTML = `
    <div class="print-title"><div class="t">信息系统组工作看板</div><div class="s">${esc(week.label)} 周 · ${stats.itemCount} 项事项 · ${stats.filledMembers}/${stats.totalMembers} 人已填写</div></div>
    <div class="page-head no-print">
      <div>
        <div class="ov">GROUP BOARD · ${esc(week.label)} 周</div>
        <h1>小组工作看板</h1>
        <div class="sub">仅统计本周已保存的有效事项 · 点击成员卡片查看个人周报</div>
      </div>
      ${notFilled > 0 ? `<div class="fill-badge">${notFilled} 人尚未填写事项</div>` : ''}
    </div>
    ${kpi}
    <div class="dash-grid">
      <section class="dash-card">
        <div class="dash-cap">工作类目分布</div>
        ${catDist}
      </section>
      <section class="dash-card">
        <div class="dash-cap">成员周报事项分布<span>条数不代表投入时长</span></div>
        ${memberDist}
      </section>
    </div>
    <section class="dash-card wide">
      <div class="dash-cap">本周需关注<span>停滞或有卡点的事项</span></div>
      ${attention}
    </section>
    <div class="dash-cap members-cap">成员入口</div>
    <div class="ov-grid">${cards}</div>
    <div class="foot-line">每周一（北京时间）自动创建空白新周 · 事项保存后全组可见</div>`;

  main.querySelectorAll('.ov-card,.mdist-row,.att-row').forEach(el => {
    el.onclick = () => setRoute(state.weekId, el.dataset.m);
  });
}

/* ============================================================
   个人周报页：总述 + 按汇报顺序全文展示（默认阅读态）
   ============================================================ */
function renderMemberPage() {
  const main = $('#main');
  const m = viewMember();
  if (!m) { state.view = 'all'; renderDashboard(); return; }
  const week = state.board.week;
  const own = m.id === state.me.id;
  const editing = own && state.editMode;
  document.title = `${m.name} · ${week.label} 周`;

  const cnt = st => m.items.filter(i => i.status === st).length;
  const blockedN = m.items.filter(i => String(i.block || '').trim() !== '').length;
  const updated = lastUpdated(m);

  /* 总述区：编辑态为文本框 + 明确保存 */
  const summarySec = editing ? `
    <section class="dsec" id="sec-summary">
      <div class="dsec-head"><div class="ov">本周总述（选填）</div></div>
      <textarea class="sum-textarea" id="sumText" rows="4" placeholder="这周主要推进什么（选填，不替代事项中的具体进展）">${esc(m.summary)}</textarea>
      <div class="sum-acts"><button class="btn btn-sm btn-pri" id="btnSaveSummary">保存总述</button><span class="sum-stamp">${m.summary_updated_at ? '上次保存 ' + fmtBeijing(m.summary_updated_at) : '尚未保存过'}</span></div>
    </section>` : `
    <section class="dsec" id="sec-summary">
      <div class="dsec-head"><div class="ov">本周总述</div></div>
      ${m.summary
        ? `<p class="doc-p">${nl2br(m.summary)}</p>`
        : `<p class="doc-p ph">${own ? '（本周未写总述）' : '（未写总述）'}</p>`}
    </section>`;

  /* 事项列表：默认完整展开；编辑态加排序与编辑控件 */
  const itemsHtml = m.items.length ? m.items.map((it, i) => articleHtml(it, i, editing)).join('')
    : `<div class="empty-box">${own
      ? (editing ? '本周还没有事项，点下方「＋ 新增事项」开始' : '本周还没有汇报事项。点右上「编辑周报」开始填写')
      : `${esc(m.name)} 本周尚无汇报事项`}</div>`;

  const addBtn = editing ? `<button class="btn btn-sm" id="btnAddItem">＋ 新增事项</button>` : '';

  /* 本人历史草稿（不计入统计与排序），仅在编辑模式提供完善/删除入口 */
  const draftsSec = editing && m.drafts && m.drafts.length ? `
    <section class="dsec drafts no-print" id="sec-drafts">
      <div class="dsec-head">
        <div class="ov">历史草稿 · ${m.drafts.length} 条</div>
        <span class="draft-note">未通过保存校验的旧记录，不计入本周统计；可完善后纳入，或删除</span>
      </div>
      <div class="draft-list">
        ${m.drafts.map(d => `
        <div class="draft-row" data-id="${d.id}">
          <span class="cat-chip" style="--c:${esc(catById(d.cat_id).color)}">${esc(catById(d.cat_id).name)}</span>
          <div class="draft-t">${esc(firstLine(d.title)) || '（无标题）'}<small>${d.done ? esc(firstLine(d.done)) : '缺本周内容'}</small></div>
          <button class="btn-text" data-fix="${d.id}">完善</button>
          <button class="btn-text" data-del-draft="${d.id}" style="color:var(--red-deep);">删除</button>
        </div>`).join('')}
      </div>
    </section>` : '';

  main.innerHTML = `
    <div class="print-title"><div class="t">信息系统组工作小结 · ${esc(m.name)}</div><div class="s">${esc(week.label)} 周${updated ? ` · 最后更新 ${fmtBeijing(updated)}` : ''}</div></div>

    <div class="doc">
      <header class="doc-head">
        <div>
          <div class="ov">${own ? 'MY WEEKLY' : 'MEMBER WEEKLY'} · ${esc(week.label)} 周</div>
          <h1>${esc(m.name)}</h1>
          <div class="kpi-strip num">
            <b>${m.items.length}</b> 项
            <span class="s">·</span> ${cnt('进行中')} 进行中
            <span class="s">·</span> ${cnt('已完成')} 已完成
            ${cnt('停滞') ? `<span class="s">·</span> ${cnt('停滞')} 停滞` : ''}
            ${blockedN ? `<span class="s">·</span> <b class="red">${blockedN}</b> 有卡点` : ''}
            ${updated ? `<span class="tag-dim">最后更新 ${fmtBeijing(updated)}</span>` : ''}
          </div>
        </div>
        <div class="doc-acts no-print">
          ${own ? `<button class="btn ${editing ? 'btn-pri' : ''}" id="btnEditToggle">${editing ? '✓ 完成编辑' : '编辑周报'}</button>` : ''}
          ${!editing ? `<button class="btn" id="btnWord">WORD</button><button class="btn" id="btnPdf">PDF</button>` : ''}
        </div>
      </header>

      ${summarySec}

      <section class="dsec items-sec" id="sec-items">
        <div class="dsec-head">
          <div class="ov">本周工作事项 · 按汇报顺序</div>
          ${editing ? '<span class="edit-hint">拖住 ⋮⋮ 或用 ↑↓ 调整顺序，调整后自动保存</span>' : ''}
          ${addBtn}
        </div>
        <div class="entries" id="itemList">${itemsHtml}</div>
      </section>

      ${draftsSec}
      <div class="foot-line">保存成功即对全组可见 · 历史周可由本人继续修改</div>
    </div>`;

  /* ---------- 绑定 ---------- */
  if (own) {
    /* 250ms 内的重复点击只算一次，避免误触双击导致编辑态开了又关 */
    let lastToggle = 0;
    $('#btnEditToggle').onclick = () => {
      const now = Date.now();
      if (now - lastToggle < 250) return;
      lastToggle = now;
      state.editMode = !state.editMode;
      renderMemberPage();
    };
  }
  if (editing) {
    $('#btnSaveSummary').onclick = async () => {
      const btn = $('#btnSaveSummary');
      btn.disabled = true;
      try {
        await api(`/api/weeks/${state.weekId}/entry`, { method: 'PUT', body: { summary: $('#sumText').value } });
        toast('总述已保存');
        await refreshBoardKeepEdit();
      } catch (e) { toast('保存失败：' + e.message); btn.disabled = false; }
    };
    const add = $('#btnAddItem');
    if (add) add.onclick = () => openItemModal(null);
    bindReorder(m);
    main.querySelectorAll('[data-edit-item]').forEach(b => b.onclick = () => {
      const it = m.items.find(x => x.id === +b.dataset.editItem) || (m.drafts || []).find(x => x.id === +b.dataset.editItem);
      if (it) openItemModal(it);
    });
    main.querySelectorAll('[data-del-item]').forEach(b => b.onclick = async () => {
      const it = m.items.find(x => x.id === +b.dataset.delItem);
      if (!it) return;
      if (!(await confirmModal('删除事项', `确认删除「${firstLine(it.title) || '无标题'}」？\n删除后不可恢复。`))) return;
      try { await api(`/api/items/${it.id}`, { method: 'DELETE' }); toast('已删除'); refreshBoardKeepEdit(); }
      catch (e) { toast('删除失败：' + e.message); }
    });
    main.querySelectorAll('[data-fix]').forEach(b => b.onclick = () => {
      const d = (m.drafts || []).find(x => x.id === +b.dataset.fix);
      if (d) openItemModal(d);
    });
    main.querySelectorAll('[data-del-draft]').forEach(b => b.onclick = async () => {
      const d = (m.drafts || []).find(x => x.id === +b.dataset.delDraft);
      if (!d) return;
      if (!(await confirmModal('删除历史草稿', `确认删除「${firstLine(d.title) || '无标题'}」？\n该记录不计入统计，删除后不可恢复。`))) return;
      try { await api(`/api/items/${d.id}`, { method: 'DELETE' }); toast('已删除'); refreshBoardKeepEdit(); }
      catch (e) { toast('删除失败：' + e.message); }
    });
  }
  if (!editing) {
    const btnWord = $('#btnWord'), btnPdf = $('#btnPdf');
    if (btnWord) btnWord.onclick = () => exportWord(m, week);
    if (btnPdf) btnPdf.onclick = () => window.print();
  }
}

/* 编辑态保存后仍停留在编辑模式 */
async function refreshBoardKeepEdit() {
  state.board = await api(`/api/weeks/${state.weekId}/board`);
  renderMain();
}

/* ---------- 事项条目 ---------- */
function articleHtml(it, i, editing) {
  const c = catById(it.cat_id);
  return `
  <article class="entry" data-id="${it.id}" style="--c:${esc(c.color)}">
    <div class="entry-head">
      ${editing ? `
      <div class="sort-seg no-print" role="group" aria-label="调整顺序">
        <span class="drag-handle" title="拖动排序">⋮⋮</span>
        <button class="mv-btn" data-mv="-1" data-id="${it.id}" title="上移" ${i === 0 ? 'disabled' : ''}>↑</button>
        <button class="mv-btn" data-mv="1" data-id="${it.id}" title="下移">↓</button>
      </div>` : ''}
      <span class="entry-no num">${i + 1}</span>
      <div class="entry-main">
        <div class="entry-titleline">
          <span class="cat-chip" style="--c:${esc(c.color)}">${esc(c.name)}</span>
          <h3 class="entry-title">${nl2br(it.title)}</h3>
          <div class="entry-badges">
            ${pill(it.status)}
            ${it.progress !== null ? `<span class="entry-pct num">${it.progress}%</span>` : ''}
          </div>
        </div>
      </div>
      ${editing ? `
      <div class="entry-tools no-print">
        <button class="btn-text" data-edit-item="${it.id}">编辑</button>
        <button class="btn-text" data-del-item="${it.id}" style="color:var(--red-deep);">删除</button>
      </div>` : ''}
    </div>
    <div class="eblock"><span class="ov">本周工作内容和进展</span><div class="etxt">${nl2br(it.done)}</div></div>
    ${it.block ? `<div class="eblock warn"><span class="ov">卡点和风险</span><div class="etxt">${nl2br(it.block)}</div></div>` : ''}
    ${it.next ? `<div class="eblock next"><span class="ov">下周工作计划</span><div class="etxt">${nl2br(it.next)}</div></div>` : ''}
    <div class="entry-meta num"><span>最近更新 ${it.updated_at ? fmtBeijing(it.updated_at) : '—'}</span></div>
  </article>`;
}

/* ---------- 排序：拖拽 + 上移/下移，调整后自动保存 ---------- */
async function saveOrder(m) {
  try {
    await api(`/api/weeks/${state.weekId}/items/order`, { method: 'PUT', body: { ids: m.items.map(i => i.id) } });
  } catch (e) {
    toast('排序保存失败：' + e.message);
    await refreshBoardKeepEdit();
  }
}

function moveItem(m, id, delta) {
  const from = m.items.findIndex(i => i.id === id);
  const to = from + delta;
  if (from < 0 || to < 0 || to >= m.items.length) return;
  const [it] = m.items.splice(from, 1);
  m.items.splice(to, 0, it);
  renderMemberPage();
  saveOrder(m);
}

function bindReorder(m) {
  const list = $('#itemList');
  if (!list) return;
  main$().querySelectorAll('[data-mv]').forEach(b => b.onclick = () => moveItem(m, +b.dataset.id, +b.dataset.mv));

  let dragEl = null;
  list.querySelectorAll('.entry[data-id]').forEach(el => {
    const handle = el.querySelector('.drag-handle');
    if (!handle) return;
    handle.addEventListener('mousedown', () => { el.draggable = true; });
    handle.addEventListener('mouseup', () => { el.draggable = false; });
    el.addEventListener('dragstart', e => {
      dragEl = el;
      el.classList.add('dragging');
      e.dataTransfer.effectAllowed = 'move';
      try { e.dataTransfer.setData('text/plain', el.dataset.id); } catch { /* IE 兼容 */ }
    });
    el.addEventListener('dragend', () => {
      el.classList.remove('dragging');
      el.draggable = false;
      commit();
    });
    el.addEventListener('dragover', e => {
      e.preventDefault();
      if (!dragEl || dragEl === el) return;
      const rect = el.getBoundingClientRect();
      const before = e.clientY < rect.top + rect.height / 2;
      list.insertBefore(dragEl, before ? el : el.nextSibling);
    });
  });
  function commit() {
    if (!dragEl) return;
    dragEl = null;
    const domIds = [...list.querySelectorAll('.entry[data-id]')].map(x => +x.dataset.id);
    if (domIds.join() === m.items.map(i => i.id).join()) return;
    m.items.sort((a, b) => domIds.indexOf(a.id) - domIds.indexOf(b.id));
    saveOrder(m);
  }
}
function main$() { return $('#main'); }

/* ---------- 弹窗框架 ---------- */
function openModal(html, { small, onClose } = {}) {
  const mask = document.createElement('div');
  mask.className = 'modal-mask';
  mask.innerHTML = `<div class="modal ${small ? 'sm' : ''}">${html}</div>`;
  document.body.appendChild(mask);
  mask.addEventListener('mousedown', e => { if (e.target === mask && onClose) onClose(); });
  const close = () => { mask.remove(); document.removeEventListener('keydown', onKey); };
  const onKey = e => { if (e.key === 'Escape' && onClose) onClose(); };
  document.addEventListener('keydown', onKey);
  return { mask, close, el: mask.querySelector('.modal') };
}

function confirmModal(title, text) {
  return new Promise(resolve => {
    const { mask, close } = openModal(`
      <div class="modal-head"><div class="t">${esc(title)}</div></div>
      <div class="modal-body"><div class="confirm-body">${nl2br(text)}</div></div>
      <div class="modal-foot"><span class="r">
        <button class="btn" id="cfNo">取消</button>
        <button class="btn btn-pri" id="cfYes">确认</button>
      </span></div>`, { small: true, onClose: () => { close(); resolve(false); } });
    mask.querySelector('#cfNo').onclick = () => { close(); resolve(false); };
    mask.querySelector('#cfYes').onclick = () => { close(); resolve(true); };
    mask.querySelector('#cfYes').focus();
  });
}

/* ---------- 工作事项编辑（明确保存，无自动保存） ---------- */
function openItemModal(item) {
  const isNew = !item;
  const itemId = isNew ? null : item.id;
  let cats = state.board.cats.slice();
  const catMissing = !isNew && !cats.some(c => c.id === item.cat_id);

  const catOpts = () => {
    const base = cats.map(c => `<option value="${c.id}" ${item && item.cat_id === c.id ? 'selected' : ''}>${esc(c.name)}</option>`).join('');
    return catMissing ? `<option value="" ${item ? 'selected' : ''}>（原类目已删除，请重选）</option>` + base : base;
  };

  const { mask, close } = openModal(`
    <div class="modal-head"><div class="t">${isNew ? '新增事项' : '编辑事项'}</div><button class="x" type="button">×</button></div>
    <div class="modal-body">
      <div class="fgrid">
        <div>
          <label class="f">工作类目 *</label>
          <select data-k="cat_id">${catOpts()}</select>
          <div class="inline-add no-print">
            <input type="text" id="newCatName" placeholder="新增类目（全组共享）" maxlength="30">
            <button class="btn btn-sm" type="button" id="btnAddCat">添加</button>
          </div>
        </div>
        <div>
          <label class="f">状态 *</label>
          <select data-k="status">
            ${STATUS_OPTS.map(s => `<option ${item && item.status === s ? 'selected' : ''}>${s}</option>`).join('')}
          </select>
          <div class="f-hint" id="statusHint"></div>
        </div>
        <div class="full">
          <label class="f">标题 *</label>
          <textarea rows="2" data-k="title" placeholder="说明本周汇报的事项">${esc(item ? item.title : '')}</textarea>
        </div>
        <div class="full">
          <label class="f">本周工作内容和进展 *</label>
          <textarea rows="6" data-k="done" placeholder="只有标题而没有本周内容的事项不会进入周报">${esc(item ? item.done : '')}</textarea>
        </div>
        <div class="full">
          <label class="f" id="blockLabel">卡点和风险<span id="blockReq" class="req ${item && item.status === '停滞' ? '' : 'hidden'}">*</span></label>
          <textarea rows="3" data-k="block" placeholder="选填；状态为「停滞」时必填">${esc(item ? item.block : '')}</textarea>
        </div>
        <div class="full">
          <label class="f">下周工作计划</label>
          <textarea rows="3" data-k="next" placeholder="选填；已完成的事项无需硬填">${esc(item ? item.next : '')}</textarea>
        </div>
        <div>
          <label class="f">进度百分比</label>
          <input type="number" min="0" max="100" step="1" data-k="progress" value="${item && item.progress !== null ? item.progress : ''}" placeholder="留空 = 不使用百分比">
          <div class="f-hint" id="progressHint">${item && item.progress !== null ? '有明确量化口径时填写' : ''}</div>
        </div>
      </div>
      <div class="err" id="itErr" style="display:none;"></div>
    </div>
    <div class="modal-foot">
      ${!isNew ? '<button class="btn-danger-text" id="itDel" type="button">删除事项</button>' : ''}
      <span class="status" id="itStatus"></span>
      <span class="r">
        <button class="btn" id="itCancel" type="button">取消</button>
        <button class="btn btn-pri" id="itSave" type="button">保存</button>
      </span>
    </div>`, { onClose: () => close() });

  const err = mask.querySelector('#itErr');
  const showErr = msg => { err.textContent = msg; err.style.display = msg ? 'block' : 'none'; };
  const statusHint = mask.querySelector('#statusHint');
  const blockReq = mask.querySelector('#blockReq');
  const progressInput = mask.querySelector('[data-k=progress]');
  const progressHint = mask.querySelector('#progressHint');
  const statusSel = mask.querySelector('[data-k=status]');

  function refreshHints() {
    const st = statusSel.value;
    blockReq.classList.toggle('hidden', st !== '停滞');
    if (st === '停滞') statusHint.textContent = '整体因卡点无法推进时选「停滞」，需说明原因';
    else if (st === '已完成') statusHint.textContent = '整件事项结束才选「已完成」；已填百分比将自动记为 100%';
    else statusHint.textContent = '默认状态；本周有阶段成果但整体仍在推进时也选「进行中」';
  }
  statusSel.addEventListener('change', () => {
    /* 已填写百分比的事项改为「已完成」时，前端即时归一为 100% */
    if (statusSel.value === '已完成' && progressInput.value !== '') {
      progressInput.value = '100';
      progressHint.textContent = '已完成，进度已自动记为 100%';
    }
    refreshHints();
  });
  refreshHints();

  /* 内联新增类目 */
  mask.querySelector('#btnAddCat').onclick = async () => {
    const input = mask.querySelector('#newCatName');
    const name = input.value.trim();
    if (!name) { toast('请输入类目名称'); return; }
    try {
      const r = await api('/api/cats', { method: 'POST', body: { name } });
      const b = await api('/api/bootstrap');
      state.cats = b.cats;
      state.board.cats = b.cats;
      cats = b.cats.slice();
      const sel = mask.querySelector('[data-k=cat_id]');
      sel.innerHTML = cats.map(c => `<option value="${c.id}">${esc(c.name)}</option>`).join('');
      sel.value = String(r.id);
      toast(`已添加类目「${name}」`);
      input.value = '';
    } catch (e) { toast(e.message); }
  };

  /* 收集 + 前端校验（与 API 同口径） */
  function collect() {
    const body = {};
    const catVal = mask.querySelector('[data-k=cat_id]').value;
    if (!catVal) throw new Error('请选择工作类目');
    body.cat_id = +catVal;
    body.title = mask.querySelector('[data-k=title]').value;
    body.done = mask.querySelector('[data-k=done]').value;
    body.status = statusSel.value;
    body.block = mask.querySelector('[data-k=block]').value;
    body.next = mask.querySelector('[data-k=next]').value;
    body.progress = progressInput.value.trim() === '' ? null : +progressInput.value;
    if (String(body.title).trim() === '') throw new Error('请填写标题');
    if (String(body.done).trim() === '') throw new Error('请填写本周工作内容和进展');
    if (body.status === '停滞' && String(body.block).trim() === '') throw new Error('状态为「停滞」时必须填写卡点和风险');
    if (body.progress !== null && (!Number.isInteger(body.progress) || body.progress < 0 || body.progress > 100)) {
      throw new Error('进度百分比须为 0–100 的整数，留空表示不使用');
    }
    return body;
  }

  mask.querySelector('#itCancel').onclick = () => close();
  mask.querySelector('.x').onclick = () => close();
  mask.querySelector('#itSave').onclick = async () => {
    showErr('');
    let body;
    try { body = collect(); }
    catch (e) { showErr(e.message); return; }
    const saveBtn = mask.querySelector('#itSave');
    saveBtn.disabled = true;
    mask.querySelector('#itStatus').textContent = '保存中…';
    try {
      if (isNew) await api('/api/items', { method: 'POST', body: Object.assign({ weekId: state.weekId }, body) });
      else await api(`/api/items/${itemId}`, { method: 'PUT', body });
      close();
      toast(isNew ? '事项已保存' : '修改已保存');
      refreshBoardKeepEdit();
    } catch (e) {
      saveBtn.disabled = false;
      mask.querySelector('#itStatus').textContent = '';
      showErr(e.message);
    }
  };

  if (!isNew) {
    mask.querySelector('#itDel').onclick = async () => {
      if (!(await confirmModal('删除事项', `确认删除「${firstLine(item.title) || '无标题'}」？\n删除后不可恢复。`))) return;
      try {
        await api(`/api/items/${itemId}`, { method: 'DELETE' });
        close();
        toast('已删除事项');
        refreshBoardKeepEdit();
      } catch (e) { toast('删除失败：' + e.message); }
    };
  }
  mask.querySelector('[data-k=title]').focus();
}

/* ---------- 工作类目管理（一期只增不删） ---------- */
function openCatsModal() {
  const counts = {};
  state.board.members.forEach(mm => mm.items.forEach(i => { counts[i.cat_id] = (counts[i.cat_id] || 0) + 1; }));
  const { mask, close } = openModal(`
    <div class="modal-head"><div class="t">工作类目</div><button class="x" type="button">×</button></div>
    <div class="modal-body">
      <div class="mg-list">
        ${state.board.cats.map(c => `
        <div class="mg-row">
          <span class="dot" style="background:${esc(c.color)}"></span>
          <span class="n">${esc(c.name)}</span>
          <span class="c">本周 ${counts[c.id] || 0} 项</span>
        </div>`).join('')}
      </div>
      <div class="mg-add">
        <input type="text" id="catName" placeholder="新类目名称，如「知识管理」" maxlength="30">
        <button class="btn btn-sm" id="catAdd" type="button">添加类目</button>
      </div>
      <div class="mg-note">类目为全组共享，所有成员都可新增，新增后立即对全组可见。一期不提供改名和删除，以保护历史周报的分类。</div>
    </div>`, { small: true, onClose: () => close() });
  mask.querySelector('.x').onclick = close;
  const doAdd = async () => {
    const name = mask.querySelector('#catName').value.trim();
    if (!name) { toast('请输入类目名称'); return; }
    try {
      await api('/api/cats', { method: 'POST', body: { name } });
      toast(`已添加类目「${name}」`);
      const b = await api('/api/bootstrap');
      state.cats = b.cats;
      state.board.cats = b.cats;
      close();
      renderMain();
    } catch (e) { toast(e.message); }
  };
  mask.querySelector('#catAdd').onclick = doAdd;
  mask.querySelector('#catName').addEventListener('keydown', e => { if (e.key === 'Enter') doAdd(); });
}

/* ---------- 成员管理 ---------- */
function openMembersModal() {
  const { mask, close } = openModal(`
    <div class="modal-head"><div class="t">成员管理</div><button class="x" type="button">×</button></div>
    <div class="modal-body">
      <div class="mg-list">
        ${state.users.map(u => `
        <div class="mg-row">
          <span class="n">${esc(u.name)}${u.id === state.me.id ? ' <span style="font-size:11px;color:var(--red);font-weight:600;">我</span>' : ''}</span>
          <button class="btn-text" data-reset="${u.id}">重置密码</button>
        </div>`).join('')}
      </div>
      <div class="mg-add">
        <input type="text" id="muName" placeholder="新成员姓名">
        <input type="text" id="muPwd" placeholder="初始密码（≥4 位）" style="flex:1;min-width:110px;">
        <button class="btn btn-sm" id="muAdd" type="button">添加成员</button>
      </div>
      <div class="mg-note">互信模式：任一成员都可以添加成员、重置他人密码。重置后对方首次登录需重新设置密码。请把新密码通过可靠渠道告知对方。</div>
    </div>`, { small: true, onClose: () => close() });
  mask.querySelector('.x').onclick = close;
  mask.querySelector('#muAdd').onclick = async () => {
    const name = mask.querySelector('#muName').value.trim();
    const password = mask.querySelector('#muPwd').value;
    if (!name || password.length < 4) { toast('姓名必填，初始密码至少 4 位'); return; }
    try {
      await api('/api/users', { method: 'POST', body: { name, password } });
      toast(`已添加成员「${name}」`);
      close();
      const b = await api('/api/bootstrap');
      state.users = b.users;
      renderShell();
      await loadBoard();
    } catch (e) { toast(e.message); }
  };
  mask.querySelectorAll('[data-reset]').forEach(b => b.onclick = async () => {
    const id = +b.dataset.reset;
    const u = state.users.find(x => x.id === id);
    const np = prompt(`为「${u.name}」设置新密码（至少 4 位，请线下告知对方）：`);
    if (np === null) return;
    if (np.length < 4) { toast('密码至少 4 位'); return; }
    try {
      await api(`/api/users/${id}/reset-password`, { method: 'POST', body: { password: np } });
      toast(`已重置「${u.name}」的密码`);
    } catch (e) { toast(e.message); }
  });
}

/* ---------- 修改密码 ---------- */
function openPasswordModal(forced) {
  const { mask, close } = openModal(`
    <div class="modal-head"><div class="t">${forced ? '首次登录 · 请修改初始密码' : '修改密码'}</div>${forced ? '' : '<button class="x" type="button">×</button>'}</div>
    <div class="modal-body">
      ${forced ? `<div class="mg-note" style="margin:0 0 14px;">检测到你还在使用初始密码，修改后才能录入周报。</div>` : ''}
      <div class="fgrid">
        <div class="full"><label class="f">当前密码</label><input type="password" id="pwOld"></div>
        <div><label class="f">新密码（至少 4 位）</label><input type="password" id="pwNew"></div>
        <div><label class="f">确认新密码</label><input type="password" id="pwNew2"></div>
      </div>
      <div class="err" id="pwErr" style="display:none;margin-top:12px;"></div>
    </div>
    <div class="modal-foot">
      ${forced ? '<button class="btn" id="pwLogout" type="button">退出登录</button>' : ''}
      <span class="r"><button class="btn btn-pri" id="pwOk" type="button">确认修改</button></span>
    </div>`, { small: true, onClose: forced ? null : () => close() });
  const err = mask.querySelector('#pwErr');
  mask.querySelector('#pwOk').onclick = async () => {
    const oldPassword = mask.querySelector('#pwOld').value;
    const newPassword = mask.querySelector('#pwNew').value;
    const confirm2 = mask.querySelector('#pwNew2').value;
    err.style.display = 'none';
    if (newPassword.length < 4) { err.textContent = '新密码至少 4 位'; err.style.display = 'block'; return; }
    if (newPassword !== confirm2) { err.textContent = '两次输入的新密码不一致'; err.style.display = 'block'; return; }
    try {
      await api('/api/me/password', { method: 'POST', body: { oldPassword, newPassword } });
      state.me.mustChange = false;
      close();
      toast('密码已修改');
      if (forced) { renderShell(); loadBoard(); }
    } catch (e) { err.textContent = e.message; err.style.display = 'block'; }
  };
  if (forced) {
    mask.querySelector('#pwLogout').onclick = async () => {
      await api('/api/logout', { method: 'POST' });
      location.hash = '';
      renderLogin();
    };
  } else {
    mask.querySelector('.x').onclick = close;
  }
  mask.querySelector('#pwOld').focus();
}

/* ---------- WORD 导出（与个人页同结构，编号按当前汇报顺序生成） ---------- */
function exportWord(m, week) {
  const wt = s => esc(s).replace(/\n/g, '<br>');
  const cnt = st => m.items.filter(i => i.status === st).length;
  let h = `<html xmlns:o="urn:schemas-microsoft-com:office:office" xmlns:w="urn:schemas-microsoft-com:office:word">
<head><meta charset="utf-8"><style>
body{font-family:"微软雅黑","Microsoft YaHei";font-size:11pt;line-height:1.7;color:#1A1A1A;}
h1{font-size:17pt;color:#17181A;border-bottom:2.5px solid #E60012;padding-bottom:8pt;margin-bottom:4pt;}
.sub{font-size:10pt;color:#777;margin-bottom:18pt;}
h2{font-size:13pt;color:#B70011;margin:20pt 0 8pt;border-bottom:1px solid #DDD;padding-bottom:4pt;}
h3{font-size:11.5pt;margin:14pt 0 4pt;}
p{margin:3pt 0;}
.lab{color:#888;font-size:9.5pt;}
.meta{color:#999;font-size:9.5pt;}
</style></head><body>`;
  h += `<h1>信息系统组工作小结</h1><div class="sub">${esc(m.name)} · ${esc(week.label)} 周 · 共 ${m.items.length} 项（进行中 ${cnt('进行中')} / 已完成 ${cnt('已完成')} / 停滞 ${cnt('停滞')}）</div>`;
  h += `<h2>本周总述</h2><p>${m.summary ? wt(m.summary) : '无'}</p>`;
  h += `<h2>本周工作事项</h2>`;
  if (!m.items.length) h += `<p>（本周尚无汇报事项）</p>`;
  m.items.forEach((it, i) => {
    const pct = it.progress !== null ? ` · ${it.progress}%` : '';
    h += `<h3>${i + 1}、【${esc(catById(it.cat_id).name)}】${wt(it.title)}　<span class="meta">[${esc(it.status)}${pct}]</span></h3>`;
    h += `<p><span class="lab">本周工作内容和进展：</span><br>${wt(it.done)}</p>`;
    if (it.block) h += `<p><span class="lab">卡点和风险：</span><br>${wt(it.block)}</p>`;
    if (it.next) h += `<p><span class="lab">下周工作计划：</span><br>${wt(it.next)}</p>`;
    if (it.updated_at) h += `<p class="meta">最近更新：${esc(fmtBeijing(it.updated_at))}（北京时间）</p>`;
  });
  h += `</body></html>`;
  const blob = new Blob(['\ufeff' + h], { type: 'application/msword;charset=utf-8' });
  const a = document.createElement('a');
  a.href = URL.createObjectURL(blob);
  a.download = `信息系统组工作小结-${m.name}-${week.label}周.doc`;
  document.body.appendChild(a); a.click(); a.remove();
  toast('WORD 已导出');
}

/* ---------- 启动 ---------- */
boot();
