// Pipelines Center -> Task Timetable & Backlog Queue sub-view (RFC-011).
import { apiFetch, escapeHtml, showToast } from '../api_client.js';

let loadSeq = 0;

export function unmountScheduleTab() {
  loadSeq += 1;
}

function fmtUtc(iso) {
  if (!iso) return '—';
  return String(iso).slice(0, 19).replace('T', ' ') + 'Z';
}

function statusPill(status) {
  const tone = {
    pending: 'blue',
    waiting_retry: 'warn',
    running: 'purple',
    done: 'ok',
    failed: 'err',
    paused: '',
    canceled: '',
  }[status] || '';
  return `<span class="pipe-pill ${tone}">${escapeHtml(status)}</span>`;
}

function recurrenceLabel(tpl) {
  const s = tpl.schedule_spec || {};
  const hh = String(s.hour ?? 0).padStart(2, '0');
  const mm = String(s.minute ?? 0).padStart(2, '0');
  if (tpl.recurrence === 'daily_at') return `每日 ${hh}:${mm}`;
  if (tpl.recurrence === 'weekly_on') {
    const names = ['周一', '周二', '周三', '周四', '周五', '周六', '周日'];
    return `每${names[s.weekday ?? 0] || '周一'} ${hh}:${mm}`;
  }
  if (tpl.recurrence === 'monthly_on') return `每月 ${s.day ?? 1} 日 ${hh}:${mm}`;
  return tpl.recurrence;
}

function taskActionsHtml(t) {
  if (t.status === 'running') return '<span class="pipe-muted">执行中</span>';
  const btns = [];
  if (['pending', 'waiting_retry', 'paused'].includes(t.status)) {
    btns.push(`<button class="btn" type="button" data-sched-act="prioritize" data-tid="${escapeHtml(t.task_id)}">插队</button>`);
    btns.push(`<button class="btn" type="button" data-sched-act="reschedule" data-tid="${escapeHtml(t.task_id)}" data-cur="${escapeHtml(t.run_after)}">改期</button>`);
  }
  if (['pending', 'waiting_retry'].includes(t.status)) {
    btns.push(`<button class="btn" type="button" data-sched-act="pause" data-tid="${escapeHtml(t.task_id)}">暂停</button>`);
  } else if (t.status === 'paused') {
    btns.push(`<button class="btn" type="button" data-sched-act="resume" data-tid="${escapeHtml(t.task_id)}">恢复</button>`);
  }
  if (['pending', 'waiting_retry', 'paused'].includes(t.status)) {
    btns.push(`<button class="btn" type="button" data-sched-act="cancel" data-tid="${escapeHtml(t.task_id)}">取消</button>`);
  }
  return btns.join(' ');
}

