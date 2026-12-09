'use strict';

const $ = (sel) => document.querySelector(sel);
const $$ = (sel) => Array.from(document.querySelectorAll(sel));

const state = {
  tab: 'record',
  sessionId: null,
  sessions: [],
  session: null,
  jobId: null,
  styles: [],
  styleSku: null,
  scenes: [],
  libraryRoom: '',
  libraryScope: [],
  doctor: null,
  unusedKind: 'idle',
  unusedDate: '',
};

const KIND_LABEL = { take: '选入', drop: '舍弃', idle: '废话', pending: '待核', running: '进行中', done: '完成', error: '失败' };

function toast(message, bad) {
  const el = $('#toast');
  el.textContent = message;
  el.className = 'toast on' + (bad ? ' bad' : '');
  clearTimeout(toast._timer);
  toast._timer = setTimeout(() => { el.className = 'toast'; }, 4200);
}

async function api(path, options) {
  const signal = !options?.method || options.method === 'GET' ? AbortSignal.timeout(8000) : undefined;
  let response, text;
  try {
    response = await fetch(path, {
      headers: { 'Content-Type': 'application/json' },
      signal,
      ...options,
    });
    text = await response.text();
  } catch (error) {
    if (signal?.aborted) throw new Error('工作台读取超时，请稍后刷新');
    throw error;
  }
  let data = null;
  try { data = text ? JSON.parse(text) : null; } catch { data = { detail: text }; }
  if (!response.ok) {
    const detail = data && (data.detail || data.error) || `HTTP ${response.status}`;
    throw new Error(typeof detail === 'string' ? detail : JSON.stringify(detail));
  }
  return data;
}

function fmtClock(seconds) {
  seconds = Math.max(0, Math.round(seconds || 0));
  const h = Math.floor(seconds / 3600);
  const m = Math.floor(seconds / 60) % 60;
  const s = seconds % 60;
  return (h ? h + ':' : '') + String(m).padStart(2, '0') + ':' + String(s).padStart(2, '0');
}

function el(tag, attrs, children) {
  const node = document.createElement(tag);
  for (const [key, value] of Object.entries(attrs || {})) {
    if (key === 'class') node.className = value;
    else if (key === 'text') node.textContent = value;
    else if (key.startsWith('on')) node.addEventListener(key.slice(2), value);
    else if (value !== undefined && value !== null) node.setAttribute(key, value);
  }
  for (const child of [].concat(children || [])) {
    if (child === null || child === undefined) continue;
    node.appendChild(typeof child === 'string' ? document.createTextNode(child) : child);
  }
  return node;
}

// ---------- 标签页 ----------
$$('#tabs button').forEach((button) => {
  button.addEventListener('click', () => switchTab(button.dataset.tab));
});

function switchTab(tab) {
  state.tab = tab;
  $$('#tabs button').forEach((b) => b.classList.toggle('on', b.dataset.tab === tab));
  $$('.panel').forEach((p) => p.classList.toggle('on', p.id === 'tab-' + tab));
  if (tab === 'library') loadStyles();
  if (tab === 'unused') loadUnused();
  if (tab === 'exports') loadExports();
  if (tab === 'doctor') loadDoctor();
}

// ---------- 场次 ----------
async function loadSessions(selectId) {
  state.sessions = await api('/api/sessions');
  const select = $('#session-select');
  select.innerHTML = '';
  if (!state.sessions.length) {
    select.appendChild(el('option', { value: '', text: '（还没有场次）' }));
    state.sessionId = null;
    renderSession(null);
    return;
  }
  for (const session of state.sessions) {
    select.appendChild(el('option', {
      value: session.id,
      text: `${session.id} · ${session.status} · ${session.segment_count}段 ${fmtClock(session.sealed_seconds)}`,
    }));
  }
  const auto = state.sessions.find((s) => s.status === 'recording')
    || state.sessions.find((s) => (s.segment_count || 0) > 0)
    || state.sessions[0];
  const preferred = selectId || state.sessionId || auto.id;
  select.value = state.sessions.some((s) => s.id === preferred) ? preferred : state.sessions[0].id;
  state.sessionId = select.value;
  await loadSession();
}

async function loadSession() {
  if (!state.sessionId) { renderSession(null); return; }
  try {
    state.session = await api('/api/sessions/' + state.sessionId);
  } catch (error) {
    toast(error.message, true);
    return;
  }
  renderSession(state.session);
  renderSegments(state.session);
}

