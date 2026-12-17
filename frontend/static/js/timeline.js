import { get } from './api.js';
import { formatINR, formatDateTime, escapeHtml, statusBadge, emptyState, showError, titleCase } from './components.js';

let events = [];
let relationships = [];
let customers = [];
let suppliers = [];

function typeLabel(t) { return titleCase(t || 'event'); }

function dotClass(ev) {
  const t = String(ev.event_type || '').toUpperCase();
  if (t.includes('OVERDUE') || t.includes('DELAY') || t.includes('MISSED') || t.includes('DISPUTE') || t.includes('SHORTAGE')) return 'danger';
  if (t.includes('DUE') || t.includes('PARTIAL') || t.includes('PROMISE')) return 'warn';
  if (t.includes('PAID') || t.includes('RESOLVED') || t.includes('DELIVERED')) return 'ok';
  return '';
}

function applyFilters() {
  const type = document.getElementById('event-type-filter').value;
  const entity = document.getElementById('entity-filter').value;
  let rows = [...events];
  if (type) rows = rows.filter((e) => e.event_type === type);
  if (entity) {
    const [kind, idStr] = entity.split(':');
    const id = Number(idStr);
    rows = rows.filter((e) => (kind === 'customer' ? e.customer_id === id : e.supplier_id === id));
  }
  renderTimeline(rows);
  renderRelationships(rows);
}

function renderTimeline(rows) {
  const el = document.getElementById('timeline-list');
  if (!rows.length) { el.innerHTML = emptyState('No events found', 'There are no financial events matching the selected filters.'); return; }
  el.innerHTML = `<div class="timeline">${rows.map((e) => {
    const customer = customers.find((c) => c.id === e.customer_id);
    const supplier = suppliers.find((s) => s.id === e.supplier_id);
    const entity = customer ? `Customer: ${customer.name}` : supplier ? `Supplier: ${supplier.name}` : 'Business';
    return `
    <div class="tl-item">
      <div style="position:relative;"><div class="tl-dot ${dotClass(e)}"></div><div class="tl-line"></div></div>
      <div class="tl-body">
        <div class="tl-top">
          <div>
            <p class="tl-title">${escapeHtml(e.title)}</p>
            <div class="tl-meta">${formatDateTime(e.occurred_at)} · ${escapeHtml(typeLabel(e.event_type))} · ${escapeHtml(entity)}</div>
          </div>
          <div class="list-right">${e.amount_paise != null ? `<div class="tl-amount">${formatINR(e.amount_paise)}</div>` : ''}</div>
        </div>
        ${e.description ? `<p class="tl-desc">${escapeHtml(e.description)}</p>` : ''}
      </div>
    </div>`;
  }).join('')}</div>`;
}

function renderRelationships(rows) {
  const el = document.getElementById('relationships-list');
  const visibleIds = new Set(rows.map((r) => r.id));
  const rels = relationships.filter((r) => visibleIds.has(r.from_event_id) || visibleIds.has(r.to_event_id));
  if (!rels.length) {
    el.innerHTML = emptyState('No relationships to show', 'No recorded or possible relationships match the current event filter.');
    return;
  }
  const byId = new Map(events.map((e) => [e.id, e]));
  el.innerHTML = `<div class="rel-flow">${rels.map((r) => {
    const from = byId.get(r.from_event_id);
    const to = byId.get(r.to_event_id);
    const conf = String(r.confidence_label || r.confidence || '').toLowerCase();
    const confBadge = statusBadge(conf || 'possible_dependency');
    const reasonText = r.evidence_text || r.reason || 'No reason recorded.';
    return `
      <div class="rel-node">
        <p class="rel-node-title">${escapeHtml(from ? from.title : `Event #${r.from_event_id}`)}</p>
        <p class="rel-node-meta">${from ? formatDateTime(from.occurred_at) : ''}</p>
        <div class="rel-edge ${conf === 'confirmed' ? 'confirmed' : 'possible'}">
          <div>${confBadge} <span class="small muted" style="margin-left:8px;">${escapeHtml(titleCase(r.relationship_type))}</span></div>
          <div class="small">${escapeHtml(reasonText)}</div>
          <div class="small muted">→ ${escapeHtml(to ? to.title : `Event #${r.to_event_id}`)}${to ? ` (${formatDateTime(to.occurred_at)})` : ''}</div>
        </div>
      </div>`;
  }).join('')}</div>`;
}

async function init() {
  try {
    [events, relationships, customers, suppliers] = await Promise.all([
      get('/api/events'),
      get('/api/events/relationships'),
      get('/api/customers'),
      get('/api/suppliers'),
    ]);
    const typeSel = document.getElementById('event-type-filter');
    const types = [...new Set(events.map((e) => e.event_type).filter(Boolean))];
    types.forEach((t) => { const o = document.createElement('option'); o.value = t; o.textContent = typeLabel(t); typeSel.appendChild(o); });

    const entitySel = document.getElementById('entity-filter');
    customers.forEach((c) => { const o = document.createElement('option'); o.value = `customer:${c.id}`; o.textContent = `Customer: ${c.name}`; entitySel.appendChild(o); });
    suppliers.forEach((s) => { const o = document.createElement('option'); o.value = `supplier:${s.id}`; o.textContent = `Supplier: ${s.name}`; entitySel.appendChild(o); });

    typeSel.addEventListener('change', applyFilters);
    entitySel.addEventListener('change', applyFilters);
    applyFilters();
  } catch (e) {
    console.error(e);
    showError(e.message || 'Failed to load timeline.');
  }
}
init();