export async function mountScheduleTab(hostEl, { pipelinesList = [], onCountChange = null, onTickSubmitted = null } = {}) {
  if (!hostEl) return;
  const seq = ++loadSeq;
  hostEl.innerHTML = '<div class="pipe-muted" style="padding:16px">正在加载任务时间表...</div>';
  let data;
  try {
    data = await apiFetch('/api/ui/pipelines/schedule');
  } catch (err) {
    if (seq !== loadSeq || !hostEl.isConnected) return;
    hostEl.innerHTML = `<div class="pipe-pill err">加载失败：${escapeHtml(err.message)}</div>`;
    return;
  }
  if (seq !== loadSeq || !hostEl.isConnected) return;

  const sum = data.summary || {};
  if (typeof onCountChange === 'function') onCountChange(sum.active || 0);

  const pipeOptions = pipelinesList
    .map((p) => `<option value="${escapeHtml(p.id)}">${escapeHtml(p.name)} (${escapeHtml(p.id)})</option>`)
    .join('') || '<option value="cycle_eval_8cp">V3.3 8 检查点双轨盲测 (cycle_eval_8cp)</option>';

  const tplHtml = (data.templates || []).map((tpl) => `
    <div class="pipe-card" style="padding:12px 14px">
      <div class="pipe-card-head">
        <div>
          <h4 class="pipe-card-name" style="margin:0 0 4px">${escapeHtml(tpl.title)}</h4>
          <p class="pipe-card-sub" style="margin:0">${escapeHtml(recurrenceLabel(tpl))} (${escapeHtml(tpl.timezone)}) · 管线 <code>${escapeHtml(tpl.pipeline_id)}</code></p>
        </div>
        <button class="btn ${tpl.enabled ? 'primary' : ''}" type="button" data-tpl-toggle="${escapeHtml(tpl.template_id)}" data-tpl-next="${tpl.enabled ? '0' : '1'}">
          ${tpl.enabled ? '运行中(点击暂停)' : '已暂停(点击启用)'}
        </button>
      </div>
      <div class="pipe-status-row" style="margin-top:8px">
        <span>下次触发：${escapeHtml(fmtUtc(tpl.next_run_at))}</span>
        <span>上次物化槽位：${escapeHtml(tpl.last_materialized_slot || '—')}</span>
      </div>
    </div>
  `).join('') || '<div class="pipe-muted">尚无周期模板（首次心跳 tick 将自动种入默认模板）</div>';

  const activeRows = (data.active_tasks || []).map((t) => `
    <tr>
      <td>${statusPill(t.status)}</td>
      <td>${escapeHtml(t.title)}<div class="pipe-muted" style="font-size:11px">${escapeHtml(t.pipeline_id)} · ${escapeHtml(t.task_id)}</div></td>
      <td>${escapeHtml(String(t.priority))}</td>
      <td>${escapeHtml(fmtUtc(t.run_after))}</td>
      <td>${escapeHtml(String(t.retry_count))}/${escapeHtml(String(t.max_retries))}${t.last_error_kind ? `<div class="pipe-muted" style="font-size:11px">${escapeHtml(t.last_error_kind)}</div>` : ''}</td>
      <td style="max-width:240px;font-size:12px">${escapeHtml(t.last_error || '—')}</td>
      <td style="white-space:nowrap">${taskActionsHtml(t)}</td>
    </tr>
  `).join('') || '<tr><td colspan="7" class="pipe-muted">当前无待执行、积压或重试等待任务</td></tr>';

  const runRows = (data.recent_runs || []).slice(0, 15).map((r) => `
    <tr>
      <td>${escapeHtml(fmtUtc(r.started_at))}</td>
      <td>${escapeHtml(r.pipeline_id)}<div class="pipe-muted" style="font-size:11px">${escapeHtml(r.task_id)}</div></td>
      <td>#${escapeHtml(String(r.attempt))}</td>
      <td>${statusPill(r.outcome)}</td>
      <td>${r.duration_sec != null ? escapeHtml(`${r.duration_sec}s`) : '—'}</td>
      <td style="max-width:260px;font-size:12px">${escapeHtml(r.error_summary || r.report_id || '—')}</td>
    </tr>
  `).join('') || '<tr><td colspan="6" class="pipe-muted">暂无调度执行记录</td></tr>';

  hostEl.innerHTML = `
    <div class="pipe-hero" style="margin-bottom:14px">
      <div>
        <div class="pipe-hero-title">统一任务时间表与积压队列（15 分钟轻心跳 · 单并发串行）</div>
        <div class="pipe-hero-meta">
          <span class="pipe-pill blue">待执行 ${escapeHtml(String(sum.pending || 0))}</span>
          <span class="pipe-pill warn">重试等待 ${escapeHtml(String(sum.waiting_retry || 0))}</span>
          <span class="pipe-pill purple">运行中 ${escapeHtml(String(sum.running || 0))}</span>
          <span class="pipe-pill">已暂停 ${escapeHtml(String(sum.paused || 0))}</span>
          <span class="pipe-pill ${sum.failed > 0 ? 'err' : 'ok'}">失败 ${escapeHtml(String(sum.failed || 0))}</span>
        </div>
      </div>
      <div style="display:flex;gap:8px">
        <button class="btn" type="button" id="sched-refresh-btn">刷新</button>
        <button class="btn primary" type="button" id="sched-tick-btn">立即触发一次 Tick</button>
      </div>
    </div>

    <div class="pipe-card" style="margin-bottom:14px;padding:12px 14px">
      <div style="display:flex;flex-wrap:wrap;gap:8px;align-items:flex-end">
        <label style="display:flex;flex-direction:column;gap:4px;font-size:12px">
          <span>管线</span>
          <select id="sched-new-pipe">${pipeOptions}</select>
        </label>
        <label style="display:flex;flex-direction:column;gap:4px;font-size:12px;min-width:170px">
          <span>任务标题（可选）</span>
          <input id="sched-new-title" type="text" placeholder="如：V3.3 AI 双轨补跑" />
        </label>
        <label style="display:flex;flex-direction:column;gap:4px;font-size:12px">
          <span>最早执行时间 (UTC ISO，留空立即)</span>
          <input id="sched-new-after" type="text" placeholder="2026-12-26T02:00:00Z" />
        </label>
        <label style="display:flex;flex-direction:column;gap:4px;font-size:12px;width:80px">
          <span>优先级</span>
          <input id="sched-new-prio" type="number" min="1" max="100" value="50" />
        </label>
        <button class="btn primary" type="button" id="sched-add-btn">加入时间表</button>
      </div>
    </div>

    <div class="pipe-section" style="margin-bottom:14px">
      <h3>周期规则模板</h3>
      <div class="pipe-grid">${tplHtml}</div>
    </div>

    <div class="pipe-section" style="margin-bottom:14px">
      <h3>待执行 / 积压 / 重试等待队列</h3>
      <div class="pipe-table-wrap">
        <table class="pipe-table">
          <thead><tr><th>状态</th><th>任务</th><th>优先级</th><th>计划 / 重试 (UTC)</th><th>重试</th><th>最后原因</th><th>操作</th></tr></thead>
          <tbody>${activeRows}</tbody>
        </table>
      </div>
    </div>

    <div class="pipe-section">
      <h3>最近调度执行账本</h3>
      <div class="pipe-table-wrap">
        <table class="pipe-table">
          <thead><tr><th>开始时间 (UTC)</th><th>管线 / 任务</th><th>次数</th><th>结果</th><th>耗时</th><th>摘要 / 报告</th></tr></thead>
          <tbody>${runRows}</tbody>
        </table>
      </div>
    </div>
  `;

  const reload = () => mountScheduleTab(hostEl, { pipelinesList, onCountChange, onTickSubmitted }).catch(() => {});

  hostEl.querySelector('#sched-refresh-btn')?.addEventListener('click', reload);
  hostEl.querySelector('#sched-tick-btn')?.addEventListener('click', async () => {
    try {
      const res = await apiFetch('/api/ui/pipelines/schedule/tick', { method: 'POST', body: {} });
      showToast(res.job?.deduplicated ? '已有 Tick 正在运行' : '已提交一次单并发 Tick', 'ok');
      if (typeof onTickSubmitted === 'function' && res.job) onTickSubmitted(res.job);
    } catch (err) {
      showToast(`触发失败：${err.message}`, 'err');
    }
  });
  hostEl.querySelector('#sched-add-btn')?.addEventListener('click', async () => {
    const pid = hostEl.querySelector('#sched-new-pipe')?.value || '';
    const title = hostEl.querySelector('#sched-new-title')?.value?.trim() || '';
    const runAfter = hostEl.querySelector('#sched-new-after')?.value?.trim() || '';
    const prio = Number(hostEl.querySelector('#sched-new-prio')?.value || 50);
    try {
      await apiFetch('/api/ui/pipelines/schedule/enqueue', {
        method: 'POST',
        body: { pipeline_id: pid, title, run_after: runAfter || null, priority: prio, params: {} },
      });
      showToast('已加入任务时间表', 'ok');
      reload();
    } catch (err) {
      showToast(`入队失败：${err.message}`, 'err');
    }
  });
  hostEl.querySelectorAll('[data-tpl-toggle]').forEach((btn) => {
    btn.addEventListener('click', async () => {
      try {
        await apiFetch('/api/ui/pipelines/schedule/template', {
          method: 'POST',
          body: { template_id: btn.dataset.tplToggle, enabled: btn.dataset.tplNext === '1' },
        });
        showToast('模板状态已更新', 'ok');
        reload();
      } catch (err) {
        showToast(`更新失败：${err.message}`, 'err');
      }
    });
  });
  hostEl.querySelectorAll('[data-sched-act]').forEach((btn) => {
    btn.addEventListener('click', async () => {
      const act = btn.dataset.schedAct;
      const tid = btn.dataset.tid;
      const payload = { action: act, task_id: tid };
      if (act === 'reschedule') {
        const nextVal = window.prompt('请输入新的 UTC ISO-8601 执行时间：', btn.dataset.cur || '');
        if (!nextVal) return;
        payload.run_after = nextVal.trim();
      }
      try {
        await apiFetch('/api/ui/pipelines/schedule/action', { method: 'POST', body: payload });
        showToast(`已执行：${act}`, 'ok');
        reload();
      } catch (err) {
        showToast(`操作失败：${err.message}`, 'err');
      }
    });
  });
}