function renderSession(session) {
  const kv = $('#session-kv');
  kv.innerHTML = '';
  const add = (key, value) => { kv.appendChild(el('dt', { text: key })); kv.appendChild(el('dd', { text: value })); };
  if (!session) {
    add('—', '还没有选择场次');
    renderLive(null);
    $('#btn-record').disabled = true;
    $('#btn-stop').disabled = true;
    $('#btn-analyze').disabled = true;
    return;
  }
  const live = session.live || {};
  const worker = session.worker || {};
  const workerActive = ['running', 'starting'].includes(worker.status);
  const sealing = session.status === 'sealing' || (workerActive && live.monitor === 'stopped');
  renderLive(session, sealing);
  add('场次', session.id);
  add('状态', sealing ? '正在封尾段' : session.status);
  if (session.segment_seconds) add('封段间隔', `${session.segment_seconds / 60} 分钟`);
  add('分段', `${session.segment_count} 段 / ${fmtClock(session.sealed_seconds)}`);
  add('商品卡', `${(session.cards || {}).lines || 0} 条采样 · ${Object.keys((session.cards || {}).skus || {}).length} 个款号`);
  add('录制进程', (session.worker || {}).status || '—');
  if ((session.worker || {}).error) add('错误', session.worker.error.slice(0, 120));
  const recording = !sealing && worker.status !== 'error' && (workerActive
    || (live.monitor === 'recording' && live.ffmpeg_alive !== false));
  $('#btn-record').disabled = recording || sealing;
  $('#btn-stop').disabled = !recording;
  $('#btn-analyze').disabled = !(session.asr && session.asr.done > 0);
  const asr = session.asr || {};
  setStep('record', recording || sealing ? 'run' : (session.segment_count ? 'ok' : ''),
    sealing ? '正在封尾段' : (recording ? `录制中 ${fmtClock(live.elapsed || 0)} · ${live.disk_mb || 0} MB` : `${session.segment_count} 段`));
  const asrLabel = { running: '本地转写中', stopping: '正在停止', stopped: '已停止', error: '转写失败',
    interrupted: '已中断', waiting: '等剪映字幕', finished: '字幕就绪' }[asr.status];
  setStep('asr', ['running', 'stopping'].includes(asr.status) ? 'run' : (asr.done ? 'ok' : ''),
    asr.total ? `${asrLabel || '字幕'} · ${asr.done || 0}/${asr.total}` : '等首段封存');
  const ledger = session.ledger || [];
  const totals = ledger.reduce((acc, row) => {
    acc.blocks += row.blocks || 0;
    for (const [k, v] of Object.entries(row.counts || {})) acc[k] = (acc[k] || 0) + v;
    return acc;
  }, { blocks: 0 });
  setStep('analyze', ledger.length ? 'ok' : '', ledger.length ? `${ledger.length} 窗 / ${totals.blocks} 块` : '—');
  setStep('export', '', '去款库');
  $('#pipeline-hint').textContent = ledger.length
    ? `已归判：选入 ${totals.take || 0} · 舍弃 ${totals.drop || 0} · 废话 ${totals.idle || 0} · 待核 ${totals.pending || 0}`
    : '分析会按 10 分钟窗口跑，每块都必须有归宿；覆盖率不到 100% 会直接报错。';
}

function fmtAge(seconds) {
  if (seconds === null || seconds === undefined) return '—';
  if (seconds < 1) return '刚刚';
  if (seconds < 60) return Math.round(seconds) + ' 秒前';
  const m = Math.floor(seconds / 60);
  return m + ' 分 ' + Math.round(seconds % 60) + ' 秒前';
}

function renderLive(session, sealing = false) {
  const box = $('#record-live');
  if (!box) return;
  if (!session) {
    box.dataset.state = 'idle';
    box.innerHTML = '<span class="dot"></span> 还没有开始录制';
    return;
  }
  const live = session.live || {};
  const worker = session.worker || {};
  const status = sealing ? 'sealing' : session.status;
  const writeAge = live.last_write_age;
  const grew = (live.delta_bytes || 0) > 0;
  let state = 'idle';
  let label = '未开始';
  if (worker.status === 'error') { state = 'bad'; label = '录制中断（进程已退出）'; }
  else if (status === 'recording' && (writeAge === null || writeAge < 30)) {
    state = (grew || (writeAge !== null && writeAge < 6)) ? 'ok' : 'warn';
    label = state === 'ok' ? '正在录制' : '录制中（最近没写入）';
  } else if (status === 'recording') { state = 'warn'; label = '录制中但 ' + fmtAge(writeAge) + '没写入'; }
  else if (status === 'sealing') { state = 'warn'; label = '正在封尾段'; }
  else if (live.monitor === 'waiting') { state = 'idle'; label = '等待开播'; }
  else if (session.segment_count) { state = 'idle'; label = '本场已结束（有封存分段）'; }
  box.dataset.state = state;
  const parts = [`<span class="dot"></span><b>${label}</b>`];
  if (live.elapsed) parts.push(`<span class="num">已录 ${fmtClock(live.elapsed)}</span>`);
  if (live.disk_mb) parts.push(`<span>已收 <span class="num">${live.disk_mb}</span> MB</span>`);
  if (live.delta_span && (live.delta_bytes > 0 || status === 'recording')) {
    parts.push(`<span>近 ${Math.round(live.delta_span)}s <span class="num">+${live.delta_mb}</span> MB${live.rate_mbps ? `（${live.rate_mbps} Mbps）` : ''}</span>`);
  }
  if (writeAge !== null && writeAge !== undefined) parts.push(`<span>最近写入 ${fmtAge(writeAge)}</span>`);
  if (live.current_file) parts.push(`<span>${live.current_file} <span class="num">${live.current_file_mb}</span> MB</span>`);
  parts.push(`<span>已封段 <span class="num">${session.segment_count || 0}</span></span>`);
  const card = live.current_card;
  if (card) {
    const price = card.price ? ` ¥${card.price}` : '';
    const stale = card.age !== null && card.age !== undefined && card.age > 60;
    const age = card.age !== null && card.age !== undefined ? `（${fmtAge(card.age)}）` : '';
    parts.push(`<span class="card-chip"${stale ? ' style="border-color:#6b4a2b"' : ''}>当前卡 <b>${card.sku}</b>${price}${stale ? ' · 已过期' : ''}${age}</span>`);
  }
  const keys = live.card_status || null;
  if (keys) {
    const map = { card: ['ok', '卡片采集正常'], empty: ['warn', '商品面板已收起'], unavailable: ['bad', '找不到直播页'], none: ['idle', '未采集'] };
    const pick = map[keys.state] || ['idle', keys.state];
    parts.push(`<span class="card-chip" title="${(keys.detail || '').replace(/"/g, '')}">采集 <b>${pick[1]}</b>${keys.age != null ? `（${fmtAge(keys.age)}）` : ''}</span>`);
  }
  const switches = live.switches || [];
  if (switches.length) {
    const last = switches[switches.length - 1];
    parts.push(`<span>换款 <span class="num">${last.at}</span> ${last.from} → <b>${last.to}</b>（今日 ${switches.length} 次）</span>`);
  }
  if (live.monitor_message) parts.push(`<span class="meta">${live.monitor_message}</span>`);
  box.innerHTML = parts.join('');
}

