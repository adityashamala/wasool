import { get, post } from './api.js';
import {
  formatINR,
  formatINRWhole,
  formatCompactINR,
  formatDate,
  escapeHtml,
  statusBadge,
  showError,
} from './components.js';

let cachedSummary = null;
let cachedInvoices = [];
let cachedPayments = [];

function renderDonut(paidPaise, openArPaise, overdueArPaise, payablesPaise) {
  const svg = document.getElementById('exposure-donut-svg');
  if (!svg) return;
  const total = Math.max(1, paidPaise + openArPaise + overdueArPaise + payablesPaise);
  const slices = [
    { val: paidPaise, color: '#241938' },
    { val: openArPaise, color: '#8263cc' },
    { val: overdueArPaise, color: '#cbb6ff' },
    { val: payablesPaise, color: '#d7cbb9' },
  ];

  const r = 52;
  const c = 2 * Math.PI * r;
  let offset = 0;
  const arcs = slices
    .filter((s) => s.val > 0)
    .map((s) => {
      const len = (s.val / total) * c;
      const gap = slices.filter((x) => x.val > 0).length > 1 ? 4 : 0;
      const dash = Math.max(2, len - gap);
      const el = `<circle cx="70" cy="70" r="${r}" fill="none" stroke="${s.color}" stroke-width="18" stroke-linecap="round" stroke-dasharray="${dash} ${c}" stroke-dashoffset="${-offset}" transform="rotate(-90 70 70)"/>`;
      offset += len;
      return el;
    });

  svg.innerHTML = `
    <circle cx="70" cy="70" r="${r}" fill="none" stroke="var(--bg-subtle)" stroke-width="18"/>
    ${arcs.join('')}`;

  const totalTracked = paidPaise + openArPaise + overdueArPaise + payablesPaise;
  document.getElementById('donut-center-total').textContent = formatCompactINR(totalTracked);
  const totalAr = paidPaise + openArPaise + overdueArPaise;
  const rate = totalAr > 0 ? Math.round((paidPaise / totalAr) * 100) : 100;
  document.getElementById('donut-health-pill').textContent = `Collected ${rate}% ↗`;
}

function renderCashflowMatrix(invoices, payments, scope = 'all') {
  const container = document.getElementById('cashflow-matrix');
  if (!container) return;

  const filtered = scope === 'all'
    ? invoices
    : invoices.filter((i) => String(i.direction || '').toLowerCase() === String(scope).toLowerCase());

  const totalPaise = filtered.reduce((acc, i) => acc + (i.total_paise || 0), 0);
  document.getElementById('cashflow-total').textContent = formatINRWhole(totalPaise);

  // Build 7 columns from real invoices/payments or recent days
  const cols = [];
  const items = [
    ...filtered.map((i) => ({
      label: i.invoice_number,
      date: i.issue_date,
      amount: i.total_paise || 0,
      kind: String(i.direction || '').toLowerCase() === 'receivable' ? 'ar' : 'ap',
    })),
    ...(scope === 'all'
      ? payments.map((p) => ({
          label: p.reference || `Pay #${p.id}`,
          date: p.payment_date,
          amount: p.amount_paise || 0,
          kind: 'paid',
        }))
      : []),
  ].sort((a, b) => String(a.date || '').localeCompare(String(b.date || '')));

  const labels = ['Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat', 'Sun'];
  for (let idx = 0; idx < 7; idx += 1) {
    const item = items[idx];
    if (item) {
      const shortDate = item.date ? String(item.date).slice(5) : labels[idx];
      cols.push({
        label: shortDate,
        amount: item.amount,
        kind: item.kind,
        title: `${item.label}: ${formatINR(item.amount)}`,
      });
    } else {
      cols.push({ label: labels[idx], amount: 0, kind: 'empty', title: 'No activity' });
    }
  }

  const maxAmount = Math.max(1, ...cols.map((c) => c.amount));
  const yTicks = [
    formatCompactINR(maxAmount),
    '',
    formatCompactINR(Math.round((maxAmount * 4) / 6)),
    '',
    formatCompactINR(Math.round((maxAmount * 2) / 6)),
    '₹0',
  ];

  const colHtml = cols
    .map((col) => {
      const levels = col.amount > 0 ? Math.max(1, Math.min(6, Math.round((col.amount / maxAmount) * 6))) : 0;
      const cells = [];
      for (let r = 0; r < 6; r += 1) {
        if (r < levels) {
          let cls = 'c-soft';
          if (col.kind === 'ar') cls = r >= levels - 2 ? 'c-dark' : 'c-mid';
          else if (col.kind === 'ap' || col.kind === 'paid') cls = r >= levels - 2 ? 'c-lime' : 'c-soft';
          cells.push(`<div class="matrix-cell ${cls}" title="${escapeHtml(col.title)}"></div>`);
        } else {
          cells.push(`<div class="matrix-cell empty-cell"></div>`);
        }
      }
      return `<div class="matrix-col" title="${escapeHtml(col.title)}"><div class="matrix-cells">${cells.join('')}</div><div class="matrix-xlabel">${escapeHtml(col.label)}</div></div>`;
    })
    .join('');

  container.innerHTML = `
    <div class="block-matrix">
      <div class="matrix-col">
        <div class="matrix-yaxis">${yTicks.map((t) => `<div class="matrix-ytick">${escapeHtml(t)}</div>`).join('')}</div>
        <div class="matrix-xlabel">&nbsp;</div>
      </div>
      ${colHtml}
    </div>`;
}

