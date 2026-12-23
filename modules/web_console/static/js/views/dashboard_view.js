// Migrated Dashboard view (policy table, batch ops, briefing archive, jobs & cost ledger).
import { apiFetch, escapeHtml, showToast } from '../api_client.js';

function fmtPctile(v) {
  if (v === null || v === undefined) return '—';
  return `${Math.round(Number(v) * 100)}%`;
}

function fmtCost(b) {
  if (!b || b.cost_usd === undefined || b.cost_usd === null) return '—';
  return `$${Number(b.cost_usd).toFixed(4)} (¥${Number(b.cost_cny || 0).toFixed(2)})`;
}

const TEMPLATE = `
  <div class="job-banner" id="job-banner">
    <div class="job-row">
      <div><strong id="job-title">后台巡检运行中</strong><span style="color:var(--muted); margin-left:8px" id="job-msg"></span></div>
      <div style="font-size:12px; color:var(--blue-text)" id="job-eta"></div>
    </div>
    <div class="prog-track"><div class="prog-fill" id="job-prog"></div></div>
  </div>
  <div class="tabs">
    <div class="tabs-left">
      <button class="tab active" data-tab="policy">标的分类与巡检开关</button>
      <button class="tab" data-tab="briefing">巡检简报</button>
      <button class="tab" data-tab="ops">任务队列 &amp; API 开销</button>
    </div>
    <div class="sub-actions" style="margin-bottom:0">
      <button class="btn" id="btn-sync">同步数据库标的</button>
      <button class="btn btn-primary" id="btn-run-all">手动触发全池巡检</button>
      <button class="btn" id="btn-refresh">刷新</button>
    </div>
  </div>
  <div id="tab-policy">
    <div class="kpis" id="kpi-grid"></div>
    <div class="toolbar">
      <div class="filter-row">
        <div class="pills" id="filter-pills">
          <button class="pill active" data-filter="all">全部</button>
          <button class="pill" data-filter="patrol_on">巡检开启</button>
          <button class="pill" data-filter="patrol_off">已暂停巡检</button>
          <button class="pill" data-filter="core">core</button>
          <button class="pill" data-filter="strike_zone">strike_zone</button>
          <button class="pill" data-filter="watchlist">watchlist</button>
          <button class="pill" data-filter="archived">archived</button>
          <button class="pill" data-filter="excluded">excluded</button>
          <button class="pill" data-filter="pending">有积压事件</button>
        </div>
        <div style="display:flex; gap:8px; align-items:center;">
          <input class="search-box" id="search-input" placeholder="搜索代码 / 公司名 / 备注..." />
          <button class="btn btn-sm" id="btn-sel-vis">全选当前筛选</button>
          <button class="btn btn-sm" id="btn-sel-clear">清空勾选</button>
        </div>
      </div>
      <div class="batch-bar" id="batch-bar">
        <span class="sel-badge" id="sel-count">已选 0 家</span>
        <select class="tier-sel" id="batch-tier">
          <option value="">-- 批量切换分类 --</option>
          <option value="core">core（核心持仓）</option>
          <option value="strike_zone">strike_zone（击球区）</option>
          <option value="watchlist">watchlist（观察池）</option>
          <option value="archived">archived（冷处理归档）</option>
          <option value="excluded">excluded（已排除淘汰）</option>
        </select>
        <button class="btn btn-sm btn-primary" id="btn-batch-tier">应用分类</button>
        <button class="btn btn-sm btn-emerald" id="btn-batch-patrol-on">批量开启巡检</button>
        <button class="btn btn-sm btn-amber" id="btn-batch-patrol-off">批量暂停巡检</button>
        <button class="btn btn-sm" id="btn-batch-rss-on">批量开 RSS</button>
        <button class="btn btn-sm" id="btn-batch-rss-off">批量关 RSS</button>
        <button class="btn btn-sm" id="btn-batch-no-esc">批量禁用高阶升级</button>
        <button class="btn btn-sm btn-primary" id="btn-run-sel">巡检选中标的</button>
      </div>
    </div>
    <div class="table-wrap">
      <table>
        <thead><tr>
          <th style="width:36px;"><input type="checkbox" id="chk-all" /></th>
          <th>标的 / 原型</th><th>分类（Tier）</th>
          <th title="独立总开关：关闭后每日定时巡检直接跳过该标的，但保留原有分类">每日巡检</th>
          <th title="是否抓取 Yahoo 个股 RSS 新闻并做 AI 初筛">Yahoo RSS</th>
          <th title="是否允许在发现 CHALLENGES 时升级调用高阶模型，或设置估值分位阈值">高阶升级 / 击球阈值</th>
          <th>估值分位 &amp; 事件积压</th><th>策略备注</th>
        </tr></thead>
        <tbody id="ticker-tbody"></tbody>
      </table>
    </div>
  </div>
  <div id="tab-briefing" class="hidden">
    <div class="panel-box">
      <div style="display:flex; justify-content:space-between; align-items:center; flex-wrap:wrap; gap:8px; margin-bottom:10px;">
        <div><strong style="font-size:15px;">巡检简报归档浏览</strong><div style="font-size:12px; color:var(--muted)" id="briefing-meta"></div></div>
        <div style="display:flex; align-items:center; gap:8px; flex-wrap:wrap;">
          <select class="tier-sel" id="briefing-select"></select>
          <button class="btn btn-sm" id="btn-brief-refresh">刷新简报</button>
        </div>
      </div>
      <pre class="md-pre" id="briefing-md">暂无简报记录</pre>
    </div>
  </div>
  <div id="tab-ops" class="hidden">
    <div class="kpis" id="cost-kpis"></div>
    <div class="panel-box" style="margin-bottom:14px;">
      <strong style="font-size:14px;">本月分模型调用明细</strong>
      <div class="table-wrap" style="margin-top:10px;">
        <table><thead><tr><th>模型</th><th>调用次数</th><th>输入 Token（命中缓存）</th><th>输出 Token</th><th>估算开销</th></tr></thead>
        <tbody id="model-cost-tbody"></tbody></table>
      </div>
    </div>
    <div class="panel-box">
      <strong style="font-size:14px;">最近后台任务队列</strong>
      <div class="table-wrap" style="margin-top:10px;">
        <table><thead><tr><th>Job ID</th><th>类型</th><th>标的</th><th>状态</th><th>进度 / 耗时</th><th>模型开销</th></tr></thead>
        <tbody id="jobs-tbody"></tbody></table>
      </div>
    </div>
  </div>
  <div class="modal-backdrop" id="notes-modal">
    <div class="modal">
      <h3 id="notes-modal-title">编辑策略备注</h3>
      <textarea id="notes-textarea" placeholder="填写该标的的跟踪关注重点..."></textarea>
      <div class="modal-foot">
        <button class="btn" data-close="notes-modal">取消</button>
        <button class="btn btn-primary" id="btn-save-notes">保存备注</button>
      </div>
    </div>
  </div>
  <div class="modal-backdrop" id="run-modal">
    <div class="modal">
      <h3 id="run-modal-title">手动触发动态巡检</h3>
      <p style="font-size:12px; color:var(--muted); margin:0 0 12px;" id="run-modal-desc"></p>
      <label class="chk-row"><input type="checkbox" id="opt-sec" /> 同时增量抓取 SEC 披露与重算（较慢，约每家多耗时 10–15 秒）</label>
      <label class="chk-row"><input type="checkbox" id="opt-market" checked /> 刷新 Yahoo 行情与估值分位</label>
      <label class="chk-row"><input type="checkbox" id="opt-rss" checked /> 抓取 Yahoo 个股 RSS 新闻</label>
      <label class="chk-row"><input type="checkbox" id="opt-ai" checked /> 启用 AI 初筛与门控复核（不勾选则仅 0 Token 采集与 Diff）</label>
      <label class="chk-row"><input type="checkbox" id="opt-no-esc" /> 强制仅跑轻量 Triage（禁止触发高阶模型）</label>
      <div class="modal-foot">
        <button class="btn" data-close="run-modal">取消</button>
        <button class="btn btn-primary" id="btn-submit-run">加入后台单并发队列</button>
      </div>
    </div>
  </div>
`;

