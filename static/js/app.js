// Shared helpers for every page
const $ = id => document.getElementById(id);

function escapeHtml(s) {
  return String(s ?? '').replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;');
}

let _toastTimer = null;
function toast(msg) {
  let t = $('toast');
  if (!t) {
    t = document.createElement('div');
    t.id = 'toast';
    t.className = 'toast';
    document.body.appendChild(t);
  }
  t.textContent = msg;
  t.classList.add('show');
  clearTimeout(_toastTimer);
  _toastTimer = setTimeout(() => t.classList.remove('show'), 3500);
}

function showAlert(id, msg, ok = false) {
  const el = $(id);
  if (!el) return toast(msg);
  el.textContent = msg;
  el.className = 'alert show ' + (ok ? 'alert-ok' : 'alert-error');
}

function hideAlert(id) {
  const el = $(id);
  if (el) el.className = 'alert';
}

function goLogin() {
  location.href = '/login?next=' + encodeURIComponent(location.pathname + location.search);
}

let _refreshing = null;
async function refreshSession() {
  if (!_refreshing) {
    _refreshing = fetch('/auth/refresh', {method: 'POST', credentials: 'same-origin'})
      .then(r => r.ok)
      .finally(() => setTimeout(() => { _refreshing = null; }, 0));
  }
  return _refreshing;
}

function errorText(body, status, statusText) {
  const d = body && body.detail;
  if (Array.isArray(d)) return d.map(x => (x.loc ? x.loc[x.loc.length - 1] + ': ' : '') + x.msg).join(', ');
  return d || (body && (body.message || body.error)) || statusText || ('HTTP ' + status);
}

/**
 * JSON fetch. On 401 it refreshes the session once and retries;
 * if that fails it sends the browser to the login page.
 * Pass {auth: false} for login/signup calls.
 */
async function api(path, opts = {}) {
  const {auth = true, json, ...rest} = opts;
  const init = {credentials: 'same-origin', ...rest};
  if (json !== undefined) {
    init.method = init.method || 'POST';
    init.headers = {'Content-Type': 'application/json', ...(init.headers || {})};
    init.body = JSON.stringify(json);
  }
  let r = await fetch(path, init);
  if (r.status === 401 && auth) {
    if (await refreshSession()) r = await fetch(path, init);
    if (r.status === 401) {
      goLogin();
      throw new Error('Session expired');
    }
  }
  let body = null;
  try { body = await r.json(); } catch (e) {}
  if (!r.ok) {
    if (r.status === 403 && auth && body && /approval/i.test(body.detail || '')) location.href = '/pending';
    throw new Error(errorText(body, r.status, r.statusText));
  }
  return body;
}

async function logout() {
  try { await fetch('/auth/logout', {method: 'POST', credentials: 'same-origin'}); } catch (e) {}
  location.href = '/login';
}

/** A nav link is active for its own page and its sub-pages (longest matching link wins) */
function isActiveLink(href, here, links) {
  const matches = l => here === l || here.startsWith(l + '/');
  if (!matches(href)) return false;
  return !links.some(o => o.href.length > href.length && matches(o.href));
}

function setNavCount(id, n) {
  const el = $(id);
  if (!el) return;
  el.textContent = n;
  el.style.display = n ? 'inline' : 'none';
  // on phones the links are inside the menu, so the menu button shows that something is waiting
  const dot = $('menuDot');
  if (dot) dot.classList.toggle('hidden', ![...document.querySelectorAll('#mainNav .nav-count')].some(c => c.style.display !== 'none'));
}

function toggleMenu(open) {
  const nav = $('mainNav');
  if (!nav) return;
  const show = open === undefined ? nav.classList.contains('hidden') : open;
  nav.classList.toggle('hidden', !show);
  nav.classList.toggle('flex', show);
  $('menuBtn').setAttribute('aria-expanded', show);
}