function renderRecentActivity(summary, invoices, filter = 'all') {
  const tbody = document.getElementById('recent-activity-body');
  if (!tbody) return;

  const invRows = (invoices || []).map((inv) => {
    const isRec = String(inv.direction || '').toLowerCase() === 'receivable';
    return {
      title: inv.invoice_number,
      sub: isRec ? 'Customer Receivable' : 'Supplier Payable',
      type: isRec ? 'Receivable' : 'Payable',
      date: inv.issue_date,
      amount: inv.total_paise,
      isNeg: !isRec,
      status: inv.status,
      href: isRec && inv.customer_id
        ? `/customers?customer_id=${inv.customer_id}`
        : inv.supplier_id
          ? `/suppliers?supplier_id=${inv.supplier_id}`
          : '/reports',
      kind: 'invoices',
    };
  });

  const evRows = (summary?.recent_events || []).map((e) => ({
    title: e.title,
    sub: (e.event_type || '').replace(/_/g, ' ').toLowerCase(),
    type: 'Event',
    date: e.occurred_at,
    amount: e.amount_paise,
    isNeg: false,
    status: String(e.event_type || '').includes('DELAY') || String(e.event_type || '').includes('RISK') || String(e.event_type || '').includes('DISCREPANCY')
      ? 'pending'
      : 'confirmed',
    href: '/timeline',
    kind: 'events',
  }));

  let combined = [];
  if (filter === 'invoices') combined = invRows;
  else if (filter === 'events') combined = evRows;
  else combined = [...evRows.slice(0, 4), ...invRows.slice(0, 4)];

  combined = combined.slice(0, 4);

  if (!combined.length) {
    tbody.innerHTML = `<tr><td colspan="5" class="muted">No recent financial activity recorded yet.</td></tr>`;
    return;
  }

  tbody.innerHTML = combined
    .map(
      (row) => `
      <tr>
        <td>
          <a class="table-link" href="${row.href}">${escapeHtml(row.title)}</a>
          <div class="small muted">${escapeHtml(row.sub)}</div>
        </td>
        <td class="small muted">${escapeHtml(row.type)}</td>
        <td class="small muted">${escapeHtml(formatDate(row.date))}</td>
        <td class="num" style="font-weight:700;color:${row.isNeg ? 'var(--danger)' : 'var(--text)'};">
          ${row.amount != null ? `${row.isNeg ? '-' : ''}${escapeHtml(formatINR(row.amount))}` : '—'}
        </td>
        <td class="num">${statusBadge(row.status)}</td>
      </tr>`
    )
    .join('');
}

function wireAiCollapse() {
  const dashboardEl = document.querySelector('.bento-dashboard');
  const launcher = document.getElementById('ai-launcher');
  const collapseBtn = document.getElementById('dash-ai-collapse');
  const AI_KEY = 'wasool-ai-open';

  const setOpen = (open) => {
    dashboardEl?.classList.toggle('ai-collapsed', !open);
    launcher?.classList.toggle('visible', !open);
    try { localStorage.setItem(AI_KEY, open ? '1' : '0'); } catch {}
  };

  let saved = null;
  try { saved = localStorage.getItem(AI_KEY); } catch {}
  setOpen(saved === '1');

  launcher?.addEventListener('click', () => setOpen(true));
  collapseBtn?.addEventListener('click', () => setOpen(false));
}