let state = { dashboard: null, filter: 'all', selected: new Set(), notesTicker: null, runSubsetMode: false, pollTimer: null, mounted: false, mountEpoch: 0 };

function stopPoll() {
  if (state.pollTimer) { clearInterval(state.pollTimer); state.pollTimer = null; }
}

function qs(id) { return document.getElementById(id); }

function filteredTickers() {
  if (!state.dashboard) return [];
  const q = (qs('search-input')?.value || '').trim().toLowerCase();
  return state.dashboard.tickers.filter((r) => {
    if (state.filter === 'patrol_on' && !r.patrol_enabled) return false;
    if (state.filter === 'patrol_off' && r.patrol_enabled) return false;
    if (['core', 'strike_zone', 'watchlist', 'archived', 'excluded'].includes(state.filter) && r.tier !== state.filter) return false;
    if (state.filter === 'pending' && !(r.pending_events_count > 0)) return false;
    if (q) {
      const hay = `${r.ticker} ${r.company_name} ${r.notes} ${r.archetype || ''}`.toLowerCase();
      if (!hay.includes(q)) return false;
    }
    return true;
  });
}

function updateBatchBar() {
  const bar = qs('batch-bar');
  if (!bar) return;
  const n = state.selected.size;
  bar.classList.toggle('show', n > 0);
  qs('sel-count').textContent = `已选 ${n} 家`;
  const vis = filteredTickers();
  qs('chk-all').checked = vis.length > 0 && vis.every((r) => state.selected.has(r.ticker));
}

