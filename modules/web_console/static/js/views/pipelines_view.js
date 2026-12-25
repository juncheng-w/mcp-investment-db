// Pipelines Center view — manages scheduled daily_patrol and packaged data pipelines.
import { apiFetch, escapeHtml, showToast } from '../api_client.js';
import { closeReportModal, openReportModal } from './pipelines_modal.js';
import { mountScheduleTab, unmountScheduleTab } from './pipelines_schedule.js';

let containerEl = null;
let pollTimer = null;
let lastActiveJobId = null;
let activeSubTab = 'overview';

function fmtTime(iso) {
  if (!iso) return '—';
  return String(iso).slice(0, 19).replace('T', ' ');
}

function privacyLabel(scope) {
  if (scope === 'none') return '无敏感';
  if (scope === 'public') return '公开数据';
  return '私有笔记';
}

function stopPolling() {
  if (pollTimer) {
    clearTimeout(pollTimer);
    pollTimer = null;
  }
}

function schedulePoll() {
  stopPolling();
  const mountRef = containerEl;
  if (!mountRef) return;
  pollTimer = setTimeout(async () => {
    if (!containerEl || containerEl !== mountRef) return;
    try {
      const jobsPayload = await apiFetch('/api/ui/jobs');
      if (!containerEl || containerEl !== mountRef) return;
      const active = jobsPayload.active_job;
      if (active) {
        renderActiveJobBanner(active);
        lastActiveJobId = active.job_id;
        schedulePoll();
      } else if (lastActiveJobId) {
        lastActiveJobId = null;
        showToast('管线任务已完成，已刷新状态', 'ok');
        renderActiveJobBanner(null);
        if (activeSubTab !== 'schedule') {
          await loadAndRender();
        }
      }
    } catch {
      if (containerEl && containerEl === mountRef) schedulePoll();
    }
  }, 2500);
}

function renderActiveJobBanner(job) {
  if (!containerEl) return;
  const host = containerEl.querySelector('#pipe-active-job-slot');
  if (!host) return;
  if (!job) {
    host.innerHTML = '';
    return;
  }
  const rawPct = Number(job.progress_pct);
  const pct = Number.isFinite(rawPct) ? Math.max(0, Math.min(100, rawPct)) : 0;
  host.innerHTML = `
    <div class="pipe-job-banner">
      <div class="pipe-job-top">
        <span><strong>运行中：</strong>${escapeHtml(job.job_type)} · ${escapeHtml(job.progress_message || job.stage || '')}</span>
        <span>${pct}%</span>
      </div>
      <div class="pipe-progress-track"><div class="pipe-progress-fill" style="width:${pct}%"></div></div>
    </div>
  `;
}

function buildOptionsHtml(card) {
  const opts = Array.isArray(card.options_schema) ? card.options_schema : [];
  if (!opts.length) return '';
  const items = opts.map((o) => {
    const key = String(o.key || '');
    if (o.type === 'tickers') {
      return `
        <label>
          <span>${escapeHtml(o.label)}</span>
          <input type="text" data-pipe-opt="${escapeHtml(card.id)}" data-opt-key="${escapeHtml(key)}" data-opt-type="tickers" placeholder="如 MU, V" />
        </label>
      `;
    }
    return `
      <label>
        <input type="checkbox" data-pipe-opt="${escapeHtml(card.id)}" data-opt-key="${escapeHtml(key)}" data-opt-type="bool" ${o.default ? 'checked' : ''} />
        <span>${escapeHtml(o.label)}</span>
      </label>
    `;
  }).join('');
  return `<div class="pipe-opts">${items}</div>`;
}

function collectCardParams(pipelineId) {
  if (!containerEl) return {};
  const params = {};
  const els = containerEl.querySelectorAll(`[data-pipe-opt="${CSS.escape(pipelineId)}"]`);
  els.forEach((el) => {
    const key = el.dataset.optKey;
    const type = el.dataset.optType;
    if (type === 'tickers') {
      const val = el.value.trim();
      if (val) params[key] = val;
    } else if (type === 'bool') {
      params[key] = Boolean(el.checked);
    }
  });
  return params;
}

