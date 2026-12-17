import { get } from './api.js';
import { formatINR, formatDate, escapeHtml, statusBadge, emptyState, showError, getParam } from './components.js';

let suppliers = [];

function renderList(filter = '') {
  const q = filter.trim().toLowerCase();
  const rows = suppliers.filter((s) => !q || s.name.toLowerCase().includes(q) || String(s.external_ref || '').toLowerCase().includes(q));
  const body = document.getElementById('suppliers-body');
  if (!rows.length) {
    body.innerHTML = `<tr><td colspan="4">${emptyState('No suppliers found', q ? 'Try a different search term.' : 'No supplier records are available for this business.')}</td></tr>`;
    return;
  }
  body.innerHTML = rows.map((s) => `
    <tr>
      <td><a class="table-link" href="/suppliers?supplier_id=${s.id}">${escapeHtml(s.name)}</a></td>
      <td>${escapeHtml(s.external_ref || '—')}</td>
      <td><span class="badge badge-open">Active</span></td>
      <td class="num"><a class="text-btn" href="/suppliers?supplier_id=${s.id}">View</a></td>
    </tr>`).join('');
}

async function loadDetail(id) {
  if (!id) return;
  const detail = document.getElementById('supplier-detail');
  const side = document.getElementById('supplier-side');
  detail.innerHTML = `<div class="muted">Loading supplier details...</div>`;
  side.innerHTML = `<div class="muted">Loading...</div>`;
  try {
    const [supplier, history] = await Promise.all([
      get(`/api/suppliers/${id}`),
      get(`/api/suppliers/${id}/invoice-history`),
    ]);
    document.getElementById('supplier-detail-title').textContent = supplier.name;
    document.getElementById('supplier-detail-sub').textContent = `${supplier.external_ref || 'No reference'} · ${supplier.email || 'No email on record'}`;

    const s = history.summary || {};
    const invoices = history.invoices || [];
    const payments = history.payments || [];
    const repeats = history.repeated_charges || [];
    const repeatCount = s.repeated_charge_count ?? repeats.length;

    detail.innerHTML = `
      <div class="grid-4" style="margin-bottom:18px;">
        <div class="card metric-card" style="box-shadow:none;"><div class="metric-label">Total invoiced</div><div class="metric-value" style="font-size:1.35rem;">${formatINR(s.total_invoiced_paise || 0)}</div></div>
        <div class="card metric-card" style="box-shadow:none;"><div class="metric-label">Total paid</div><div class="metric-value" style="font-size:1.35rem;">${formatINR(s.total_paid_paise || 0)}</div></div>
        <div class="card metric-card" style="box-shadow:none;"><div class="metric-label">Outstanding</div><div class="metric-value" style="font-size:1.35rem;">${formatINR(s.outstanding_paise || 0)}</div></div>
        <div class="card metric-card" style="box-shadow:none;"><div class="metric-label">Repeated charges</div><div class="metric-value" style="font-size:1.35rem;">${Number(repeatCount)}</div><div class="metric-meta ${repeatCount > 0 ? 'warn' : 'good'}">${repeatCount > 0 ? 'Review evidence' : 'No repeats detected'}</div></div>
      </div>

      <div style="margin-bottom:18px;">
        <div class="split" style="margin-bottom:10px;"><h3 style="margin:0;font-size:.95rem;">Supplier invoices & charges</h3><span class="small muted">${invoices.length} record(s)</span></div>
        <div class="table-wrap"><table><thead><tr><th>Invoice</th><th>Issue</th><th>Due</th><th>Status</th><th>Items</th><th class="num">Total</th><th class="num">Paid</th><th class="num">Outstanding</th></tr></thead>
        <tbody>${invoices.length ? invoices.map((inv) => `
          <tr>
            <td>${escapeHtml(inv.invoice_number)}</td>
            <td>${formatDate(inv.issue_date)}</td>
            <td>${formatDate(inv.due_date)}</td>
            <td>${statusBadge(inv.status)}</td>
            <td>${(inv.items || []).length ? inv.items.map((it) => `<div class="small">${escapeHtml(it.description)} <span class="muted">(${formatINR(it.line_total_paise)})</span></div>`).join('') : '<span class="muted">—</span>'}</td>
            <td class="num">${formatINR(inv.total_paise)}</td>
            <td class="num">${formatINR(inv.paid_paise)}</td>
            <td class="num">${formatINR(inv.outstanding_paise)}</td>
          </tr>`).join('') : `<tr><td colspan="8">${emptyState('No invoices', 'No supplier invoices are recorded for this supplier.')}</td></tr>`}</tbody></table></div>
      </div>

      <div>
        <div class="split" style="margin-bottom:10px;"><h3 style="margin:0;font-size:.95rem;">Payments made</h3><span class="small muted">${payments.length} record(s)</span></div>
        <div class="table-wrap"><table><thead><tr><th>Date</th><th>Reference</th><th>Status</th><th class="num">Amount</th></tr></thead>
        <tbody>${payments.length ? payments.map((p) => `
          <tr><td>${formatDate(p.payment_date)}</td><td>${escapeHtml(p.reference || '—')}</td><td>${statusBadge(p.status || 'completed')}</td><td class="num">${formatINR(p.amount_paise)}</td></tr>`).join('') : `<tr><td colspan="4">${emptyState('No payments', 'No supplier payments have been recorded.')}</td></tr>`}</tbody></table></div>
      </div>`;

    const disputes = history.disputes || [];
    const deliveries = history.deliveries || [];
    side.innerHTML = `
      <div style="margin-bottom:18px;">
        <h3 style="margin:0 0 10px;font-size:.95rem;">Repeated / unexpected charges</h3>
        ${repeats.length ? `<div class="stack">${repeats.map((r) => `
          <div class="list-row">
            <div>
              <p class="list-title">${escapeHtml(r.description)}</p>
              <p class="list-sub">Seen ${r.occurrences} time(s) · ${formatDate(r.first_seen)} to ${formatDate(r.last_seen)}</p>
              <p class="list-sub">${escapeHtml(r.evidence || '')}</p>
            </div>
            <div class="list-right"><span class="badge badge-possible">Potential discrepancy</span><div class="tl-amount" style="margin-top:6px;">${formatINR(r.amount_paise)}</div></div>
          </div>`).join('')}</div>` : emptyState('No repeated charges', 'No repeated same-description, same-amount supplier charges were detected.')}
      </div>
      <div style="margin-bottom:18px;">
        <h3 style="margin:0 0 10px;font-size:.95rem;">Deliveries</h3>
        ${deliveries.length ? `<div class="stack">${deliveries.map((d) => `
          <div class="list-row"><div><p class="list-title">Delivery #${d.id}${d.related_invoice_id ? ` · Invoice #${d.related_invoice_id}` : ''}</p><p class="list-sub">${escapeHtml(d.notes || '')}</p><p class="list-sub">Promised ${formatDate(d.promised_date)}${d.actual_date ? ` · Actual ${formatDate(d.actual_date)}` : ''}</p></div><div class="list-right">${statusBadge(d.status)}</div></div>`).join('')}</div>` : emptyState('No deliveries', 'No supplier delivery records found.')}
      </div>
      <div>
        <h3 style="margin:0 0 10px;font-size:.95rem;">Disputes</h3>
        ${disputes.length ? `<div class="stack">${disputes.map((d) => `
          <div class="list-row"><div><p class="list-title">Dispute #${d.id}</p><p class="list-sub">${escapeHtml(d.reason || '')}</p></div><div class="list-right">${statusBadge(d.status)}</div></div>`).join('')}</div>` : emptyState('No disputes', 'No supplier disputes recorded.')}
      </div>`;
  } catch (e) {
    console.error(e);
    detail.innerHTML = emptyState('Unable to load supplier', e.message || 'An error occurred.');
    side.innerHTML = '';
  }
}

async function init() {
  try {
    suppliers = await get('/api/suppliers');
    renderList('');
    const selected = getParam('supplier_id') || (suppliers[0]?.id ? String(suppliers[0].id) : null);
    if (selected) loadDetail(selected);
    document.getElementById('supplier-search').addEventListener('input', (e) => renderList(e.target.value));
  } catch (e) {
    console.error(e);
    showError(e.message || 'Failed to load suppliers.');
  }
}
init();
