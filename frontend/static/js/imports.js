import { get } from './api.js';
import { escapeHtml, formatDateTime, statusBadge, emptyState, showError } from './components.js';
import { requireAuth } from './app.js';

const fileInput = document.getElementById('import-file');
const typeSelect = document.getElementById('default-record-type');
const validateBtn = document.getElementById('validate-btn');
const importBtn = document.getElementById('import-btn');
const fileMetaEl = document.getElementById('import-file-meta');
const bannerEl = document.getElementById('import-status-banner');
const summarySection = document.getElementById('import-summary-section');
const errorsPanel = document.getElementById('import-errors-panel');
const errorsBody = document.getElementById('import-errors-body');
const historyBody = document.getElementById('import-history-body');

function setBanner(kind, text) {
  if (!bannerEl) return;
  if (!text) {
    bannerEl.style.display = 'none';
    bannerEl.textContent = '';
    bannerEl.className = 'alert';
    return;
  }
  bannerEl.style.display = 'block';
  bannerEl.className = `alert ${kind === 'error' ? 'alert-error' : kind === 'warn' ? 'alert-warn' : 'alert-ok'}`;
  bannerEl.textContent = text;
}

function setBusy(busy) {
  if (validateBtn) validateBtn.disabled = busy;
  if (importBtn) importBtn.disabled = busy;
  if (fileInput) fileInput.disabled = busy;
}

function renderReport(report, isPreview) {
  if (!report) return;
  summarySection.style.display = 'block';
  document.getElementById('imp-total').textContent = String(report.total_received ?? 0);
  document.getElementById('imp-inserted-label').textContent = isPreview ? 'Ready to Import' : 'Imported';
  document.getElementById('imp-inserted').textContent = String(report.inserted ?? 0);
  document.getElementById('imp-dups').textContent = String(report.skipped_duplicates ?? 0);
  const errCount = (report.rejected ?? 0) + (report.conflicts ?? 0);
  document.getElementById('imp-errors-count').textContent = String(errCount);

  const errs = Array.isArray(report.errors) ? report.errors : [];
  if (errs.length) {
    errorsPanel.style.display = 'block';
    errorsBody.innerHTML = errs.map((e) => `
      <tr>
        <td>${escapeHtml(String(e.row ?? '—'))}</td>
        <td>${escapeHtml(String(e.record_type ?? '—'))}</td>
        <td>${statusBadge(e.kind || 'rejected')}</td>
        <td>${escapeHtml(String(e.error ?? ''))}</td>
      </tr>`).join('');
  } else {
    errorsPanel.style.display = 'none';
    errorsBody.innerHTML = '';
  }

  if (isPreview) {
    if (errCount > 0) {
      setBanner('warn', `Validation preview: ${report.inserted} ready, ${report.skipped_duplicates} duplicate(s), ${errCount} issue(s) to review.`);
    } else {
      setBanner('ok', `Validation passed: ${report.inserted} record(s) ready to import, ${report.skipped_duplicates} duplicate(s) will be skipped.`);
    }
    return;
  }

  const mem = report.memory_sync;
  const memNote = mem && mem.status === 'synced'
    ? ` Hindsight memory synced (${mem.retained ?? 0} retained).`
    : mem && mem.status === 'failed'
      ? ' Warning: Hindsight memory sync failed; database records were saved and can be synced later.'
      : '';

  if (report.status === 'completed') {
    setBanner('ok', `Import completed: ${report.inserted} inserted, ${report.skipped_duplicates} duplicate(s) skipped.${memNote}`);
  } else if (report.status === 'partial_success') {
    setBanner('warn', `Partial import: ${report.inserted} inserted, ${report.skipped_duplicates} skipped, ${errCount} rejected/conflicted.${memNote}`);
  } else {
    setBanner('error', `Import failed: 0 records inserted, ${errCount} rejected/conflicted.`);
  }
}

async function submitDataset(endpoint, isPreview) {
  showError('');
  setBanner('', '');
  const file = fileInput?.files?.[0];
  if (!file) {
    showError('Please select a .csv or .json file first.');
    return;
  }
  const formData = new FormData();
  formData.append('file', file);
  if (typeSelect?.value) {
    formData.append('default_record_type', typeSelect.value);
  }

  setBusy(true);
  fileMetaEl.textContent = isPreview ? `Validating ${file.name}…` : `Importing ${file.name}…`;
  try {
    const res = await fetch(endpoint, {
      method: 'POST',
      credentials: 'same-origin',
      body: formData,
    });
    if (res.status === 401) {
      window.location.href = '/login?next=' + encodeURIComponent(window.location.pathname);
      return;
    }
    const data = await res.json().catch(() => null);
    if (!res.ok) {
      throw new Error((data && (data.detail || data.message)) || `Request failed (${res.status})`);
    }
    renderReport(data, isPreview);
    if (!isPreview) {
      await loadHistory();
    }
  } catch (e) {
    showError(e.message || 'Dataset operation failed.');
  } finally {
    setBusy(false);
    fileMetaEl.textContent = file ? `Selected: ${file.name} (${(file.size / 1024).toFixed(1)} KB)` : '';
  }
}

async function loadHistory() {
  try {
    const batches = await get('/api/imports');
    if (!batches.length) {
      historyBody.innerHTML = `<tr><td colspan="9">${emptyState('No imports yet', 'Upload a CSV or JSON dataset above to import historical records.')}</td></tr>`;
      return;
    }
    historyBody.innerHTML = batches.map((b) => {
      const c = b.counts || {};
      const errCount = (c.rejected || 0) + (c.conflicts || 0);
      return `
        <tr>
          <td>#${b.id}</td>
          <td>${escapeHtml(b.source_name)}</td>
          <td>${escapeHtml(String(b.source_type || '').toUpperCase())}</td>
          <td>${statusBadge(b.status)}</td>
          <td class="num">${c.total_received ?? 0}</td>
          <td class="num">${c.inserted ?? 0}</td>
          <td class="num">${c.skipped_duplicates ?? 0}</td>
          <td class="num">${errCount}</td>
          <td>${formatDateTime(b.completed_at || b.started_at)}</td>
        </tr>`;
    }).join('');
  } catch (e) {
    historyBody.innerHTML = `<tr><td colspan="9" class="muted" style="padding:20px;">Could not load import history.</td></tr>`;
  }
}

fileInput?.addEventListener('change', () => {
  const f = fileInput.files?.[0];
  fileMetaEl.textContent = f ? `Selected: ${f.name} (${(f.size / 1024).toFixed(1)} KB)` : 'Select a CSV or JSON file to validate or import.';
});
validateBtn?.addEventListener('click', () => submitDataset('/api/imports/validate', true));
importBtn?.addEventListener('click', () => submitDataset('/api/imports', false));

async function init() {
  await requireAuth();
  await loadHistory();
}

init().catch((e) => {
  console.error(e);
  showError(e.message || 'Failed to load imports page.');
});
