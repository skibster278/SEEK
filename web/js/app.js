import { Core3D } from './core3d.js';
import { Voice } from './voice.js';
import { esc, md, visual } from './render.js';
import { disablePush, enablePush, pushStatus, registerServiceWorker, supported as pushSupported } from './push.js';

const $ = (s, el = document) => el.querySelector(s);
const $$ = (s, el = document) => [...el.querySelectorAll(s)];
const h = (html) => { const t = document.createElement('template'); t.innerHTML = html.trim(); return t.content.firstElementChild; };

// ---------------------------------------------------------------- state
const S = {
  token: '', tasks: new Map(), current: null, settings: {}, backends: [], machines: [], tools: [], vault: [],
  taskState: {}, voiceState: 'idle', stream: null, thinkEl: null, chips: new Map(), acts: new Map(),
  lastAssistant: {}, screenMachine: 'browser', pendingAttachments: [], evalsCache: [], pushStatus: 'checking',
  ttsVoices: [], minimal: false, minimalScreenTimer: null, voiceTurn: false,
};

// Browsers refuse programmatic audio until a real user gesture has happened on the page; SEEK's own
// speech starts later, from a websocket event, with no gesture of its own. Unlock the shared audio
// context (and open the mic stream) on the very first tap anywhere, once — see voice.unlock().
addEventListener('pointerdown', () => voice.unlock(), { once: true });
const PRICES = { // USD per million tokens [input, output]; cache reads 0.1x, writes 1.25x input
  'claude-opus-5-5': [4, 20], 'claude-opus-5': [5, 25], 'claude-fable-5-2': [8, 40], 'claude-fable-5-1': [10, 50],
  'claude-sonnet-5-5': [2, 10], 'claude-sonnet-5': [2, 10], 'claude-haiku-5-5': [0.1, 0.5], 'claude-opus-4-8': [5, 25],
};
const EXAMPLES = [
  'Research the current state of solid-state batteries and give me a sourced brief with a comparison table',
  'Write a Python script that finds duplicate files by hash, test it on sample data, and explain it',
  'Open the sandbox browser, go to news.ycombinator.com and summarize the top 5 stories',
  'Remember that I prefer concise answers with sources',
  'What do you remember about me?',
  'chart 12 19 7 25 31',
];

// ---------------------------------------------------------------- api
function readToken() {
  const m = location.hash.match(/token=([^&]+)/);
  if (m) { localStorage.setItem('seek.token', m[1]); history.replaceState(null, '', location.pathname); }
  return localStorage.getItem('seek.token') || '';
}
async function api(path, opts = {}) {
  const res = await fetch(path, {
    ...opts, headers: { 'Content-Type': 'application/json', Authorization: `Bearer ${S.token}`, ...(opts.headers || {}) },
    body: opts.body && typeof opts.body !== 'string' ? JSON.stringify(opts.body) : opts.body,
  });
  if (res.status === 401) { showAuth(); throw new Error('unauthorized'); }
  const data = res.headers.get('content-type')?.includes('json') ? await res.json() : await res.text();
  if (!res.ok) throw new Error(data?.detail || data?.error || res.statusText);
  return data;
}
const post = (p, body) => api(p, { method: 'POST', body: body || {} });
const patch = (p, body) => api(p, { method: 'PATCH', body });
const del = (p) => api(p, { method: 'DELETE' });

function showAuth() {
  $('#auth').hidden = false;
  $('#token-save').onclick = () => { localStorage.setItem('seek.token', $('#token-input').value.trim()); location.reload(); };
}
function toast(text, level = 'info', ms = 4500) {
  const t = h(`<div class="toast ${level}">${esc(text)}</div>`); $('#toasts').append(t); setTimeout(() => t.remove(), ms);
}

// ---------------------------------------------------------------- 3D core + voice
const core = new Core3D($('#core'), { quality: 'auto' });
function placeCore() {
  // Voice-only mode: orb dead center of the screen (a touch above middle, the mic sits below it).
  if (S.minimal) { core.setFocus(0.5, 0.44); return; }
  const r = $('#center').getBoundingClientRect();
  if (r.width) core.setFocus((r.left + r.width / 2) / innerWidth, (r.top + r.height * 0.36) / innerHeight);
}
addEventListener('resize', placeCore);

const voice = new Voice({
  onInterim: (t) => { $('#input').value = t; autosize(); },
  onFinal: (t) => { $('#input').value = t; S.voiceTurn = true; send(); },
  onLevel: (v) => core.setAudioLevel(v),
  getToken: () => S.token,
  onState: (st, err) => {
    S.voiceState = st === 'error' ? 'idle' : st;
    $('#mic').classList.toggle('listening', st === 'listening');
    $('#voice-status').textContent = st === 'listening' ? 'listening…' : st === 'speaking' ? 'speaking… (click mic to interrupt)' : (err ? `voice: ${err}` : '');
    updateCoreState();
  },
});

// Cutting SEEK off: anything he is doing right now (talking, mid-reply, thinking, running tools).
function isBusy() {
  const st = S.tasks.get(S.current)?.status;
  return !!(voice.speaking || voice._sq || st === 'running' || st === 'waiting');
}
function cutOff() {
  voice.stopSpeaking(); // also silences the rest of a reply that is still streaming in
  const st = S.tasks.get(S.current)?.status;
  if (S.current && (st === 'running' || st === 'waiting')) post(`/api/tasks/${S.current}/stop`).catch(() => {});
}
// Tap the mic or the orb: if he is busy, cut him off first, then start listening to you.
function talkOrInterrupt() {
  if (isBusy()) cutOff();
  voice.listen();
}

function updateCoreState() {
  const states = Object.values(S.taskState);
  let st = 'idle';
  if (S.voiceState === 'listening') st = 'listening';
  else if (states.includes('waiting')) st = 'waiting';
  else if (S.voiceState === 'speaking') st = 'speaking';
  else if (states.includes('acting')) st = 'acting';
  else if (states.includes('thinking')) st = 'thinking';
  else if (states.includes('error')) st = 'error';
  core.setState(st);
  $('#mic').classList.toggle('stop', isBusy());
  $('#state-pill').textContent = st.toUpperCase();
  core.setTasks([...S.tasks.values()].filter((t) => ['running', 'waiting'].includes(t.status)).map((t) => t.status));
}

// ---------------------------------------------------------------- websocket
let ws, wsRetry = 0;
function connect() {
  ws = new WebSocket(`${location.protocol === 'https:' ? 'wss' : 'ws'}://${location.host}/ws?token=${encodeURIComponent(S.token)}`);
  ws.onopen = () => { wsRetry = 0; $('#conn-dot').classList.add('on'); };
  ws.onclose = (e) => {
    $('#conn-dot').classList.remove('on');
    if (e.code === 4401) return showAuth();
    setTimeout(connect, Math.min(8000, 500 * 2 ** wsRetry++));
  };
  ws.onmessage = (m) => { try { handle(JSON.parse(m.data)); } catch (e) { console.error(e, m.data); } };
  clearInterval(S.ping); S.ping = setInterval(() => ws.readyState === 1 && ws.send('ping'), 25000);
}