function setStep(name, cls, text) {  const node = $('#step-' + name);
  if (!node) return;
  node.className = 'badge ' + (cls || '');
  node.textContent = text || '—';
}

function renderSegments(session) {
  const list = $('#segment-list');
  list.innerHTML = '';
  const segments = (session.timeline || {}).segments || [];
  if (!segments.length) { list.appendChild(el('li', { class: 'empty', text: '还没有封存分段' })); return; }
  for (const segment of segments) {
    const copy = el('button', { type: 'button', text: '复制视频路径' });
    copy.onclick = async () => {
      try { await navigator.clipboard.writeText(segment.source); toast('已复制封段视频路径'); }
      catch (error) { toast(error.message, true); }
    };
    const upload = el('input', { type: 'file', accept: '.srt', 'aria-label': '导入这段视频的剪映 SRT' });
    upload.onchange = async () => {
      const file = upload.files[0];
      if (!file) return;
      upload.disabled = true;
      try {
        const result = await api(`/api/sessions/${session.id}/segments/${segment.id}/subtitles`,
          { method: 'POST', body: JSON.stringify({ srt: await file.text() }) });
        toast(`已导入 ${result.sentences} 条字幕`);
        if (state.sessionId === session.id) await loadSession();
      } catch (error) { toast(error.message, true); }
      finally { upload.value = ''; upload.disabled = false; }
    };
    list.appendChild(el('li', {}, [
      el('div', { class: 't', text: `#${segment.seq + 1}  ${fmtClock(segment.duration)}  ${segment.id.slice(0, 12)}` }),
      el('div', { class: 'm', text: `会话 ${fmtClock(segment.t0)} 起 · ${segment.wall_start || ''}` }),
      el('div', { class: 'actions' }, [
        copy, segment.has_subtitles ? el('span', { class: 'm', text: '字幕已就绪' }) : upload,
      ]),
    ]));
  }
}

$('#session-select').addEventListener('change', async (event) => {
  state.sessionId = event.target.value || null;
  await loadSession();
});
$('#session-refresh').addEventListener('click', () => loadSessions(state.sessionId));

$('#btn-create').addEventListener('click', async () => {
  const url = $('#room-url').value.trim();
  if (!url) { toast('先粘一个直播间链接', true); return; }
  const minutes = $('#segment-minutes');
  if (!minutes.reportValidity()) return;
  try {
    if (minutes.value !== '') {
      const health = await api('/api/health');
      if (health.default_segment_minutes == null) {
        throw new Error('重启工作台后才能设置自定义封段间隔');
      }
    }
    const created = await api('/api/sessions', {
      method: 'POST',
      body: JSON.stringify({ url, track_cards: $('#track-cards').checked,
        segment_minutes: minutes.value === '' ? null : minutes.valueAsNumber }),
    });
    toast('已建场次 ' + created.id);
    $('#create-hint').textContent = '场次已建好，点“开始录制”。商品卡需要你另外开一个 Edge 窗口停在直播间页面。';
    await loadSessions(created.id);
  } catch (error) { toast(error.message, true); }
});

async function recordAction(action) {
  if (!state.sessionId) { toast('先建一场', true); return; }
  try {
    await api(`/api/sessions/${state.sessionId}/record/${action}`, { method: 'POST' });
    toast(action === 'start' ? '已开始录制' : '已请求停止并封尾段');
    await loadSession();
  } catch (error) { toast(error.message, true); }
}
$('#btn-record').addEventListener('click', () => recordAction('start'));
$('#btn-stop').addEventListener('click', () => recordAction('stop'));

// ---------- 任务 ----------
async function startJob(path, body, label) {
  try {
    const entry = await api(path, { method: 'POST', body: JSON.stringify(body || {}) });
    state.jobId = entry.id;
    $('#job-meta').textContent = label + ' · ' + entry.id;
    toast('已开始：' + label);
    await pollJob();
  } catch (error) { toast(error.message, true); }
}

async function pollJob() {
  if (!state.jobId) return;
  let entry;
  try { entry = await api('/api/jobs/' + state.jobId); } catch { return; }
  const log = $('#job-log');
  log.textContent = (entry.lines || []).join('\n') || '等待输出……';
  log.scrollTop = log.scrollHeight;
  $('#job-meta').textContent = `${entry.kind} · ${KIND_LABEL[entry.status] || entry.status}`;
  if (entry.status === 'running') return;
  if (entry.status === 'done') {
    toast('完成：' + entry.kind);
    state.jobId = null;
    await loadSession();
    if (state.tab === 'library') await loadStyles();
  } else if (entry.status === 'stopped') {
    state.jobId = null;
    await loadSession();
  } else {
    toast(entry.error || '任务失败', true);
    state.jobId = null;
  }
}

$('#btn-analyze').addEventListener('click', () => {
  if (!state.sessionId) return;
  startJob(`/api/sessions/${state.sessionId}/analyze`, { force: false }, '10 分钟归款');
});

// ---------- 款库 ----------
function libraryParams() {
  return new URLSearchParams(state.libraryScope.map((id) => ['session_ids', id]));
}

function sceneLabel(scene) {
  return scene.started_at.match(/^\d{4}-\d\d-\d\dT\d\d:\d\d/)?.[0].replace('T', ' ') || scene.id;
}