function renderKpis() {
  const d = state.dashboard;
  const s = d.summary;
  const cs = d.cost_summary || {};
  const m = cs.this_month || {};
  const today = cs.today || {};
  qs('kpi-grid').innerHTML = `
    <div class="kpi"><div class="label">每日巡检已开启</div><div class="val">${s.patrol_enabled_count} / ${s.total_tickers}</div><div class="hint">已暂停 ${s.patrol_paused_count} 家</div></div>
    <div class="kpi"><div class="label">分类分布</div><div class="val" style="font-size:15px;">C:${s.tier_counts.core} · SZ:${s.tier_counts.strike_zone} · W:${s.tier_counts.watchlist}</div><div class="hint">归档 ${s.tier_counts.archived} · 排除 ${s.tier_counts.excluded}</div></div>
    <div class="kpi"><div class="label">会触发高阶复核</div><div class="val" style="color:${s.would_escalate_count > 0 ? 'var(--amber-kpi)' : 'var(--text-strong)'}">${s.would_escalate_count} 家</div><div class="hint">含估值已落入阈值区的标的</div></div>
    <div class="kpi"><div class="label">待初筛事件积压</div><div class="val">${s.total_pending_events} 条</div><div class="hint">RSS 已开启 ${s.rss_enabled_count} 家</div></div>
    <div class="kpi"><div class="label">本月 API 开销</div><div class="val" style="font-size:16px;">${fmtCost(m)}</div><div class="hint">今日 ${fmtCost(today)} · 本月 ${m.calls || 0} 次调用</div></div>
  `;
  const subMeta = qs('sub-meta');
  if (subMeta) subMeta.textContent = `策略更新：${d.policy_updated_at || '—'} · 总计 ${s.total_tickers} 家标的 · 单并发队列保护已启用`;
}

