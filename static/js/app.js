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

/** Render the top bar. links: [{href, label, id?}] */
function renderTopbar(me, links) {
  const bar = document.createElement('header');
  bar.className = 'topbar';
  const here = location.pathname;
  bar.innerHTML = `
    <a class="brand" href="/"><span class="logo">📱</span> FB Automation</a>
    <nav>${links.map(l => `<a href="${l.href}" class="${here === l.href ? 'active' : ''}">${escapeHtml(l.label)}${l.id ? `<span class="count" id="${l.id}" style="display:none"></span>` : ''}</a>`).join('')}</nav>
    <div class="who">
      ${me.role === 'admin' ? '<span class="badge badge-accent">Admin</span>' : ''}
      <span>${escapeHtml(me.name)}</span><span class="email">(${escapeHtml(me.email)})</span>
      <a class="btn btn-ghost btn-sm" href="/account">⚙️ অ্যাকাউন্ট</a>
      <button class="btn btn-ghost btn-sm" onclick="logout()">লগআউট</button>
    </div>`;
  document.body.prepend(bar);
}

const ADMIN_LINKS = [
  {href: '/admin', label: '🤖 অটোমেশন'},
  {href: '/admin/users', label: '👥 ইউজার', id: 'navPending'},
];
const USER_LINKS = [
  {href: '/app', label: '🏠 হোম'},
];

/** Load the logged-in user and draw the top bar for their role */
async function initPage() {
  const me = await api('/auth/me');
  renderTopbar(me, me.role === 'admin' ? ADMIN_LINKS : USER_LINKS);
  if (me.role === 'admin') {
    api('/api/admin/users?status_filter=pending').then(res => {
      const el = $('navPending');
      if (el && res.counts.pending) { el.textContent = res.counts.pending; el.style.display = 'inline'; }
    }).catch(() => {});
  }
  return me;
}

function fmtDate(s) {
  if (!s) return '—';
  const d = new Date(s);
  return isNaN(d) ? s : d.toLocaleString();
}