function renderScenes() {
  const host = $('#library-host');
  const scenes = $('#library-scene');
  const labels = new Map();
  for (const scene of state.scenes) {
    if (!labels.has(scene.room_id) || (!labels.get(scene.room_id) && scene.anchor)) {
      labels.set(scene.room_id, scene.anchor);
    }
  }
  if (!labels.has(state.libraryRoom)) state.libraryRoom = labels.keys().next().value || '';
  host.replaceChildren(...Array.from(labels, ([room, anchor]) =>
    el('option', { value: room, text: anchor ? `${anchor} · ${room}` : `直播间 ${room}` })));
  host.value = state.libraryRoom;
  const rows = state.scenes.filter((scene) => scene.room_id === state.libraryRoom);
  const mix = $('#library-mix').checked;
  state.libraryScope = state.libraryScope.filter((id) => rows.some((scene) => scene.id === id));
  if (!mix) state.libraryScope = state.libraryScope.slice(0, 1);
  if (!state.libraryScope.length && rows.length) state.libraryScope = [rows[0].id];
  scenes.multiple = mix;
  scenes.size = mix ? Math.min(5, Math.max(rows.length, 2)) : 1;
  scenes.replaceChildren(...rows.map((scene) => {
    const option = el('option', { value: scene.id, text: sceneLabel(scene) + (scene.status === 'recording' ? ' · 录制中' : '') });
    option.selected = state.libraryScope.includes(scene.id);
    return option;
  }));
}

async function loadStyles() {
  const request = state.libraryRequest = (state.libraryRequest || 0) + 1;
  try {
    const scenes = await api('/api/library/scenes');
    if (request !== state.libraryRequest) return;
    state.scenes = scenes;
    renderScenes();
    const query = libraryParams();
    const [rows, ready] = state.libraryScope.length
      ? await Promise.all([api('/api/styles?' + query), api('/api/readiness?' + query)])
      : [[], null];
    if (request !== state.libraryRequest) return;
    state.styles = rows;
    state.readiness = ready;
    if (!rows.some((row) => row.sku === state.styleSku)) {
      state.styleSku = null;
      $('#style-body').textContent = state.libraryScope.length ? '左边选一个款。' : '还没有录制场次。';
    }
  } catch (error) { toast(error.message, true); return; }
  renderReadiness();
  renderStyles();
  if (state.styleSku) await openStyle(state.styleSku);
}

function renderReadiness() {
  const box = $('#style-summary');
  if (!box) return;
  const data = state.readiness || { summary: {}, styles: [] };
  const s = data.summary || {};
  const parts = [
    `<span class="pill">款 <b>${s.styles || 0}</b></span>`,
    `<span class="pill">可导出 <b>${s.exportable || 0}</b></span>`,
    `<span class="pill">已导出 <b>${s.exported || 0}</b></span>`,
    `<span class="pill">还差素材/证据 <b>${s.blocked || 0}</b></span>`,
  ];
  box.innerHTML = parts.join('');
  const first = (data.styles || []).find((row) => row.blockers?.length && !row.exported?.length);
  if (first) {
    box.appendChild(el('span', { class: 'meta', text: `为什么还没有成片：${first.sku} — ${first.blockers[0]}` }));
  }
}

function renderStyles() {
  const filter = ($('#style-search').value || '').trim().toLowerCase();
  const list = $('#style-list');
  list.innerHTML = '';
  const rows = state.styles.filter((style) =>
    !filter || `${style.sku} ${style.name || ''} ${(style.aliases || []).join(' ')}`.toLowerCase().includes(filter));
  if (!rows.length) {
    list.appendChild(el('li', { class: 'empty', text: state.styles.length ? '没有匹配的款' : '还没有归款结果' }));
    return;
  }
  for (const style of rows) {
    const take = style.take_seconds || 0;
    const ready = Math.round(take / 1.2);
    const blocker = (style.blockers || [])[0];
    list.appendChild(el('li', {
      class: state.styleSku === style.sku ? 'active' : '',
      onclick: () => openStyle(style.sku),
    }, [
      el('div', { class: 't', text: `${style.sku} · ${(style.name || '').slice(0, 22)}` }),
      el('div', { class: 'm', text: `选入 ${fmtClock(take)}（1.2× 后 ${fmtClock(ready)}）· ${(style.days || []).length} 天 · 待核 ${style.pending || 0}` }),
      blocker ? el('div', { class: 'why', text: '还差：' + blocker }) : null,
    ]));
  }
}

$('#style-search').addEventListener('input', renderStyles);
$('#styles-refresh').addEventListener('click', loadStyles);
$('#library-host').addEventListener('change', (event) => {
  state.libraryRoom = event.target.value;
  state.libraryScope = [];
  $('#library-mix').checked = false;
  changeLibraryScope();
});
$('#library-scene').addEventListener('change', (event) => {
  state.libraryScope = Array.from(event.target.selectedOptions, (option) => option.value);
  changeLibraryScope();
});
$('#library-mix').addEventListener('change', changeLibraryScope);

function changeLibraryScope() {
  state.styleSku = null;
  state.styles = [];
  renderStyles();
  $('#style-body').textContent = '读取所选场次…';
  loadStyles();
}