function renderTable() {
  const tbody = qs('ticker-tbody');
  if (!tbody) return;
  const rows = filteredTickers();
  if (!rows.length) {
    tbody.innerHTML = '<tr><td colspan="8" style="text-align:center;color:var(--muted);padding:28px;">没有匹配的标的</td></tr>';
    updateBatchBar();
    return;
  }
  const tierOpts = (cur) => [
    ['core', 'core（核心）'], ['strike_zone', 'strike_zone（击球区）'],
    ['watchlist', 'watchlist（观察池）'], ['archived', 'archived（归档）'], ['excluded', 'excluded（排除）'],
  ].map(([v, lbl]) => `<option value="${v}" ${cur === v ? 'selected' : ''}>${lbl}</option>`).join('');

  tbody.innerHTML = rows.map((r) => {
    const inactive = r.tier === 'archived' || r.tier === 'excluded';
    const tEsc = escapeHtml(r.ticker);
    const pctVal = r.strike_zone_val_pctile ?? '';
    const escBadge = (r.patrol_enabled && r.would_escalate)
      ? `<div class="esc-hit" title="${escapeHtml(r.escalation_reason)}">⚡ 命中门控：会调高阶模型</div>` : '';
    const pendingCls = r.pending_events_count > 0 ? 'pending-badge' : 'pending-badge zero';
    return `<tr class="${r.patrol_enabled ? '' : 'row-paused'}" data-ticker="${tEsc}">
      <td><input type="checkbox" class="row-chk" ${state.selected.has(r.ticker) ? 'checked' : ''} /></td>
      <td>
        <div class="ticker-sym"><a class="ent-ticker-link" href="#entity/ticker/${encodeURIComponent(r.ticker)}" title="打开 ${tEsc} 实体工作台">${tEsc}</a></div>
        <div class="company-sub" title="${escapeHtml(r.company_name)}">${escapeHtml(r.company_name || '未入库名称')}</div>
        ${r.archetype ? `<span class="arch-tag">${escapeHtml(r.archetype)}</span>` : ''}
      </td>
      <td><select class="tier-sel tier-${escapeHtml(r.tier)}" data-action="tier">${tierOpts(r.tier)}</select></td>
      <td><label class="switch"><input type="checkbox" data-action="patrol" ${r.patrol_enabled ? 'checked' : ''} ${inactive ? 'disabled' : ''} /><span class="slider"></span></label></td>
      <td><label class="switch sw-blue"><input type="checkbox" data-action="rss" ${r.rss_enabled ? 'checked' : ''} ${inactive ? 'disabled' : ''} /><span class="slider"></span></label></td>
      <td>
        <div style="display:flex; align-items:center; gap:8px; flex-wrap:wrap;">
          <label class="switch sw-amber"><input type="checkbox" data-action="auto_esc" ${r.auto_escalate ? 'checked' : ''} ${inactive ? 'disabled' : ''} /><span class="slider"></span></label>
          <div class="pct-box">
            <input class="pct-input" data-action="pctile" type="number" step="0.05" min="0.01" max="1" placeholder="分位阈值" value="${escapeHtml(pctVal)}" ${inactive ? 'disabled' : ''} />
            ${pctVal !== '' && !inactive ? '<button class="btn btn-sm" data-action="clear_pct" title="清除阈值">×</button>' : ''}
          </div>
        </div>
        ${escBadge}
      </td>
      <td>
        <div class="val-txt">P/B <strong>${fmtPctile(r.pb_hist_percentile)}</strong> · EV/EBITDA <strong>${fmtPctile(r.ev_ebitda_hist_percentile)}</strong></div>
        <div style="margin-top:4px;"><span class="${pendingCls}">待筛 ${r.pending_events_count} 条</span></div>
      </td>
      <td class="notes-cell">
        <div class="notes-preview" title="${escapeHtml(r.notes)}">${escapeHtml(r.notes || '—')}</div>
        <button class="btn btn-sm" data-action="edit_notes" style="margin-top:4px;">编辑</button>
      </td>
    </tr>`;
  }).join('');
  updateBatchBar();
}

