// History & Intel Console coordinator view (4 subtabs + shared backfill job polling).
import { apiFetch, escapeHtml, showToast } from '../api_client.js';
import { renderIntelTab, unmountIntelTab } from './history_intel_tab.js';
import { renderCycleLabTab, renderMacroTab } from './history_cycle_macro_tab.js';
import { renderBlindEvalTab } from './history_blind_tab.js';

let containerEl = null;
let activeSubtab = 'intel';
let subtabEpoch = 0;
let pollTimer = null;
let lastActiveJobId = null;

const SUBTABS = [
  { id: 'intel', label: '① 情报库与滚动矩阵' },
  { id: 'cycle', label: '② 周期财报切片 (Cycle Lab)' },
  { id: 'macro', label: '③ 宏观时序 (Macro PoT)' },
  { id: 'blind', label: '④ 盲测对比 (Blind Eval)' },
];

function stopPolling() {
  if (pollTimer) {
    clearTimeout(pollTimer);
    pollTimer = null;
  }
}

function renderJobBanner(job) {
  if (!containerEl) return;
  const host = containerEl.querySelector('#hist-job-slot');
  if (!host) return;
  if (!job) {
    host.innerHTML = '';
    return;
  }
  const pct = Number.isFinite(Number(job.progress_pct)) ? Math.max(0, Math.min(100, Number(job.progress_pct))) : 0;
  host.innerHTML = `
    <div class="pipe-job-banner">
      <div class="pipe-job-top">
        <span><strong>后台任务：</strong>${escapeHtml(job.job_type)} · ${escapeHtml(job.progress_message || job.stage || '')}</span>
        <span>${pct}%</span>
      </div>
      <div class="pipe-progress-track"><div class="pipe-progress-fill" style="width:${pct}%"></div></div>
    </div>
  `;
}

export function notifyHistoryJobStarted(job) {
  if (job) {
    lastActiveJobId = job.job_id || 'pending';
    renderJobBanner(job);
  }
  scheduleJobPoll();
}

function scheduleJobPoll() {
  stopPolling();
  const mountRef = containerEl;
  if (!mountRef) return;
  pollTimer = setTimeout(async () => {
    if (!containerEl || containerEl !== mountRef) return;
    try {
      const payload = await apiFetch('/api/ui/jobs');
      if (!containerEl || containerEl !== mountRef) return;
      const active = payload.active_job && String(payload.active_job.job_type || '').startsWith('history:')
        ? payload.active_job
        : null;
      if (active) {
        lastActiveJobId = active.job_id;
        renderJobBanner(active);
        scheduleJobPoll();
      } else if (lastActiveJobId) {
        lastActiveJobId = null;
        renderJobBanner(null);
        showToast('历史补采任务已完成，正在刷新视图', 'ok');
        await mountSubtab(activeSubtab);
      }
    } catch {
      if (containerEl && containerEl === mountRef) scheduleJobPoll();
    }
  }, 2500);
}

async function checkInitialActiveJob() {
  if (!containerEl) return;
  try {
    const payload = await apiFetch('/api/ui/jobs');
    if (!containerEl) return;
    const active = payload.active_job && String(payload.active_job.job_type || '').startsWith('history:')
      ? payload.active_job
      : null;
    if (active) {
      lastActiveJobId = active.job_id;
      renderJobBanner(active);
      scheduleJobPoll();
    }
  } catch {
    // Non-fatal on initial load
  }
}

async function mountSubtab(tabId) {
  if (!containerEl) return;
  activeSubtab = tabId;
  const myEpoch = ++subtabEpoch;
  const isStale = () => !containerEl || myEpoch !== subtabEpoch;
  containerEl.querySelectorAll('.hist-subtab').forEach((btn) => {
    btn.classList.toggle('active', btn.dataset.subtab === tabId);
  });
  const body = containerEl.querySelector('#hist-tab-body');
  if (!body) return;
  unmountIntelTab();
  body.innerHTML = '<div class="hist-panel hist-muted">加载中...</div>';
  try {
    if (tabId === 'intel') {
      await renderIntelTab(body, { onJobStarted: notifyHistoryJobStarted, isStale });
    } else if (tabId === 'cycle') {
      await renderCycleLabTab(body, { isStale });
    } else if (tabId === 'macro') {
      await renderMacroTab(body, { isStale });
    } else if (tabId === 'blind') {
      await renderBlindEvalTab(body, { isStale });
    }
  } catch (err) {
    if (isStale()) return;
    body.innerHTML = `<div class="hist-panel" style="color:var(--red-light)">加载失败：${escapeHtml(err.message || String(err))}</div>`;
  }
}

export const historyView = {
  id: 'history',
  label: '历史与情报库',
  async mount(root) {
    containerEl = root;
    root.innerHTML = `
      <div class="hist-subtabs" role="tablist">
        ${SUBTABS.map((t) => `<button type="button" class="hist-subtab${t.id === activeSubtab ? ' active' : ''}" data-subtab="${escapeHtml(t.id)}">${escapeHtml(t.label)}</button>`).join('')}
      </div>
      <div id="hist-job-slot"></div>
      <div id="hist-tab-body"></div>
    `;
    root.querySelectorAll('.hist-subtab').forEach((btn) => {
      btn.addEventListener('click', () => mountSubtab(btn.dataset.subtab));
    });
    const metaEl = document.getElementById('sub-meta');
    if (metaEl) metaEl.textContent = '全量历史数据浏览器（严格 ?mode=ro 只读 & PoT 零未来泄露）';
    await Promise.all([checkInitialActiveJob(), mountSubtab(activeSubtab)]);
  },
  unmount() {
    subtabEpoch++;
    stopPolling();
    unmountIntelTab();
    containerEl = null;
  },
};