/** Render the top bar. links: [{href, label, id?}] */
function renderTopbar(me, links) {
  const bar = document.createElement('header');
  bar.className = 'sticky top-0 z-40 border-b border-slate-200 bg-white/85 backdrop-blur dark:border-slate-800 dark:bg-slate-900/85';
  const here = location.pathname;
  const initial = escapeHtml((me.name || me.email || '?').trim().charAt(0).toUpperCase());
  bar.innerHTML = `
    <div class="mx-auto flex max-w-6xl flex-wrap items-center gap-x-4 gap-y-2 px-4 py-2.5">
      <button type="button" class="btn btn-ghost btn-icon relative -ml-2 lg:hidden" id="menuBtn" onclick="toggleMenu()" aria-label="Menu" aria-controls="mainNav" aria-expanded="false">
        <svg class="size-5" viewBox="0 0 20 20" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" aria-hidden="true"><path d="M3 5h14M3 10h14M3 15h14"/></svg>
        <span id="menuDot" class="absolute top-1 right-1 hidden size-2 rounded-full bg-rose-500"></span>
      </button>
      <a href="/" class="flex items-center gap-2.5 font-bold text-slate-900 hover:text-slate-900 dark:text-white dark:hover:text-white">
        <span class="logo">📱</span><span class="hidden sm:inline">FB Automation</span>
      </a>
      <nav id="mainNav" class="order-last hidden w-full flex-col gap-0.5 border-t border-slate-200 pt-2 lg:order-none lg:flex lg:w-auto lg:flex-row lg:border-0 lg:pt-0 dark:border-slate-800">
        ${links.map(l => `<a href="${l.href}" class="nav-link ${isActiveLink(l.href, here, links) ? 'active' : ''}">${escapeHtml(l.label)}${l.id ? `<span class="nav-count" id="${l.id}" style="display:none"></span>` : ''}</a>`).join('')}
        <button type="button" class="nav-link cursor-pointer text-left lg:hidden" onclick="logout()">🚪 Log out</button>
      </nav>
      <div class="ml-auto flex items-center gap-1.5">
        <div class="relative" id="bellWrap">
          <button type="button" class="btn btn-ghost btn-icon relative" id="bellBtn" onclick="toggleBell(event)" aria-label="Notifications" aria-expanded="false" title="Notifications">
            🔔<span id="bellCount" class="nav-count absolute -top-0.5 -right-0.5 !ml-0" style="display:none"></span>
          </button>
          <div id="bellPanel" class="card absolute right-0 z-50 mt-2 hidden w-80 !p-0 shadow-xl max-sm:fixed max-sm:inset-x-3 max-sm:top-14 max-sm:w-auto" role="dialog" aria-label="Notifications">
            <div class="flex items-center justify-between border-b border-slate-200 px-4 py-3 dark:border-slate-800">
              <span class="text-sm font-semibold text-slate-900 dark:text-white">Notifications</span>
              <button type="button" class="text-xs font-medium text-brand-600 hover:underline dark:text-brand-400" onclick="markAllRead()">Mark all read</button>
            </div>
            <div id="bellList" class="max-h-96 overflow-y-auto"></div>
          </div>
        </div>
        ${themeButtonHtml()}
        <a href="/account" class="flex items-center gap-2 rounded-lg px-2 py-1.5 text-sm text-slate-700 hover:bg-slate-100 hover:text-slate-900 dark:text-slate-300 dark:hover:bg-slate-800 dark:hover:text-white" title="${escapeHtml(me.name)} (${escapeHtml(me.email)}) - Account">
          <span class="inline-flex size-8 items-center justify-center rounded-full bg-brand-100 text-sm font-bold text-brand-700 dark:bg-brand-500/20 dark:text-brand-300">${initial}</span>
        </a>
        <button class="btn btn-secondary btn-sm max-lg:hidden" onclick="logout()">Log out</button>
      </div>
    </div>`;
  document.body.prepend(bar);
}

const ADMIN_LINKS = [
  {href: '/admin/dashboard', label: '📊 Dashboard'},
  {href: '/admin/campaigns', label: '📋 Campaigns', id: 'navCampaigns'},
  {href: '/admin', label: '🤖 Automation'},
  {href: '/admin/users', label: '👥 Users', id: 'navPending'},
  {href: '/admin/audit', label: '🧾 Audit log'},
  {href: '/admin/settings', label: '🔑 Settings'},
];
const USER_LINKS = [
  {href: '/app', label: '📋 My campaigns'},
];

// ---------- notifications (bell) ----------

let _bellItems = [];

