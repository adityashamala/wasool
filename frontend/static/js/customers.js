import { get } from './api.js';
import { formatINR, formatDate, escapeHtml, statusBadge, emptyState, showError, getParam } from './components.js';

let customers = [];

function renderList(filter = '') {
  const q = filter.trim().toLowerCase();
  const rows = customers.filter((c) => !q || c.name.toLowerCase().includes(q) || String(c.external_ref || '').toLowerCase().includes(q));
  const body = document.getElementById('customers-body');
  if (!rows.length) {
    body.innerHTML = `<tr><td colspan="4">${emptyState('No customers found', q ? 'Try a different search term.' : 'No customer records are available for this business.')}</td></tr>`;
    return;
  }
  body.innerHTML = rows.map((c) => `
    <tr>
      <td><a class="table-link" href="/customers?customer_id=${c.id}">${escapeHtml(c.name)}</a></td>
      <td>${escapeHtml(c.external_ref || '—')}</td>
      <td><span class="badge badge-open">Active</span></td>
      <td class="num"><a class="text-btn" href="/customers?customer_id=${c.id}">View</a></td>
    </tr>`).join('');
}

async function loadDetail(id) {
  if (!id) return;
  const detail = document.getElementById('customer-detail');
  const side = document.getElementById('customer-side');
  detail.innerHTML = `<div class="muted">Loading customer details...</div>`;
  side.innerHTML = `<div class="muted">Loading...</div>`;
  try {
    const [customer, history] = await Promise.all([
      get(`/api/customers/${id}`),
      get(`/api/customers/${id}/payment-history`),
    ]);
    document.getElementById('customer-detail-title').textContent = customer.name;
    document.getElementById('customer-detail-sub').textContent = `${customer.external_ref || 'No reference'} · ${customer.email || 'No email on record'}`;

    const s = history.summary || {};
    const invoices = history.invoices || [];
    const payments = history.payments || [];
    detail.innerHTML = `
      <div class="grid-4" style="margin-bottom:18px;">
        <div class="card metric-card" style="box-shadow:none;"><div class="metric-label">Total invoiced</div><div class="metric-value" style="font-size:1.35rem;">${formatINR(s.total_invoiced_paise || 0)}</div></div>
        <div class="card metric-card" style="box-shadow:none;"><div class="metric-label">Total paid</div><div class="metric-value" style="font-size:1.35rem;">${formatINR(s.total_paid_paise || 0)}</div></div>
        <div class="card metric-card" style="box-shadow:none;"><div class="metric-label">Outstanding</div><div class="metric-value" style="font-size:1.35rem;">${formatINR(s.outstanding_paise || 0)}</div></div>
        <div class="card metric-card" style="box-shadow:none;"><div class="metric-label">Overdue</div><div class="metric-value" style="font-size:1.35rem;">${formatINR(s.overdue_amount_paise || 0)}</div><div class="metric-meta ${ (s.overdue_amount_paise||0) > 0 ? 'bad':'good'}">${Number(s.overdue_invoice_count||0)} overdue invoice(s)</div></div>
      </div>

      <div style="margin-bottom:18px;">
        <div class="split" style="margin-bottom:10px;"><h3 style="margin:0;font-size:.95rem;">Invoices</h3><span class="small muted">${invoices.length} record(s)</span></div>
        <div class="table-wrap"><table><thead><tr><th>Invoice</th><th>Issue</th><th>Due</th><th>Status</th><th class="num">Total</th><th class="num">Paid</th><th class="num">Outstanding</th></tr></thead>
        <tbody>${invoices.length ? invoices.map((inv) => `
          <tr>
            <td>${escapeHtml(inv.invoice_number)}</td>
            <td>${formatDate(inv.issue_date)}</td>
            <td>${formatDate(inv.due_date)}</td>
            <td>${statusBadge(inv.status)}</td>
            <td class="num">${formatINR(inv.total_paise)}</td>
            <td class="num">${formatINR(inv.paid_paise)}</td>
            <td class="num">${formatINR(inv.outstanding_paise)}</td>
          </tr>`).join('') : `<tr><td colspan="7">${emptyState('No invoices', 'No receivable invoices are recorded for this customer.')}</td></tr>`}</tbody></table></div>
      </div>

      <div>
        <div class="split" style="margin-bottom:10px;"><h3 style="margin:0;font-size:.95rem;">Payments received</h3><span class="small muted">${payments.length} record(s)</span></div>
        <div class="table-wrap"><table><thead><tr><th>Date</th><th>Reference</th><th>Status</th><th class="num">Amount</th></tr></thead>
        <tbody>${payments.length ? payments.map((p) => `
          <tr><td>${formatDate(p.payment_date)}</td><td>${escapeHtml(p.reference || '—')}</td><td>${statusBadge(p.status || 'completed')}</td><td class="num">${formatINR(p.amount_paise)}</td></tr>`).join('') : `<tr><td colspan="4">${emptyState('No payments', 'No payments have been recorded for this customer.')}</td></tr>`}</tbody></table></div>
      </div>`;

    const promises = history.promises || [];
    const missed = history.missed_promises || [];
    const followups = history.followups || [];
    const disputes = history.disputes || [];
    side.innerHTML = `
      <div class="stack">
        <div class="list-row"><div><p class="list-title">Missed promises</p><p class="list-sub">Recorded commitments not kept.</p></div><div class="list-right"><span class="badge ${missed.length ? 'badge-missed':'badge-paid'}">${missed.length}</span></div></div>
        <div class="list-row"><div><p class="list-title">Partial payments</p><p class="list-sub">Invoices with partial settlement.</p></div><div class="list-right"><span class="badge ${(s.partial_payment_count||0)?'badge-partial':'badge-open'}">${Number(s.partial_payment_count||0)}</span></div></div>
      </div>
      <div style="margin-top:18px;">
        <h3 style="margin:0 0 10px;font-size:.95rem;">Promises & follow-ups</h3>
        ${promises.length || followups.length ? `<div class="stack">${[...promises, ...followups].sort((a,b)=>new Date(b.occurred_at)-new Date(a.occurred_at)).slice(0,8).map((i) => `
          <div class="list-row"><div><p class="list-title">${escapeHtml(i.type.replace(/_/g,' '))}</p><p class="list-sub">${escapeHtml(i.summary || '')}</p><p class="list-sub">${formatDate(i.occurred_at)}${i.promised_date ? ` · promised ${formatDate(i.promised_date)}` : ''}</p></div><div class="list-right">${statusBadge(i.outcome || 'pending')}</div></div>`).join('')}</div>` : emptyState('No promises/follow-ups', 'No payment promises or follow-up interactions are recorded.')}
      </div>
      <div style="margin-top:18px;">
        <h3 style="margin:0 0 10px;font-size:.95rem;">Disputes</h3>
        ${disputes.length ? `<div class="stack">${disputes.map((d) => `
          <div class="list-row"><div><p class="list-title">Dispute #${d.id}</p><p class="list-sub">${escapeHtml(d.reason || '')}</p></div><div class="list-right">${statusBadge(d.status)}</div></div>`).join('')}</div>` : emptyState('No disputes', 'No disputes recorded for this customer.')}
      </div>`;
  } catch (e) {
    console.error(e);
    detail.innerHTML = emptyState('Unable to load customer', e.message || 'An error occurred.');
    side.innerHTML = '';
  }
}

async function init() {
  try {
    customers = await get('/api/customers');
    renderList('');
    const selected = getParam('customer_id') || (customers[0]?.id ? String(customers[0].id) : null);
    if (selected) loadDetail(selected);
    document.getElementById('customer-search').addEventListener('input', (e) => renderList(e.target.value));
  } catch (e) {
    console.error(e);
    showError(e.message || 'Failed to load customers.');
  }
}
init();