async function openStyle(sku) {
  const request = state.styleRequest = (state.styleRequest || 0) + 1;
  state.styleSku = sku;
  renderStyles();
  const body = $('#style-body');
  body.className = '';
  body.innerHTML = '<div class="empty-state">读取中……</div>';
  let detail, sentenceData;
  const base = '/api/styles/' + encodeURIComponent(sku);
  const query = libraryParams();
  try {
    [detail, sentenceData] = await Promise.all([api(base + '?' + query), api(base + '/sentences?' + query)]);
  } catch (error) {
    if (state.styleSku !== sku || state.styleRequest !== request) return;
    body.innerHTML = '';
    body.appendChild(el('div', { class: 'empty-state', text: error.message }));
    return;
  }
  if (state.styleSku !== sku || state.styleRequest !== request) return;
  const style = detail.style || {};
  body.innerHTML = '';
  body.appendChild(el('div', { class: 'style-head' }, [
    el('h2', { text: style.name || sku }),
    el('span', { class: 'sku', text: sku }),
    el('span', { class: 'meta', text: `${(detail.dates || []).length} 场有素材` }),
  ]));
  const entry = (state.readiness?.styles || []).find((row) => row.sku === sku);
  if (entry && entry.blockers && entry.blockers.length) {
    body.appendChild(el('ul', { class: 'blockers' }, entry.blockers.map((text) => el('li', { text }))));
  }
  const styleSelect = el('select', { 'aria-label': '成片风格' }, [
    el('option', { value: 'classic', text: 'Jarvis 原版' }),
    el('option', { value: 'official', text: '官方参考风格' }),
  ]);
  const modelSelect = el('select', { 'aria-label': '定剪模型' }, [
    el('option', { value: 'deepseek', text: 'DeepSeek' }),
    el('option', { value: 'luna', text: 'Luna' }),
    el('option', { value: 'compare', text: '双模型盲测' }),
  ]);
  const selectionMode = el('select', { 'aria-label': '选句范围' }, [
    el('option', { value: 'prefer', text: '优先用已勾选，可补未用原句' }),
    el('option', { value: 'only', text: '只用我勾选的' }),
  ]);
  const short = el('input', { type: 'checkbox' });
  const selected = new Set();
  body.appendChild(el('div', { class: 'actions' }, [
    styleSelect, modelSelect, selectionMode, el('label', {}, [short, ' 允许 30 秒起短版']),
    el('button', { class: 'primary', text: '同款定剪并导出', onclick: () =>
      startReview(sku, styleSelect.value, modelSelect.value, [...selected], selectionMode.value, short.checked) }),
    el('button', { text: '导出审片草稿', onclick: () => exportStyle(sku, 'draft') }),
  ]));
  body.appendChild(el('div', { id: 'sku-reviews' }));
  loadReviews('#sku-reviews', sku);
  const player = el('div', { class: 'split2' });
  const videoBox = el('div', {}, [el('div', { class: 'empty-state', text: '点左边任意一条 ▶ 回放原声片段' })]);
  player.appendChild(videoBox);
  body.appendChild(player);
  const originals = el('details', { class: 'day' }, [el('summary', {
    text: `勾选原句 · ${sentenceData.sentences.filter((line) => !line.clips.length).length} 句未用`,
  })]);
  body.appendChild(originals);
  if (sentenceData.reason) originals.appendChild(el('p', { text: sentenceData.reason }));
  let group, groupKey;
  for (const row of sentenceData.sentences) {
    const key = row.session_id + ':' + row.round;
    if (key !== groupKey) {
      const scene = state.scenes.find(({ id }) => id === row.session_id);
      group = el('details', { class: 'day' }, [el('summary', {}, [
        el('b', { text: `${scene ? sceneLabel(scene) : row.session_id} · 第 ${row.round} 段讲解` }),
      ])]);
      originals.appendChild(group);
      groupKey = key;
    }
    const checkbox = el('input', { type: 'checkbox', 'aria-label': '选用：' + row.text,
      onchange: (event) => event.target.checked ? selected.add(row.key) : selected.delete(row.key) });
    const usage = row.clips.length
      ? el('details', { class: 'why' }, [
        el('summary', { text: `已用 ${row.clips.length} 次` }),
        el('ul', {}, row.clips.map((title) => el('li', { text: title }))),
      ])
      : el('span', { class: 'why', text: '未用' });
    group.appendChild(el('div', { class: 'rec' }, [
      el('label', { class: 'tc' }, [checkbox, fmtClock(row.at)]),
      el('div', {}, [el('div', { class: 'txt', text: row.text }), usage]),
      el('button', { class: 'ghost', text: '▶', onclick: () => playRecord(row.record, videoBox) }),
    ]));
  }
  const days = el('div', { class: 'days' });
  body.appendChild(days);
  if (!(detail.dates || []).length) {
    days.appendChild(el('div', { class: 'empty-state', text: '这个款还没有选入/舍弃记录。' }));
    return;
  }
  for (const day of detail.dates) {
    const box = el('div', { class: 'day' });
    box.appendChild(el('header', {}, [
      el('b', { text: state.scenes.find(({ id }) => id === day.session_id)?.started_at.slice(0, 16).replace('T', ' ') || day.date }),
      el('span', { class: 'meta', text: `选入 ${day.take} 段 ${fmtClock(day.take_seconds)} · 舍弃 ${day.drop} · 待核 ${day.pending}` }),
    ]));
    for (const row of day.records) {
      box.appendChild(el('div', { class: 'rec' }, [
        el('span', { class: 'tc', text: row.tc || fmtClock(row.in_s) }),
        el('div', {}, [
          el('div', { class: 'txt', text: row.text || '' }),
          el('div', { class: 'why', text: `${row.kind} · 1.2× 后 ${fmtClock(Math.max(0, (row.out_s - row.in_s) / 1.2))}` }),
        ]),
        el('button', { class: 'ghost', text: '▶', onclick: () => playRecord(row.id, videoBox) }),
      ]));
    }
    days.appendChild(box);
  }
}

