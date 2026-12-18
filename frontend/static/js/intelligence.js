import { get, post } from './api.js';
import { escapeHtml, formatINR, formatDate, showError } from './components.js';
import { requireAuth } from './app.js';

const messagesEl = document.getElementById('chat-messages');
const emptyEl = document.getElementById('chat-empty');
const inputEl = document.getElementById('chat-input');
const sendBtn = document.getElementById('chat-send');
const syncBtn = document.getElementById('sync-memory-btn');
const clearBtn = document.getElementById('clear-chat-btn');
const chatErrorEl = document.getElementById('chat-error');
const evidenceEl = document.getElementById('evidence-panel');
const statusNoteEl = document.getElementById('chat-status-note');
const suggestionsEl = document.getElementById('suggested-questions');
const layoutEl = document.getElementById('intelligence-layout');
const evidenceToggleBtn = document.getElementById('evidence-toggle');
const evidenceCloseBtn = document.getElementById('evidence-close');

let busy = false;
let messages = [];

function setPill(id, state, text) {
  const el = document.getElementById(id);
  if (!el) return;
  el.className = `status-pill ${state || ''}`.trim();
  const label = text || (id === 'status-agent' ? 'Agent' : id === 'status-groq' ? 'Groq' : 'Memory');
  el.innerHTML = `<span class="status-dot"></span>${escapeHtml(label)}`;
}

function showChatError(msg) {
  if (!chatErrorEl) return;
  if (!msg) { chatErrorEl.style.display = 'none'; chatErrorEl.textContent = ''; return; }
  chatErrorEl.style.display = 'block';
  chatErrorEl.textContent = msg;
}

function scrollToBottom() {
  if (!messagesEl) return;
  messagesEl.scrollTop = messagesEl.scrollHeight;
}

function renderMessages() {
  if (!messagesEl) return;
  if (!messages.length) {
    messagesEl.innerHTML = '';
    messagesEl.appendChild(emptyEl);
    emptyEl.style.display = 'block';
    return;
  }
  emptyEl.style.display = 'none';
  messagesEl.innerHTML = messages.map((m) => {
    if (m.role === 'typing') {
      return `<div class="chat-msg assistant"><div class="chat-bubble"><span class="typing-dots" aria-label="Thinking"><span></span><span></span><span></span></span></div><div class="chat-msg-meta">Wasool is reviewing records…</div></div>`;
    }
    const who = m.role === 'user' ? 'You' : 'Wasool';
    const metaBits = [who];
    if (m.meta) metaBits.push(m.meta);
    return `<div class="chat-msg ${m.role === 'user' ? 'user' : 'assistant'}"><div class="chat-bubble">${m.html || escapeHtml(m.text || '')}</div><div class="chat-msg-meta">${escapeHtml(metaBits.join(' · '))}</div></div>`;
  }).join('');
  scrollToBottom();
}

function formatAnswer(text) {
  const safe = escapeHtml(text || '');
  // lightweight formatting: bold labels and line breaks
  return safe
    .replace(/\*\*(.+?)\*\*/g, '<strong>$1</strong>')
    .replace(/\n/g, '<br>');
}

function renderEvidence(evidence, memoriesUsed) {
  if (!evidenceEl) return;
  const ev = Array.isArray(evidence) ? evidence : [];
  const mems = Array.isArray(memoriesUsed) ? memoriesUsed : [];
  if (!ev.length && !mems.length) {
    evidenceEl.innerHTML = '<div class="empty"><p class="empty-title">No evidence returned</p><p>The answer did not include structured evidence items. Try asking about a specific customer, supplier, or risk.</p></div>';
    return;
  }
  const evHtml = ev.length ? `
    <div style="margin-bottom:16px;">
      <div class="small muted" style="font-weight:700;text-transform:uppercase;letter-spacing:.05em;margin-bottom:8px;">Structured evidence</div>
      ${ev.map((e) => `
        <div class="evidence-item">
          <p class="evidence-label">${escapeHtml(e.label || 'Evidence')}</p>
          <div class="evidence-meta">
            ${e.reference ? `Ref: ${escapeHtml(String(e.reference))}<br>` : ''}
            ${e.amount_paise != null ? `Amount: ${escapeHtml(formatINR(e.amount_paise))}<br>` : ''}
            ${e.date ? `Date: ${escapeHtml(formatDate(e.date))}<br>` : ''}
            ${e.detail ? escapeHtml(e.detail) : ''}
          </div>
          ${e.confidence ? `<div class="evidence-badge">${confidenceBadge(e.confidence)}</div>` : ''}
        </div>`).join('')}
    </div>` : '';

  const memHtml = mems.length ? `
    <div>
      <div class="small muted" style="font-weight:700;text-transform:uppercase;letter-spacing:.05em;margin-bottom:8px;">Memory context used</div>
      ${mems.map((m) => `
        <div class="evidence-item">
          <p class="evidence-label">${escapeHtml((m.context || m.type || 'Memory').toString().replace(/_/g, ' '))}</p>
          <div class="evidence-meta">${escapeHtml((m.text || '').slice(0, 280))}${(m.text || '').length > 280 ? '…' : ''}</div>
          ${m.document_id ? `<div class="evidence-meta" style="margin-top:6px;">Source: ${escapeHtml(String(m.document_id))}</div>` : ''}
        </div>`).join('')}
    </div>` : '';

  evidenceEl.innerHTML = evHtml + memHtml;
}

