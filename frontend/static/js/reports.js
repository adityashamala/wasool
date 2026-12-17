import { get } from './api.js';
import { formatINR, formatDate, escapeHtml, statusBadge, emptyState, showError, downloadCsv } from './components.js';

let lastRows = [];
let lastHeaders = [];
let lastTitle = 'report';

function inRange(dateStr, from, to) {
  if (!dateStr) return true;
  const d = String(dateStr).slice(0, 10);
  if (from && d < from) return false;
  if (to && d > to) return false;
  return true;
}

function setTable(headers, rows) {
  lastHeaders = headers;
  lastRows = rows;
  document.getElementById('report-head').innerHTML = `<tr>${headers.map((h) => `<th class="${h.align === 'right' ? 'num' : ''}">${escapeHtml(h.label)}</th>`).join('')}</tr>`;
  document.getElementById('report-body').innerHTML = rows.length
    ? rows.map((r) => `<tr>${headers.map((h) => `<td class="${h.align === 'right' ? 'num' : ''}">${h.html ? h.html(r) : escapeHtml(String(r[h.key] ?? '—'))}</td>`).join('')}</tr>`).join('')
    : `<tr><td colspan="${headers.length}">${emptyState('No records', 'No data matched the selected report filters.')}</td></tr>`;
}