async function playRecord(id, box) {
  try {
    const record = await api('/api/records/' + encodeURIComponent(id));
    box.innerHTML = '';
    const video = el('video', { controls: '', autoplay: '', src: record.clip });
    box.appendChild(video);
    box.appendChild(el('div', { class: 'why', text: `${record.kind} · ${record.reason || ''} · 依据 ${record.by || ''}` }));
  } catch (error) { toast(error.message, true); }
}

async function exportStyle(sku, mode) {
  try {
    const entry = await api('/api/exports', {
      method: 'POST',
      body: JSON.stringify({ sku, mode, mood: '暖调电钢琴', max_seconds: 80, session_ids: state.libraryScope }),
    });
    state.jobId = entry.id;
    toast('开始渲染：' + (mode === 'final' ? '商用版' : '审片草稿') + '（成片页可看进度）');
    $('#job-meta').textContent = 'export · ' + entry.id;
    switchTab('exports');
  } catch (error) { toast(error.message, true); }
}

// ---------- 未采用 ----------
async function loadUnused() {
  try {
    const date = $('#unused-date').value;
    const [idle, drops, pending] = await Promise.all([
      api('/api/idle' + (date ? '?date=' + date : '')),
      api('/api/records?kind=drop' + (date ? '&date=' + date : '')),
      api('/api/records?kind=pending' + (date ? '&date=' + date : '')),
    ]);
    const select = $('#unused-date');
    const current = select.value;
    select.innerHTML = '<option value="">全部日期</option>';
    for (const day of idle.days || []) {
      if (!Array.from(select.options).some((o) => o.value === day.date)) {
        select.appendChild(el('option', { value: day.date, text: `${day.date}（废话 ${day.total}）` }));
      }
    }
    select.value = current || '';
    const body = $('#unused-body');
    body.className = '';
    body.innerHTML = '';
    const kind = state.unusedKind;
    const rows = kind === 'idle' ? (idle.records || []).map((r) => ({ ...r, text: r.text })) : (kind === 'drop' ? drops : pending);
    if (!rows.length) {
      body.appendChild(el('div', { class: 'empty-state', text: '这一类还没有记录。' }));
      return;
    }
    const table = el('div', {});
    for (const row of rows) {
      const id = row.id;
      const full = row.kind ? row : null;
      const label = full ? full.text : (row.text || '');
      const subtype = full && full.subtype ? ` · ${full.subtype}` : '';
      const box = el('div', { class: 'rec' }, [
        el('span', { class: 'tc', text: full ? `${fmtClock(full.in_s)}–${fmtClock(full.out_s)}` : '' }),
        el('div', {}, [
          el('div', { class: 'txt', text: label }),
          el('div', { class: 'why', text: `${(full && full.date) || ''}${subtype} · ${(full && full.reason) || ''}` }),
        ]),
        el('div', { class: 'actions' }, [
          el('button', { class: 'ghost', text: '▶', onclick: () => playUnused(id) }),
          el('button', { class: 'ghost', text: '改为选入', onclick: () => setVerdict(id, 'take') }),
          el('button', { class: 'ghost', text: '改为废话', onclick: () => setVerdict(id, 'idle') }),
        ]),
      ]);
      table.appendChild(box);
    }
    body.appendChild(table);
    body.appendChild(el('div', { id: 'unused-player' }));
  } catch (error) { toast(error.message, true); }
}

async function playUnused(id) {
  try {
    const record = await api('/api/records/' + encodeURIComponent(id));
    const box = $('#unused-player');
    box.innerHTML = '';
    box.appendChild(el('video', { controls: '', autoplay: '', src: record.clip }));
    box.appendChild(el('div', { class: 'why', text: `${record.kind} · ${record.reason || ''}` }));
  } catch (error) { toast(error.message, true); }
}

async function setVerdict(id, kind) {
  try {
    await api(`/api/records/${encodeURIComponent(id)}/verdict`, {
      method: 'POST',
      body: JSON.stringify({ kind, reason: '人工改判' }),
    });
    toast('已改判为 ' + KIND_LABEL[kind]);
    await loadUnused();
    if (state.tab === 'library') await loadStyles();
  } catch (error) { toast(error.message, true); }
}

$('#unused-kind').addEventListener('change', (event) => { state.unusedKind = event.target.value; loadUnused(); });
$('#unused-date').addEventListener('change', loadUnused);
$('#unused-refresh').addEventListener('click', loadUnused);

// ---------- 同款定剪 ----------
async function startReview(sku, style, model, selected, selection_mode, short) {
  try {
    const job = await api('/api/reviews', { method: 'POST', body: JSON.stringify({
      sku, style, model, selected, selection_mode, short, session_ids: state.libraryScope,
    }) });
    state.jobId = job.id;
    switchTab('exports');
  } catch (error) { toast(error.message, true); }
}

