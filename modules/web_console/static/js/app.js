// Lightweight view_registry router (5.0+ extension seam for adding new views cleanly).
import { getBootConfig } from './api_client.js';
import { dashboardView } from './views/dashboard_view.js';
import { horizonView } from './views/horizon_view.js';

const viewRegistry = new Map();
let activeViewId = null;

export function registerView(viewDef) {
  if (!viewDef || !viewDef.id || typeof viewDef.mount !== 'function') {
    throw new Error('Invalid view definition');
  }
  viewRegistry.set(viewDef.id, viewDef);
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

export function switchView(viewId, { updateHash = true } = {}) {
  const next = viewRegistry.get(viewId) || viewRegistry.values().next().value;
  if (!next) return;
  if (activeViewId === next.id) return;

  const root = document.getElementById('app-view-root');
  if (!root) return;

  const prev = activeViewId ? viewRegistry.get(activeViewId) : null;
  if (prev && typeof prev.unmount === 'function') {
    prev.unmount();
  }
  root.innerHTML = '';
  activeViewId = next.id;
  if (updateHash) {
    history.replaceState(null, '', `#${next.id}`);
  }
  renderSwitcher();
  next.mount(root);
}

function initApp() {
  const { authRequired } = getBootConfig();
  const logoutForm = document.getElementById('logout-form');
  if (logoutForm && !authRequired) {
    logoutForm.classList.add('hidden');
  }
  registerView(dashboardView);
  registerView(horizonView);
  const initialHash = (location.hash || '').replace(/^#/, '');
  const initialView = viewRegistry.has(initialHash) ? initialHash : 'dashboard';
  switchView(initialView, { updateHash: false });
}

window.addEventListener('hashchange', () => {
  const target = (location.hash || '').replace(/^#/, '');
  if (target && viewRegistry.has(target) && target !== activeViewId) {
    switchView(target, { updateHash: false });
  }
});

initApp();