function renderCardHtml(card) {
  const badge = card.health_badge || { tone: 'idle', text: '未知' };
  const toneClass = ['ok', 'warn', 'err'].includes(badge.tone) ? badge.tone : '';
  const last = card.last_run;
  const pending = card.pending_report;
  const layerClass = card.layer === 'combo' ? 'purple' : 'blue';
  const lastHtml = last
    ? `<span>上次：${escapeHtml(fmtTime(last.generated_at))}</span><span>${escapeHtml(last.summary_line || last.status)}</span>`
    : '<span>尚未运行</span><span>—</span>';

  const pendingBtn = pending
    ? `<button class="btn pipe-btn-warn" type="button" data-open-report="${escapeHtml(pending.report_id)}">审阅并应用 (${escapeHtml(String(pending.remaining_count ?? pending.applicable_count))})</button>`
    : '';
  const viewLastBtn = last
    ? `<button class="btn" type="button" data-open-report="${escapeHtml(last.report_id)}">最近报告</button>`
    : '';

  return `
    <div class="pipe-card ${pending ? 'has-pending' : ''}">
      <div class="pipe-card-head">
        <div>
          <h4 class="pipe-card-name">${escapeHtml(card.name)}</h4>
          <p class="pipe-card-sub">${escapeHtml(card.subtitle)}</p>
        </div>
        <span class="pipe-pill ${toneClass}">${escapeHtml(badge.text)}</span>
      </div>
      <div class="pipe-badges">
        <span class="pipe-pill ${layerClass}">${escapeHtml(card.layer)}</span>
        <span class="pipe-pill">${escapeHtml(privacyLabel(card.privacy_scope))}</span>
        <span class="pipe-pill">${escapeHtml(card.cost_badge)}</span>
        <span class="pipe-pill">${escapeHtml(card.schedule_label)}</span>
      </div>
      <div class="pipe-status-row">${lastHtml}</div>
      ${buildOptionsHtml(card)}
      <div class="pipe-card-foot">
        <button class="btn primary" type="button" data-run-pipe="${escapeHtml(card.id)}">立即运行</button>
        ${pendingBtn}
        ${viewLastBtn}
      </div>
    </div>
  `;
}

async function triggerPipeline(pipelineId, params = {}) {
  try {
    const res = await apiFetch('/api/ui/pipelines/run', {
      method: 'POST',
      body: { pipeline_id: pipelineId, params },
    });
    const job = res.job;
    showToast(job.deduplicated ? '已有相同任务运行中，已复用' : `已提交管线任务：${pipelineId}`, 'ok');
    lastActiveJobId = job.job_id;
    renderActiveJobBanner(job);
    schedulePoll();
  } catch (err) {
    showToast(`提交失败：${err.message}`, 'err');
  }
}