function safeLink(link) {
  return typeof link === 'string' && link.startsWith('/') && !link.startsWith('//') ? link : null;
}

function renderBell(res) {
  _bellItems = res.items || [];
  const count = $('bellCount');
  if (count) { count.textContent = res.unread > 99 ? '99+' : res.unread; count.style.display = res.unread ? 'inline' : 'none'; }
  const list = $('bellList');
  if (!list) return;
  list.innerHTML = _bellItems.length ? _bellItems.map(n => `
    <button type="button" onclick="openNotification(${n.id})"
      class="block w-full border-b border-slate-100 px-4 py-3 text-left transition last:border-b-0 hover:bg-slate-50 dark:border-slate-800 dark:hover:bg-slate-800/50 ${n.read ? '' : 'bg-brand-50/60 dark:bg-brand-500/5'}">
      <div class="flex items-start gap-2">
        <span class="mt-1.5 size-2 shrink-0 rounded-full ${n.read ? 'bg-transparent' : 'bg-brand-500'}"></span>
        <span class="min-w-0">
          <span class="block text-sm ${n.read ? 'text-slate-700 dark:text-slate-300' : 'font-semibold text-slate-900 dark:text-white'}">${escapeHtml(n.title)}</span>
          ${n.body ? `<span class="mt-0.5 block truncate text-xs muted">${escapeHtml(n.body)}</span>` : ''}
          <span class="mt-0.5 block text-xs muted">${timeAgo(n.created_at)}</span>
        </span>
      </div>
    </button>`).join('')
    : '<div class="px-4 py-10 text-center text-sm muted">🔕 Nothing yet</div>';
}

async function loadBell() {
  try { renderBell(await api('/api/notifications')); } catch (e) {}
}

function toggleBell(ev) {
  ev.stopPropagation();
  const panel = $('bellPanel');
  toggleMenu(false);
  const open = panel.classList.toggle('hidden') === false;
  $('bellBtn').setAttribute('aria-expanded', open);
  if (open) loadBell();
}

async function openNotification(id) {
  const n = _bellItems.find(x => x.id === id);
  try { renderBell(await api('/api/notifications/read', {json: {ids: [id]}})); } catch (e) {}
  const link = n && safeLink(n.link);
  if (link) location.href = link;
}

async function markAllRead() {
  try { renderBell(await api('/api/notifications/read', {json: {}})); } catch (e) {}
}

document.addEventListener('click', e => {
  const nav = $('mainNav');
  if (nav && nav.classList.contains('flex') && !nav.contains(e.target) && !$('menuBtn').contains(e.target)) toggleMenu(false);
  const panel = $('bellPanel');
  if (panel && !panel.classList.contains('hidden') && !$('bellWrap').contains(e.target)) {
    panel.classList.add('hidden');
    $('bellBtn').setAttribute('aria-expanded', 'false');
  }
});
document.addEventListener('keydown', e => {
  if (e.key === 'Escape') toggleMenu(false);
  if (e.key === 'Escape' && $('bellPanel') && !$('bellPanel').classList.contains('hidden')) {
    $('bellPanel').classList.add('hidden');
    $('bellBtn').setAttribute('aria-expanded', 'false');
  }
});

/** Load the logged-in user and draw the top bar for their role */
async function initPage() {
  const me = await api('/auth/me');
  renderTopbar(me, me.role === 'admin' ? ADMIN_LINKS : USER_LINKS);
  loadBell();
  setInterval(loadBell, 30000);
  if (me.role === 'admin') {
    api('/api/admin/users?status_filter=pending').then(res => setNavCount('navPending', res.counts.pending)).catch(() => {});
    api('/api/admin/campaigns?status_filter=attention').then(res => setNavCount('navCampaigns', res.needs_attention)).catch(() => {});
  }
  return me;
}

