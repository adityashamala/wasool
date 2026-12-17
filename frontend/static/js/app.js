
import { get, post } from './api.js';

function initials(text) {
  const parts = String(text || 'W').trim().split(/\s+/).filter(Boolean);
  return ((parts[0]?.[0] || 'W') + (parts[1]?.[0] || '')).toUpperCase();
}

export async function requireAuth() {
  try {
    const me = await get('/api/auth/me');
    window.__wasoolUser = me;
    const name = me.email || 'User';
    const biz = me.business_name || `Business #${me.business_id}`;
    const set = (id, v) => { const el = document.getElementById(id); if (el) el.textContent = v; };
    set('sidebar-user', name);
    set('sidebar-business', biz);
    set('topbar-business', biz);
    set('topbar-avatar', initials(biz));
    return me;
  } catch (e) {
    if (!location.pathname.startsWith('/login')) location.href = '/login?next=' + encodeURIComponent(location.pathname + location.search);
    throw e;
  }
}

function wireShell() {
  const btn = document.getElementById('logout-btn');
  btn?.addEventListener('click', async () => {
    btn.disabled = true;
    try { await post('/api/auth/logout', {}); } catch {}
    window.location.href = '/login';
  });
  const toggle = document.getElementById('mobile-nav-toggle');
  const sidebar = document.getElementById('sidebar');
  toggle?.addEventListener('click', () => sidebar?.classList.toggle('open'));
  document.addEventListener('click', (e) => {
    if (!sidebar?.classList.contains('open')) return;
    if (sidebar.contains(e.target) || toggle.contains(e.target)) return;
    sidebar.classList.remove('open');
  });
}

if (!location.pathname.startsWith('/login')) {
  wireShell();
  requireAuth().catch(() => {});
}
