const INR = new Intl.NumberFormat('en-IN', { style: 'currency', currency: 'INR', minimumFractionDigits: 2, maximumFractionDigits: 2 });
const INR_WHOLE = new Intl.NumberFormat('en-IN', { style: 'currency', currency: 'INR', maximumFractionDigits: 0 });

export function paiseToRupees(paise) {
  return Number(paise || 0) / 100;
}
export function formatINR(paise) {
  return INR.format(paiseToRupees(paise));
}
export function formatINRWhole(paise) {
  return INR_WHOLE.format(paiseToRupees(paise));
}
export function formatCompactINR(paise) {
  const val = Math.abs(paiseToRupees(paise));
  const sign = paise < 0 ? '-' : '';
  if (val >= 10000000) return `${sign}₹${(val / 10000000).toFixed(1)}Cr`;
  if (val >= 100000) return `${sign}₹${(val / 100000).toFixed(1)}L`;
  if (val >= 1000) return `${sign}₹${(val / 1000).toFixed(1)}K`;
  return `${sign}₹${Math.round(val)}`;
}
export function formatDate(value) {
  if (!value) return '—';
  const d = new Date(value);
  if (!Number.isNaN(d.getTime())) return d.toLocaleDateString('en-IN', { day: '2-digit', month: 'short', year: 'numeric' });
  const d2 = new Date(String(value) + 'T00:00:00');
  if (!Number.isNaN(d2.getTime())) return d2.toLocaleDateString('en-IN', { day: '2-digit', month: 'short', year: 'numeric' });
  return String(value);
}
export function formatDateTime(value) {
  if (!value) return '—';
  const d = new Date(value);
  if (Number.isNaN(d.getTime())) return formatDate(value);
  return d.toLocaleString('en-IN', { day: '2-digit', month: 'short', year: 'numeric', hour: '2-digit', minute: '2-digit' });
}
export function escapeHtml(str) {
  return String(str ?? '').replace(/[&<>"']/g, (s) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[s]));
}
export function titleCase(s) {
  return String(s || '').replace(/_/g, ' ').toLowerCase().replace(/\b\w/g, (c) => c.toUpperCase());
}
export function statusBadge(status) {
  const s = String(status || 'unknown').toLowerCase();
  const map = {
    paid: ['Paid', 'badge-paid'],
    completed: ['Completed', 'badge-paid'],
    overdue: ['Overdue', 'badge-overdue'],
    open: ['Open', 'badge-open'],
    partially_paid: ['Partial', 'badge-partial'],
    disputed: ['Disputed', 'badge-disputed'],
    pending: ['Pending', 'badge-pending'],
    delayed: ['Delayed', 'badge-delayed'],
    delivered: ['Delivered', 'badge-paid'],
    cancelled: ['Cancelled', 'badge-open'],
    missed: ['Missed', 'badge-missed'],
    kept: ['Kept', 'badge-paid'],
    resolved: ['Resolved', 'badge-resolved'],
    confirmed: ['Confirmed', 'badge-confirmed'],
    possible_dependency: ['Possible', 'badge-possible'],
    unrelated: ['Unrelated', 'badge-open'],
    resolved_corrected: ['Corrected', 'badge-resolved'],
  };
  const [label, cls] = map[s] || [titleCase(s), 'badge-open'];
  return `<span class="badge ${cls}">${escapeHtml(label)}</span>`;
}
export function emptyState(title, message) {
  return `<div class="empty"><p class="empty-title">${escapeHtml(title)}</p><p>${escapeHtml(message)}</p></div>`;
}
export function showError(message) {
  const el = document.getElementById('page-error');
  if (!el) return;
  el.style.display = message ? '' : 'none';
  el.textContent = message || '';
}
export function getParam(name) {
  return new URLSearchParams(window.location.search).get(name);
}
export function downloadCsv(filename, rows) {
  const esc = (v) => {
    const s = String(v ?? '');
    return /[",\n]/.test(s) ? '"' + s.replace(/"/g, '""') + '"' : s;
  };
  const csv = rows.map((r) => r.map(esc).join(',')).join('\n');
  const blob = new Blob([csv], { type: 'text/csv;charset=utf-8;' });
  const url = URL.createObjectURL(blob);
  const a = document.createElement('a');
  a.href = url; a.download = filename; document.body.appendChild(a); a.click(); a.remove();
  URL.revokeObjectURL(url);
}
