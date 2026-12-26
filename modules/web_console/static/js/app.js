// Unified 4-Lens contextual deep-link router (RFC-012): supports #view[/subview][?k=v].
// Backward-compatible with legacy #horizon and #entity/<scope>/<targetId>.
import { getBootConfig } from './api_client.js';
import { dashboardView } from './views/dashboard_view.js';
import { entityView } from './views/entity_view.js';
import { timeStudioView } from './views/time_studio_view.js';
import { cardsView } from './views/cards_view.js';
import { pipelinesView } from './views/pipelines_view.js';
import { historyView } from './views/history_view.js';

const viewRegistry = new Map();
let activeViewId = null;
let activeRouteKey = '';

export function registerView(viewDef) {
  if (!viewDef || !viewDef.id || typeof viewDef.mount !== 'function') {
    throw new Error('Invalid view definition');
  }
  viewRegistry.set(viewDef.id, viewDef);
}

function parseQueryString(qsRaw) {
  const query = {};
  if (!qsRaw) return query;
  const sp = new URLSearchParams(qsRaw);
  for (const [k, v] of sp.entries()) {
    if (k) query[k] = v;
  }
  return query;
}

function serializeHash(viewId, { subview = '', query = {}, params = {} } = {}) {
  if (viewId === 'entity' && params.scope && params.targetId) {
    return `#entity/${encodeURIComponent(params.scope)}/${encodeURIComponent(params.targetId)}`;
  }
  let base = `#${viewId}`;
  if (subview) base += `/${encodeURIComponent(subview)}`;
  const sp = new URLSearchParams();
  Object.keys(query || {}).sort().forEach((k) => {
    const val = query[k];
    if (val !== undefined && val !== null && String(val) !== '') {
      sp.set(k, String(val));
    }
  });
  const qStr = sp.toString();
  return qStr ? `${base}?${qStr}` : base;
}

function parseHashRoute() {
  const raw = (location.hash || '').replace(/^#/, '');
  if (!raw) return { viewId: 'dashboard', subview: '', query: {}, params: {}, key: 'dashboard' };
  const qIdx = raw.indexOf('?');
  const pathPart = qIdx >= 0 ? raw.slice(0, qIdx) : raw;
  const query = parseQueryString(qIdx >= 0 ? raw.slice(qIdx + 1) : '');
  const parts = pathPart.split('/').filter(Boolean);
  const viewId = parts[0] || 'dashboard';
  if (!viewRegistry.has(viewId)) {
    return { viewId: 'dashboard', subview: '', query: {}, params: {}, key: 'dashboard' };
  }
  if (viewId === 'entity' && parts.length >= 3) {
    const scope = decodeURIComponent(parts[1] || '').trim();
    const targetId = decodeURIComponent(parts.slice(2).join('/') || '').trim();
    return { viewId, subview: '', query, params: { scope, targetId, query }, key: `entity/${scope}/${targetId}` };
  }
  const subview = parts.length >= 2 ? decodeURIComponent(parts[1]).trim() : '';
  const key = serializeHash(viewId, { subview, query });
  return { viewId, subview, query, params: { subview, query }, key };
}

function renderSwitcher() {
  const box = document.getElementById('view-switcher');
  if (!box) return;
  box.innerHTML = '';
  for (const view of viewRegistry.values()) {
    const btn = document.createElement('button');
    btn.type = 'button';
    btn.className = `view-btn${view.id === activeViewId ? ' active' : ''}`;
    btn.dataset.viewId = view.id;
    btn.textContent = view.label;
    btn.addEventListener('click', () => switchView(view.id));
    box.appendChild(btn);
  }
}

export function switchView(viewId, { updateHash = true, params = {}, subview = '', query = {}, force = false } = {}) {
  const next = viewRegistry.get(viewId) || viewRegistry.values().next().value;
  if (!next) return;
  const mergedSubview = subview || params.subview || '';
  const mergedQuery = Object.keys(query || {}).length ? query : (params.query || {});
  const mergedParams = { ...params, subview: mergedSubview, query: mergedQuery };
  const hashTarget = serializeHash(next.id, { subview: mergedSubview, query: mergedQuery, params: mergedParams });
  if (!force && activeViewId === next.id && activeRouteKey === hashTarget) return;

  const root = document.getElementById('app-view-root');
  if (!root) return;

  const prev = activeViewId ? viewRegistry.get(activeViewId) : null;
  if (prev && typeof prev.unmount === 'function') {
    prev.unmount();
  }
  root.innerHTML = '';
  activeViewId = next.id;
  activeRouteKey = hashTarget;
  if (updateHash) {
    history.replaceState(null, '', hashTarget);
  }
  renderSwitcher();
  next.mount(root, mergedParams);
}

export function navigateTo(viewId, { subview = '', query = {}, params = {}, updateHash = true, force = true } = {}) {
  switchView(viewId, { subview, query, params, updateHash, force });
}

export function navigateToEntity(scope, targetId) {
  switchView('entity', { params: { scope, targetId }, updateHash: true, force: true });
}

function initApp() {
  const { authRequired } = getBootConfig();
  const logoutForm = document.getElementById('logout-form');
  if (logoutForm && !authRequired) {
    logoutForm.classList.add('hidden');
  }
  registerView(dashboardView);
  registerView(cardsView);
  registerView(entityView);
  registerView(timeStudioView);
  registerView(pipelinesView);
  registerView(historyView);
  const route = parseHashRoute();
  switchView(route.viewId, { updateHash: false, params: route.params, subview: route.subview, query: route.query, force: true });
}

window.addEventListener('hashchange', () => {
  const route = parseHashRoute();
  if (route.key !== activeRouteKey) {
    switchView(route.viewId, { updateHash: false, params: route.params, subview: route.subview, query: route.query, force: true });
  }
});

initApp();