async function runReport() {
  const type = document.getElementById('report-type').value;
  const from = document.getElementById('date-from').value;
  const to = document.getElementById('date-to').value;
  showError('');
  try {
    if (type === 'receivables') {
      const [customers, invoices] = await Promise.all([get('/api/customers'), get('/api/invoices')]);
      const byId = new Map(customers.map((c) => [c.id, c.name]));
      const rows = invoices
        .filter((i) => String(i.direction || '').toLowerCase() === 'receivable' && inRange(i.issue_date, from, to))
        .map((i) => ({ ...i, party: byId.get(i.customer_id) || `Customer #${i.customer_id}` }));
      const total = rows.reduce((a, r) => a + (r.outstanding_paise || 0), 0);
      document.getElementById('report-count').textContent = String(rows.length);
      document.getElementById('report-total').textContent = formatINR(total);
      document.getElementById('report-notes').textContent = 'Outstanding amount across filtered receivable invoices.';
      document.getElementById('report-title').textContent = 'Customer receivables';
      document.getElementById('report-sub').textContent = 'Receivable invoices with paid/outstanding amounts from backend records.';
      lastTitle = 'customer-receivables';
      setTable([
        { label: 'Customer', key: 'party' },
        { label: 'Invoice', key: 'invoice_number' },
        { label: 'Issue date', html: (r) => escapeHtml(formatDate(r.issue_date)) },
        { label: 'Due date', html: (r) => escapeHtml(formatDate(r.due_date)) },
        { label: 'Status', html: (r) => statusBadge(r.status) },
        { label: 'Total', align: 'right', html: (r) => escapeHtml(formatINR(r.total_paise)) },
        { label: 'Paid', align: 'right', html: (r) => escapeHtml(formatINR(r.paid_paise)) },
        { label: 'Outstanding', align: 'right', html: (r) => escapeHtml(formatINR(r.outstanding_paise)) },
      ], rows);
      return;
    }

    if (type === 'overdue') {
      const [customers, invoices] = await Promise.all([get('/api/customers'), get('/api/invoices')]);
      const byId = new Map(customers.map((c) => [c.id, c.name]));
      const rows = invoices
        .filter((i) => String(i.direction || '').toLowerCase() === 'receivable' && String(i.status || '').toLowerCase() === 'overdue' && inRange(i.due_date, from, to))
        .map((i) => ({ ...i, party: byId.get(i.customer_id) || `Customer #${i.customer_id}` }));
      const total = rows.reduce((a, r) => a + (r.outstanding_paise || 0), 0);
      document.getElementById('report-count').textContent = String(rows.length);
      document.getElementById('report-total').textContent = formatINR(total);
      document.getElementById('report-notes').textContent = 'Overdue is determined by due date and outstanding balance (paid invoices are never overdue).';
      document.getElementById('report-title').textContent = 'Overdue invoices';
      document.getElementById('report-sub').textContent = 'Overdue receivable invoices requiring follow-up.';
      lastTitle = 'overdue-invoices';
      setTable([
        { label: 'Customer', key: 'party' },
        { label: 'Invoice', key: 'invoice_number' },
        { label: 'Due date', html: (r) => escapeHtml(formatDate(r.due_date)) },
        { label: 'Status', html: (r) => statusBadge(r.status) },
        { label: 'Outstanding', align: 'right', html: (r) => escapeHtml(formatINR(r.outstanding_paise)) },
        { label: 'Total', align: 'right', html: (r) => escapeHtml(formatINR(r.total_paise)) },
      ], rows);
      return;
    }

    if (type === 'supplier_obligations') {
      const [suppliers, invoices] = await Promise.all([get('/api/suppliers'), get('/api/invoices')]);
      const byId = new Map(suppliers.map((s) => [s.id, s.name]));
      const rows = invoices
        .filter((i) => String(i.direction || '').toLowerCase() === 'payable' && inRange(i.issue_date, from, to))
        .map((i) => ({ ...i, party: byId.get(i.supplier_id) || `Supplier #${i.supplier_id}` }));
      const total = rows.reduce((a, r) => a + (r.outstanding_paise || 0), 0);
      document.getElementById('report-count').textContent = String(rows.length);
      document.getElementById('report-total').textContent = formatINR(total);
      document.getElementById('report-notes').textContent = 'Outstanding amount across filtered supplier/payable invoices.';
      document.getElementById('report-title').textContent = 'Supplier obligations';
      document.getElementById('report-sub').textContent = 'Payable invoices and outstanding obligations to suppliers.';
      lastTitle = 'supplier-obligations';
      setTable([
        { label: 'Supplier', key: 'party' },
        { label: 'Invoice', key: 'invoice_number' },
        { label: 'Issue date', html: (r) => escapeHtml(formatDate(r.issue_date)) },
        { label: 'Due date', html: (r) => escapeHtml(formatDate(r.due_date)) },
        { label: 'Status', html: (r) => statusBadge(r.status) },
        { label: 'Total', align: 'right', html: (r) => escapeHtml(formatINR(r.total_paise)) },
        { label: 'Outstanding', align: 'right', html: (r) => escapeHtml(formatINR(r.outstanding_paise)) },
      ], rows);
      return;
    }

    if (type === 'repeated_charges') {
      const [suppliers, summary] = await Promise.all([get('/api/suppliers'), get('/api/dashboard/summary')]);
      const alerts = summary?.repeated_charge_alerts || [];
      const byId = new Map(suppliers.map((s) => [s.id, s.name]));
      const rows = alerts
        .filter((a) => inRange(a.last_seen, from, to))
        .map((a) => ({ ...a, supplier: byId.get(a.supplier_id) || a.supplier_name || `Supplier #${a.supplier_id}` }));
      const total = rows.reduce((a, r) => a + (r.amount_paise || 0), 0);
      document.getElementById('report-count').textContent = String(rows.length);
      document.getElementById('report-total').textContent = formatINR(total);
      document.getElementById('report-notes').textContent = 'Repeated same-description, same-amount charges. Review evidence before action.';
      document.getElementById('report-title').textContent = 'Repeated supplier charges';
      document.getElementById('report-sub').textContent = 'Evidence-backed repeated charge signals from supplier invoice line items.';
      lastTitle = 'repeated-supplier-charges';
      setTable([
        { label: 'Supplier', key: 'supplier' },
        { label: 'Description', key: 'description' },
        { label: 'Occurrences', align: 'right', html: (r) => escapeHtml(String(r.occurrences)) },
        { label: 'First seen', html: (r) => escapeHtml(formatDate(r.first_seen)) },
        { label: 'Last seen', html: (r) => escapeHtml(formatDate(r.last_seen)) },
        { label: 'Amount', align: 'right', html: (r) => escapeHtml(formatINR(r.amount_paise)) },
        { label: 'Evidence', key: 'evidence' },
      ], rows);
      return;
    }

    if (type === 'events') {
      const [events, customers, suppliers] = await Promise.all([get('/api/events'), get('/api/customers'), get('/api/suppliers')]);
      const cMap = new Map(customers.map((c) => [c.id, c.name]));
      const sMap = new Map(suppliers.map((s) => [s.id, s.name]));
      const rows = events.filter((e) => inRange(e.occurred_at, from, to)).map((e) => ({
        ...e,
        entity: e.customer_id ? `Customer: ${cMap.get(e.customer_id) || e.customer_id}` : e.supplier_id ? `Supplier: ${sMap.get(e.supplier_id) || e.supplier_id}` : 'Business',
      }));
      const total = rows.reduce((a, r) => a + (r.amount_paise || 0), 0);
      document.getElementById('report-count').textContent = String(rows.length);
      document.getElementById('report-total').textContent = formatINR(total);
      document.getElementById('report-notes').textContent = 'Sum of event amounts where present (not a cash total).';
      document.getElementById('report-title').textContent = 'Financial event history';
      document.getElementById('report-sub').textContent = 'Recorded financial events in the selected date range.';
      lastTitle = 'financial-events';
      setTable([
        { label: 'Occurred at', html: (r) => escapeHtml(formatDate(r.occurred_at)) },
        { label: 'Type', html: (r) => escapeHtml(String(r.event_type || '').replace(/_/g, ' ')) },
        { label: 'Title', key: 'title' },
        { label: 'Entity', key: 'entity' },
        { label: 'Amount', align: 'right', html: (r) => r.amount_paise != null ? escapeHtml(formatINR(r.amount_paise)) : '—' },
        { label: 'Status', key: 'verification_status' },
      ], rows);
    }
  } catch (e) {
    console.error(e);
    showError(e.message || 'Failed to run report.');
  }
}

function exportCurrent() {
  if (!lastHeaders.length) { showError('Run a report before exporting.'); return; }
  const headerRow = lastHeaders.map((h) => h.label);
  const rows = lastRows.map((r) => lastHeaders.map((h) => {
    if (h.key === 'amount_paise' || h.key === 'total_paise' || h.key === 'outstanding_paise' || h.key === 'paid_paise') return (r[h.key] ?? '') === '' ? '' : (Number(r[h.key]) / 100).toFixed(2);
    if (h.html) {
      const tmp = document.createElement('div'); tmp.innerHTML = h.html(r); return tmp.textContent || '';
    }
    return r[h.key] ?? '';
  }));
  downloadCsv(`${lastTitle}.csv`, [headerRow, ...rows]);
}

document.getElementById('run-report').addEventListener('click', runReport);
document.getElementById('export-csv-btn').addEventListener('click', exportCurrent);

const params = new URLSearchParams(location.search);
const t = params.get('type');
if (t) document.getElementById('report-type').value = t;
runReport();