// Campaign status -> [badge class, label for admins, label for the owner]
const CAMPAIGN_STATUS = {
  submitted: ['badge-blue', 'New request', 'Waiting for a plan'],
  proposed: ['badge-amber', 'Plan sent', 'Needs your approval'],
  changes_requested: ['badge-red', 'Changes requested', 'Changes requested'],
  user_approved: ['badge-green', 'Approved', 'Approved'],
  rejected: ['badge-muted', 'Rejected', 'Declined'],
  cancelled: ['badge-muted', 'Cancelled', 'Cancelled'],
  scheduled: ['badge-blue', 'Scheduled', 'Scheduled'],
  running: ['badge-amber', 'Running', 'Running'],
  completed: ['badge-green', 'Completed', 'Completed'],
  partial: ['badge-amber', 'Partly completed', 'Partly completed'],
  failed: ['badge-red', 'Failed', "Couldn't complete"],
  stopped: ['badge-muted', 'Stopped', 'Stopped'],
  interrupted: ['badge-red', 'Interrupted', 'Paused'],
};

// Timeline wording for each status
const EVENT_TEXT = {
  submitted: 'Request submitted', proposed: 'Plan proposed', changes_requested: 'Changes requested',
  user_approved: 'Plan approved', rejected: 'Request rejected', cancelled: 'Request cancelled',
  scheduled: 'Scheduled to run', running: 'Started running', completed: 'Completed',
  partial: 'Finished (partly)', failed: 'Finished (failed)', stopped: 'Stopped', interrupted: 'Interrupted',
  message: '✉️ Message to the user',
};

/** One progress bar per action: progress = {like: {done, total, failed?...}, ...} */
function progressBars(progress, detailed = false) {
  const names = {like: '👍 Likes', comment: '💬 Comments', share: '↗️ Shares'};
  return Object.entries(progress || {}).map(([a, p]) => {
    const pct = p.total ? Math.round(p.done / p.total * 100) : 0;
    const extra = detailed ? [
      p.failed ? `<span class="text-rose-600 dark:text-rose-400">${p.failed} failed</span>` : '',
      p.skipped ? `<span>${p.skipped} skipped</span>` : '',
      p.unknown ? `<span class="text-amber-600 dark:text-amber-400" title="Interrupted during this action: check the phone">${p.unknown} unknown</span>` : '',
      p.running ? `<span class="text-brand-600 dark:text-brand-400">${p.running} running</span>` : '',
    ].filter(Boolean).join(' · ') : '';
    return `<div>
      <div class="mb-1 flex items-baseline justify-between gap-2 text-sm">
        <span class="font-medium text-slate-800 dark:text-slate-200">${names[a] || escapeHtml(a)}</span>
        <span class="text-xs muted"><b class="text-slate-800 dark:text-slate-200">${p.done}</b> of ${p.total} done${extra ? ' · ' + extra : ''}</span>
      </div>
      <div class="progress !my-0"><div style="width:${pct}%"></div></div>
    </div>`;
  }).join('');
}

function campaignBadge(status, forOwner = false) {
  const [cls, adminLabel, ownerLabel] = CAMPAIGN_STATUS[status] || ['badge-muted', status, status];
  return `<span class="badge ${cls}">${escapeHtml(forOwner ? ownerLabel : adminLabel)}</span>`;
}

const ACTION_ICONS = {like: '👍 Like', comment: '💬 Comment', share: '↗️ Share'};

function actionChips(actions) {
  return (actions || []).map(a => `<span class="badge badge-muted">${ACTION_ICONS[a] || escapeHtml(a)}</span>`).join(' ');
}

/** "in 5 min", "3 h ago" ... */
function timeAgo(s) {
  const d = new Date(s);
  if (isNaN(d)) return '';
  const sec = Math.round((Date.now() - d) / 1000);
  // the database clock can be a little ahead of the browser's
  if (sec > -120 && sec < 45) return 'just now';
  const abs = Math.abs(sec);
  const [n, unit] = abs < 60 ? [abs, 's'] : abs < 3600 ? [Math.round(abs / 60), 'min'] :
                    abs < 86400 ? [Math.round(abs / 3600), 'h'] : [Math.round(abs / 86400), 'd'];
  return sec >= 0 ? `${n} ${unit} ago` : `in ${n} ${unit}`;
}

/** Path id for pages like /app/campaigns/12 */
function pathId() {
  const m = location.pathname.match(/\/campaigns\/(\d+)/);
  return m ? parseInt(m[1], 10) : null;
}

function fmtDate(s) {
  if (!s) return '—';
  const d = new Date(s);
  return isNaN(d) ? s : d.toLocaleString();
}