async function wireInlineAssistant() {
  const pill = document.getElementById('dash-ai-pill');
  const input = document.getElementById('dash-ai-input');
  const sendBtn = document.getElementById('dash-ai-send');
  const replyEl = document.getElementById('dash-ai-reply');
  const chipsWrap = document.getElementById('dash-ai-chips');
  const chips = document.querySelectorAll('#dash-ai-chips .ai-chip');

  try {
    const st = await get('/api/agent/status');
    const groqOk = st?.groq?.available;
    if (pill) {
      pill.className = `status-pill ${groqOk ? 'ok' : 'warn'}`;
      pill.innerHTML = `<span class="status-dot"></span>${groqOk ? 'Online' : 'DB Ready'}`;
    }
  } catch {
    if (pill) {
      pill.className = 'status-pill warn';
      pill.innerHTML = '<span class="status-dot"></span>Offline';
    }
  }

  const ask = async (text) => {
    const msg = String(text || '').trim();
    if (!msg) return;
    if (chipsWrap) chipsWrap.style.display = 'none';
    if (replyEl) {
      replyEl.classList.add('open');
      replyEl.innerHTML = '<span class="muted">Wasool is checking your financial records…</span>';
    }
    if (sendBtn) sendBtn.disabled = true;
    try {
      const res = await post('/api/agent/chat', { message: msg });
      const formatted = escapeHtml(res?.answer || 'No response returned.')
        .replace(/\*\*(.+?)\*\*/g, '<strong>$1</strong>')
        .replace(/\n/g, '<br>');
      replyEl.innerHTML = `<div>${formatted}</div><div style="margin-top:8px;"><a class="text-btn" href="/intelligence">Inspect full evidence in Intelligence →</a></div>`;
    } catch (e) {
      replyEl.innerHTML = `<span style="color:var(--danger);font-weight:600;">${escapeHtml(e.message || 'Agent unavailable.')}</span> <a class="text-btn" href="/intelligence">Open Intelligence →</a>`;
    } finally {
      if (sendBtn) sendBtn.disabled = false;
    }
  };

  sendBtn?.addEventListener('click', () => {
    const q = input?.value || '';
    if (input) input.value = '';
    ask(q);
  });
  input?.addEventListener('keydown', (e) => {
    if (e.key === 'Enter') {
      e.preventDefault();
      const q = input.value;
      input.value = '';
      ask(q);
    }
  });
  chips.forEach((c) => {
    c.addEventListener('click', () => ask(c.textContent));
  });
}

