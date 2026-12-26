// Time Studio wrapper view (RFC-012): hosts the Time Lens with 2 clean subviews:
//   - cockpit: V3.4 multi-pane Cycle Cockpit (KLineCharts K-line + Regime Band + Units/Gantt)
//   - logic:   Legacy V2.0 Bitemporal Logic Horizon (preserved untouched!)
// Keeps route id='horizon' for 100% backward compatibility with existing #horizon links.
import { navigateTo } from '../app.js';
import { cockpitView } from './cockpit_view.js';
import { horizonView } from './horizon_view.js';

let rootEl = null;
let subHost = null;
let activeSub = 'cockpit';
let lastQuery = {};

export const timeStudioView = {
  id: 'horizon',
  label: '时空与周期',
  mount(root, params = {}) {
    rootEl = root;
    lastQuery = params.query || {};
    const requested = params.subview === 'logic' ? 'logic' : 'cockpit';
    root.innerHTML = `
      <div class="time-studio-tabs">
        <button class="btn ${requested === 'cockpit' ? 'btn-primary' : ''}" type="button" data-ts-sub="cockpit">周期复盘 (三舱 K 线)</button>
        <button class="btn ${requested === 'logic' ? 'btn-primary' : ''}" type="button" data-ts-sub="logic">逻辑时空图 (Horizon)</button>
      </div>
      <div id="time-studio-subhost"></div>
    `;
    subHost = root.querySelector('#time-studio-subhost');
    root.querySelectorAll('[data-ts-sub]').forEach((btn) => {
      btn.addEventListener('click', () => {
        const nextSub = btn.dataset.tsSub === 'logic' ? 'logic' : 'cockpit';
        if (nextSub === activeSub) return;
        navigateTo('horizon', { subview: nextSub, query: lastQuery, updateHash: true, force: true });
      });
    });
    activeSub = requested;
    if (requested === 'logic') {
      horizonView.mount(subHost, params);
    } else {
      cockpitView.mount(subHost, params);
    }
  },
  unmount() {
    if (activeSub === 'cockpit') cockpitView.unmount();
    if (activeSub === 'logic') horizonView.unmount();
    subHost = null;
    rootEl = null;
  },
};