function handle(ev) {
  const mine = ev.task_id && ev.task_id === S.current;
  switch (ev.type) {
    case 'hello': (ev.approvals || []).forEach(showApproval); break;
    case 'task.created': case 'task.updated': {
      const prev = S.tasks.get(ev.task_id);
      S.tasks.set(ev.task_id, ev.task);
      if (prev && ['running', 'waiting'].includes(prev.status) && ['idle', 'stopped', 'error'].includes(ev.task.status)) runFinished(ev.task_id, ev.task.status);
      if (!['running', 'waiting'].includes(ev.task.status)) delete S.taskState[ev.task_id];
      renderTasks(); if (mine) { renderPlan(ev.task.plan); renderUsage(); setRunning(); }
      updateCoreState(); break;
    }
    case 'task.deleted': S.tasks.delete(ev.task_id); delete S.taskState[ev.task_id]; if (mine) selectTask(null); renderTasks(); updateCoreState(); break;
    case 'message':
      if (ev.role === 'assistant') S.lastAssistant[ev.task_id] = ev.text;
      if (mine) { if (ev.role === 'assistant') finalizeStream(ev.text); else addMessage('user', ev.text, ev.memories); }
      break;
    case 'token': if (mine) { streamToken(ev.text); speakStreamFeed(ev.text); } break;
    case 'thinking': if (mine) streamThinking(ev.text); break;
    case 'tool.start': toolStart(ev, mine); break;
    case 'tool.end': toolEnd(ev, mine); break;
    case 'plan': if (mine) renderPlan(ev.steps); break;
    case 'approval.request': showApproval(ev.request); break;
    case 'open_app': addLaunch(ev); break;
    case 'approval.resolved': $(`#ap-${ev.id}`)?.remove(); break;
    case 'screen': showScreen(ev); break;
    case 'visual': addVisual(ev, mine); break;
    case 'status': S.taskState[ev.task_id] = ev.state; if (ev.state === 'idle') delete S.taskState[ev.task_id]; updateCoreState(); break;
    case 'notice':
      if (mine) addNotice(ev.text, ev.level);
      else if (ev.level !== 'info' || !ev.task_id) toast(ev.text, ev.level);
      break;
    case 'usage': if (mine) { const t = S.tasks.get(ev.task_id); if (t) { t.usage = ev.usage; renderUsage(); } } break;
    case 'memory.changed': if (activeTab() === 'memory') loadMemory(); break;
    case 'machine.updated': if (ev.machine) { S.machines = S.machines.map((m) => (m.id === ev.machine.id ? ev.machine : m)); renderMachines(); renderScreenSelect(); } break;
    case 'files': if (mine) addNotice(`Files: ${ev.paths.map((p) => `<a href="/api/files/${encodeURI(p)}?token=${S.token}" target="_blank">${esc(p)}</a>`).join(', ')}`, 'info', true); break;
    case 'evals.changed': loadEvals(); break;
    case 'tools.changed': S.tools = ev.tools; renderTools(); break;
  }
}

// "Open <App>" buttons. The tap is a real user gesture, which is what lets iOS open another app.
function addLaunch(ev) {
  if (!/^[a-z][a-z0-9+.-]*:/i.test(ev.url || '') || /^(javascript|data|vbscript|file|blob):/i.test(ev.url)) return;
  const a = h(`<a href="${esc(ev.url)}" rel="noopener">▸ Open ${esc(ev.app || 'app')}</a>`);
  a.onclick = () => setTimeout(() => a.remove(), 800);
  $('#launch-bar').append(a);
  setTimeout(() => a.remove(), 90000);
}

// Speak the reply as it is written: sentences go to the voice the moment they complete, so the first
// words are heard about a second after the model starts instead of after it finishes.
function speakStreamFeed(text) {
  if (S.settings.voice?.tts === false || !voice.streamingSpeech) return;
  if (!voice._sq && !voice._sqInterrupted) voice.streamStart();
  voice.streamFeed(text);
}
function runFinished(tid, status) {
  if (tid !== S.current || status !== 'idle') return;
  const text = S.lastAssistant[tid];
  const convo = S.voiceTurn; // keep the back-and-forth going only when the user actually used voice
  const relisten = () => { if (convo) setTimeout(() => voice.listen(), 400); };
  if (S.settings.voice?.tts === false) { if (convo) voice.listen(); }
  else if (voice._sq && voice.streamed) voice.streamEnd(relisten);          // already speaking as it streamed
  else if (voice._sqInterrupted) { /* the user talked over it: stay quiet */ }
  else if (text) { voice.stopSpeaking(); voice.speak(text, relisten); }     // nothing streamed: speak it whole
  else if (convo) voice.listen();
  addRating(tid);
}

// ---------------------------------------------------------------- transcript
const T = () => $('#transcript');
function scrollDown(force) { const t = T(); if (force || t.scrollHeight - t.scrollTop - t.clientHeight < 220) t.scrollTop = t.scrollHeight; }
function addMessage(role, text, memories) {
  $('#welcome')?.remove();
  const el = h(`<div class="msg ${role}">${role === 'assistant' ? md(text) : esc(text).replace(/\n/g, '<br>')}</div>`);
  if (memories?.length) el.append(h(`<div class="mem">recalled: ${memories.map((m) => esc(m.content.slice(0, 60))).join(' · ')}</div>`));
  T().append(el); scrollDown(role === 'user'); return el;
}
function streamToken(text) {
  $('#welcome')?.remove();
  if (!S.stream) { S.stream = { el: h('<div class="msg assistant cursor"></div>'), text: '' }; T().append(S.stream.el); }
  S.stream.text += text;
  if (!S.stream.raf) S.stream.raf = requestAnimationFrame(() => { if (S.stream) { S.stream.el.innerHTML = md(S.stream.text); S.stream.raf = 0; scrollDown(); } });
}
function finalizeStream(text) {
  if (S.stream) { cancelAnimationFrame(S.stream.raf); S.stream.el.classList.remove('cursor'); S.stream.el.innerHTML = md(text); S.stream = null; }
  else addMessage('assistant', text);
  S.thinkEl = null; scrollDown();
}
function streamThinking(text) {
  if (!S.thinkEl) { S.thinkEl = h('<div class="thinking"></div>'); S.thinkEl.onclick = () => S.thinkEl?.classList.toggle('open'); T().append(S.thinkEl); }
  S.thinkEl.textContent += text; scrollDown();
}
function addNotice(text, level = 'info', html = false) {
  T().append(h(`<div class="notice ${level}">${html ? text : esc(text)}</div>`)); scrollDown();
}
function addRating(tid) {
  $$('.rating', T()).forEach((e) => e.remove());
  const t = S.tasks.get(tid);
  const el = h(`<div class="notice rating">Was this useful? <button class="btn small" data-r="1">👍</button> <button class="btn small" data-r="-1">👎</button> <span class="dim">${t?.rating ? '(rated)' : 'ratings select training data'}</span></div>`);
  el.onclick = async (e) => { const r = e.target.dataset?.r; if (!r) return; await patch(`/api/tasks/${tid}`, { rating: +r }); el.querySelector('.dim').textContent = '(thanks — saved)'; };
  T().append(el); scrollDown();
}

function toolStart(ev, mine) {
  core.pulse(ev.risk === 'external' ? 'acting' : 'thinking', ev.server ? 2 : 3);
  if (S.stream && mine) { S.stream.el.classList.remove('cursor'); S.stream = null; }
  S.thinkEl = null;
  const key = ev.id || `${ev.name}-${ev.ts}`;
  const act = h(`<div class="act run"><div class="h"><span class="n">${esc(ev.name)}</span><span class="risk ${ev.risk || 'safe'}">${ev.risk || 'safe'}</span><span class="task-tag">${esc((S.tasks.get(ev.task_id)?.title || '').slice(0, 24))}</span><span class="ms">…</span></div><div class="p">${esc(ev.summary || '')}</div></div>`);
  act.querySelector('.p').onclick = (e) => e.target.classList.toggle('open');
  $('#activity').prepend(act); S.acts.set(key, act);
  while ($('#activity').children.length > 300) $('#activity').lastChild.remove();
  if (mine) { const chip = h(`<div class="toolchip run"><span class="st">●</span><span class="n">${esc(ev.name)}</span><span class="s">${esc(ev.summary || '')}</span></div>`); T().append(chip); S.chips.set(key, chip); scrollDown(); }
  if (ev.args && ev.args.x != null && ev.args.y != null) clickMark(ev.args.x, ev.args.y);
  if (activeTab() !== 'activity') $('[data-tab=activity]').classList.add('badge');
}
function toolEnd(ev, mine) {
  const key = ev.id || [...S.acts.keys()].reverse().find((k) => k.startsWith(ev.name)) || '';
  const act = S.acts.get(key);
  const cls = ev.ok ? 'ok' : 'err';
  if (act) {
    act.className = `act ${cls}`; act.querySelector('.ms').textContent = ev.ms != null ? `${ev.ms} ms` : 'server';
    if (ev.preview) act.querySelector('.p').textContent = ev.preview;
  } else if (ev.server) {
    $('#activity').prepend(h(`<div class="act ${cls}"><div class="h"><span class="n">${esc(ev.name)}</span><span class="ms">server</span></div><div class="p">${esc(ev.preview || '')}</div></div>`));
  }
  const chip = S.chips.get(key);
  if (chip) { chip.className = `toolchip ${cls}`; chip.querySelector('.st').textContent = ev.ok ? '✓' : '✗'; }
}

