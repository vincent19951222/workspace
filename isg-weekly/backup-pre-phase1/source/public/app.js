'use strict';
/* ============================================================
   信息系统组 · 周报看板 —— 前端（零依赖原生 JS）
   ============================================================ */

/* ---------- 基础工具 ---------- */
const $ = s => document.querySelector(s);
const esc = s => String(s == null ? '' : s)
  .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
  .replace(/"/g, '&quot;');
const nl2br = s => esc(s).replace(/\n/g, '<br>');

let toastTimer = null;
function toast(msg) {
  const t = $('#toast');
  t.textContent = msg;
  t.classList.add('show');
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => t.classList.remove('show'), 2000);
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

function debounce(fn, ms) {
  let t = null;
  const wrapped = (...a) => { clearTimeout(t); t = setTimeout(() => fn(...a), ms); };
  wrapped.flush = (...a) => { clearTimeout(t); fn(...a); };
  wrapped.cancel = () => clearTimeout(t);
  return wrapped;
}

/* ---------- 全局状态 ---------- */
const state = {
  me: null, users: [], cats: [], weeks: [],
  weekId: null,      // 当前周
  view: 'all',       // 'all' | userId
  board: null,       // 当前周看板数据
  filter: '全部',
  userMenuOpen: false
};

const STATUS_TEXT = { '进行中': 'pill-prog', '已完成': 'pill-done', '停滞': 'pill-stop' };
const pill = st => `<span class="pill ${STATUS_TEXT[st] || 'pill-prog'}">${esc(st || '进行中')}</span>`;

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
  state.filter = '全部';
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
  $('#loginForm').addEventListener('submit', async e => {
    e.preventDefault();
    doLogin();
  });
  // 回车提交保险（个别 webview 不触发隐式提交）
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
  // 点击周标签弹出周列表
  $('.wk-label').style.cursor = 'pointer';
  $('.wk-label').onclick = e => {
    e.stopPropagation();
    closePops();
    const sel = document.createElement('select');
    // 用原生 select 简化：直接弹一个选择浮层
    const pop = document.createElement('div');
    pop.className = 'pop';
    pop.style.left = 'auto'; pop.style.right = '0'; pop.style.top = '40px'; pop.style.position = 'fixed';
    pop.style.maxHeight = '320px'; pop.style.overflowY = 'auto'; pop.style.width = '130px';
    pop.innerHTML = state.weeks.map(w =>
      `<div class="pi" data-w="${w.id}">${esc(w.label)} 周</div>`).join('');
    document.body.appendChild(pop);
    const rect = e.target.getBoundingClientRect();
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
  const initial = state.me.name.slice(0, 1);
  el.innerHTML = `<div class="avatar" id="avatarBtn" title="${esc(state.me.name)}">${esc(initial)}</div>`;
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
      <div class="pi" data-a="cats">板块管理</div>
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
  let html = `<button class="tab ${state.view === 'all' ? 'on' : ''}" data-v="all">全组总览</button>`;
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
  state.board = await api(`/api/weeks/${state.weekId}/board`);
  renderMain();
}

function renderMain() {
  if (state.view === 'all') renderOverview();
  else renderMemberBoard(+state.view);
}

function meData() {
  return state.board.members.find(m => m.id === state.me.id);
}
function viewMember() {
  return state.board.members.find(m => m.id === +state.view);
}
function catById(id) {
  return state.cats.find(c => c.id === id) || { name: '未分类', color: '#9DA1A8' };
}

/* ---------- 全组总览 ---------- */
function renderOverview() {
  const main = $('#main');
  const week = state.board.week;
  document.title = `全组总览 · ${week.label} 周`;

  const html = state.board.members.map(m => {
    const cnt = st => m.items.filter(i => i.status === st).length;
    const aiN = m.items.filter(i => i.is_ai).length;
    const top = m.items.slice(0, 4);
    let aiLine = (m.entry.ai_agent || '').split('\n').map(l => l.trim()).find(l => l) || '';
    aiLine = aiLine.replace(/[：:]\s*$/, '');
    const empty = !m.items.length && !m.entry.summary;
    return `
    <div class="ov-card" data-m="${m.id}">
      <div class="name-row">
        <div class="n">${esc(m.name)}${m.id === state.me.id ? ' <span class="me-badge">我</span>' : ''}</div>
        <div class="go">查看看板 →</div>
      </div>
      <div class="ov-kpis">
        <div class="ov-kpi"><div class="n ${m.items.length ? '' : 'zero'}">${m.items.length}</div><div class="l">工作项</div></div>
        <div class="ov-kpi"><div class="n ${cnt('进行中') ? '' : 'zero'}">${cnt('进行中')}</div><div class="l">进行中</div></div>
        <div class="ov-kpi"><div class="n ${cnt('已完成') ? '' : 'zero'}">${cnt('已完成')}</div><div class="l">已完成</div></div>
        <div class="ov-kpi"><div class="n red ${aiN ? '' : 'zero'}">${aiN}</div><div class="l">AI 相关</div></div>
      </div>
      ${empty
        ? `<div class="ov-empty">${m.id === state.me.id ? '本周还没有内容，去填写你的周报 →' : '本周还没有填写，等待更新'}</div>`
        : `
        <div class="ov-sum">${m.entry.summary ? nl2br(m.entry.summary) : '<span class="ph">本周暂无概述</span>'}</div>
        ${top.length ? `<div class="ov-items">${top.map(i => `
          <div class="ov-item"><span class="st-dot ${STATUS_TEXT[i.status] || 'pill-prog'}"></span><div class="t">${esc(i.title.split('\n')[0])}</div></div>`).join('')}
          ${m.items.length > 4 ? `<div class="ov-item" style="color:var(--faint);font-size:12px;">… 共 ${m.items.length} 项</div>` : ''}
        </div>` : ''}
        ${aiLine ? `<div class="ov-ai"><b>AI</b>${esc(aiLine)}</div>` : ''}`}
    </div>`;
  }).join('');

  main.innerHTML = `
    <div class="print-title"><div class="t">信息系统组工作小结 · 全组总览</div><div class="s">${esc(week.label)} 周 · ${esc(state.board.members.map(m => m.name).join(' / '))}</div></div>
    <div class="page-head no-print">
      <div>
        <div class="ov">WEEKLY REVIEW</div>
        <h1>全组总览</h1>
        <div class="sub">${esc(week.label)} 周 · 共 ${state.board.members.reduce((s, m) => s + m.items.length, 0)} 项工作</div>
      </div>
    </div>
    <div class="ov-grid">${html}</div>
    <div class="foot-line">周报数据实时保存于服务端 · 每周一自动创建新周</div>`;
  main.querySelectorAll('.ov-card').forEach(c => c.onclick = () => setRoute(state.weekId, c.dataset.m));
}

/* ---------- 成员看板（文档流 + 侧栏目录） ---------- */
const hasContent = it => !!(it.done || it.block || it.next);
const pad2 = n => String(n).padStart(2, '0');

function memberGroups(m) {
  const groups = [];
  state.cats.forEach(c => {
    const arr = m.items.filter(i => i.cat_id === c.id);
    if (arr.length) groups.push({ cat: c, arr });
  });
  const other = m.items.filter(i => !state.cats.some(c => c.id === i.cat_id));
  if (other.length) groups.push({ cat: { id: -1, name: '未分类', color: '#9DA1A8' }, arr: other });
  return groups;
}

function renderMemberBoard() {
  const main = $('#main');
  const m = viewMember();
  if (!m) { state.view = 'all'; renderOverview(); return; }
  const week = state.board.week;
  const own = m.id === state.me.id;
  document.title = `${m.name} · ${week.label} 周`;

  const groups = memberGroups(m);
  const cnt = st => m.items.filter(i => i.status === st).length;
  const aiN = m.items.filter(i => i.is_ai).length;
  const emptyN = m.items.filter(i => !hasContent(i)).length;

  /* 侧栏目录（只读视角下空的重点方向不占目录位） */
  const showFocus = !!(m.focus || own);
  const tocItems = [
    { id: 'sec-summary', label: '概述' },
    { id: 'sec-ai', label: 'AI 模块' },
    ...groups.map((g, i) => ({
      id: `sec-cat-${g.cat.id}`,
      label: g.cat.name,
      no: pad2(i + 1),
      count: g.arr.length,
      allEmpty: g.arr.every(it => !hasContent(it))
    })),
    ...(showFocus ? [{ id: 'sec-focus', label: '重点方向' }] : [])
  ];

  main.innerHTML = `
    <div class="print-title"><div class="t">信息系统组工作小结 · ${esc(m.name)}</div><div class="s">${esc(week.label)} 周</div></div>

    <div class="board-layout">
      <nav class="toc no-print" id="toc" aria-label="目录">
        <div class="toc-cap">目录</div>
        ${tocItems.map(t => `
        <a class="toc-it" data-sec="${t.id}" href="javascript:void(0)">
          ${t.no ? `<span class="toc-no">${t.no}</span>` : ''}
          <span class="toc-lb">${esc(t.label)}</span>
          ${t.count !== undefined ? `<span class="toc-cnt ${t.allEmpty ? 'dim' : ''}">${t.count}</span>` : ''}
        </a>`).join('')}
        ${own ? '<button class="btn btn-sm toc-add" id="btnAddItem">＋ 添加工作项</button>' : ''}
      </nav>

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
              <span class="s">·</span> <b class="red">${aiN}</b> AI
              ${emptyN ? `<span class="tag-dim">${emptyN} 项未更新</span>` : ''}
            </div>
          </div>
          <div class="doc-acts no-print">
            <button class="btn" id="btnPresent">▶ 演示</button>
            <button class="btn" id="btnWord">WORD</button>
            <button class="btn" id="btnPdf">PDF</button>
          </div>
        </header>

        <section class="dsec" id="sec-summary">
          <div class="dsec-head">
            <div class="ov">上周概述</div>
            ${own ? '<button class="btn-text" id="btnEditEntry">编辑概述与 AI 模块</button>' : ''}
          </div>
          <p class="doc-p ${m.entry.summary ? '' : 'ph'}">${m.entry.summary ? nl2br(m.entry.summary) : (own ? '（待填写，点击右上「编辑概述与 AI 模块」录入）' : '（待填写）')}</p>
        </section>

        <section class="dsec" id="sec-ai">
          <div class="dsec-head"><div class="ov">AI 模块汇报</div></div>
          <div class="ai-list">
            ${[['ai_agent', '智能体 / 平台进展'], ['ai_tool', 'AI 工具使用情况'], ['ai_result', 'AI 提效成果'], ['ai_next', '下周 AI 计划']].map(([k, lab]) => `
            <div class="ai-row">
              <span class="ai-lb"><span class="ai-tag">AI</span>${lab}</span>
              <div class="ai-tx ${m.entry[k] ? '' : 'ph'}">${m.entry[k] ? nl2br(m.entry[k]) : '（待填写）'}</div>
            </div>`).join('')}
          </div>
        </section>

        ${groups.length ? groups.map((g, i) => {
          const allEmpty = g.arr.every(it => !hasContent(it));
          return `
          <section class="dsec" id="sec-cat-${g.cat.id}">
            <div class="chap-head">
              <span class="chap-no num" style="--c:${esc(g.cat.color)}">${pad2(i + 1)}</span>
              <div class="chap-t">
                <h2>${esc(g.cat.name)}</h2>
                <div class="chap-meta num">${g.arr.length} 项${allEmpty ? ' · 本周未更新' : ''}</div>
              </div>
            </div>
            <div class="entries">
              ${g.arr.map(it => hasContent(it) ? entryHtml(it, own) : compactRow(it, own)).join('')}
            </div>
          </section>`;
        }).join('') : `<div class="empty-box">${own ? '本周还没有工作项，点左侧「＋ 添加工作项」开始' : `${esc(m.name)} 本周暂未填写周报`}</div>`}

        ${showFocus ? `
        <section class="dsec" id="sec-focus">
          <div class="dsec-head">
            <div class="ov">下半年工作重点方向</div>
            ${own ? '<button class="btn-text" id="btnEditFocus">编辑</button>' : ''}
          </div>
          <p class="doc-p ${m.focus ? '' : 'ph'}">${m.focus ? nl2br(m.focus) : '（待填写）'}</p>
        </section>` : ''}

        <div class="foot-line">周报数据实时保存于服务端 · 每周一自动创建新周</div>
      </div>
    </div>`;

  /* 绑定 */
  $('#btnWord').onclick = () => exportWord(m, week);
  $('#btnPdf').onclick = () => window.print();
  $('#btnPresent').onclick = () => openPresentation(m, week, groups);
  if (own) {
    const addBtn = $('#btnAddItem');
    if (addBtn) addBtn.onclick = () => openItemModal(null, groups[0] && groups[0].cat.id);
    $('#btnEditEntry').onclick = () => openEntryModal(m);
    $('#btnEditFocus').onclick = () => openFocusModal(m);
  }
  main.querySelectorAll('[data-edit-item]').forEach(b => b.onclick = () => {
    const it = m.items.find(x => x.id === +b.dataset.editItem);
    if (it) openItemModal(it);
  });

  /* 目录点击 → 平滑滚动 */
  main.querySelectorAll('.toc-it').forEach(a => a.onclick = () => {
    const el = document.getElementById(a.dataset.sec);
    if (el) el.scrollIntoView({ behavior: 'smooth', block: 'start' });
  });

  /* 滚动联动高亮 */
  setupScrollspy();

  /* 长文本折叠按钮（同步判定实际高度，避免后台标签页 rAF 暂停） */
  applyClamps(main);
}

/* 有内容的工作项：文档式条目 */
function entryHtml(it, own) {
  const c = catById(it.cat_id);
  const seq = it.seq ? `<span class="entry-seq num">${esc(it.seq)}</span>` : '';
  return `
  <article class="entry" style="--c:${esc(c.color)}">
    <div class="entry-head">
      ${seq}
      <h3 class="entry-title">${nl2br(it.title) || '<span class="ph">（无标题）</span>'}</h3>
      <div class="entry-badges">
        ${it.is_ai ? '<span class="pill pill-ai">AI</span>' : ''}
        ${pill(it.status)}
        ${it.progress ? `<span class="entry-pct num">${it.progress}%</span>` : ''}
      </div>
      ${own ? `<button class="btn-text act-edit no-print" data-edit-item="${it.id}">编辑</button>` : ''}
    </div>
    ${it.done ? `<div class="eblock"><span class="ov">本周工作内容</span><div class="etxt txt-clamp">${nl2br(it.done)}</div><button class="clamp-btn no-print" hidden>展开 ▾</button></div>` : ''}
    ${it.block ? `<div class="eblock warn"><span class="ov">卡点 / 风险</span><div class="etxt">${nl2br(it.block)}</div></div>` : ''}
    ${it.next ? `<div class="eblock next"><span class="ov">下一步计划</span><div class="etxt">${nl2br(it.next)}</div></div>` : ''}
    ${(it.owner || it.updated) ? `<div class="entry-meta num"><span>责任人 ${it.owner ? esc(it.owner) : '—'}</span><span>最近更新 ${it.updated ? esc(it.updated) : '—'}</span></div>` : ''}
  </article>`;
}

/* 无内容的工作项：单行索引 */
function compactRow(it, own) {
  const c = catById(it.cat_id);
  return `
  <div class="entry-row" style="--c:${esc(c.color)}">
    <span class="st-dot ${STATUS_TEXT[it.status] || 'pill-prog'}"></span>
    <span class="row-title">${esc(it.title.split('\n')[0]) || '（无标题）'}</span>
    ${pill(it.status)}
    ${own ? `<button class="btn-text act-edit no-print" data-edit-item="${it.id}">编辑</button>` : ''}
  </div>`;
}

/* 目录滚动联动（几何计算；同步执行，后台标签页也可靠） */
let spyBound = false;
function setupScrollspy() {
  if (!spyBound) {
    spyBound = true;
    window.addEventListener('scroll', () => spyByGeometry(), { passive: true });
  }
  spyByGeometry();
}
function spyByGeometry() {
  const secs = [...document.querySelectorAll('.dsec[id]')];
  if (!secs.length) return;
  const links = {};
  document.querySelectorAll('.toc-it').forEach(a => { links[a.dataset.sec] = a; });
  const setActive = id => {
    document.querySelectorAll('.toc-it.on').forEach(a => a.classList.remove('on'));
    const el = links[id];
    if (el) {
      el.classList.add('on');
      /* 高亮项滚入目录可视区（目录自身较长时） */
      const toc = document.getElementById('toc');
      if (toc) {
        const t = el.offsetTop - toc.offsetTop;
        if (t < toc.scrollTop || t > toc.scrollTop + toc.clientHeight - 30) {
          toc.scrollTop = t - toc.clientHeight / 2;
        }
      }
    }
  };
  const line = 150;
  let cur = secs[0];
  for (const s of secs) {
    if (s.getBoundingClientRect().top <= line) cur = s;
  }
  /* 章节头吸顶态降级（滚动时同步更新） */
  document.querySelectorAll('.chap-head').forEach(h => {
    h.classList.toggle('stuck', h.getBoundingClientRect().top <= 120);
  });
  const doc = document.querySelector('.doc');
  if (doc && window.innerHeight + window.scrollY >= doc.offsetTop + doc.scrollHeight - 60) {
    cur = secs[secs.length - 1];
  }
  setActive(cur.id);
}

/* 长文本截断（仅对高度超限的显示展开按钮） */
function applyClamps(scope) {
  scope.querySelectorAll('.txt-clamp').forEach(el => {
    const btn = el.parentElement.querySelector('.clamp-btn');
    if (!btn) return;
    if (el.scrollHeight > el.clientHeight + 6) {
      btn.hidden = false;
      btn.onclick = () => {
        const open = el.classList.toggle('open');
        btn.textContent = open ? '收起 ▴' : '展开 ▾';
      };
    }
  });
}

/* ---------- 演示模式（全屏逐章节 + 键盘翻页） ---------- */
function openPresentation(m, week, groups) {
  const cnt = st => m.items.filter(i => i.status === st).length;
  const aiN = m.items.filter(i => i.is_ai).length;
  const slides = [{ type: 'intro' }];
  groups.forEach((g, i) => slides.push({ type: 'sec', g, no: pad2(i + 1), total: groups.length }));
  if (m.focus) slides.push({ type: 'focus' });
  let idx = 0;
  let wentFullscreen = false;

  const mask = document.createElement('div');
  mask.className = 'pres-mask';
  mask.innerHTML = `
    <div class="pres-top no-print">
      <span class="pres-brand">周 · 信息系统组周报</span>
      <span class="pres-exit" id="presExit">退出演示 ×</span>
    </div>
    <div class="pres-body" id="presBody"></div>
    <div class="pres-foot no-print">
      <button class="pres-nav" id="presPrev" title="上一页（←）">‹</button>
      <span class="pres-count num" id="presCount"></span>
      <button class="pres-nav" id="presNext" title="下一页（→）">›</button>
      <span class="pres-hint">← → 翻页 · Esc 退出</span>
    </div>`;
  document.body.appendChild(mask);

  const slideIntro = () => `
    <div class="pslide">
      <div class="ov">WEEKLY REPORT · ${esc(week.label)} 周</div>
      <h1 class="pres-name">${esc(m.name)}</h1>
      <div class="pres-stats num">
        <b>${m.items.length}</b> 项工作
        <span class="s">·</span> ${cnt('进行中')} 进行中
        <span class="s">·</span> ${cnt('已完成')} 已完成
        ${cnt('停滞') ? `<span class="s">·</span> ${cnt('停滞')} 停滞` : ''}
        <span class="s">·</span> <b class="red">${aiN}</b> AI 相关
      </div>
      ${m.entry.summary ? `<p class="pres-sum">${nl2br(m.entry.summary)}</p>` : ''}
    </div>`;

  const slideSec = s => {
    const emptyRows = s.g.arr.filter(it => !hasContent(it));
    const fullRows = s.g.arr.filter(it => hasContent(it));
    return `
    <div class="pslide">
      <div class="pres-chap">
        <span class="pres-chapno num" style="--c:${esc(s.g.cat.color)}">${s.no}</span>
        <div>
          <h2>${esc(s.g.cat.name)}</h2>
          <div class="chap-meta num">${s.no} / ${pad2(s.total)} · ${s.g.arr.length} 项</div>
        </div>
      </div>
      ${fullRows.map(it => `
      <div class="pres-entry">
        <div class="pres-et">
          <span class="pres-etitle">${esc(it.title.split('\n')[0])}</span>
          ${pill(it.status)}${it.is_ai ? '<span class="pill pill-ai">AI</span>' : ''}${it.progress ? `<span class="entry-pct num">${it.progress}%</span>` : ''}
        </div>
        ${it.done ? `<div class="pres-done">${nl2br(it.done)}</div>` : ''}
        ${it.block ? `<div class="pres-block"><b>卡点</b>${nl2br(it.block)}</div>` : ''}
        ${it.next ? `<div class="pres-next"><b>下一步</b>${nl2br(it.next)}</div>` : ''}
      </div>`).join('')}
      ${emptyRows.length ? `<div class="pres-idle">未更新：${emptyRows.map(it => esc(it.title.split('\n')[0])).join(' · ')}</div>` : ''}
    </div>`;
  };

  const slideFocus = () => `
    <div class="pslide">
      <div class="ov">下半年工作重点方向</div>
      <p class="pres-focus-txt">${nl2br(m.focus)}</p>
    </div>`;

  function renderSlide() {
    const body = mask.querySelector('#presBody');
    const s = slides[idx];
    body.innerHTML = s.type === 'intro' ? slideIntro() : s.type === 'sec' ? slideSec(s) : slideFocus();
    body.scrollTop = 0;
    mask.querySelector('#presCount').textContent = `${idx + 1} / ${slides.length}`;
    mask.querySelector('#presPrev').disabled = idx === 0;
    mask.querySelector('#presNext').disabled = idx === slides.length - 1;
    const el = body.querySelector('.pslide');
    if (el) { el.style.animation = 'none'; void el.offsetWidth; el.style.animation = ''; }
  }
  const next = () => { if (idx < slides.length - 1) { idx++; renderSlide(); } };
  const prev = () => { if (idx > 0) { idx--; renderSlide(); } };

  const onKey = e => {
    if (e.key === 'ArrowRight' || e.key === 'ArrowDown' || e.key === 'PageDown' || e.key === ' ') { e.preventDefault(); next(); }
    else if (e.key === 'ArrowLeft' || e.key === 'ArrowUp' || e.key === 'PageUp') { e.preventDefault(); prev(); }
    else if (e.key === 'Escape') { e.preventDefault(); close(); }
  };
  function close() {
    document.removeEventListener('keydown', onKey);
    mask.remove();
    if (wentFullscreen && document.fullscreenElement) document.exitFullscreen().catch(() => {});
  }

  mask.querySelector('#presExit').onclick = close;
  mask.querySelector('#presPrev').onclick = e => { e.stopPropagation(); prev(); };
  mask.querySelector('#presNext').onclick = e => { e.stopPropagation(); next(); };
  document.addEventListener('keydown', onKey);
  renderSlide();

  try {
    document.documentElement.requestFullscreen().then(() => { wentFullscreen = true; }).catch(() => {});
  } catch { /* 环境不支持全屏则仅覆盖层 */ }
}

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

/* ---------- 概述 + AI 模块编辑 ---------- */
function openEntryModal(m) {
  const fields = [
    ['summary', '上周概述', 4],
    ['ai_agent', '智能体 / 平台进展', 4],
    ['ai_tool', 'AI 工具使用情况', 3],
    ['ai_result', 'AI 提效成果', 3],
    ['ai_next', '下周 AI 计划', 3]
  ];
  const { mask, close } = openModal(`
    <div class="modal-head"><div class="t">编辑概述与 AI 模块</div><button class="x">×</button></div>
    <div class="modal-body">
      <div class="fgrid">
        ${fields.map(([k, lab, rows]) => `
        <div class="full">
          <label class="f">${lab}</label>
          <textarea rows="${rows}" data-k="${k}">${esc(m.entry[k] || '')}</textarea>
        </div>`).join('')}
      </div>
    </div>
    <div class="modal-foot">
      <span class="status" id="enStatus"></span>
      <span class="r"><button class="btn btn-pri" id="enDone">完成</button></span>
    </div>`, { onClose: () => finish() });

  const statusEl = mask.querySelector('#enStatus');
  const showStatus = (cls, text) => { statusEl.className = 'status ' + cls; statusEl.textContent = text; };

  const collect = () => {
    const body = {};
    mask.querySelectorAll('textarea[data-k]').forEach(t => { body[t.dataset.k] = t.value; });
    return body;
  };
  const save = async () => {
    showStatus('saving', '保存中…');
    try {
      await api(`/api/weeks/${state.weekId}/entry`, { method: 'PUT', body: collect() });
      const t = new Date(); const p = n => String(n).padStart(2, '0');
      showStatus('ok', `已自动保存 ${p(t.getHours())}:${p(t.getMinutes())}`);
    } catch (e) {
      showStatus('saving', `保存失败：${e.message}`);
    }
  };
  const debounced = debounce(save, 700);
  mask.querySelectorAll('textarea[data-k]').forEach(t => t.addEventListener('input', debounced));

  let closed = false;
  async function finish() {
    if (closed) return;
    closed = true;
    debounced.cancel();
    try { await save(); } catch { /* finish 里再试一次 */ }
    close();
    refreshBoard();
  }
  mask.querySelector('.x').onclick = finish;
  mask.querySelector('#enDone').onclick = finish;
  mask.querySelector('textarea').focus();
}

/* ---------- 工作项编辑 ---------- */
function openItemModal(item, presetCatId) {
  const isNew = !item;
  let itemId = isNew ? null : item.id;

  const catOpts = state.cats.map(c => `<option value="${c.id}" ${item && item.cat_id === c.id || (!item && c.id === presetCatId) ? 'selected' : ''}>${esc(c.name)}</option>`).join('');
  const statusOpts = ['进行中', '已完成', '停滞'].map(s => `<option ${item && item.status === s ? 'selected' : ''}>${s}</option>`).join('');

  const { mask, close } = openModal(`
    <div class="modal-head"><div class="t">${isNew ? '新增工作项' : '编辑工作项'}</div><button class="x">×</button></div>
    <div class="modal-body">
      <div class="fgrid">
        <div>
          <label class="f">工作大类</label>
          <select data-k="cat_id">${catOpts}</select>
        </div>
        <div>
          <label class="f">状态</label>
          <select data-k="status">${statusOpts}</select>
        </div>
        <div class="full">
          <label class="f">子项内容（标题）</label>
          <textarea rows="3" data-k="title">${esc(item ? item.title : '')}</textarea>
        </div>
        <div>
          <label class="f">子项序号（可选）</label>
          <input type="text" data-k="seq" value="${esc(item ? item.seq : '')}" placeholder="如 1、2">
        </div>
        <div>
          <label class="f">进展（0–100）</label>
          <input type="number" min="0" max="100" data-k="progress" value="${item ? item.progress : 0}">
        </div>
        <div class="full">
          <div class="checks">
            <label class="check"><input type="checkbox" data-k="is_ai" ${item && item.is_ai ? 'checked' : ''}> AI 相关事项</label>
          </div>
        </div>
        <div class="full">
          <label class="f">本周工作内容</label>
          <textarea rows="9" data-k="done">${esc(item ? item.done : '')}</textarea>
        </div>
        <div class="full">
          <label class="f">卡点 / 风险</label>
          <textarea rows="3" data-k="block">${esc(item ? item.block : '')}</textarea>
        </div>
        <div class="full">
          <label class="f">下一步计划</label>
          <textarea rows="3" data-k="next">${esc(item ? item.next : '')}</textarea>
        </div>
        <div>
          <label class="f">责任人</label>
          <input type="text" data-k="owner" value="${esc(item ? item.owner : '')}">
        </div>
        <div>
          <label class="f">备注</label>
          <input type="text" data-k="note" value="${esc(item ? item.note : '')}">
        </div>
      </div>
    </div>
    <div class="modal-foot">
      ${!isNew ? '<button class="btn-danger-text" id="itDel">删除工作项</button>' : ''}
      <span class="status" id="itStatus"></span>
      <span class="r"><button class="btn btn-pri" id="itDone">完成</button></span>
    </div>`, { onClose: () => finish() });

  const statusEl = mask.querySelector('#itStatus');
  const showStatus = (cls, text) => { statusEl.className = 'status ' + cls; statusEl.textContent = text; };

  const collect = () => {
    const body = {};
    mask.querySelectorAll('[data-k]').forEach(el => {
      const k = el.dataset.k;
      if (el.type === 'checkbox') body[k] = el.checked;
      else if (k === 'cat_id') body[k] = +el.value;
      else if (k === 'progress') body[k] = +el.value || 0;
      else body[k] = el.value;
    });
    return body;
  };

  let touched = false;
  const save = async () => {
    if (!touched) return;
    showStatus('saving', '保存中…');
    try {
      const body = collect();
      if (itemId === null) {
        const r = await api('/api/items', { method: 'POST', body: Object.assign({ weekId: state.weekId }, body) });
        itemId = r.id;
      } else {
        await api(`/api/items/${itemId}`, { method: 'PUT', body });
      }
      const t = new Date(); const p = n => String(n).padStart(2, '0');
      showStatus('ok', `已自动保存 ${p(t.getHours())}:${p(t.getMinutes())}`);
    } catch (e) {
      showStatus('saving', `保存失败：${e.message}`);
    }
  };
  const debounced = debounce(save, 700);
  mask.querySelectorAll('[data-k]').forEach(el => {
    const ev = el.tagName === 'SELECT' || el.type === 'checkbox' || el.type === 'number' ? 'change' : 'input';
    el.addEventListener(ev, () => { touched = true; debounced(); });
    el.addEventListener('input', () => { touched = true; debounced(); });
  });

  let closed = false;
  async function finish() {
    if (closed) return;
    closed = true;
    debounced.cancel();
    if (touched) { try { await save(); } catch { /* 已在状态条提示 */ } }
    close();
    if (itemId !== null || touched) refreshBoard();
  }
  mask.querySelector('.x').onclick = finish;
  mask.querySelector('#itDone').onclick = finish;
  if (!isNew) {
    mask.querySelector('#itDel').onclick = async () => {
      const okToDel = await confirmModal('删除工作项', `确认删除「${(item.title || '无标题').split('\n')[0]}」？\n删除后不可恢复。`);
      if (!okToDel) return;
      try {
        await api(`/api/items/${itemId}`, { method: 'DELETE' });
        closed = true;
        close();
        refreshBoard();
        toast('已删除工作项');
      } catch (e) { toast('删除失败：' + e.message); }
    };
  }
  mask.querySelector('[data-k=title]').focus();
}

/* ---------- 下半年方向编辑 ---------- */
function openFocusModal(m) {
  const { mask, close } = openModal(`
    <div class="modal-head"><div class="t">编辑下半年工作重点方向</div><button class="x">×</button></div>
    <div class="modal-body">
      <label class="f">内容</label>
      <textarea rows="5" id="fcTxt">${esc(m.focus || '')}</textarea>
    </div>
    <div class="modal-foot">
      <span class="status" id="fcStatus"></span>
      <span class="r"><button class="btn btn-pri" id="fcDone">保存</button></span>
    </div>`, { onClose: () => { close(); } });
  const statusEl = mask.querySelector('#fcStatus');
  const txt = mask.querySelector('#fcTxt');
  const save = debounce(async () => {
    statusEl.className = 'status saving'; statusEl.textContent = '保存中…';
    try {
      await api('/api/me/focus', { method: 'PUT', body: { focus: txt.value } });
      statusEl.className = 'status ok'; statusEl.textContent = '已自动保存';
    } catch (e) { statusEl.className = 'status saving'; statusEl.textContent = '保存失败：' + e.message; }
  }, 700);
  txt.addEventListener('input', save);
  mask.querySelector('.x').onclick = () => { save.flush(); close(); refreshBoard(); };
  mask.querySelector('#fcDone').onclick = async () => {
    try { await api('/api/me/focus', { method: 'PUT', body: { focus: txt.value } }); } catch { /* 忽略 */ }
    close(); refreshBoard();
  };
  txt.focus();
}

/* ---------- 改密码 ---------- */
function openPasswordModal(forced) {
  const { mask, close } = openModal(`
    <div class="modal-head"><div class="t">${forced ? '首次登录 · 请修改初始密码' : '修改密码'}</div>${forced ? '' : '<button class="x">×</button>'}</div>
    <div class="modal-body">
      ${forced ? `<div class="mg-note" style="margin:0 0 14px;">检测到你还在使用初始密码，修改后才能录入周报。</div>` : ''}
      <div class="fgrid">
        <div class="full"><label class="f">当前密码</label><input type="password" id="pwOld"></div>
        <div><label class="f">新密码（至少 4 位）</label><input type="password" id="pwNew"></div>
        <div><label class="f">确认新密码</label><input type="password" id="pwNew2"></div>
      </div>
      <div class="err" id="pwErr" style="display:none;color:var(--red-deep);font-size:12.5px;background:var(--red-soft);border-radius:8px;padding:8px 12px;margin-top:12px;"></div>
    </div>
    <div class="modal-foot">
      ${forced ? '<button class="btn" id="pwLogout">退出登录</button>' : ''}
      <span class="r"><button class="btn btn-pri" id="pwOk">确认修改</button></span>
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

/* ---------- 板块管理 ---------- */
async function openCatsModal() {
  const { cats } = await api('/api/cats');
  const counts = {};
  state.board.members.forEach(m => m.items.forEach(i => { counts[i.cat_id] = (counts[i.cat_id] || 0) + 1; }));
  const { mask, close } = openModal(`
    <div class="modal-head"><div class="t">板块管理</div><button class="x">×</button></div>
    <div class="modal-body">
      <div class="mg-list">
        ${cats.map(c => `
        <div class="mg-row">
          <span class="dot" style="background:${esc(c.color)}"></span>
          <span class="n">${esc(c.name)}</span>
          <span class="c">${counts[c.id] || 0} 项（本周全组）</span>
          <button class="btn-text" data-del="${c.id}" style="color:var(--red-deep);">删除</button>
        </div>`).join('')}
      </div>
      <div class="mg-add">
        <input type="text" id="catName" placeholder="新板块名称，如「知识管理」">
        <button class="btn btn-sm" id="catAdd">添加板块</button>
      </div>
      <div class="mg-note">板块为全组共享。删除板块会同时删除所有成员所有周中该板块下的工作项，请谨慎操作。</div>
    </div>`, { small: true, onClose: () => close() });

  mask.querySelector('.x').onclick = close;
  mask.querySelector('#catAdd').onclick = async () => {
    const name = mask.querySelector('#catName').value.trim();
    if (!name) { toast('请输入板块名称'); return; }
    try {
      await api('/api/cats', { method: 'POST', body: { name } });
      toast('已添加板块');
      close();
      await reloadMeta();
    } catch (e) { toast(e.message); }
  };
  mask.querySelectorAll('[data-del]').forEach(b => b.onclick = async () => {
    const id = +b.dataset.del;
    const cat = cats.find(c => c.id === id);
    const n = counts[id] || 0;
    let okToDel = await confirmModal('删除板块',
      n > 0
        ? `板块「${cat.name}」下（本周）有 ${n} 个工作项。\n删除板块将移除所有成员所有周中该板块下的全部工作项，且不可恢复。\n\n确认删除？`
        : `确认删除板块「${cat.name}」？`);
    if (!okToDel) return;
    try {
      await api(`/api/cats/${id}`, { method: 'DELETE' });
    } catch (e) {
      if (e.code === 'confirm_delete') {
        const ok2 = await confirmModal('再次确认', e.message + '\n\n请再次确认删除。');
        if (!ok2) return;
        await api(`/api/cats/${id}`, { method: 'DELETE', headers: { 'X-Confirm-Delete': 'yes' } });
      } else throw e;
    }
    toast('已删除板块');
    close();
    await reloadMeta();
  });
}

/* ---------- 成员管理 ---------- */
function openMembersModal() {
  const { mask, close } = openModal(`
    <div class="modal-head"><div class="t">成员管理</div><button class="x">×</button></div>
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
        <button class="btn btn-sm" id="muAdd">添加成员</button>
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
      await reloadMeta();
    } catch (e) { toast(e.message); }
  };
  mask.querySelectorAll('[data-reset]').forEach(b => b.onclick = async () => {
    const id = +b.dataset.reset;
    const u = state.users.find(x => x.id === id);
    const np = prompt(`为「${u.name}」设置新密码（至少 6 位，请线下告知对方）：`);
    if (np === null) return;
    if (np.length < 4) { toast('密码至少 4 位'); return; }
    try {
      await api(`/api/users/${id}/reset-password`, { method: 'POST', body: { password: np } });
      toast(`已重置「${u.name}」的密码`);
    } catch (e) { toast(e.message); }
  });
}

