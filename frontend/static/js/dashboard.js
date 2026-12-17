import { get } from './api.js';
import { formatINR, formatDateTime, escapeHtml, statusBadge, emptyState, showError } from './components.js';

function attentionItem(title, sub, amount, badge, href) {
  return `<div class="list-row">
    <div><p class="list-title">${href ? `<a class="table-link" href="${href}">` : ''}${escapeHtml(title)}${href ? '</a>' : ''}</p><p class="list-sub">${escapeHtml(sub)}</p></div>
    <div class="list-right">${badge || ''}${amount !== undefined ? `<div class="tl-amount" style="margin-top:6px">${escapeHtml(amount)}</div>` : ''}</div>
  </div>`;
}

async function load() {
  try {
    const s = await get('/api/dashboard/summary');
    document.getElementById('kpi-receivables').textContent = formatINR(s.receivables_paise);
    document.getElementById('kpi-overdue').textContent = formatINR(s.overdue_receivables_paise);
    document.getElementById('kpi-payables').textContent = formatINR(s.payables_paise);
    const signalCount = (s.repeated_charge_alerts?.length || 0) + (s.delivery_delays?.length || 0) + (s.customers_with_outstanding || []).filter((c) => (c.missed_promise_count || 0) > 0).length;
    document.getElementById('kpi-signals').textContent = String(signalCount);
    document.getElementById('kpi-overdue-meta').textContent = s.overdue_receivables_paise > 0 ? 'Needs follow-up' : 'No overdue receivables';
    document.getElementById('kpi-overdue-meta').className = 'metric-meta ' + (s.overdue_receivables_paise > 0 ? 'bad' : 'good');
    document.getElementById('kpi-payables-meta').textContent = `Overdue: ${formatINR(s.overdue_payables_paise)}`;
    document.getElementById('kpi-signals-meta').textContent = signalCount > 0 ? 'Repeated charges, delays, or missed promises' : 'No active signals detected';
    document.getElementById('kpi-signals-meta').className = 'metric-meta ' + (signalCount > 0 ? 'warn' : 'good');
    document.getElementById('last-updated').textContent = 'Updated ' + new Date().toLocaleString('en-IN', { day: '2-digit', month: 'short', hour: '2-digit', minute: '2-digit' });

    const items = [];
    (s.customers_with_outstanding || []).forEach((c) => {
      if ((c.overdue_amount_paise || 0) > 0 || (c.missed_promise_count || 0) > 0) {
        items.push(attentionItem(c.name, `${c.missed_promise_count || 0} missed promise(s) recorded`, formatINR(c.overdue_amount_paise || c.outstanding_paise), statusBadge('overdue'), `/customers?customer_id=${c.customer_id}`));
      }
    });
    (s.repeated_charge_alerts || []).forEach((a) => {
      items.push(attentionItem(`${a.supplier_name}: ${a.description}`, `${a.occurrences} occurrences (${a.first_seen || '—'} to ${a.last_seen || '—'}). ${a.evidence || ''}`, formatINR(a.amount_paise), '<span class="badge badge-possible">Potential discrepancy</span>', `/suppliers?supplier_id=${a.supplier_id}`));
    });
    (s.delivery_delays || []).forEach((d) => {
      items.push(attentionItem('Supplier delivery delayed', d.notes || `Delivery #${d.id} was delayed.`, d.promised_date ? `Promised ${d.promised_date}` : undefined, statusBadge('delayed'), `/suppliers?supplier_id=${d.supplier_id}`));
    });
    document.getElementById('attention-list').innerHTML = items.length ? `<div class="stack">${items.join('')}</div>` : emptyState('No urgent signals', 'No overdue balances, repeated charge alerts, or delayed deliveries to review right now.');

    const ev = s.recent_events || [];
    document.getElementById('recent-events').innerHTML = ev.length ? `<div class="stack">${ev.map((e) => `
      <div class="list-row">
        <div><p class="list-title">${escapeHtml(e.title)}</p><p class="list-sub">${formatDateTime(e.occurred_at)} · ${escapeHtml((e.event_type || '').replace(/_/g, ' ').toLowerCase())}</p></div>
        <div class="list-right">${e.amount_paise != null ? `<div class="tl-amount">${formatINR(e.amount_paise)}</div>` : ''}</div>
      </div>`).join('')}</div>` : emptyState('No events yet', 'Financial events will appear here as activity is recorded.');

    const cust = s.customers_with_outstanding || [];
    document.getElementById('customers-outstanding-body').innerHTML = cust.length ? cust.map((c) => `
      <tr>
        <td><a class="table-link" href="/customers?customer_id=${c.customer_id}">${escapeHtml(c.name)}</a></td>
        <td class="num">${formatINR(c.outstanding_paise)}</td>
        <td class="num">${formatINR(c.overdue_amount_paise)}</td>
        <td class="num">${Number(c.missed_promise_count || 0)}</td>
      </tr>`).join('') : `<tr><td colspan="4"><div class="empty"><p class="empty-title">No outstanding customer balances</p><p>All recorded customer invoices are settled.</p></div></td></tr>`;

    const sup = s.suppliers_with_outstanding || [];
    const alerts = s.repeated_charge_alerts || [];
    const supHtml = [];
    if (sup.length) {
      supHtml.push(`<div style="margin-bottom:14px"><div class="small muted" style="margin-bottom:8px;font-weight:600;text-transform:uppercase;letter-spacing:.05em;">Outstanding obligations</div><div class="stack">${sup.map((x) => `
        <div class="list-row"><div><p class="list-title"><a class="table-link" href="/suppliers?supplier_id=${x.supplier_id}">${escapeHtml(x.name)}</a></p><p class="list-sub">Outstanding payable balance</p></div><div class="list-right"><div class="tl-amount">${formatINR(x.outstanding_paise)}</div></div></div>`).join('')}</div></div>`);
    }
    if (alerts.length) {
      supHtml.push(`<div><div class="small muted" style="margin-bottom:8px;font-weight:600;text-transform:uppercase;letter-spacing:.05em;">Repeated charges (evidence-backed)</div><div class="stack">${alerts.map((a) => `
        <div class="list-row"><div><p class="list-title"><a class="table-link" href="/suppliers?supplier_id=${a.supplier_id}">${escapeHtml(a.supplier_name)}</a> · ${escapeHtml(a.description)}</p><p class="list-sub">${escapeHtml(a.evidence || '')}</p></div><div class="list-right"><span class="badge badge-possible">Potential discrepancy</span><div class="tl-amount" style="margin-top:6px">${formatINR(a.amount_paise)}</div></div></div>`).join('')}</div></div>`);
    }
    document.getElementById('supplier-signals').innerHTML = supHtml.length ? supHtml.join('') : emptyState('No supplier signals', 'No outstanding supplier balances or repeated charge alerts were found.');

    const nav = (id, href) => { const el = document.getElementById(id)?.closest('.metric-card'); if (el) { el.style.cursor = 'pointer'; el.onclick = () => { location.href = href; }; } };
    nav('kpi-receivables', '/customers');
    nav('kpi-overdue', '/reports?type=overdue');
    nav('kpi-payables', '/suppliers');
    nav('kpi-signals', '/timeline');
  } catch (e) {
    console.error(e);
    showError(e.message || 'Failed to load dashboard.');
  }
}
load();