function renderPlan(steps) {
  const el = $('#plan');
  if (!steps?.length) { el.innerHTML = '<div class="empty">No active plan.</div>'; $('#plan-progress').textContent = ''; return; }
  const icons = { pending: '○', active: '◉', done: '✓', failed: '✗', skipped: '–' };
  el.innerHTML = steps.map((s) => `<div class="step ${s.status}"><span class="ic">${icons[s.status] || '○'}</span><span>${esc(s.title)}${s.note ? `<span class="note">${esc(s.note)}</span>` : ''}</span></div>`).join('');
  $('#plan-progress').textContent = `${steps.filter((s) => s.status === 'done').length}/${steps.length}`;
}
function renderUsage() {
  const t = S.tasks.get(S.current); const u = t?.usage || {};
  if (!t || !u.turns) { $('#usage').innerHTML = ''; return; }
  const model = Object.keys(PRICES).find((m) => (t.backend || '').includes(m));
  let cost = '';
  if (model) {
    const [pi, po] = PRICES[model];
    const usd = ((u.input_tokens || 0) * pi + (u.output_tokens || 0) * po + (u.cache_read_input_tokens || 0) * pi * 0.1 + (u.cache_creation_input_tokens || 0) * pi * 1.25) / 1e6;
    cost = ` · ≈ $${usd.toFixed(usd < 1 ? 4 : 2)}`;
  }
  $('#usage').innerHTML = `${u.turns} turns · in ${(u.input_tokens || 0).toLocaleString()} · out ${(u.output_tokens || 0).toLocaleString()}<br>cache read ${(u.cache_read_input_tokens || 0).toLocaleString()}${cost}<br><span title="${esc(t.backend)}">${esc((t.backend || '').slice(0, 44))}</span>`;
}

// ---------------------------------------------------------------- tasks
function renderTasks() {
  const all = [...S.tasks.values()].filter((t) => !/^\[(eval|practice)\]/.test(t.title)).sort((a, b) => b.updated - a.updated);
  const roots = all.filter((t) => !t.parent_id || !S.tasks.has(t.parent_id));
  const html = [];
  const row = (t, child) => html.push(`<div class="task ${child ? 'child' : ''} ${t.id === S.current ? 'active' : ''}" data-id="${t.id}"><span class="sdot ${t.status}"></span><span class="t" title="${esc(t.title)}">${esc(t.title)}</span><button class="x" data-del="${t.id}" title="Delete">✕</button></div>`);
  for (const t of roots) { row(t); all.filter((c) => c.parent_id === t.id).forEach((c) => row(c, true)); }
  $('#task-list').innerHTML = html.join('') || '<div class="empty">No tasks yet.</div>';
}
$('#task-list').addEventListener('click', async (e) => {
  const d = e.target.dataset.del;
  if (d) { e.stopPropagation(); if (confirm('Delete this task and its history?')) await del(`/api/tasks/${d}`); return; }
  const row = e.target.closest('.task'); if (row) selectTask(row.dataset.id);
});
$('#task-list').addEventListener('dblclick', async (e) => {
  const row = e.target.closest('.task'); if (!row) return;
  const title = prompt('Rename task', S.tasks.get(row.dataset.id)?.title); if (title) await patch(`/api/tasks/${row.dataset.id}`, { title });
});

async function selectTask(id) {
  S.current = id; S.stream = null; S.thinkEl = null; S.chips.clear();
  T().innerHTML = ''; renderTasks();
  if (!id) { welcome(); renderPlan([]); renderUsage(); setRunning(); return; }
  const data = await api(`/api/tasks/${id}`);
  S.tasks.set(id, data.task);
  for (const ev of data.events) {
    if (ev.type === 'message') { ev.role === 'assistant' ? addMessage('assistant', ev.text) : addMessage('user', ev.text, ev.memories); }
    else if (ev.type === 'tool.start') { const chip = h(`<div class="toolchip run"><span class="st">●</span><span class="n">${esc(ev.name)}</span><span class="s">${esc(ev.summary || '')}</span></div>`); T().append(chip); if (ev.id) S.chips.set(ev.id, chip); }
    else if (ev.type === 'tool.end') { const c = S.chips.get(ev.id); if (c) { c.className = `toolchip ${ev.ok ? 'ok' : 'err'}`; c.querySelector('.st').textContent = ev.ok ? '✓' : '✗'; } }
    else if (ev.type === 'visual') T().append(h(visual(ev)));
    else if (ev.type === 'notice') addNotice(ev.text, ev.level);
  }
  renderPlan(data.task.plan); renderUsage(); setRunning(); scrollDown(true);
  if (!data.running && data.events.some((e) => e.type === 'message')) addRating(id);
}
function setRunning() {
  const t = S.tasks.get(S.current); const running = t && ['running', 'waiting'].includes(t.status);
  $('#stop').hidden = !running;
}
function welcome() {
  T().innerHTML = `<div id="welcome"><div class="hello">SEEK online.</div><div class="sub">Ask anything, hand me a multi-step job, or talk to me with the mic. I'll show my plan, actions and screens as I work, and you can interrupt at any time.</div><div class="chips">${EXAMPLES.map((x) => `<span class="chip">${esc(x)}</span>`).join('')}</div></div>`;
  $$('.chip').forEach((c) => (c.onclick = () => { $('#input').value = c.textContent; S.voiceTurn = false; send(); }));
}
async function newTask() { const t = await post('/api/tasks', { title: 'New task' }); S.tasks.set(t.id, t); await selectTask(t.id); $('#input').focus(); return t; }
$('#new-task').onclick = () => { selectTask(null); $('#input').focus(); };

// ---------------------------------------------------------------- composer
const input = $('#input');
function autosize() { input.style.height = 'auto'; input.style.height = Math.min(180, input.scrollHeight) + 'px'; }
input.addEventListener('input', autosize);
input.addEventListener('keydown', (e) => { if (e.key === 'Enter' && !e.shiftKey) { e.preventDefault(); S.voiceTurn = false; send(); } });
$('#send').onclick = () => { S.voiceTurn = false; send(); };
$('#stop').onclick = () => S.current && post(`/api/tasks/${S.current}/stop`);
async function send() {
  const text = input.value.trim(); if (!text && !S.pendingAttachments.length) return;
  voice.stopSpeaking(); voice._sqInterrupted = false; // a new message starts a fresh spoken reply
  input.value = ''; autosize();
  try {
    const payload = { text, attachments: S.pendingAttachments.map((a) => a.path) };
    if (!S.current) await newTask();
    try { await post(`/api/tasks/${S.current}/message`, payload); }
    catch (e) {
      // The server forgets tasks when it restarts/redeploys, but this page still holds the old id:
      // start a fresh task and send again instead of failing.
      if (!/not found/i.test(e.message)) throw e;
      await newTask();
      await post(`/api/tasks/${S.current}/message`, payload);
    }
    S.pendingAttachments = []; renderAttachments();
  } catch (e) { toast(`Send failed: ${e.message}`, 'error'); input.value = text; }
}
$('#mic').onclick = talkOrInterrupt;
// Voice mode: tapping the empty screen (the orb) does the same as the mic.
document.addEventListener('click', (e) => {
  if (!S.minimal) return;
  if (e.target.closest('button, a, input, textarea, select, form, #minimal-screen-overlay, #approvals, #launch-bar, #topbar, #toasts, .toast, .approval')) return;
  talkOrInterrupt();
});
$('#attach').onclick = () => $('#file-input').click();
$('#file-input').onchange = (e) => upload([...e.target.files]);
addEventListener('dragover', (e) => e.preventDefault());
addEventListener('drop', (e) => { e.preventDefault(); upload([...e.dataTransfer.files]); });
async function upload(files) {
  for (const f of files) {
    if (f.size > 25e6) { toast(`${f.name} is over 25 MB`, 'warn'); continue; }
    const data = await new Promise((r) => { const fr = new FileReader(); fr.onload = () => r(fr.result); fr.readAsDataURL(f); });
    try { const res = await post('/api/upload', { name: f.name, data }); S.pendingAttachments.push({ name: f.name, path: res.path }); }
    catch (e) { toast(`Upload failed: ${e.message}`, 'error'); }
  }
  renderAttachments();
}
function renderAttachments() {
  $('#attachments').innerHTML = S.pendingAttachments.map((a, i) => `<span class="att" data-i="${i}" title="click to remove">📎 ${esc(a.name)} ✕</span>`).join('');
  $$('.att').forEach((el) => (el.onclick = () => { S.pendingAttachments.splice(+el.dataset.i, 1); renderAttachments(); }));
}