function renderBriefingAndOps() {
  const d = state.dashboard;
  const lt = d.latest_tracker || {};
  const meta = lt.meta || {};
  const avail = lt.available_briefings || [];
  const selEl = qs('briefing-select');
  if (avail.length) {
    const currSel = selEl.value && avail.some((x) => x.name === selEl.value) ? selEl.value : lt.selected_name;
    selEl.innerHTML = avail.map((b) =>
      `<option value="${escapeHtml(b.name)}" ${b.name === currSel ? 'selected' : ''}>${escapeHtml(b.name)} (${(b.size_bytes / 1024).toFixed(1)} KB)</option>`
    ).join('');
  } else {
    selEl.innerHTML = '<option value="">暂无简报文件</option>';
  }
  qs('briefing-meta').textContent = lt.exists
    ? `当前显示：${lt.selected_name || '—'} · 最近巡检：${meta.generated_at || '—'} · 标的：${meta.tickers_count ?? '—'} 家 · 挑战：${(meta.challenged_tickers || []).join(', ') || '无'} · 升级：${(meta.escalated_tickers || []).join(', ') || '无'}`
    : '尚未生成简报';
  qs('briefing-md').textContent = lt.markdown || '暂无最新简报内容。';

  const cs = d.cost_summary || {};
  const bucket = (lbl, b) => `<div class="kpi"><div class="label">${lbl}</div><div class="val" style="font-size:16px;">${fmtCost(b)}</div><div class="hint">${b?.runs || 0} 次任务 · ${b?.calls || 0} 次调用</div></div>`;
  qs('cost-kpis').innerHTML = bucket('今日开销', cs.today) + bucket('近 7 日开销', cs.last_7_days) + bucket('本月开销', cs.this_month) + bucket('历史累计', cs.all_time);

  const modRows = Object.entries(cs.by_model_this_month || {});
  qs('model-cost-tbody').innerHTML = modRows.length ? modRows.map(([m, s]) => `
    <tr><td><code>${escapeHtml(m)}</code></td><td>${s.calls}</td>
    <td>${Number(s.prompt_tokens || 0).toLocaleString()} (${Number(s.cached_tokens || 0).toLocaleString()})</td>
    <td>${Number(s.completion_tokens || 0).toLocaleString()}</td><td>${fmtCost(s)}</td></tr>`).join('')
    : '<tr><td colspan="5" style="color:var(--muted);text-align:center;">本月暂无 API 调用记录</td></tr>';

  const jobs = d.jobs || [];
  qs('jobs-tbody').innerHTML = jobs.length ? jobs.map((j) => {
    const tickers = Array.isArray(j.params?.tickers) ? j.params.tickers.join(', ') : (j.params?.tickers || 'ALL');
    return `<tr><td><code>${escapeHtml(j.job_id)}</code></td><td>${escapeHtml(j.job_type)}</td>
      <td style="max-width:220px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;" title="${escapeHtml(tickers)}">${escapeHtml(tickers)}</td>
      <td>${escapeHtml(j.status)}</td><td>${escapeHtml(j.progress_summary || '')}</td><td>${fmtCost(j.cost_summary)}</td></tr>`;
  }).join('') : '<tr><td colspan="6" style="color:var(--muted);text-align:center;">暂无任务记录</td></tr>';
}

function updateJobBanner(activeJob) {
  const banner = qs('job-banner');
  if (!banner) return;
  if (!activeJob) { banner.classList.remove('show'); stopPoll(); return; }
  banner.classList.add('show');
  qs('job-title').textContent = `后台任务 ${activeJob.job_id} (${activeJob.status})`;
  qs('job-msg').textContent = activeJob.progress_message || '';
  qs('job-eta').textContent = activeJob.progress_summary || '';
  qs('job-prog').style.width = `${Math.min(100, Math.max(3, activeJob.progress_pct || 0))}%`;
  if (!state.pollTimer && state.mounted) {
    state.pollTimer = setInterval(pollActiveJob, 2500);
  }
}

async function pollActiveJob() {
  if (!state.mounted) { stopPoll(); return; }
  const epoch = state.mountEpoch;
  try {
    const data = await apiFetch('/api/ui/jobs');
    if (!state.mounted || epoch !== state.mountEpoch) { stopPoll(); return; }
    if (data.active_job) updateJobBanner(data.active_job);
    else { updateJobBanner(null); showToast('后台巡检任务已完成，已刷新最新数据'); await loadDashboard(); }
  } catch { /* transient poll jitter */ }
}

async function loadDashboard() {
  if (!state.mounted) return;
  const epoch = state.mountEpoch;
  try {
    const dash = await apiFetch('/api/ui/dashboard');
    if (!state.mounted || epoch !== state.mountEpoch) return;
    state.dashboard = dash;
    renderKpis(); renderTable(); renderBriefingAndOps();
    updateJobBanner(state.dashboard.active_job);
  } catch (e) { if (state.mounted && epoch === state.mountEpoch) showToast(`加载失败: ${e.message}`, 'err'); }
}

