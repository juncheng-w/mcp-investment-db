// Time Studio wrapper view (RFC-012): hosts the Time Lens with 2 clean subviews:
//   - cockpit: V3.4 3-pane Cycle Cockpit (lightweight-charts K-line + Regime Band + Units/Gantt)
//   - logic:   Legacy V2.0 Bitemporal Logic Horizon (preserved untouched!)
// Keeps route id='horizon' for 100% backward compatibility with existing #horizon links.
import { cockpitView } from './cockpit_view.js';
import { horizonView } from './horizon_view.js';

let rootEl = null;
let subHost = null;
let activeSub = 'cockpit';

function mountSub(sub, params = {}) {
  if (!subHost || !rootEl) return;
  if (activeSub === 'cockpit') cockpitView.unmount();
  if (activeSub === 'logic') horizonView.unmount();
  subHost.innerHTML = '';
  activeSub = sub === 'logic' ? 'logic' : 'cockpit';
  rootEl.querySelectorAll('[data-ts-sub]').forEach((b) => {
    b.classList.toggle('primary', b.dataset.tsSub === activeSub);
  });
  const targetHash = activeSub === 'logic' ? '#horizon/logic' : '#horizon/cockpit';
  if (!location.hash.startsWith(targetHash) && location.hash !== '#horizon') {
    history.replaceState(null, '', targetHash);
  }
  if (activeSub === 'logic') {
    horizonView.mount(subHost, params);
  } else {
    cockpitView.mount(subHost, params);
  }
}

export const timeStudioView = {
  id: 'horizon',
  label: '时空与周期',
  mount(root, params = {}) {
    rootEl = root;
    const requested = params.subview === 'logic' ? 'logic' : 'cockpit';
    root.innerHTML = `
      <div class="time-studio-tabs">
        <button class="btn ${requested === 'cockpit' ? 'primary' : ''}" type="button" data-ts-sub="cockpit">周期复盘 (三舱 K 线)</button>
        <button class="btn ${requested === 'logic' ? 'primary' : ''}" type="button" data-ts-sub="logic">逻辑时空图 (Horizon)</button>
      </div>
      <div id="time-studio-subhost"></div>
    `;
    subHost = root.querySelector('#time-studio-subhost');
    root.querySelectorAll('[data-ts-sub]').forEach((btn) => {
      btn.addEventListener('click', () => mountSub(btn.dataset.tsSub, {}));
    });
    activeSub = requested === 'logic' ? 'cockpit' : 'logic'; // ensure mountSub doesn't double-unmount wrong one
    if (requested === 'logic') {
      activeSub = 'logic';
      horizonView.mount(subHost, params);
    } else {
      activeSub = 'cockpit';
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
