// Time Studio wrapper view (RFC-012 / RFC-014): hosts the Time Lens with 3 clean subviews:
//   - cockpit: V3.4 multi-pane Cycle Cockpit (KLineCharts K-line + Regime Band + Units/Gantt)
//   - logic:   Legacy V2.0 Bitemporal Logic Horizon (preserved untouched!)
//   - ledger:  V3.5 read-only Production Forward Prediction Ledger (#horizon/ledger)
// Keeps route id='horizon' for 100% backward compatibility with existing #horizon links.
import { navigateTo } from '../app.js';
import { cockpitView } from './cockpit_view.js';
import { horizonView } from './horizon_view.js';
import { forwardLedgerView } from './forward_ledger_view.js';

let rootEl = null;
let subHost = null;
let activeSub = 'cockpit';
let lastQuery = {};

function normalizeSub(raw) {
  if (raw === 'logic') return 'logic';
  if (raw === 'ledger') return 'ledger';
  return 'cockpit';
}

export const timeStudioView = {
  id: 'horizon',
  label: '时空与周期',
  mount(root, params = {}) {
    rootEl = root;
    lastQuery = params.query || {};
    const requested = normalizeSub(params.subview);
    root.innerHTML = `
      <div class="time-studio-tabs">
        <button class="btn ${requested === 'cockpit' ? 'btn-primary' : ''}" type="button" data-ts-sub="cockpit">周期复盘 (三舱 K 线)</button>
        <button class="btn ${requested === 'logic' ? 'btn-primary' : ''}" type="button" data-ts-sub="logic">逻辑时空图 (Horizon)</button>
        <button class="btn ${requested === 'ledger' ? 'btn-primary' : ''}" type="button" data-ts-sub="ledger">前向台账 (实盘)</button>
      </div>
      <div id="time-studio-subhost"></div>
    `;
    subHost = root.querySelector('#time-studio-subhost');
    root.querySelectorAll('[data-ts-sub]').forEach((btn) => {
      btn.addEventListener('click', () => {
        const nextSub = normalizeSub(btn.dataset.tsSub);
        if (nextSub === activeSub) return;
        navigateTo('horizon', { subview: nextSub, query: lastQuery, updateHash: true, force: true });
      });
    });
    activeSub = requested;
    if (requested === 'logic') {
      horizonView.mount(subHost, params);
    } else if (requested === 'ledger') {
      forwardLedgerView.mount(subHost, params);
    } else {
      cockpitView.mount(subHost, params);
    }
  },
  unmount() {
    if (activeSub === 'cockpit') cockpitView.unmount();
    if (activeSub === 'logic') horizonView.unmount();
    if (activeSub === 'ledger') forwardLedgerView.unmount();
    subHost = null;
    rootEl = null;
  },
};
