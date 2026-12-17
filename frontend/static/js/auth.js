
import { post, get } from './api.js';

function showError(msg) {
  const el = document.getElementById('login-error');
  if (!el) return;
  el.textContent = msg;
  el.style.display = msg ? '' : 'none';
}

async function bootLogin() {
  try {
    const me = await get('/api/auth/me');
    if (me && me.id) {
      window.location.href = new URLSearchParams(location.search).get('next') || '/dashboard';
      return;
    }
  } catch (_) { /* not logged in */ }

  const form = document.getElementById('login-form');
  const toggle = document.getElementById('toggle-password');
  const pwd = document.getElementById('password');
  const submit = document.getElementById('login-submit');
  const label = submit?.querySelector('.btn-label');
  const spinner = submit?.querySelector('.spinner');

  toggle?.addEventListener('click', () => {
    const show = pwd.type === 'password';
    pwd.type = show ? 'text' : 'password';
    toggle.textContent = show ? 'Hide' : 'Show';
  });

  form?.addEventListener('submit', async (e) => {
    e.preventDefault();
    showError('');
    const email = document.getElementById('email').value.trim();
    const password = pwd.value;
    if (!email || !password) { showError('Please enter your email and password.'); return; }
    submit.disabled = true; label.textContent = 'Signing in...'; spinner.style.display = '';
    try {
      await post('/api/auth/login', { email, password });
      window.location.href = new URLSearchParams(location.search).get('next') || '/dashboard';
    } catch (err) {
      showError(err.message || 'Unable to sign in.');
    } finally {
      submit.disabled = false; label.textContent = 'Sign in'; spinner.style.display = 'none';
    }
  });
}

if (document.getElementById('login-form')) bootLogin();