// global keys
let lastEsc = 0;
addEventListener('keydown', (e) => {
  if (e.key === 'Escape') {
    voice.stopSpeaking();
    if (Date.now() - lastEsc < 900) post('/api/stop_all'); else if (S.current) post(`/api/tasks/${S.current}/stop`);
    lastEsc = Date.now();
  }
  if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === 'k') { e.preventDefault(); selectTask(null); input.focus(); }
  if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === 'm') { e.preventDefault(); voice.listen(); }
});
$('#stop-all').onclick = async () => { voice.stopSpeaking(); const r = await post('/api/stop_all'); toast(`Stopped ${r.stopped} task(s).`); };

// ---------------------------------------------------------------- approvals
function showApproval(req) {
  if ($(`#ap-${req.id}`)) return;
  const el = h(`<div class="approval" id="ap-${req.id}"><h3>APPROVAL REQUIRED · <span class="risk ${req.risk}">${req.risk}</span></h3>
    <div class="sum">${esc(req.summary)}</div><pre>${esc(JSON.stringify(req.args, null, 2))}</pre>
    <div class="row"><input placeholder="optional note to SEEK"><button class="btn primary" data-a="once">Approve</button>
    <button class="btn" data-a="task">Allow for this task</button><button class="btn danger" data-a="deny">Deny</button></div></div>`);
  el.onclick = async (e) => {
    const a = e.target.dataset.a; if (!a) return;
    try { await post(`/api/approvals/${req.id}`, { approved: a !== 'deny', scope: a === 'task' ? 'task' : 'once', note: el.querySelector('input').value }); } catch (err) { toast(err.message, 'error'); }
    el.remove();
  };
  $('#approvals').append(el);
  chime();
}
function chime() {
  try { const c = new AudioContext(), o = c.createOscillator(), g = c.createGain(); o.frequency.value = 880; g.gain.value = 0.04; o.connect(g); g.connect(c.destination); o.start(); o.frequency.exponentialRampToValueAtTime(1320, c.currentTime + 0.12); o.stop(c.currentTime + 0.18); } catch {}
}

// ---------------------------------------------------------------- tabs
function activeTab() { return $('#tabs button.active').dataset.tab; }
$('#tabs').onclick = (e) => {
  const b = e.target.closest('button'); if (!b) return;
  $$('#tabs button').forEach((x) => x.classList.toggle('active', x === b)); b.classList.remove('badge');
  $$('.tab').forEach((t) => t.classList.toggle('active', t.id === `tab-${b.dataset.tab}`));
  ({ memory: loadMemory, evals: loadEvals, machines: renderMachines, tools: renderTools, settings: renderSettings }[b.dataset.tab] || (() => {}))();
};

// ---------------------------------------------------------------- screen
function renderScreenSelect() {
  const sel = $('#screen-machine'); const cur = S.screenMachine;
  sel.innerHTML = S.machines.map((m) => `<option value="${m.id}" ${m.id === cur ? 'selected' : ''}>${esc(m.name)} (${m.kind}${m.connected ? ', connected' : ''})</option>`).join('');
  const m = S.machines.find((x) => x.id === cur); $('#live-toggle').checked = !!m?.live;
  $('#url-bar').style.display = m?.kind === 'browser' ? 'flex' : 'none';
}
$('#screen-machine').onchange = (e) => { S.screenMachine = e.target.value; renderScreenSelect(); };
function showScreen(ev) {
  if (ev.machine_id !== S.screenMachine) {
    if (!ev.task_id) return;
    S.screenMachine = ev.machine_id; renderScreenSelect();
  }
  const img = $('#screen-img'); img.src = `data:image/jpeg;base64,${ev.image}`; img.dataset.w = ev.width; img.dataset.h = ev.height;
  $('#screen-empty').style.display = 'none';
  if (ev.url && document.activeElement !== $('#screen-url')) $('#screen-url').value = ev.url;
  if (ev.task_id && activeTab() !== 'screen') $('[data-tab=screen]').classList.add('badge');
  if (S.minimal) minimalScreenShow(ev);
}