async function load() {
  try {
    const [s, invoices, payments] = await Promise.all([
      get('/api/dashboard/summary'),
      get('/api/invoices').catch(() => []),
      get('/api/payments').catch(() => []),
    ]);
    cachedSummary = s;
    cachedInvoices = invoices || [];
    cachedPayments = payments || [];

    const signalCount =
      (s.repeated_charge_alerts?.length || 0) +
      (s.delivery_delays?.length || 0) +
      (s.customers_with_outstanding || []).filter((c) => (c.missed_promise_count || 0) > 0).length;

    const netPaise = (s.receivables_paise || 0) - (s.payables_paise || 0);
    document.getElementById('kpi-hero-net').textContent = formatINRWhole(netPaise);
    document.getElementById('kpi-hero-sub').textContent = `Net Position · Receivables ${formatCompactINR(s.receivables_paise)} vs Payables ${formatCompactINR(s.payables_paise)}`;

    document.getElementById('kpi-receivables').textContent = formatINRWhole(s.receivables_paise);
    document.getElementById('kpi-overdue').textContent = formatINRWhole(s.overdue_receivables_paise);
    document.getElementById('kpi-payables').textContent = formatINRWhole(s.payables_paise);
    document.getElementById('kpi-signals').textContent = String(signalCount);

    document.getElementById('kpi-receivables-meta').textContent = `${(s.customers_with_outstanding || []).length} customer(s)`;
    document.getElementById('kpi-overdue-chip').textContent = s.overdue_receivables_paise > 0 ? 'Overdue' : 'Clear';
    document.getElementById('kpi-overdue-chip').className = `trend-chip ${s.overdue_receivables_paise > 0 ? 'bad' : 'good'}`;
    document.getElementById('kpi-overdue-meta').textContent = s.overdue_receivables_paise > 0 ? 'Needs follow-up' : 'All current';

    document.getElementById('kpi-payables-meta').textContent = `Overdue: ${formatCompactINR(s.overdue_payables_paise)}`;
    document.getElementById('kpi-signals-chip').textContent = signalCount > 0 ? `${signalCount} Flagged` : 'Healthy';
    document.getElementById('kpi-signals-chip').className = `trend-chip ${signalCount > 0 ? 'warn' : 'good'}`;

    // Left mini cards
    const custCount = (s.customers_with_outstanding || []).length;
    document.getElementById('mini-cust-count').textContent = `${custCount} due`;
    document.getElementById('mini-cust-meta').textContent = s.overdue_receivables_paise > 0
      ? `${formatCompactINR(s.overdue_receivables_paise)} overdue`
      : 'No overdue AR';
    document.getElementById('mini-payables-val').textContent = formatCompactINR(s.payables_paise);
    document.getElementById('mini-payables-meta').textContent = `${(s.suppliers_with_outstanding || []).length} supplier(s)`;

    const arPaid = cachedInvoices
      .filter((i) => String(i.direction || '').toLowerCase() === 'receivable')
      .reduce((acc, i) => acc + (i.paid_paise || 0), 0);
    const arOverdue = s.overdue_receivables_paise || 0;
    const maxMiniBar = Math.max(1, arPaid, arOverdue);
    document.getElementById('pill-paid').textContent = formatCompactINR(arPaid);
    document.getElementById('pill-overdue').textContent = formatCompactINR(arOverdue);
    document.getElementById('bar-paid').style.height = `${Math.max(22, Math.round((arPaid / maxMiniBar) * 100))}%`;
    document.getElementById('bar-overdue').style.height = `${Math.max(22, Math.round((arOverdue / maxMiniBar) * 100))}%`;

    document.getElementById('mini-attention-sub').textContent =
      signalCount > 0 ? `${signalCount} alert(s) to inspect` : 'No urgent alerts';
    document.getElementById('last-updated').textContent =
      'Updated ' + new Date().toLocaleTimeString('en-IN', { hour: '2-digit', minute: '2-digit' });

    // Donut
    const openCurrentAr = Math.max(0, (s.receivables_paise || 0) - arOverdue);
    renderDonut(arPaid, openCurrentAr, arOverdue, s.payables_paise || 0);

    // Split Account Overview
    const totalVolume = (s.receivables_paise || 0) + (s.payables_paise || 0);
    document.getElementById('balance-overview-total').textContent = formatINRWhole(totalVolume);
    document.getElementById('split-ar-val').textContent = formatINRWhole(s.receivables_paise);
    document.getElementById('split-ar-sub').textContent = `${custCount} customer account(s)`;
    document.getElementById('split-ap-val').textContent = formatINRWhole(s.payables_paise);
    document.getElementById('split-ap-sub').textContent = `${(s.repeated_charge_alerts || []).length} charge signal(s)`;

    // Cashflow & Recent Activity
    renderCashflowMatrix(cachedInvoices, cachedPayments, 'all');
    renderRecentActivity(cachedSummary, cachedInvoices, 'all');

    document.getElementById('cashflow-scope')?.addEventListener('change', (e) => {
      renderCashflowMatrix(cachedInvoices, cachedPayments, e.target.value);
    });
    document.getElementById('activity-filter')?.addEventListener('change', (e) => {
      renderRecentActivity(cachedSummary, cachedInvoices, e.target.value);
    });

    // Make KPI cards clickable
    document.querySelectorAll('.kpi-bento[data-href]').forEach((card) => {
      card.addEventListener('click', () => {
        location.href = card.getAttribute('data-href');
      });
    });
  } catch (e) {
    console.error(e);
    showError(e.message || 'Failed to load dashboard.');
  }
}

load();
wireAiCollapse();
wireInlineAssistant();
