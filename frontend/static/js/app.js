import { get, post } from './api.js';

function initials(text) {
  const parts = String(text || 'W').trim().split(/\s+/).filter(Boolean);
  return ((parts[0]?.[0] || 'W') + (parts[1]?.[0] || '')).toUpperCase();
}

function applyTheme(theme) {
  const t = theme === 'dark' ? 'dark' : 'light';
  document.documentElement.setAttribute('data-theme', t);
  try { localStorage.setItem('wasool_theme', t); } catch {}
  const lightBtn = document.getElementById('theme-light-btn');
  const darkBtn = document.getElementById('theme-dark-btn');
  lightBtn?.classList.toggle('active', t === 'light');
  darkBtn?.classList.toggle('active', t === 'dark');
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
    set('hero-avatar', initials(biz));
    set('hero-greeting-name', `Hi, ${biz}`);
    return me;
  } catch (e) {
    if (!location.pathname.startsWith('/login')) {
      location.href = '/login?next=' + encodeURIComponent(location.pathname + location.search);
    }
    throw e;
  }
}

let searchIndexCache = null;
async function getSearchIndex() {
  if (searchIndexCache) return searchIndexCache;
  const staticPages = [
    { label: 'Overview Dashboard', tag: 'Page', href: '/dashboard' },
    { label: 'Customers & Receivables', tag: 'Page', href: '/customers' },
    { label: 'Suppliers & Payables', tag: 'Page', href: '/suppliers' },
    { label: 'Financial Timeline', tag: 'Page', href: '/timeline' },
    { label: 'Wasool AI Intelligence', tag: 'Page', href: '/intelligence' },
    { label: 'Import Financial Data', tag: 'Page', href: '/imports' },
    { label: 'Reports & CSV Export', tag: 'Page', href: '/reports' },
  ];
  try {
    const [customers, suppliers] = await Promise.all([
      get('/api/customers').catch(() => []),
      get('/api/suppliers').catch(() => []),
    ]);
    const custItems = (customers || []).map((c) => ({
      label: c.name,
      tag: 'Customer',
      href: `/customers?customer_id=${c.id}`,
    }));
    const supItems = (suppliers || []).map((s) => ({
      label: s.name,
      tag: 'Supplier',
      href: `/suppliers?supplier_id=${s.id}`,
    }));
    searchIndexCache = [...custItems, ...supItems, ...staticPages];
  } catch {
    searchIndexCache = staticPages;
  }
  return searchIndexCache;
}

function wireSearch() {
  const input = document.getElementById('global-search');
  const dropdown = document.getElementById('search-dropdown');
  if (!input || !dropdown) return;

  const renderResults = async (q) => {
    const items = await getSearchIndex();
    const term = q.trim().toLowerCase();
    const matches = term
      ? items.filter((i) => i.label.toLowerCase().includes(term) || i.tag.toLowerCase().includes(term)).slice(0, 7)
      : items.slice(0, 6);
    if (!matches.length) {
      dropdown.innerHTML = `<div class="small muted" style="padding:10px 12px;">No matching pages, customers, or suppliers.</div>`;
    } else {
      dropdown.innerHTML = matches.map((m) => `
        <a class="search-result" href="${m.href}">
          <span>${m.label.replace(/[<>&"']/g, '')}</span>
          <span class="search-result-tag">${m.tag}</span>
        </a>`).join('');
    }
    dropdown.classList.add('open');
  };

  input.addEventListener('focus', () => renderResults(input.value));
  input.addEventListener('input', () => renderResults(input.value));
  document.addEventListener('click', (e) => {
    if (!dropdown.contains(e.target) && e.target !== input) dropdown.classList.remove('open');
  });
  document.addEventListener('keydown', (e) => {
    if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === 'k') {
      e.preventDefault();
      input.focus();
      input.select();
    } else if (e.key === 'Escape') {
      dropdown.classList.remove('open');
    }
  });
}

function wireShell() {
  let savedTheme = 'light';
  try { savedTheme = localStorage.getItem('wasool_theme') || 'light'; } catch {}
  applyTheme(savedTheme);

  document.getElementById('theme-light-btn')?.addEventListener('click', () => applyTheme('light'));
  document.getElementById('theme-dark-btn')?.addEventListener('click', () => applyTheme('dark'));

  const avatarBtn = document.getElementById('topbar-avatar');
  const popover = document.getElementById('profile-popover');
  avatarBtn?.addEventListener('click', (e) => {
    e.stopPropagation();
    popover?.classList.toggle('open');
  });
  document.addEventListener('click', (e) => {
    if (popover?.classList.contains('open') && !popover.contains(e.target) && e.target !== avatarBtn) {
      popover.classList.remove('open');
    }
  });

  const logoutBtn = document.getElementById('logout-btn');
  logoutBtn?.addEventListener('click', async () => {
    logoutBtn.disabled = true;
    try { await post('/api/auth/logout', {}); } catch {}
    window.location.href = '/login';
  });

  wireSearch();
}

if (!location.pathname.startsWith('/login')) {
  wireShell();
  requireAuth().catch(() => {});
}