async function updateSingle(ticker, patch) {
  try {
    await apiFetch('/api/ui/policy/update', { method: 'POST', body: JSON.stringify(Object.assign({ ticker }, patch)) });
    showToast(`已更新 ${ticker}`);
  } catch (e) { showToast(e.message, 'err'); }
  await loadDashboard();
}

async function applyBatch(patch) {
  const tickers = Array.from(state.selected);
  if (!tickers.length) return;
  try {
    const res = await apiFetch('/api/ui/policy/batch', { method: 'POST', body: JSON.stringify(Object.assign({ tickers }, patch)) });
    showToast(`已批量更新 ${res.updated_count} 家标的`);
    await loadDashboard();
  } catch (e) { showToast(e.message, 'err'); }
}

function openRunModal(subsetOnly) {
  state.runSubsetMode = subsetOnly;
  const sel = Array.from(state.selected);
  if (subsetOnly && !sel.length) { showToast('请先勾选需要巡检的标的', 'err'); return; }
  qs('run-modal-title').textContent = subsetOnly ? `手动巡检选中标的 (${sel.length} 家)` : '手动触发全池活跃巡检';
  qs('run-modal-desc').textContent = subsetOnly
    ? `将仅对已勾选标的 [${sel.join(', ')}] 执行串行增量巡检。`
    : '将对全部「每日巡检已开启」的活跃标的串行执行增量巡检（自动跳过已暂停、archived 与 excluded）。';
  qs('run-modal').classList.add('show');
}

