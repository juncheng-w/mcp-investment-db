// Lightweight view_registry router (5.0+ extension seam for adding new views cleanly).
import { getBootConfig } from './api_client.js';
import { dashboardView } from './views/dashboard_view.js';
import { entityView } from './views/entity_view.js';
import { horizonView } from './views/horizon_view.js';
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

function parseHashRoute() {
  const raw = (location.hash || '').replace(/^#/, '');
  if (!raw) return { viewId: 'dashboard', params: {}, key: 'dashboard' };
  const parts = raw.split('/');
  const viewId = parts[0];
  if (!viewRegistry.has(viewId)) return { viewId: 'dashboard', params: {}, key: 'dashboard' };
  if (viewId === 'entity' && parts.length >= 3) {
    const scope = decodeURIComponent(parts[1] || '').trim();
    const targetId = decodeURIComponent(parts.slice(2).join('/') || '').trim();
    return { viewId, params: { scope, targetId }, key: `${viewId}/${scope}/${targetId}` };
  }
  return { viewId, params: {}, key: viewId };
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

export function switchView(viewId, { updateHash = true, params = {}, force = false } = {}) {
  const next = viewRegistry.get(viewId) || viewRegistry.values().next().value;
  if (!next) return;
  const routeKey = (next.id === 'entity' && params.scope && params.targetId)
    ? `entity/${params.scope}/${params.targetId}`
    : next.id;
  if (!force && activeViewId === next.id && activeRouteKey === routeKey) return;

  const root = document.getElementById('app-view-root');
  if (!root) return;

  const prev = activeViewId ? viewRegistry.get(activeViewId) : null;
  if (prev && typeof prev.unmount === 'function') {
    prev.unmount();
  }
  root.innerHTML = '';
  activeViewId = next.id;
  activeRouteKey = routeKey;
  if (updateHash) {
    const hashTarget = (next.id === 'entity' && params.scope && params.targetId)
      ? `#entity/${encodeURIComponent(params.scope)}/${encodeURIComponent(params.targetId)}`
      : `#${next.id}`;
    history.replaceState(null, '', hashTarget);
  }
  renderSwitcher();
  next.mount(root, params);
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
  registerView(entityView);
  registerView(horizonView);
  registerView(pipelinesView);
  registerView(historyView);
  const route = parseHashRoute();
  switchView(route.viewId, { updateHash: false, params: route.params, force: true });
}

window.addEventListener('hashchange', () => {
  const route = parseHashRoute();
  if (route.key !== activeRouteKey) {
    switchView(route.viewId, { updateHash: false, params: route.params, force: true });
  }
});

initApp();