async function loadReviews(selector, sku) {
  const box = $(selector);
  if (!box) return;
  const reveal = !!state.revealReviews;
  const params = sku ? libraryParams() : new URLSearchParams();
  params.set('reveal', reveal);
  if (sku) params.set('sku', sku);
  try {
    const rows = await api('/api/reviews?' + params);
    if ($(selector) !== box || reveal !== !!state.revealReviews) return;
    const stamp = JSON.stringify(rows) + reveal;
    if (box.dataset.stamp === stamp) {
      for (const time of box.querySelectorAll('[data-started]')) {
        time.textContent = fmtClock((Date.now() - Date.parse(time.dataset.started)) / 1000);
      }
      return;
    }
    box.dataset.stamp = stamp;
    box.replaceChildren(el('div', { class: 'actions' }, [
      el('b', { text: '同款定剪' }),
      el('button', { class: 'ghost', text: reveal ? '恢复盲看' : '揭晓模型和用量',
        onclick: () => { state.revealReviews = !reveal; loadReviews(selector, sku); } }),
    ]));
    if (!rows.length) box.appendChild(el('div', { class: 'why', text: '这款还没有定剪记录。' }));
    const labels = { reviewing: '正在审片', approved: '定剪通过', hold: '等补素材', blocked: '校验拦截' };
    for (const row of rows) {
      const details = el('details', { class: 'job' });
      const start = Date.parse(row.started_at);
      const end = row.ended_at ? Date.parse(row.ended_at) : Date.now();
      details.appendChild(el('summary', {}, [
        row.sku + ' · ' + row.id + ' · ' + (labels[row.status] || row.status) + ' · ',
        el('span', { text: fmtClock((end - start) / 1000), 'data-started': row.ended_at ? null : row.started_at }),
        row.export_error ? ' · 成片导出失败' : '',
      ]));
      details.appendChild(el('div', { class: 'why', text: row.input_sentences + ' 条候选原句 · ' + (row.style === 'official' ? '官方参考风格' : 'Jarvis 原版') }));
      if (row.reason || row.export_error) details.appendChild(el('p', { text: row.export_error || row.reason }));
      if (reveal) {
        const u = row.usage || {};
        const input = u.prompt_tokens_details || {};
        const output = u.completion_tokens_details || {};
        const cost = row.standard_usd == null ? '本次无可核对的计价数据' : '参考费用 US$' + row.standard_usd.toFixed(6);
        const n = (v) => v == null ? '—' : v.toLocaleString();
        details.appendChild(el('p', { text: [row.provider + ' · ' + row.model, '输入 ' + n(u.prompt_tokens),
          '读缓存 ' + n(input.cached_tokens ?? u.prompt_cache_hit_tokens), '写缓存 ' + n(input.cache_write_tokens ?? u.cache_creation_input_tokens),
          '输出 ' + n(u.completion_tokens), '其中推理 ' + n(output.reasoning_tokens), '总量 ' + n(u.total_tokens), cost].join(' · ') }));
      }
      if (row.selections?.length) {
        const player = el('div', {});
        details.appendChild(player);
        for (const item of row.selections) {
          details.appendChild(el('div', { class: 'rec' }, [
            el('span', { class: 'tc', text: fmtClock(item.at) }),
            el('div', {}, [el('div', { text: item.text }), el('div', { class: 'why', text: item.role + ' · ' + item.why })]),
            el('button', { class: 'ghost', text: '听原声', onclick: () => {
              player.replaceChildren(el('video', { controls: '', autoplay: '', src: item.url }));
            } }),
          ]));
        }
      }
      box.appendChild(details);
    }
  } catch (error) { if ($(selector) === box) box.replaceChildren(el('div', { class: 'why', text: error.message })); }
}

// ---------- 成片 ----------
async function renderJobs() {
  const box = $('#jobs-body');
  if (!box) return;
  let rows = [];
  try { rows = await api('/api/jobs'); } catch { return; }
  const live = rows.filter((r) => ['export', 'review'].includes(r.kind) && ['running', 'interrupted', 'error'].includes(r.status));
  const stamp = JSON.stringify(live);
  if (box.dataset.stamp === stamp) return;
  box.dataset.stamp = stamp;
  box.className = live.length ? '' : 'empty-state';
  box.innerHTML = '';
  if (!live.length) { box.appendChild(document.createTextNode('当前没有导出任务。')); return; }
  if (!live.some((row) => row.status === 'running')) {
    box.appendChild(el('div', { class: 'meta', text: '当前空闲。下方为失败或已中断的任务。' }));
  }
  for (const row of live) {
    const boxEl = el('div', { class: 'job' + (row.status === 'running' ? '' : ' interrupted') });
    const head = el('h4', { text: `${row.target || ''} · ${row.status === 'running' ? '正在处理' : (row.status === 'error' ? '失败' : '已中断')}` });
    boxEl.appendChild(head);
    const percent = row.status === 'running' ? (row.progress || 0) : (row.progress || 0);
    boxEl.appendChild(el('div', { class: 'stage', text: `${row.stage || ''}${row.detail ? ' · ' + row.detail : ''} · ${percent}%` }));
    const bar = el('div', { class: 'bar' });
    bar.appendChild(el('i', { style: `width:${percent}%` }));
    boxEl.appendChild(bar);
    if (row.error) boxEl.appendChild(el('div', { class: 'why', text: row.error }));
    const logBox = el('pre', { class: 'log', text: '' });
    boxEl.appendChild(logBox);
    const actions = el('div', { class: 'actions' });
    actions.appendChild(el('button', { class: 'ghost', text: '查看完整日志', onclick: async () => {
      try {
        const full = await api('/api/jobs/' + row.id);
        logBox.textContent = (full.lines || []).slice(-40).join('\n');
      } catch (e) { toast(e.message, true); }
    } }));
    if (row.can_dismiss) {
      const label = '移除任务记录（保留日志）';
      actions.appendChild(el('button', {
        class: 'ghost', text: '🗑', title: label, 'aria-label': label,
        onclick: async (event) => {
          const button = event.currentTarget;
          button.disabled = true;
          try {
            await api(`/api/jobs/${encodeURIComponent(row.id)}/dismiss`, { method: 'POST' });
            boxEl.remove();
            delete box.dataset.stamp;
            await renderJobs();
          } catch (error) {
            button.disabled = false;
            toast(error.message, true);
          }
        },
      }));
    }
    boxEl.appendChild(actions);
    box.appendChild(boxEl);
  }
}