function confidenceBadge(conf) {
  const c = String(conf || '').toLowerCase();
  if (c.includes('confirm')) return '<span class="badge badge-confirmed">Confirmed fact</span>';
  if (c.includes('possible')) return '<span class="badge badge-possible">Possible dependency</span>';
  if (c.includes('observed')) return '<span class="badge badge-pending">Observed pattern</span>';
  return `<span class="badge badge-info">${escapeHtml(conf)}</span>`;
}

function setBusy(v) {
  busy = v;
  if (sendBtn) {
    sendBtn.disabled = v;
    sendBtn.querySelector('.btn-label').style.display = v ? 'none' : '';
    sendBtn.querySelector('.spinner').style.display = v ? 'inline-block' : 'none';
  }
  if (inputEl) inputEl.disabled = v;
  document.querySelectorAll('.suggestion-chip').forEach((b) => { b.disabled = v; });
}

async function loadStatus() {
  try {
    const s = await get('/api/agent/status');
    const agentOk = s?.agent?.available;
    const groqOk = s?.groq?.available;
    const memConfigured = s?.hindsight?.configured;
    const memOk = s?.hindsight?.available;
    const memSync = s?.memory_sync || {};

    setPill('status-agent', agentOk ? 'ok' : 'warn', agentOk ? 'Agent ready' : 'Agent unavailable');
    setPill('status-groq', groqOk ? 'ok' : (s?.groq?.configured ? 'warn' : 'bad'), groqOk ? `Groq (${s?.groq?.model || 'model'})` : (s?.groq?.configured ? 'Groq configured' : 'Groq not configured'));
    if (!memConfigured) setPill('status-memory', 'warn', 'Memory not configured');
    else if (memOk) setPill('status-memory', 'ok', 'Memory available');
    else setPill('status-memory', 'warn', 'Memory unavailable');

    const syncBits = [];
    if (memConfigured) {
      if (memSync.last_synced_at) syncBits.push(`Last sync: ${new Date(memSync.last_synced_at).toLocaleString('en-IN')}`);
      else syncBits.push('Memory not synced yet');
      if (memSync.total_records != null) syncBits.push(`${memSync.total_records} tracked records`);
    } else {
      syncBits.push('Memory sync disabled (Hindsight not configured)');
    }
    if (!groqOk) syncBits.unshift('Groq must be configured to answer.');
    statusNoteEl.textContent = syncBits.join(' · ');

    // disable input when groq not configured
    if (!groqOk) {
      inputEl.placeholder = 'Groq is not configured. Set GROQ_API_KEY and GROQ_MODEL in the server environment.';
    }
    return s;
  } catch (e) {
    setPill('status-agent', 'warn', 'Status unknown');
    setPill('status-groq', 'warn', 'Groq unknown');
    setPill('status-memory', 'warn', 'Memory unknown');
    statusNoteEl.textContent = 'Could not load service status.';
    return null;
  }
}