async function loadAndRender() {
  if (!containerEl) return;
  const mountRef = containerEl;
  containerEl.innerHTML = '<div class="pipe-muted" style="padding:20px">正在加载管线中心...</div>';
  let data;
  try {
    data = await apiFetch('/api/ui/pipelines');
  } catch (err) {
    if (!containerEl || containerEl !== mountRef) return;
    containerEl.innerHTML = `<div class="pipe-pill err">加载失败：${escapeHtml(err.message)}</div>`;
    return;
  }
  if (!containerEl || containerEl !== mountRef) return;

  const macro = (data.health || {}).macro || {};
  const vcs = (data.health || {}).vcs || {};
  const extPush = Array.isArray(macro.external_push) ? macro.external_push[0] : null;
  const extText = extPush
    ? `EIA SPR 推送：${extPush.latest_obs_date || '无'} (${extPush.is_stale ? '已陈旧' : '正常'})`
    : 'EIA 外部推送：未配置';

  const cardsHtml = (data.pipelines || []).map(renderCardHtml).join('');
  const reportsHtml = (data.recent_reports || []).slice(0, 12).map((r) => `
    <tr>
      <td>${escapeHtml(fmtTime(r.generated_at))}</td>
      <td>${escapeHtml(r.pipeline_name)}</td>
      <td><span class="pipe-pill ${r.status === 'ok' ? 'ok' : (r.status === 'error' ? 'err' : 'warn')}">${escapeHtml(r.status)}</span></td>
      <td>${escapeHtml(r.summary_line || '—')}</td>
      <td>${r.supports_apply ? (r.applied ? '<span class="pipe-pill ok">已应用</span>' : (r.partially_applied ? `<span class="pipe-pill warn">待应用 ${escapeHtml(String(r.remaining_count ?? r.applicable_count))}</span>` : (r.applicable_count > 0 ? `<span class="pipe-pill warn">待应用 ${escapeHtml(String(r.applicable_count))}</span>` : '无需应用'))) : '自动'}</td>
      <td><button class="btn" type="button" data-open-report="${escapeHtml(r.report_id)}">查看</button></td>
    </tr>
  `).join('') || '<tr><td colspan="6" class="pipe-muted">暂无历史报告</td></tr>';

  const subMeta = document.getElementById('sub-meta');
  if (subMeta) subMeta.textContent = `管线中心 · 定时总巡检 ${data.schedule?.cron_label || ''}`;

  containerEl.innerHTML = `
    <div style="display:flex;gap:8px;margin-bottom:12px">
      <button class="btn ${activeSubTab === 'overview' ? 'primary' : ''}" type="button" id="pipe-tab-overview">管线总览</button>
      <button class="btn ${activeSubTab === 'schedule' ? 'primary' : ''}" type="button" id="pipe-tab-schedule">任务时间表</button>
    </div>
    <div id="pipe-active-job-slot"></div>
    <div id="pipe-schedule-slot" style="${activeSubTab === 'schedule' ? '' : 'display:none'}"></div>
    <div id="pipe-overview-slot" style="${activeSubTab === 'overview' ? '' : 'display:none'}">
    <div class="pipe-hero">
      <div>
        <div class="pipe-hero-title">自动化管线中心（每日定时巡检 + 按需工具）</div>
        <div class="pipe-hero-meta">
          <span class="pipe-pill blue">⏰ ${escapeHtml(data.schedule?.cron_label || '每日 06:30')}</span>
          <span class="pipe-pill ${macro.stale > 0 ? 'warn' : 'ok'}">宏观源新鲜 ${escapeHtml(String(macro.fresh || 0))}/${escapeHtml(String(macro.total || 0))}</span>
          <span class="pipe-pill ${vcs.drifted_targets > 0 ? 'warn' : 'ok'}">漂移目标 ${escapeHtml(String(vcs.drifted_targets || 0))}</span>
          <span class="pipe-pill">${escapeHtml(extText)}</span>
        </div>
      </div>
      <div style="display:flex;gap:8px">
        <button class="btn" type="button" id="pipe-refresh-btn">刷新</button>
        <button class="btn primary" type="button" id="pipe-run-daily-btn">一键运行每日总巡检</button>
      </div>
    </div>
    <div class="pipe-grid">${cardsHtml}</div>
    <div class="pipe-section">
      <h3>最近运行报告</h3>
      <div class="pipe-table-wrap">
        <table class="pipe-table">
          <thead><tr><th>时间</th><th>管线</th><th>状态</th><th>摘要</th><th>应用态</th><th>操作</th></tr></thead>
          <tbody>${reportsHtml}</tbody>
        </table>
      </div>
    </div>
    </div>
  `;

  const switchSub = (tab) => {
    activeSubTab = tab;
    const ovEl = containerEl?.querySelector('#pipe-overview-slot');
    const scEl = containerEl?.querySelector('#pipe-schedule-slot');
    const bOv = containerEl?.querySelector('#pipe-tab-overview');
    const bSc = containerEl?.querySelector('#pipe-tab-schedule');
    if (ovEl) ovEl.style.display = tab === 'overview' ? '' : 'none';
    if (scEl) scEl.style.display = tab === 'schedule' ? '' : 'none';
    bOv?.classList.toggle('primary', tab === 'overview');
    bSc?.classList.toggle('primary', tab === 'schedule');
    if (tab === 'schedule' && scEl) {
      mountScheduleTab(scEl, {
        pipelinesList: data.pipelines || [],
        onCountChange: (cnt) => { if (bSc) bSc.textContent = cnt > 0 ? `任务时间表 (${cnt})` : '任务时间表'; },
        onTickSubmitted: (job) => { lastActiveJobId = job.job_id; renderActiveJobBanner(job); schedulePoll(); },
      }).catch(() => {});
    }
  };
  containerEl.querySelector('#pipe-tab-overview')?.addEventListener('click', () => switchSub('overview'));
  containerEl.querySelector('#pipe-tab-schedule')?.addEventListener('click', () => switchSub('schedule'));
  if (activeSubTab === 'schedule') switchSub('schedule');

  containerEl.querySelector('#pipe-refresh-btn')?.addEventListener('click', () => loadAndRender());
  containerEl.querySelector('#pipe-run-daily-btn')?.addEventListener('click', () => {
    triggerPipeline('daily_patrol', collectCardParams('daily_patrol'));
  });
  containerEl.querySelectorAll('[data-run-pipe]').forEach((btn) => {
    btn.addEventListener('click', () => {
      const pid = btn.dataset.runPipe;
      triggerPipeline(pid, collectCardParams(pid));
    });
  });
  containerEl.querySelectorAll('[data-open-report]').forEach((btn) => {
    btn.addEventListener('click', () => {
      openReportModal({ reportId: btn.dataset.openReport, onApplied: () => loadAndRender() });
    });
  });

  if (data.active_job) {
    lastActiveJobId = data.active_job.job_id;
    renderActiveJobBanner(data.active_job);
    schedulePoll();
  }
}

export const pipelinesView = {
  id: 'pipelines',
  label: '管线中心',
  mount(root) {
    containerEl = root;
    lastActiveJobId = null;
    loadAndRender();
  },
  unmount() {
    stopPolling();
    unmountScheduleTab();
    closeReportModal();
    containerEl = null;
  },
};