async function reloadMeta() {
  const b = await api('/api/bootstrap');
  state.me = b.me; state.users = b.users; state.cats = b.cats; state.weeks = b.weeks;
  state.board = await api(`/api/weeks/${state.weekId}/board`);
  renderShell();
  renderMain();
}

/* ---------- WORD 导出 ---------- */
function exportWord(m, week) {
  const wt = s => esc(s).replace(/\n/g, '<br>');
  const cnt = st => m.items.filter(i => i.status === st).length;
  let h = `<html xmlns:o="urn:schemas-microsoft-com:office:office" xmlns:w="urn:schemas-microsoft-com:office:word">
<head><meta charset="utf-8"><style>
body{font-family:"微软雅黑","Microsoft YaHei";font-size:11pt;line-height:1.7;color:#1A1A1A;}
h1{font-size:17pt;color:#17181A;border-bottom:2.5px solid #E60012;padding-bottom:8pt;margin-bottom:4pt;}
.sub{font-size:10pt;color:#777;margin-bottom:18pt;}
h2{font-size:13pt;color:#B70011;margin:20pt 0 8pt;border-bottom:1px solid #DDD;padding-bottom:4pt;}
h3{font-size:11.5pt;margin:12pt 0 3pt;}
p{margin:3pt 0;}
.lab{color:#888;font-size:9.5pt;}
.meta{color:#999;font-size:9.5pt;}
</style></head><body>`;
  h += `<h1>信息系统组工作小结</h1><div class="sub">${esc(m.name)} · ${esc(week.label)} 周 · ${cnt('进行中') + cnt('已完成') + cnt('停滞')} 项工作（进行中 ${cnt('进行中')} / 已完成 ${cnt('已完成')} / 停滞 ${cnt('停滞')}）</div>`;
  h += `<h2>上周概述</h2><p>${wt(m.entry.summary) || '无'}</p>`;
  h += `<h2>AI 模块汇报</h2>`;
  h += `<p><span class="lab">智能体 / 平台进展：</span><br>${wt(m.entry.ai_agent) || '无'}</p>`;
  h += `<p><span class="lab">AI 工具使用情况：</span><br>${wt(m.entry.ai_tool) || '无'}</p>`;
  h += `<p><span class="lab">AI 提效成果：</span><br>${wt(m.entry.ai_result) || '无'}</p>`;
  h += `<p><span class="lab">下周 AI 计划：</span><br>${wt(m.entry.ai_next) || '无'}</p>`;

  const groups = [];
  state.cats.forEach(c => {
    const arr = m.items.filter(i => i.cat_id === c.id);
    if (arr.length) groups.push({ c, arr });
  });
  groups.forEach(g => {
    h += `<h2>${esc(g.c.name)}</h2>`;
    g.arr.forEach(it => {
      h += `<h3>${it.seq ? esc(it.seq) + '、' : ''}${wt(it.title)}　<span class="meta">[${esc(it.status)}${it.is_ai ? ' · AI' : ''}]</span></h3>`;
      if (it.done) h += `<p><span class="lab">本周工作内容：</span><br>${wt(it.done)}</p>`;
      if (it.block) h += `<p><span class="lab">卡点/风险：</span><br>${wt(it.block)}</p>`;
      if (it.next) h += `<p><span class="lab">下一步计划：</span><br>${wt(it.next)}</p>`;
      if (it.owner) h += `<p class="meta">责任人：${esc(it.owner)}</p>`;
    });
  });
  h += `<h2>下半年工作重点方向</h2><p>${wt(m.focus) || '无'}</p>`;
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