// ---------------------------------------------------------------- minimal (voice-only) mode
function setMinimal(on) {
  S.minimal = on;
  document.body.classList.toggle('minimal', on);
  const btn = $('#minimal-toggle');
  btn.classList.toggle('active', !on); // highlighted while the full menu is open (the non-default state)
  btn.textContent = on ? '☰' : '✕';
  btn.title = on ? 'Open menu (tasks, settings, tools…)' : 'Back to voice mode';
  if (!on) { $('#minimal-screen-overlay').hidden = true; clearTimeout(S.minimalScreenTimer); }
  placeCore(); setTimeout(placeCore, 50);
}
// Floating screen panel (voice mode): shows the live frame + a search bar. Stays up until closed,
// or until it has been idle for a while; once closed, it stays away for 30s so it doesn't nag.
function minimalScreenShow(ev) {
  if (Date.now() < (S.msoClosedUntil || 0)) return;
  const img = $('#minimal-screen-img');
  img.src = `data:image/jpeg;base64,${ev.image}`; img.dataset.w = ev.width; img.dataset.h = ev.height;
  if (ev.url) {
    S.msoUrl = ev.url;
    try { $('#mso-title').textContent = new URL(ev.url).hostname.replace(/^www\./, ''); } catch { $('#mso-title').textContent = 'SCREEN'; }
    if (document.activeElement !== $('#mso-url')) $('#mso-url').value = '';
  }
  $('#minimal-screen-overlay').hidden = false;
  clearTimeout(S.minimalScreenTimer);
  S.minimalScreenTimer = setTimeout(() => { $('#minimal-screen-overlay').hidden = true; }, 60000);
}
$('#mso-close').onclick = () => {
  $('#minimal-screen-overlay').hidden = true; clearTimeout(S.minimalScreenTimer); S.msoClosedUntil = Date.now() + 30000;
};
// Turn what was typed into a page: a URL goes there directly, anything else becomes a search on
// the site you're already on (YouTube search when on YouTube, otherwise DuckDuckGo).
$('#mso-form').onsubmit = (e) => {
  e.preventDefault();
  const q = $('#mso-url').value.trim(); if (!q) return;
  let url;
  if (/^https?:\/\//i.test(q)) url = q;
  else if (/^[\w-]+(\.[\w-]+)+(\/\S*)?$/.test(q) && !/\s/.test(q)) url = `https://${q}`;
  else if (/youtube\.com/i.test(S.msoUrl || '')) url = `https://www.youtube.com/results?search_query=${encodeURIComponent(q)}`;
  else url = `https://duckduckgo.com/?q=${encodeURIComponent(q)}`;
  screenInput({ action: 'goto', url });
  $('#mso-url').value = ''; $('#mso-url').blur();
};
// Tap the frame to click that spot on the page (same mapping as the Screen tab).
$('#minimal-screen-img').onclick = (e) => {
  const img = e.target, w = +img.dataset.w || img.naturalWidth, hh = +img.dataset.h || img.naturalHeight;
  screenInput({ action: 'click', x: Math.round((e.offsetX / img.clientWidth) * w), y: Math.round((e.offsetY / img.clientHeight) * hh) });
};
$('#minimal-toggle').onclick = async () => {
  setMinimal(!S.minimal);
  S.settings = await patch('/api/settings', { ui: { minimal: S.minimal } });
};
function clickMark(x, y) {
  const img = $('#screen-img'); if (!img.src) return;
  const w = +img.dataset.w || img.naturalWidth, hh = +img.dataset.h || img.naturalHeight;
  const m = h('<div class="click-mark"></div>'); m.style.left = `${(x / w) * img.clientWidth}px`; m.style.top = `${(y / hh) * img.clientHeight}px`;
  $('#screen-wrap').append(m); setTimeout(() => m.remove(), 1000);
}
async function screenInput(body) {
  try { await post(`/api/machines/${S.screenMachine}/input`, body); } catch (e) { toast(e.message, 'error'); }
}
$('#screen-img').onclick = (e) => {
  const img = e.target, w = +img.dataset.w || img.naturalWidth, hh = +img.dataset.h || img.naturalHeight;
  const x = Math.round((e.offsetX / img.clientWidth) * w), y = Math.round((e.offsetY / img.clientHeight) * hh);
  clickMark(x, y); screenInput({ action: 'click', x, y });
};
$('#screen-img').addEventListener('wheel', (e) => { e.preventDefault(); screenInput({ action: 'scroll', dy: e.deltaY > 0 ? 400 : -400 }); }, { passive: false });
$('#screen-send').onclick = () => { const v = $('#screen-type').value; if (v) { screenInput({ action: 'type', text: v }); $('#screen-type').value = ''; } };
$$('[data-key]').forEach((b) => (b.onclick = () => screenInput({ action: 'key', keys: b.dataset.key })));
$('#screen-go').onclick = () => screenInput({ action: 'goto', url: $('#screen-url').value });
$('#screen-refresh').onclick = async () => { try { await post(`/api/machines/${S.screenMachine}/connect`); } catch (e) { toast(e.message, 'error'); } };
$('#live-toggle').onchange = async (e) => { try { await post(`/api/machines/${S.screenMachine}/live`, { on: e.target.checked }); } catch (err) { toast(err.message, 'error'); e.target.checked = false; } };

// ---------------------------------------------------------------- visuals
function addVisual(ev, mine) {
  const gal = $('#visuals'); gal.querySelector('.empty')?.remove();
  gal.prepend(h(visual(ev)));
  if (mine) { T().append(h(visual(ev))); scrollDown(); }
  if (activeTab() !== 'visuals') $('[data-tab=visuals]').classList.add('badge');
}

// ---------------------------------------------------------------- memory
async function loadMemory() {
  const q = $('#mem-search').value.trim();
  const rows = await api(`/api/memory${q ? `?q=${encodeURIComponent(q)}` : ''}`);
  $('#memory').innerHTML = rows.map((m) => `<div class="mem" data-id="${m.id}"><div class="meta"><span class="kind">${esc(m.kind)}</span><span>${'★'.repeat(m.importance)}${'☆'.repeat(5 - m.importance)}</span><span>${m.source === 'seek' ? 'learned' : 'you'} · used ${m.uses}×</span>
    <span class="acts"><button class="btn small" data-edit>edit</button><button class="btn small danger" data-del>✕</button></span></div><div class="c">${esc(m.content)}</div>${m.tags ? `<div class="dim small-note">${esc(m.tags)}</div>` : ''}</div>`).join('')
    || '<div class="empty">No memories yet. SEEK saves durable facts and preferences as you work, and you can add your own.</div>';
}
$('#mem-search').oninput = () => { clearTimeout(S.memT); S.memT = setTimeout(loadMemory, 250); };
$('#memory').onclick = async (e) => {
  const row = e.target.closest('.mem'); if (!row) return; const id = row.dataset.id;
  if (e.target.dataset.del !== undefined) { await del(`/api/memory/${id}`); loadMemory(); }
  if (e.target.dataset.edit !== undefined) {
    const c = row.querySelector('.c'); const old = c.textContent;
    c.innerHTML = `<textarea>${esc(old)}</textarea><div class="row" style="display:flex;gap:6px;margin-top:4px"><select>${[1, 2, 3, 4, 5].map((i) => `<option>${i}</option>`).join('')}</select><button class="btn small primary" data-save>save</button></div>`;
    c.querySelector('select').value = row.querySelectorAll('.meta span')[1].textContent.split('★').length - 1;
    c.querySelector('[data-save]').onclick = async () => { await patch(`/api/memory/${id}`, { content: c.querySelector('textarea').value, importance: +c.querySelector('select').value }); loadMemory(); };
  }
};
$('#mem-add').onclick = async () => {
  const content = prompt('New memory (one self-contained statement):'); if (!content) return;
  const kind = prompt('Kind: fact, preference, project, skill, person, note', 'preference') || 'note';
  await post('/api/memory', { content, kind, importance: kind === 'preference' ? 4 : 3 }); loadMemory();
};

// ---------------------------------------------------------------- machines & vault
function renderMachines() {
  const el = $('#machines'); if (!el) return;
  const cards = S.machines.map((m) => {
    const p = m.permissions;
    return `<div class="card" data-id="${m.id}"><h4>${m.kind === 'browser' ? '◧' : '▣'} ${esc(m.name)} <span class="dim">${m.id}</span>
      <span style="margin-left:auto" class="${m.connected ? '' : 'dim'}">${m.connected ? '● connected' : '○ idle'}${m.live ? ' · live' : ''}</span></h4>
      <div class="dim small-note" style="padding:0 0 4px">${esc(m.kind === 'browser' ? (m.config.mode === 'cdp' ? `cloud/remote browser · ${m.config.cdp_url || ''}` : `local Chromium · ${m.config.headless === false ? 'visible window' : 'headless'} · isolated profile`) : (m.config.transport === 'ssh' ? `ssh ${m.config.username || ''}@${m.config.host}:${m.config.port || 22} · display ${m.config.display || ':0'}${m.config.known_hosts === 'accept-unknown' ? ' · ⚠ host key not verified' : ''}` : `local display ${m.config.display || ':0'}`))}</div>
      <div class="row"><label class="toggle"><input type="checkbox" data-p="enabled" ${p.enabled ? 'checked' : ''}> enabled</label>
      <label class="toggle"><input type="checkbox" data-p="allow_gui" ${p.allow_gui ? 'checked' : ''}> screen control</label>
      ${m.kind === 'desktop' ? `<label class="toggle"><input type="checkbox" data-p="allow_shell" ${p.allow_shell ? 'checked' : ''}> shell</label>` : ''}</div>
      <div class="row"><label>approval</label><select data-p="require_approval">${['default', 'always', 'never'].map((o) => `<option ${p.require_approval === o ? 'selected' : ''}>${o}</option>`).join('')}</select></div>
      ${m.kind === 'browser' ? `<div class="row"><label>allowed domains</label><input data-p="allowed_domains" placeholder="any (comma-separated to restrict)" value="${esc((p.allowed_domains || []).join(', '))}"></div>` : ''}
      <div class="row"><button class="btn small" data-act="connect">connect</button><button class="btn small" data-act="view">view</button><button class="btn small" data-act="disconnect">disconnect</button><button class="btn small danger" data-act="delete" style="margin-left:auto">remove</button></div></div>`;
  }).join('');
  el.innerHTML = `${cards}
    <div class="card"><h4>＋ ADD MACHINE</h4>
      <div class="row"><label>name</label><input id="nm-name" placeholder="e.g. Ubuntu VM"></div>
      <div class="row"><label>type</label><select id="nm-type"><option value="ssh">Remote desktop over SSH (Linux/X11)</option><option value="cdp">Cloud / remote browser (CDP URL)</option><option value="local-browser">Local browser (isolated profile)</option><option value="local-desktop">This computer's display</option></select></div>
      <div id="nm-fields"></div>
      <div class="row"><button class="btn primary small" id="nm-add">add</button></div></div>
    <div class="card"><h4>🔐 CREDENTIAL VAULT</h4><div class="dim small-note" style="padding:0 0 6px">Encrypted at rest. SEEK sees names only and types values with type_secret; values never enter the transcript.</div>
      ${S.vault.map((v) => `<div class="row"><span class="nm">${esc(v.name)}</span><span class="dim">${esc(v.description)}${v.machines.length ? ` · ${esc(v.machines.join(', '))}` : ' · any machine'}</span><button class="btn small danger" data-vdel="${esc(v.name)}" style="margin-left:auto">✕</button></div>`).join('') || '<div class="dim">No credentials stored.</div>'}
      <div class="grid2" style="margin-top:8px"><input id="v-name" placeholder="name (e.g. github_password)"><input id="v-value" type="password" placeholder="secret value" autocomplete="new-password"><input id="v-desc" placeholder="description (e.g. GitHub login for me@x.com)"><input id="v-machines" placeholder="restrict to machine ids (optional)"></div>
      <div class="row"><button class="btn small primary" id="v-add">store</button></div></div>`;
  const fields = () => {
    const t = $('#nm-type').value;
    $('#nm-fields').innerHTML = t === 'ssh' ? `<div class="row"><label>host</label><input id="nm-host" placeholder="10.0.0.5"></div><div class="row"><label>port / user</label><input id="nm-port" value="22" style="max-width:70px"><input id="nm-user" placeholder="username"></div>
        <div class="row"><label>private key</label><input id="nm-key" placeholder="~/.ssh/id_ed25519"></div><div class="row"><label>password (vault)</label><input id="nm-pw" placeholder="vault credential name (optional)"></div>
        <div class="row"><label>X display</label><input id="nm-display" value=":0"></div><div class="row"><label>host key</label><select id="nm-kh"><option value="default">verify with ~/.ssh/known_hosts</option><option value="accept-unknown">accept unknown (insecure)</option></select></div>`
      : t === 'cdp' ? '<div class="row"><label>CDP URL</label><input id="nm-cdp" placeholder="wss://connect.browserbase.com?apiKey=… or http://host:9222"></div>'
      : t === 'local-browser' ? '<div class="row"><label class="toggle"><input type="checkbox" id="nm-visible"> show window (not headless)</label></div>'
      : '<div class="row"><label>X display</label><input id="nm-display" value=":0"></div>';
  };
  $('#nm-type').onchange = fields; fields();
  $('#nm-add').onclick = async () => {
    const t = $('#nm-type').value, name = $('#nm-name').value || t;
    const v = (id) => $(id)?.value?.trim();
    let body;
    if (t === 'ssh') body = { name, kind: 'desktop', config: { transport: 'ssh', host: v('#nm-host'), port: +v('#nm-port') || 22, username: v('#nm-user'), key_path: v('#nm-key') || null, password_secret: v('#nm-pw') || null, display: v('#nm-display') || ':0', known_hosts: v('#nm-kh') } };
    else if (t === 'cdp') body = { name, kind: 'browser', config: { mode: 'cdp', cdp_url: v('#nm-cdp') } };
    else if (t === 'local-browser') body = { name, kind: 'browser', config: { mode: 'local', headless: !$('#nm-visible').checked } };
    else body = { name, kind: 'desktop', config: { transport: 'local', display: v('#nm-display') || ':0' } };
    try { await post('/api/machines', body); await refreshMachines(); toast(`Added ${name}. It starts with shell access off and approval set to default.`); } catch (e) { toast(e.message, 'error'); }
  };
  $('#v-add').onclick = async () => {
    try {
      S.vault = await post('/api/vault', { name: v2('#v-name'), value: $('#v-value').value, description: v2('#v-desc'), machines: v2('#v-machines') ? v2('#v-machines').split(',').map((s) => s.trim()) : [] });
      renderMachines(); toast('Credential stored.');
    } catch (e) { toast(e.message, 'error'); }
  };
}
const v2 = (s) => $(s)?.value?.trim();
async function refreshMachines() { S.machines = await api('/api/machines'); S.vault = await api('/api/vault'); renderMachines(); renderScreenSelect(); }
$('#machines').addEventListener('change', async (e) => {
  const card = e.target.closest('.card[data-id]'); const k = e.target.dataset.p; if (!card || !k) return;
  let val = e.target.type === 'checkbox' ? e.target.checked : e.target.value;
  if (k === 'allowed_domains') val = val.split(',').map((s) => s.trim()).filter(Boolean);
  try { await patch(`/api/machines/${card.dataset.id}`, { permissions: { [k]: val } }); await refreshMachines(); } catch (err) { toast(err.message, 'error'); }
});
$('#machines').addEventListener('click', async (e) => {
  if (e.target.dataset.vdel) { S.vault = await del(`/api/vault/${encodeURIComponent(e.target.dataset.vdel)}`); renderMachines(); return; }
  const card = e.target.closest('.card[data-id]'); const a = e.target.dataset.act; if (!card || !a) return;
  const id = card.dataset.id;
  try {
    if (a === 'connect') { e.target.textContent = 'connecting…'; await post(`/api/machines/${id}/connect`); S.screenMachine = id; }
    if (a === 'view') { S.screenMachine = id; renderScreenSelect(); $('[data-tab=screen]').click(); await post(`/api/machines/${id}/connect`); }
    if (a === 'disconnect') await post(`/api/machines/${id}/disconnect`);
    if (a === 'delete' && confirm('Remove this machine from SEEK?')) await del(`/api/machines/${id}`);
  } catch (err) { toast(err.message, 'error'); }
  await refreshMachines();
});

// ---------------------------------------------------------------- tools
function renderTools() {
  const cats = {}; S.tools.forEach((t) => (cats[t.category] ||= []).push(t));
  $('#tools').innerHTML = `<div class="card"><h4>TOOLS <button class="btn small" id="reload-tools" style="margin-left:auto">⟳ reload plugins</button></h4>
    <div class="dim small-note" style="padding:0">Add a tool: drop a .py file with an <code>@tool</code> function into <code>plugins/</code> and click reload. No restart needed.</div>
    ${Object.entries(S.pluginErrors || {}).map(([f, err]) => `<pre class="notice error">${esc(f)}: ${esc(err)}</pre>`).join('')}</div>` +
    Object.entries(cats).map(([c, ts]) => `<div class="card"><h4>${esc(c.toUpperCase())}</h4>${ts.map((t) => `<div class="tool-row"><input type="checkbox" data-tool="${t.name}" ${t.enabled ? 'checked' : ''}>
      <div><span class="nm">${esc(t.name)}</span> <span class="risk ${t.risk}">${t.risk}</span> ${t.source !== 'builtin' ? `<span class="dim">${esc(t.source)}</span>` : ''}<div class="d">${esc(t.description.split('\n')[0])}</div></div></div>`).join('')}</div>`).join('');
  $('#reload-tools').onclick = async () => { const r = await post('/api/tools/reload'); S.pluginErrors = r.errors; S.tools = await api('/api/tools'); renderTools(); toast(`Plugins loaded: ${r.loaded.join(', ') || 'none'}`); };
}
$('#tools').addEventListener('change', async (e) => { const n = e.target.dataset.tool; if (n) S.tools = await patch(`/api/tools/${n}`, { enabled: e.target.checked }); });

// ---------------------------------------------------------------- evals
async function loadEvals() {
  if (activeTab() !== 'evals') return;
  const runs = await api('/api/evals');
  $('#evals').innerHTML = `<div class="card"><h4>EVALUATION</h4><div class="dim small-note" style="padding:0 0 6px">Measure SEEK on fixed tasks to see whether a prompt, tool or model change actually helped. Suites live in <code>evals/suites/</code>.</div>
    <div class="row"><button class="btn small" data-suite="core">run core</button><button class="btn small" data-suite="agentic">run agentic (needs a model)</button></div></div>
    <div class="card"><h4>TRAINING DATA</h4><div class="dim small-note" style="padding:0 0 6px">Export your rated task trajectories as JSONL for fine-tuning your own model (docs/TRAINING.md).</div>
    <div class="row"><a class="btn small" href="/api/export/trajectories?min_rating=1&token=${S.token}" download>export 👍 only</a><a class="btn small" href="/api/export/trajectories?min_rating=0&token=${S.token}" download>export unrated + 👍</a></div></div>
    <div class="card"><h4>RUNS</h4>${runs.map((r) => `<div class="tool-row" data-run="${r.id}" style="cursor:pointer"><span class="nm">${esc(r.suite)}</span><span>${r.passed}/${r.total} · ${(r.score * 100).toFixed(0)}%</span><span class="dim">${esc(r.backend)}:${esc(r.model)}</span><span class="dim" style="margin-left:auto">${new Date(r.created * 1000).toLocaleString()}</span></div>`).join('') || '<div class="dim">No runs yet.</div>'}<div id="run-detail"></div></div>`;
}
$('#evals').addEventListener('click', async (e) => {
  if (e.target.dataset.suite) { await post('/api/evals/run', { suite: e.target.dataset.suite }); toast(`Running ${e.target.dataset.suite} suite…`); }
  const row = e.target.closest('[data-run]');
  if (row) {
    const r = await api(`/api/evals/${row.dataset.run}`);
    $('#run-detail').innerHTML = r.details.map((c) => `<div class="act ${c.skipped ? '' : c.passed ? 'ok' : 'err'}"><div class="h"><span class="n">${esc(c.id)}</span><span class="ms">${c.skipped ? 'skipped' : `${c.seconds}s · ${c.turns} turns`}</span></div>
      <div class="p">${esc(c.skipped ? c.reason : (c.checks || []).map((k) => `${k.ok ? '✓' : '✗'} ${k.check.type} ${JSON.stringify(k.check.value ?? '')} ${k.note || ''}`).join('\n') + (c.error ? `\nerror: ${c.error}` : ''))}</div></div>`).join('');
  }
});

// ---------------------------------------------------------------- settings
function renderSettings() {
  const s = S.settings;
  const voices = (voice.voices || []).filter((v) => v.lang?.startsWith('en'));
  $('#settings').innerHTML = `
  <div class="card"><h4>OWNER</h4>
    <div class="dim small-note" style="padding:0 0 6px">SEEK works for you. Your standing instructions go into its system prompt word for word, on every backend, and into exported training data.</div>
    <div class="row"><label>your name</label><input data-s="owner.name" value="${esc(s.owner?.name || '')}" placeholder="how SEEK addresses you"></div>
    <textarea data-s="owner.instructions" rows="5" style="width:100%;margin-top:6px" placeholder="Standing orders, e.g. tone, priorities, things SEEK should always or never do">${esc(s.owner?.instructions || '')}</textarea></div>
  <div class="card"><h4>REASONING BACKEND</h4>
    <div class="dim small-note" style="padding:0 0 6px">SEEK's orchestration, memory, tools and UI are its own code. The backend is the language model it reasons with. Switch any time; tasks keep their history.</div>
    ${S.backends.map((b) => `<div class="row"><label class="toggle"><input type="radio" name="backend" value="${b.name}" ${s.backend === b.name ? 'checked' : ''}> ${esc(b.label)}</label><span class="${b.available ? '' : 'dim'}">${b.available ? '● ready' : '○ ' + esc(b.status)}</span></div>`).join('')}
    <div class="row"><label>model</label><input data-s="groq.model" list="groq-models" value="${esc(s.groq?.model || 'openai/gpt-oss-20b')}" placeholder="model id" autocapitalize="off" autocorrect="off" spellcheck="false">
      <datalist id="groq-models">${['openai/gpt-oss-20b', 'llama-3.1-8b-instant', 'llama-3.3-70b-versatile', 'openai/gpt-oss-120b',
        'accounts/fireworks/models/kimi-k3', 'accounts/fireworks/models/deepseek-v4p1-flash', 'accounts/fireworks/models/glm-5p3',
        'accounts/fireworks/models/minimax-m3', 'accounts/fireworks/models/glm-5p3-flash', 'accounts/fireworks/models/qwen3p8-max'].map((m) => `<option value="${m}">`).join('')}</datalist></div>
    <div class="row"><label>API base URL</label><input data-s="groq.base_url" value="${esc(s.groq?.base_url || 'https://api.groq.com/openai/v1')}" autocapitalize="off" autocorrect="off" spellcheck="false"></div>
    <div class="dim small-note" style="padding:0 0 6px">Works with any OpenAI-compatible provider (Groq, Fireworks, OpenRouter, DeepSeek…). Keys go in the server's environment, never here: GROQ_API_KEY, FIREWORKS_API_KEY or OPENAI_COMPAT_API_KEY. With FIREWORKS_API_KEY set and the URL left on Groq, SEEK uses Fireworks automatically.</div>
    <div class="row"><label>Claude model</label><input data-s="anthropic.model" value="${esc(s.anthropic.model)}"></div>
    <div class="row"><label>effort</label><select data-s="anthropic.effort">${['low', 'medium', 'high', 'xhigh', 'max'].map((o) => `<option ${s.anthropic.effort === o ? 'selected' : ''}>${o}</option>`).join('')}</select></div>
    <div class="row"><label class="toggle"><input type="checkbox" data-s="anthropic.server_web_search" ${s.anthropic.server_web_search ? 'checked' : ''}> Anthropic-hosted web search/fetch</label></div>
    <div class="row"><label class="toggle"><input type="checkbox" data-s="anthropic.fallbacks" ${s.anthropic.fallbacks ? 'checked' : ''}> server-side fallback model on refusals</label></div>
    <div class="row"><label>Ollama host</label><input data-s="ollama.host" value="${esc(s.ollama.host)}"></div>
    <div class="row"><label>Ollama model</label><input data-s="ollama.model" value="${esc(s.ollama.model)}"></div></div>
  <div class="card"><h4>AUTONOMY & SAFETY</h4>
    <div class="row"><label>approvals</label><select data-s="approvals.mode">${[['ask', 'ask for local code/shell + remote actions'], ['ask_external', 'ask only for remote machines/accounts'], ['auto', 'never ask (machines set to "always" still ask)']].map(([v, l]) => `<option value="${v}" ${s.approvals.mode === v ? 'selected' : ''}>${l}</option>`).join('')}</select></div>
    <div class="row"><label>max steps / message</label><input type="number" data-s="agent.max_steps" value="${s.agent.max_steps}"></div>
    <div class="row"><label>memories recalled</label><input type="number" data-s="agent.auto_recall_memories" value="${s.agent.auto_recall_memories}"></div>
    <div class="row"><label>code timeout (s)</label><input type="number" data-s="code.timeout_s" value="${s.code.timeout_s}"></div>
    <div class="row"><label>search provider</label><select data-s="search.provider"><option ${s.search.provider === 'duckduckgo' ? 'selected' : ''}>duckduckgo</option><option ${s.search.provider === 'brave' ? 'selected' : ''}>brave</option></select></div></div>
  <div class="card"><h4>VOICE & DISPLAY</h4>
    <div class="row"><label class="toggle"><input type="checkbox" data-s="voice.tts" ${s.voice.tts !== false ? 'checked' : ''}> speak replies out loud</label>
      <button class="btn small" id="voice-beep" style="margin-left:auto">🔔 Beep</button>
      <button class="btn small" id="voice-test" style="margin-left:6px">🔊 Test voice</button></div>
    <div id="voice-test-result" class="dim small-note" style="padding:2px 0;white-space:normal">${esc(S.lastVoiceResult || 'Tap 🔔 Beep first — if you hear it, output works. Then 🔊 Test voice. On iPhone: side switch off silent, and press volume-up while it plays (media volume is separate from the ringer).')}</div>
    <div class="row"><label>voice engine</label><select data-s="voice.engine">
      <option value="browser" ${s.voice.engine !== 'neural' ? 'selected' : ''}>device (instant, offline, robotic)</option>
      <option value="neural" ${s.voice.engine === 'neural' ? 'selected' : ''}>realistic (free, needs network)</option>
    </select></div>
    ${s.voice.engine === 'neural'
      ? `<div class="row"><label>realistic voice</label><select data-s="voice.neural_voice">${S.ttsVoices.map((v) => `<option value="${v.name}" ${s.voice.neural_voice === v.name ? 'selected' : ''}>${esc(v.label)}</option>`).join('')}</select></div>`
      : `<div class="row"><label>voice</label><select data-s="voice.voice_name"><option value="">auto</option>${voices.map((v) => `<option ${s.voice.voice_name === v.name ? 'selected' : ''}>${esc(v.name)}</option>`).join('')}</select></div>`}
    <div class="row"><label>rate</label><input type="number" step="0.05" data-s="voice.rate" value="${s.voice.rate}"></div>
    <div class="row"><label>pitch</label><input type="number" step="0.05" data-s="voice.pitch" value="${s.voice.pitch}"></div>
    <div class="row"><label>3D quality</label><select data-s="ui.quality">${['auto', 'high', 'low'].map((o) => `<option ${s.ui.quality === o ? 'selected' : ''}>${o}</option>`).join('')}</select></div>
    <div class="dim small-note" style="padding:0">${s.voice.engine === 'neural'
      ? 'Realistic voice streams free from SEEK\'s server (Microsoft Edge neural voices, then a Google British accent if Edge can\'t be reached, then the device voice) — no key, no account. Tap Test voice to check it on this device.'
      : `Voice uses your browser's speech engines${voice.sttSupported ? '' : ' (speech recognition unavailable here: use Chrome or Edge)'}.`}</div></div>
  <div class="card"><h4>PHONE</h4>
    <div class="dim small-note" style="padding:0 0 6px">On your iPhone: open this page in Safari, tap Share, then "Add to Home Screen". SEEK then opens
      full-screen like an app. This needs SEEK reachable over HTTPS or on the phone's own localhost
      — see docs/MACHINES.md.</div>
    <div class="row"><label>push notifications</label>
      <span id="push-state">${{ unsupported: 'unsupported in this browser', denied: 'blocked by the browser',
        on: '● enabled', off: 'off', checking: 'checking…' }[S.pushStatus] || S.pushStatus}</span>
      ${pushSupported() ? `<button class="btn small" id="push-toggle">${S.pushStatus === 'on' ? 'Disable' : 'Enable'}</button>` : ''}
    </div>
    <div class="dim small-note" style="padding:0">Approval requests can then reach you as a phone notification, like any other installed app.</div></div>
  <div class="dim small-note" style="padding:4px 2px">SEEK v${esc(S.version || '?')} — check this after a deploy to confirm the live site updated.</div>`;
}
$('#settings').addEventListener('click', async (e) => {
  if (e.target.id === 'voice-beep') {
    await voice.unlock(); // this click is a user gesture — unlock audio output
    const ok = await voice._beep();
    const msg = ok ? 'Beep played ✓ — heard it? Then output works; now tap Test voice.'
      : 'Beep was blocked ✗ — tap the orb once, then try again.';
    S.lastVoiceResult = msg;
    const el = $('#voice-test-result'); if (el) el.textContent = msg;
    toast(msg, ok ? 'info' : 'warn', 7000);
    return;
  }
  if (e.target.id === 'voice-test') {
    await voice.unlock(); // this click is a user gesture — unlock audio output first
    const res = $('#voice-test-result'); if (res) res.textContent = 'Testing… (beep, then fetch, then voice)';
    toast('Testing voice…', 'info', 2000);
    const r = await voice.test();
    S.lastVoiceResult = r.detail;
    if (res) res.textContent = r.detail;
    toast(r.ok ? 'Test done — read the line under the button.' : 'Test hit a problem — read the line under the button.', r.ok ? 'info' : 'warn', 6000);
    return;
  }
  if (e.target.id !== 'push-toggle') return;
  if (S.pushStatus === 'on') { await disablePush(api); S.pushStatus = 'off'; }
  else {
    const r = await enablePush(api);
    if (!r.ok) { toast(r.reason, 'warn', 6000); S.pushStatus = await pushStatus(); }
    else { S.pushStatus = 'on'; toast('Push notifications enabled.', 'info', 2500); }
  }
  renderSettings();
});
$('#settings').addEventListener('change', async (e) => {
  let patchObj;
  if (e.target.name === 'backend') patchObj = { backend: e.target.value };
  else if (e.target.dataset.s) {
    const keys = e.target.dataset.s.split('.');
    let v = e.target.type === 'checkbox' ? e.target.checked : e.target.type === 'number' ? +e.target.value : e.target.value;
    patchObj = { [keys[0]]: { [keys[1]]: v } };
  } else return;
  S.settings = await patch('/api/settings', patchObj);
  applySettings();
  if (patchObj.backend) { const st = await api('/api/state'); S.backends = st.backends; renderSettings(); }
  else if (patchObj.voice?.engine) renderSettings();
  toast('Saved.', 'info', 1500);
});
function applySettings() {
  const s = S.settings;
  Object.assign(voice.settings, s.voice || {});
  core.setQuality(s.ui?.quality || 'auto');
  const b = S.backends.find((x) => x.name === s.backend);
  $('#engine-label').textContent = b ? `reasoning: ${b.label}${b.available ? '' : ' — not ready'}` : s.backend;
  $('#engine').title = b ? `${b.label}\n${b.status}\nSEEK's orchestration, memory, tools and UI run locally as SEEK's own code.` : '';
}

// ---------------------------------------------------------------- boot
async function boot() {
  S.token = readToken();
  if (!S.token) return showAuth();
  // The full hint wraps to 3 lines on a phone-width composer, forcing it tall enough to crowd out
  // the actual conversation above it — a real bug, not hypothetical (seen with a live chat open).
  if (window.matchMedia('(max-width: 480px)').matches) input.placeholder = 'Message SEEK…';
  welcome(); placeCore(); setTimeout(placeCore, 300);
  let st;
  try { st = await api('/api/state'); } catch { return; }
  S.settings = st.settings; S.backends = st.backends; S.machines = st.machines; S.tools = st.tools; S.vault = st.vault; S.pluginErrors = st.plugin_errors;
  S.ttsVoices = st.tts_voices || []; S.version = st.version;
  st.tasks.forEach((t) => S.tasks.set(t.id, t));
  st.tasks.filter((t) => ['running', 'waiting'].includes(t.status)).forEach((t) => (S.taskState[t.id] = t.status === 'waiting' ? 'waiting' : 'thinking'));
  applySettings(); setMinimal(!!S.settings.ui?.minimal); renderTasks(); renderScreenSelect(); renderMachines(); renderTools(); updateCoreState();
  (st.approvals || []).forEach(showApproval);
  connect();
  registerServiceWorker();
  pushStatus().then((v) => { S.pushStatus = v; if (activeTab() === 'settings') renderSettings(); });
  const active = st.tasks.find((t) => !/^\[(eval|practice)\]/.test(t.title) && !t.parent_id);
  if (active && Date.now() / 1000 - active.updated < 3600) selectTask(active.id);
  if (!st.backends.find((b) => b.active)?.available) toast(`${st.backends.find((b) => b.active)?.status || 'Backend unavailable'} — open Settings to choose a backend.`, 'warn', 9000);
}
boot();