async function sendMessage(text) {
  const message = String(text || '').trim();
  if (!message || busy) return;
  showChatError(null);
  const history = messages
    .filter((m) => m.role === 'user' || m.role === 'assistant')
    .slice(-6)
    .map((m) => ({ role: m.role, content: String(m.text || '').slice(0, 1500) }))
    .filter((m) => m.content);
  if (suggestionsEl) suggestionsEl.style.display = 'none';
  messages.push({ role: 'user', text: message });
  messages.push({ role: 'typing' });
  renderMessages();
  setBusy(true);
  try {
    const res = await post('/api/agent/chat', { message, history });
    // remove typing
    messages = messages.filter((m) => m.role !== 'typing');
    const answer = res?.answer || 'No answer was returned.';
    const metaParts = [];
    if (Array.isArray(res?.tools_used) && res.tools_used.length) metaParts.push(`Tools: ${res.tools_used.join(', ')}`);
    if (Array.isArray(res?.memories_used) && res.memories_used.length) metaParts.push(`${res.memories_used.length} memory item(s)`);
    if (Array.isArray(res?.warnings) && res.warnings.length) metaParts.push('Warning');
    messages.push({ role: 'assistant', text: answer, html: formatAnswer(answer), meta: metaParts.join(' · ') || 'Evidence-backed response' });

    if (Array.isArray(res?.warnings) && res.warnings.length) {
      const warn = res.warnings.join(' ');
      showChatError(warn);
    }
    renderEvidence(res?.evidence || [], res?.memories_used || []);
    renderMessages();
    // refresh status pills (memory availability may change)
    loadStatus().catch(() => {});
  } catch (e) {
    messages = messages.filter((m) => m.role !== 'typing');
    const msg = e?.message || 'The agent could not answer right now.';
    messages.push({ role: 'assistant', html: `<strong>Could not complete request.</strong><br>${escapeHtml(msg)}`, meta: 'Error' });
    showChatError(msg);
    renderMessages();
  } finally {
    setBusy(false);
    inputEl?.focus();
  }
}

async function syncMemory() {
  if (!syncBtn) return;
  showChatError(null);
  syncBtn.disabled = true;
  const prev = syncBtn.textContent;
  syncBtn.textContent = 'Syncing…';
  try {
    const res = await post('/api/agent/memory/sync', {});
    const msg = `Memory sync complete: ${res.retained ?? 0} retained, ${res.skipped ?? 0} unchanged, ${res.failed ?? 0} failed.`;
    statusNoteEl.textContent = msg;
    if (res.failed) showChatError(`Some memory items failed to sync (${res.failed}). Structured records are unaffected.`);
    await loadStatus();
  } catch (e) {
    showChatError(e?.message || 'Memory sync failed.');
  } finally {
    syncBtn.textContent = prev;
    syncBtn.disabled = false;
  }
}

function setEvidenceOpen(open) {
  layoutEl?.classList.toggle('evidence-open', open);
  evidenceToggleBtn?.setAttribute('aria-expanded', open ? 'true' : 'false');
  if (evidenceToggleBtn) evidenceToggleBtn.textContent = open ? 'Evidence & context ▴' : 'Evidence & context ▾';
}

function wire() {
  evidenceToggleBtn?.addEventListener('click', () => {
    setEvidenceOpen(!layoutEl?.classList.contains('evidence-open'));
  });
  evidenceCloseBtn?.addEventListener('click', () => setEvidenceOpen(false));
  sendBtn?.addEventListener('click', () => {
    const v = inputEl?.value || '';
    if (inputEl) inputEl.value = '';
    sendMessage(v);
  });
  inputEl?.addEventListener('keydown', (e) => {
    if (e.key === 'Enter' && !e.shiftKey) {
      e.preventDefault();
      const v = inputEl?.value || '';
      if (inputEl) inputEl.value = '';
      sendMessage(v);
    }
  });
  document.querySelectorAll('.suggestion-chip').forEach((btn) => {
    btn.addEventListener('click', () => {
      const q = btn.textContent?.trim() || '';
      if (!q) return;
      inputEl.value = q;
      sendMessage(q);
      inputEl.value = '';
    });
  });
  clearBtn?.addEventListener('click', () => {
    messages = [];
    showChatError(null);
    if (suggestionsEl) suggestionsEl.style.display = '';
    renderEvidence([], []);
    renderMessages();
  });
  syncBtn?.addEventListener('click', syncMemory);
}

async function main() {
  await requireAuth();
  setEvidenceOpen(false);
  wire();
  renderMessages();
  renderEvidence([], []);
  await loadStatus();
}

main().catch((e) => {
  console.error(e);
  showError(e.message || 'Failed to load intelligence page.');
});