function bindEvents(root) {
  root.querySelectorAll('.tab').forEach((btn) => btn.addEventListener('click', () => {
    const name = btn.dataset.tab;
    root.querySelectorAll('.tab').forEach((b) => b.classList.toggle('active', b.dataset.tab === name));
    ['policy', 'briefing', 'ops'].forEach((t) => qs(`tab-${t}`).classList.toggle('hidden', t !== name));
  }));
  root.querySelectorAll('#filter-pills .pill').forEach((p) => p.addEventListener('click', () => {
    state.filter = p.dataset.filter;
    root.querySelectorAll('#filter-pills .pill').forEach((x) => x.classList.toggle('active', x.dataset.filter === state.filter));
    renderTable();
  }));
  qs('search-input').addEventListener('input', renderTable);
  qs('btn-refresh').addEventListener('click', loadDashboard);
  qs('btn-brief-refresh').addEventListener('click', loadDashboard);
  qs('btn-sync').addEventListener('click', async () => {
    try {
      const res = await apiFetch('/api/ui/policy/sync', { method: 'POST', body: '{}' });
      const added = (res.added_tickers || []).length;
      showToast(added ? `已同步新增 ${added} 家标的` : '策略表已与数据库一致，无新增标的');
      await loadDashboard();
    } catch (e) { showToast(e.message, 'err'); }
  });
  qs('btn-run-all').addEventListener('click', () => openRunModal(false));
  qs('btn-run-sel').addEventListener('click', () => openRunModal(true));
  qs('chk-all').addEventListener('change', (e) => {
    filteredTickers().forEach((r) => e.target.checked ? state.selected.add(r.ticker) : state.selected.delete(r.ticker));
    renderTable();
  });
  qs('btn-sel-vis').addEventListener('click', () => { filteredTickers().forEach((r) => state.selected.add(r.ticker)); renderTable(); });
  qs('btn-sel-clear').addEventListener('click', () => { state.selected.clear(); renderTable(); });
  qs('btn-batch-tier').addEventListener('click', () => {
    const tier = qs('batch-tier').value;
    if (!tier) { showToast('请先选择目标分类', 'err'); return; }
    applyBatch({ tier });
  });
  qs('btn-batch-patrol-on').addEventListener('click', () => applyBatch({ patrol_enabled: true }));
  qs('btn-batch-patrol-off').addEventListener('click', () => applyBatch({ patrol_enabled: false }));
  qs('btn-batch-rss-on').addEventListener('click', () => applyBatch({ rss_enabled: true }));
  qs('btn-batch-rss-off').addEventListener('click', () => applyBatch({ rss_enabled: false }));
  qs('btn-batch-no-esc').addEventListener('click', () => applyBatch({ auto_escalate: false, clear_strike_zone_pctile: true }));
  qs('briefing-select').addEventListener('change', async (e) => {
    const name = e.target.value;
    if (!name) return;
    try {
      const res = await apiFetch(`/api/ui/briefing?name=${encodeURIComponent(name)}`);
      qs('briefing-md').textContent = res.markdown || '';
      if (state.dashboard?.latest_tracker) {
        state.dashboard.latest_tracker.selected_name = res.name;
        state.dashboard.latest_tracker.markdown = res.markdown;
      }
    } catch (err) { showToast(`读取简报失败: ${err.message}`, 'err'); }
  });
  qs('ticker-tbody').addEventListener('change', (e) => {
    const tr = e.target.closest('tr[data-ticker]');
    if (!tr) return;
    const ticker = tr.dataset.ticker;
    if (e.target.classList.contains('row-chk')) {
      if (e.target.checked) state.selected.add(ticker); else state.selected.delete(ticker);
      updateBatchBar();
      return;
    }
    const act = e.target.dataset.action;
    if (act === 'tier') updateSingle(ticker, { tier: e.target.value });
    else if (act === 'patrol') updateSingle(ticker, { patrol_enabled: e.target.checked });
    else if (act === 'rss') updateSingle(ticker, { rss_enabled: e.target.checked });
    else if (act === 'auto_esc') updateSingle(ticker, { auto_escalate: e.target.checked });
    else if (act === 'pctile') {
      const s = String(e.target.value || '').trim();
      if (!s) { updateSingle(ticker, { clear_strike_zone_pctile: true }); return; }
      const n = Number(s);
      if (!Number.isFinite(n) || n <= 0 || n > 1) { showToast('分位阈值必须为 (0, 1] 之间的数字', 'err'); return; }
      updateSingle(ticker, { strike_zone_val_pctile: n });
    }
  });
  qs('ticker-tbody').addEventListener('click', (e) => {
    const tr = e.target.closest('tr[data-ticker]');
    if (!tr) return;
    const ticker = tr.dataset.ticker;
    const act = e.target.dataset.action;
    if (act === 'clear_pct') updateSingle(ticker, { clear_strike_zone_pctile: true });
    else if (act === 'edit_notes') {
      const row = state.dashboard?.tickers.find((x) => x.ticker === ticker);
      state.notesTicker = ticker;
      qs('notes-modal-title').textContent = `编辑 ${ticker} 策略备注`;
      qs('notes-textarea').value = row?.notes || '';
      qs('notes-modal').classList.add('show');
    }
  });
  root.querySelectorAll('[data-close]').forEach((b) => b.addEventListener('click', () => qs(b.dataset.close).classList.remove('show')));
  qs('btn-save-notes').addEventListener('click', async () => {
    if (!state.notesTicker) return;
    const notes = qs('notes-textarea').value;
    qs('notes-modal').classList.remove('show');
    await updateSingle(state.notesTicker, { notes });
  });
  qs('btn-submit-run').addEventListener('click', async () => {
    const payload = {
      tickers: state.runSubsetMode ? Array.from(state.selected) : null,
      refresh_sec: qs('opt-sec').checked, refresh_market: qs('opt-market').checked,
      refresh_rss: qs('opt-rss').checked, with_ai: qs('opt-ai').checked,
      force_no_escalate: qs('opt-no-esc').checked,
    };
    qs('run-modal').classList.remove('show');
    try {
      const snap = await apiFetch('/api/ui/tracking/run', { method: 'POST', body: JSON.stringify(payload) });
      showToast(snap.deduplicated ? `复用了进行中的任务 ${snap.job_id}` : `已加入后台队列 (${snap.job_id})`);
      updateJobBanner(snap);
    } catch (e) { showToast(e.message, 'err'); }
  });
}

export const dashboardView = {
  id: 'dashboard',
  label: '控制台 (Dashboard)',
  mount(root) {
    state.mounted = true;
    state.mountEpoch += 1;
    state.filter = 'all';
    state.selected = new Set();
    root.innerHTML = TEMPLATE;
    bindEvents(root);
    loadDashboard();
  },
  unmount() {
    state.mounted = false;
    stopPoll();
  },
};
