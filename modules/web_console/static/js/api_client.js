// Shared authenticated fetch wrapper, HTML escaping, boot config, and toast helper.

export function getBootConfig() {
  const boot = window.__HARNESS_UI_BOOT__ || {};
  return {
    csrfSecret: typeof boot.csrfSecret === 'string' ? boot.csrfSecret : '',
    authRequired: Boolean(boot.authRequired),
  };
}

export function escapeHtml(s) {
  return String(s ?? '').replace(/[&<>"']/g, (c) => ({
    '&': '&amp;',
    '<': '&lt;',
    '>': '&gt;',
    '"': '&quot;',
    "'": '&#39;',
  }[c]));
}

export function showToast(msg, type = 'ok') {
  const el = document.getElementById('toast');
  if (!el) return;
  el.textContent = String(msg ?? '');
  el.className = `toast show ${type}`;
  clearTimeout(el._timerId);
  el._timerId = setTimeout(() => el.classList.remove('show'), 3200);
}

export async function apiFetch(url, options = {}) {
  const { csrfSecret } = getBootConfig();
  const headers = Object.assign({}, options.headers || {});
  if (options.method && String(options.method).toUpperCase() !== 'GET') {
    headers['Content-Type'] = 'application/json';
    if (csrfSecret) headers['X-CSRF-Token'] = csrfSecret;
  }
  const resp = await fetch(url, Object.assign({}, options, { headers }));
  if (resp.status === 401) {
    location.reload();
    throw new Error('登录已过期');
  }
  const data = await resp.json().catch(() => ({}));
  if (!resp.ok) {
    throw new Error(data.error_description || data.error || `HTTP ${resp.status}`);
  }
  return data;
}