async function loadExports() {
  await Promise.all([renderJobs(), loadReviews('#all-reviews')]);
  const body = $('#export-body');
  let rows = [];
  try { rows = await api('/api/exports'); } catch (error) { body.innerHTML = ''; body.appendChild(el('div', { class: 'empty-state', text: error.message })); return; }
  const stamp = JSON.stringify(rows);
  if (body.dataset.stamp === stamp) return;
  body.dataset.stamp = stamp;
  body.innerHTML = '';
  body.className = rows.length ? '' : 'empty-state';
  if (!rows.length) { body.appendChild(document.createTextNode('还没有导出。去款库选一个款导出。')); return; }
  for (const row of rows) {
    const box = el('div', { class: 'export' });
    box.appendChild(el('h4', { text: `${row.title || ''} · ${row.mode || ''}` }));
    box.appendChild(el('div', { class: 'why', text: `${fmtClock(row.seconds)} · ${row.frames} 帧 · ${row.resolution || ''} · 配乐 ${row.music || '无'} · ${(row.bytes / 1048576).toFixed(1)} MB · ${row.verified_at || ''}` }));
    if (row.archive) {
      const archived = row.archive.state === 'archived';
      const note = archived ? '已归档到 E 盘' : '已在 D 盘，可播放 · 等待归档到 E 盘';
      box.appendChild(el('div', { class: 'why', text: note, title: row.archive.error || '' }));
    }
    if (row.exists) {
      box.appendChild(el('video', { controls: '', preload: 'none', src: row.url }));
      const links = el('div', { class: 'actions' });
      links.appendChild(el('a', { href: row.url, target: '_blank', rel: 'noopener' }, ['打开 MP4']));
      if (row.cover_url) links.appendChild(el('a', { href: row.cover_url, target: '_blank', rel: 'noopener' }, ['查看封面']));
      if (row.package_url) links.appendChild(el('a', { href: row.package_url, download: '' }, ['下载 Motion 工程']));
      box.appendChild(links);
    } else {
      box.appendChild(el('div', { class: 'why', text: '文件不在原位置（可能被移动或清理）' }));
    }
    body.appendChild(box);
  }
}

// ---------- 设置 ----------
async function loadDoctor() {
  const body = $('#doctor-body');
  try { state.doctor = await api('/api/doctor'); } catch (error) { body.textContent = error.message; return; }
  body.className = '';
  body.innerHTML = '';
  for (const [name, value] of Object.entries(state.doctor)) {
    if (value && typeof value === 'object' && 'ok' in value) {
      body.appendChild(el('div', { class: 'check-row' }, [
        el('span', { class: 'st ' + (value.ok ? 'ok' : 'bad'), text: value.ok ? 'OK' : '缺' }),
        el('code', { text: name }),
        el('span', { class: 'why', text: String(value.detail || '') }),
      ]));
    }
  }
  const dot = $('#health-dot');
  dot.className = 'dot ' + (state.doctor.ready_for_export && state.doctor.ready_for_export.ok ? 'ok' : 'bad');
}

async function refreshPipeline() {
  const line = $('#pipeline-line');
  if (!line) return;
  try {
    const p = await api('/api/pipeline');
    const stage = { idle: '空闲', sealing: '补封中断的录制块', transcribing: '逐句转写', analyzing: '10 分钟归款', error: '出错' }[p.stage] || p.stage;
    const bits = [`后台：${stage}${p.detail ? '（' + p.detail + '）' : ''}`];
    if (p.sealed) bits.push(`已补封 ${p.sealed}`);
    if (p.transcribed) bits.push(`已转写 ${p.transcribed} 段`);
    if (p.analyzed) bits.push(`已归款 ${p.analyzed} 窗`);
    line.textContent = bits.join(' · ');
    line.style.color = p.stage === 'error' ? '#f2606a' : '';
    if (p.error) line.textContent += ' · ' + String(p.error).slice(0, 120);
    const task = p.transcription;
    const stop = $('#btn-stop-asr');
    stop.hidden = !task || !['running', 'stopping'].includes(task.status);
    stop.disabled = !task || task.status !== 'running';
    $('#asr-line').textContent = task
      ? `${task.status === 'stopping' ? '正在停止' : '本地转写'} · 场次 ${task.session_id} · ${task.done}/${task.total} 段 · 已用 ${fmtClock(Math.max(0, (Date.now() - Date.parse(task.started_at)) / 1000))}${task.current ? ' · ' + task.current : ''}`
      : '本地转写空闲';
    stop.onclick = async () => {
      stop.disabled = true;
      try {
        await api(`/api/sessions/${task.session_id}/transcribe/${task.task_id}/stop`, { method: 'POST' });
        toast('已请求停止该场转写');
      } catch (error) { toast(error.message, true); }
      await refreshPipeline();
    };
  } catch { /* 后端重启中 */ }
}

async function refreshLive() {
  const sessionId = state.sessionId;
  if (!sessionId) return;
  try {
    const live = await api(`/api/sessions/${sessionId}/live`);
    if (state.sessionId !== sessionId) return;
    if (live.segment_count !== state.session?.segment_count) {
      await loadSession();
      return;
    }
    state.session = Object.assign({}, state.session, live);
    renderSession(state.session);
  } catch { /* 后端重启中：下一轮再试，不清空界面 */ }
}

// ---------- 启动 ----------
(async function boot() {
  try {
    await api('/api/health');
    $('#health-dot').className = 'dot ok';
  } catch {
    $('#health-dot').className = 'dot bad';
    toast('后端没有响应', true);
    return;
  }
  loadSessions().catch(error => toast(error.message, true));
  loadDoctor();
  setInterval(async () => {
    if (state.jobId) await pollJob();
    if (state.tab === 'record' && state.sessionId) { await refreshLive(); await refreshPipeline(); }
    if (state.tab === 'exports') await loadExports();
    if (state.tab === 'library' && state.styleSku) await loadReviews('#sku-reviews', state.styleSku);
  }, 2500);
})();
