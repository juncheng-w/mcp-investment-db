// Bitemporal Logic Horizon View (RFC-003 Slice 3): filter bar, read-only as_of preview, chart & detail drawer.
import { apiFetch, escapeHtml, showToast } from '../api_client.js';
import { HorizonChart } from '../charts/horizon_chart.js';
import { LIFECYCLE_TAG, classifyCommitKind, isBarAlert } from '../charts/horizon_geometry.js';

const TEMPLATE = `
  <div class="horizon-toolbar">
    <div class="horizon-toolbar-row">
      <div class="horizon-controls">
        <div class="pills" id="hz-scope-pills">
          <button class="pill active" data-scope="macro">Macro</button>
          <button class="pill active" data-scope="theme">Theme</button>
          <button class="pill active" data-scope="ticker">Ticker</button>
        </div>
        <label class="chk-row" style="margin:0; font-size:12px;"><input type="checkbox" id="hz-alert-only" /> 仅看预警</label>
        <label class="chk-row" style="margin:0; font-size:12px;"><input type="checkbox" id="hz-include-resolved" checked /> 含已终结预期</label>
        <label class="chk-row" style="margin:0; font-size:12px;"><input type="checkbox" id="hz-show-deps" /> 显示全部依赖连线</label>
        <input class="search-box" id="hz-search" placeholder="筛选标的 / 预期标签..." style="min-width:180px;" />
      </div>
      <div class="horizon-controls">
        <label style="font-size:11px; color:var(--muted);">只读 as_of 预览</label>
        <input class="date-box" type="date" id="hz-as-of" />
        <button class="btn btn-sm btn-primary" id="hz-btn-preview">预览该日期</button>
        <button class="btn btn-sm" id="hz-btn-live">回到 LIVE</button>
        <button class="btn btn-sm" id="hz-btn-refresh">刷新</button>
      </div>
    </div>
    <div class="horizon-toolbar-row">
      <div class="horizon-stats" id="hz-stats"></div>
      <div class="hz-legend">
        <span class="hz-legend-item"><span class="hz-dot" style="background:var(--act-create)"></span>逻辑提交</span>
        <span class="hz-legend-item"><span class="hz-dot hz-dot-baseline"></span>基线导入</span>
        <span class="hz-legend-item"><span class="hz-dot hz-dot-snapshot"></span>历史快照</span>
        <span class="hz-legend-item"><span class="hz-diamond" style="background:var(--impact-reinforces)"></span>加强</span>
        <span class="hz-legend-item"><span class="hz-diamond" style="background:var(--impact-challenges)"></span>挑战</span>
        <span class="hz-legend-item"><span class="hz-diamond" style="background:var(--impact-invalidates)"></span>证伪</span>
        <span class="hz-legend-item"><span class="hz-bar-swatch" style="background:rgba(100,116,139,0.45);border:1px solid rgba(148,163,184,0.5);"></span>未到未来</span>
        <span class="hz-legend-item"><span class="hz-bar-swatch" style="background:var(--health-fresh)"></span>已走过/正常</span>
        <span class="hz-legend-item"><span class="hz-bar-swatch" style="background:var(--health-due)"></span>待复审/规则预警</span>
        <span class="hz-legend-item"><span class="hz-bar-swatch" style="background:var(--health-expired)"></span>到期/规则触线</span>
        <span class="hz-legend-item"><span class="hz-line-swatch drifted"></span>漂移连线</span>
      </div>
    </div>
  </div>
  <div class="horizon-hint-bar">
    <span><strong>怎么读：</strong>悬停/点击左侧泳道可高亮该行的上下游依赖（点右侧 <code>▾</code> 可折叠）；<code>NOW</code> 左边看历史提交，右边看未来预期。</span>
    <span>提示：勾选「显示全部依赖连线」可全局查看依赖柱内的全部连线。</span>
  </div>
  <div class="horizon-workspace" id="hz-workspace">
    <div class="horizon-canvas-card">
      <div class="horizon-scroll" id="hz-chart-container"></div>
    </div>
    <aside class="horizon-drawer hidden" id="hz-drawer"></aside>
  </div>
`;

const VERDICT_ICON = { breached: '🔴', approaching: '🟡', safe: '🟢', unverified: '⚪', insufficient_data: '⚪' };

let state = {
  chart: null,
  data: null,
  asOfQuery: '',
  scopes: new Set(['macro', 'theme', 'ticker']),
  mounted: false,
  mountEpoch: 0,
  loadReqId: 0,
  drawerReqId: 0,
};

function qs(id) { return document.getElementById(id); }

function fmtVal(v, suffix = '') {
  if (v === null || v === undefined || v === '') return '—';
  return `${v}${suffix}`;
}

function fmtPct(v) {
  if (v === null || v === undefined) return '—';
  return `${Math.round(Number(v) * 100)}%`;
}

function renderStats(data) {
  const box = qs('hz-stats');
  if (!box || !data) return;
  const lanes = data.lanes || [];
  const commits = data.past_commits || [];
  const bars = data.future_bars || [];
  const openBars = bars.filter((b) => b.status === 'open' || b.status === 'under_review');
  const alertBars = openBars.filter((b) => isBarAlert(b));
  const drifted = (data.dependency_edges || []).filter((e) => e.is_drifted);
  const modeCls = data.clock_mode === 'live' ? 'live' : 'virtual';
  box.innerHTML = `
    <span class="hz-stat-badge ${modeCls}">${escapeHtml(data.clock_mode || 'live')} · ${escapeHtml(data.as_of || '—')}</span>
    <span class="hz-stat-badge">泳道 ${lanes.length}</span>
    <span class="hz-stat-badge">历史提交 ${commits.length}</span>
    <span class="hz-stat-badge">未来预期 ${openBars.length} / ${bars.length}</span>
    <span class="hz-stat-badge ${alertBars.length ? 'alert' : ''}">预警 ${alertBars.length}</span>
    <span class="hz-stat-badge ${drifted.length ? 'alert' : ''}">上游漂移边 ${drifted.length}</span>
  `;
}

function openDrawerHtml(innerHtml) {
  const ws = qs('hz-workspace');
  const drawer = qs('hz-drawer');
  if (!ws || !drawer) return;
  drawer.innerHTML = innerHtml;
  drawer.classList.remove('hidden');
  ws.classList.add('has-drawer');
  const closeBtn = drawer.querySelector('[data-hz-close]');
  if (closeBtn) {
    closeBtn.addEventListener('click', () => {
      drawer.classList.add('hidden');
      ws.classList.remove('has-drawer');
      if (state.chart) state.chart.setSelected(null);
    });
  }
}

async function inspectCommit(commitId) {
  const reqId = ++state.drawerReqId;
  const epoch = state.mountEpoch;
  openDrawerHtml(`<div class="hz-drawer-head"><h3 class="hz-drawer-title">加载提交详情...</h3><button class="btn btn-sm" data-hz-close>关闭</button></div>`);
  try {
    const query = state.asOfQuery ? `?as_of=${encodeURIComponent(state.asOfQuery)}` : '';
    const det = await apiFetch(`/api/ui/logic-commit/${encodeURIComponent(commitId)}${query}`);
    if (!state.mounted || epoch !== state.mountEpoch || reqId !== state.drawerReqId) return;
    const snap = det.context_snapshot || {};
    const created = det.created_claims || [];
    const resolved = det.resolved_claims || [];
    const driftedUps = det.drifted_upstreams || [];
    const driftedHtml = driftedUps.length
      ? `<div class="hz-section-title">上游漂移明细 (${driftedUps.length})</div>` + driftedUps.map((d) => {
        const pinnedTxt = d.pinned_commit_id ? escapeHtml(String(d.pinned_commit_id).slice(0, 8)) : '未锚定（早于上游首版）';
        const currTxt = d.current_head_commit_id ? escapeHtml(String(d.current_head_commit_id).slice(0, 8)) : '—';
        const jumpBtn = d.current_head_commit_id
          ? `<button class="btn btn-sm hz-inline-btn" data-hz-jump-commit="${escapeHtml(d.current_head_commit_id)}">查看上游最新</button>`
          : '';
        return `<div class="hz-list-item hz-drift-item">
          <div class="hz-drift-row"><strong>${escapeHtml(d.upstream_scope)}:${escapeHtml(d.upstream_target_id)}</strong>${jumpBtn}</div>
          <span class="hz-drawer-sub">原锚定 ${pinnedTxt} → 最新 ${currTxt}</span>
        </div>`;
      }).join('') : '';
    const claimList = (arr, lbl) => arr.length
      ? `<div class="hz-section-title">${lbl} (${arr.length})</div>` + arr.map((c) =>
        `<div class="hz-list-item"><strong>${escapeHtml(c.short_label)}</strong><span class="hz-drawer-sub">${escapeHtml(c.status)} · ${escapeHtml(c.claim_id)}</span></div>`
      ).join('') : '';
    openDrawerHtml(`
      <div class="hz-drawer-head">
        <div>
          <h3 class="hz-drawer-title">${escapeHtml(det.display_title || det.commit_message)}</h3>
          <div class="hz-drawer-sub">${escapeHtml(det.scope)}:${escapeHtml(det.target_id)} · ${escapeHtml(det.commit_id.slice(0, 12))}</div>
        </div>
        <button class="btn btn-sm" data-hz-close>关闭</button>
      </div>
      <div style="margin-bottom:8px;"><a class="btn btn-sm btn-primary" style="text-decoration:none;" href="#entity/${encodeURIComponent(det.scope)}/${encodeURIComponent(det.target_id)}">打开实体工作台 →</a></div>
      <div class="hz-kv-grid">
        <div class="hz-kv"><div class="hz-kv-k">生效日期</div><div class="hz-kv-v">${escapeHtml(det.effective_date)}</div></div>
        <div class="hz-kv"><div class="hz-kv-k">动作 / 立场</div><div class="hz-kv-v">${escapeHtml(classifyCommitKind(det).label)} / ${escapeHtml(det.stance || '—')}</div></div>
        <div class="hz-kv"><div class="hz-kv-k">驱动归因</div><div class="hz-kv-v">${escapeHtml(det.driver_category || '—')}</div></div>
        <div class="hz-kv"><div class="hz-kv-k">上游漂移</div><div class="hz-kv-v">${det.is_drifted ? `是（${driftedUps.length || 1} 项待复核）` : '否（已对齐）'}</div></div>
        <div class="hz-kv"><div class="hz-kv-k">当时股价</div><div class="hz-kv-v">${snap.price !== null && snap.price !== undefined ? `$${Number(snap.price).toFixed(2)}` : '—'}</div></div>
        <div class="hz-kv"><div class="hz-kv-k">P/B · EV/EBITDA 分位</div><div class="hz-kv-v">${fmtPct(snap.pb_hist_percentile)} · ${fmtPct(snap.ev_ebitda_hist_percentile)}</div></div>
        <div class="hz-kv"><div class="hz-kv-k">最新披露财期</div><div class="hz-kv-v">${escapeHtml(snap.latest_fiscal_period || '—')}</div></div>
        <div class="hz-kv"><div class="hz-kv-k">跟踪档位</div><div class="hz-kv-v">${escapeHtml(snap.tracking_tier || '—')}</div></div>
      </div>
      ${driftedHtml}
      <div class="hz-section-title">提交说明</div>
      <div class="hz-text-box">${escapeHtml(det.commit_message || '—')}</div>
      ${claimList(created, '新建未来预期')}
      ${claimList(resolved, '终结/修正预期')}
      <div class="hz-section-title">内容 Diff（只读）</div>
      <pre class="hz-diff-pre">${escapeHtml(det.diff_from_parent || '(无差异)')}</pre>
    `);
    const drawer = qs('hz-drawer');
    if (drawer) {
      drawer.querySelectorAll('[data-hz-jump-commit]').forEach((btn) => {
        btn.addEventListener('click', () => inspectCommit(btn.dataset.hzJumpCommit));
      });
    }
  } catch (e) {
    if (!state.mounted || epoch !== state.mountEpoch || reqId !== state.drawerReqId) return;
    openDrawerHtml(`<div class="hz-drawer-head"><h3 class="hz-drawer-title">加载失败</h3><button class="btn btn-sm" data-hz-close>关闭</button></div><div class="hz-text-box">${escapeHtml(e.message)}</div>`);
    showToast(`读取提交失败: ${e.message}`, 'err');
  }
}

async function inspectClaim(claimId) {
  const reqId = ++state.drawerReqId;
  const epoch = state.mountEpoch;
  openDrawerHtml(`<div class="hz-drawer-head"><h3 class="hz-drawer-title">加载未来预期...</h3><button class="btn btn-sm" data-hz-close>关闭</button></div>`);
  try {
    const query = state.asOfQuery ? `?as_of=${encodeURIComponent(state.asOfQuery)}` : '';
    const c = await apiFetch(`/api/ui/logic-claim/${encodeURIComponent(claimId)}${query}`);
    if (!state.mounted || epoch !== state.mountEpoch || reqId !== state.drawerReqId) return;
    const impacts = c.impacts || [];
    const msList = c.milestones || [];
    openDrawerHtml(`
      <div class="hz-drawer-head">
        <div>
          <h3 class="hz-drawer-title">${escapeHtml(c.short_label)}</h3>
          <div class="hz-drawer-sub">${escapeHtml(c.scope)}:${escapeHtml(c.target_id)} · ${escapeHtml(c.claim_id)}</div>
        </div>
        <button class="btn btn-sm" data-hz-close>关闭</button>
      </div>
      <div style="margin-bottom:8px;"><a class="btn btn-sm btn-primary" style="text-decoration:none;" href="#entity/${encodeURIComponent(c.scope)}/${encodeURIComponent(c.target_id)}">打开实体工作台 →</a></div>
      <div class="hz-kv-grid">
        <div class="hz-kv"><div class="hz-kv-k">状态</div><div class="hz-kv-v"><span class="hz-tag ${escapeHtml(c.status)}">${escapeHtml(c.status)}</span></div></div>
        <div class="hz-kv"><div class="hz-kv-k">预期类型 / 三态</div><div class="hz-kv-v">${escapeHtml(c.claim_type)} · ${escapeHtml(LIFECYCLE_TAG[c.lifecycle_mode] || c.lifecycle_mode || '—')}</div></div>
        <div class="hz-kv"><div class="hz-kv-k">立论日 / 截止日</div><div class="hz-kv-v">${escapeHtml(c.as_of_date)} → ${escapeHtml(c.horizon_end_date || 'open_ended')}</div></div>
        <div class="hz-kv"><div class="hz-kv-k">窗口精度 / 检视日</div><div class="hz-kv-v">${escapeHtml(c.horizon_precision)} · ${escapeHtml(c.review_date || '—')}</div></div>
        <div class="hz-kv"><div class="hz-kv-k">主观概率 / 不确定度</div><div class="hz-kv-v">${fmtPct(c.prob_estimate)} / ${escapeHtml(c.uncertainty_band || '—')}</div></div>
        <div class="hz-kv"><div class="hz-kv-k">观测指标</div><div class="hz-kv-v">${escapeHtml(fmtVal(c.observable_metric))}</div></div>
      </div>
      <div class="hz-section-title">完整预期陈述</div>
      <div class="hz-text-box">${escapeHtml(c.claim_text)}</div>
      <div class="hz-section-title">证伪触发条件</div>
      <div class="hz-text-box">${escapeHtml(c.falsification_rule || '未填写')}</div>
      ${(c.rule_evaluations && c.rule_evaluations.length) ? `<div class="hz-section-title">结构化规则对账 (${c.rule_evaluations.length})</div>` + c.rule_evaluations.map((r) =>
        `<div class="hz-list-item"><div>${VERDICT_ICON[r.verdict] || '⚪'} <strong>${escapeHtml(r.label)}</strong> <span class="hz-tag ${escapeHtml(r.verdict)}">${escapeHtml(r.verdict)}</span></div><div class="hz-drawer-sub">${escapeHtml(r.detail || '')}</div></div>`
      ).join('') : ''}
      ${msList.length ? `<div class="hz-section-title">中途里程碑 (${msList.length})</div>` + msList.map((m) =>
        `<div class="hz-list-item"><strong>${escapeHtml(m.date)}</strong><span>${escapeHtml(m.label)}</span></div>`
      ).join('') : ''}
      ${c.resolution_note ? `<div class="hz-section-title">终态复盘 (${escapeHtml(c.resolved_at || '')})</div><div class="hz-text-box">${escapeHtml(c.resolution_note)}</div>` : ''}
      <div class="hz-section-title">消息冲击记录 (${impacts.length})</div>
      ${impacts.length ? impacts.map((imp) => `
        <div class="hz-list-item">
          <div><span class="hz-tag ${escapeHtml(imp.impact_direction)}">${escapeHtml(imp.impact_direction)}</span> <span class="hz-tag">${escapeHtml(imp.impact_weight)}</span> <span class="hz-drawer-sub">${escapeHtml(String(imp.event_published_at || '').slice(0, 10))}</span></div>
          <div>${escapeHtml(imp.summary)}</div>
        </div>`).join('') : '<div class="hz-drawer-sub">暂无关联事件冲击</div>'}
    `);
  } catch (e) {
    if (!state.mounted || epoch !== state.mountEpoch || reqId !== state.drawerReqId) return;
    openDrawerHtml(`<div class="hz-drawer-head"><h3 class="hz-drawer-title">加载失败</h3><button class="btn btn-sm" data-hz-close>关闭</button></div><div class="hz-text-box">${escapeHtml(e.message)}</div>`);
    showToast(`读取预期失败: ${e.message}`, 'err');
  }
}

function inspectImpact(imp) {
  state.drawerReqId += 1;
  openDrawerHtml(`
    <div class="hz-drawer-head">
      <div>
        <h3 class="hz-drawer-title">事件冲击详情</h3>
        <div class="hz-drawer-sub">${escapeHtml(imp.impact_id)}</div>
      </div>
      <button class="btn btn-sm" data-hz-close>关闭</button>
    </div>
    <div class="hz-kv-grid">
      <div class="hz-kv"><div class="hz-kv-k">冲击方向</div><div class="hz-kv-v"><span class="hz-tag ${escapeHtml(imp.impact_direction)}">${escapeHtml(imp.impact_direction)}</span></div></div>
      <div class="hz-kv"><div class="hz-kv-k">权重</div><div class="hz-kv-v">${escapeHtml(imp.impact_weight)}</div></div>
      <div class="hz-kv"><div class="hz-kv-k">来源</div><div class="hz-kv-v">${escapeHtml(imp.event_source)}</div></div>
      <div class="hz-kv"><div class="hz-kv-k">发布 / 观测</div><div class="hz-kv-v">${escapeHtml(String(imp.event_published_at || '').slice(0, 10))} / ${escapeHtml(String(imp.observed_at || '').slice(0, 10))}</div></div>
    </div>
    <div class="hz-section-title">事件摘要</div>
    <div class="hz-text-box">${escapeHtml(imp.summary)}</div>
    <div class="hz-section-title">事件引用</div>
    <div class="hz-drawer-sub">${escapeHtml(imp.event_ref)}</div>
    ${imp.resulting_commit_id ? `<button class="btn btn-sm btn-primary" id="hz-jump-commit">查看关联修正 Commit (${escapeHtml(imp.resulting_commit_id.slice(0, 10))})</button>` : ''}
  `);
  const jumpBtn = qs('hz-jump-commit');
  if (jumpBtn && imp.resulting_commit_id) {
    jumpBtn.addEventListener('click', () => inspectCommit(imp.resulting_commit_id));
  }
}

function applyChartFilters() {
  if (!state.chart) return;
  state.chart.setFilters({
    scopes: state.scopes,
    search: qs('hz-search')?.value || '',
    alertOnly: Boolean(qs('hz-alert-only')?.checked),
    showAllDeps: Boolean(qs('hz-show-deps')?.checked),
  });
}

async function loadHorizonData() {
  if (!state.mounted) return;
  const reqId = ++state.loadReqId;
  const epoch = state.mountEpoch;
  const params = new URLSearchParams();
  if (state.asOfQuery) params.set('as_of', state.asOfQuery);
  params.set('include_resolved', qs('hz-include-resolved')?.checked ? 'true' : 'false');
  try {
    const url = `/api/ui/logic-horizon${params.toString() ? `?${params.toString()}` : ''}`;
    const data = await apiFetch(url);
    if (!state.mounted || epoch !== state.mountEpoch || reqId !== state.loadReqId) return;
    state.data = data;
    renderStats(state.data);
    state.chart.setData(state.data);
    applyChartFilters();
  } catch (e) {
    if (!state.mounted || epoch !== state.mountEpoch || reqId !== state.loadReqId) return;
    showToast(`加载时空逻辑图失败: ${e.message}`, 'err');
  }
}

function bindEvents(root) {
  root.querySelectorAll('#hz-scope-pills .pill').forEach((btn) => btn.addEventListener('click', () => {
    const sc = btn.dataset.scope;
    if (state.scopes.has(sc) && state.scopes.size > 1) state.scopes.delete(sc);
    else state.scopes.add(sc);
    btn.classList.toggle('active', state.scopes.has(sc));
    applyChartFilters();
  }));
  qs('hz-alert-only').addEventListener('change', applyChartFilters);
  qs('hz-show-deps').addEventListener('change', applyChartFilters);
  qs('hz-search').addEventListener('input', applyChartFilters);
  qs('hz-include-resolved').addEventListener('change', loadHorizonData);
  qs('hz-btn-refresh').addEventListener('click', loadHorizonData);
  qs('hz-btn-preview').addEventListener('click', () => {
    const val = (qs('hz-as-of').value || '').trim();
    if (!val) { showToast('请先选择预览日期', 'err'); return; }
    state.asOfQuery = val;
    loadHorizonData();
  });
  qs('hz-btn-live').addEventListener('click', () => {
    state.asOfQuery = '';
    qs('hz-as-of').value = '';
    loadHorizonData();
  });
}

export const horizonView = {
  id: 'horizon',
  label: '时空逻辑图 (Horizon)',
  mount(root) {
    state.mounted = true;
    state.mountEpoch += 1;
    state.asOfQuery = '';
    state.scopes = new Set(['macro', 'theme', 'ticker']);
    root.innerHTML = TEMPLATE;
    state.chart = new HorizonChart(qs('hz-chart-container'), {
      onSelectCommit: (cid) => inspectCommit(cid),
      onSelectClaim: (clmId) => inspectClaim(clmId),
      onSelectImpact: (_iid, imp) => inspectImpact(imp),
    });
    bindEvents(root);
    loadHorizonData();
  },
  unmount() {
    state.mounted = false;
    if (state.chart) { state.chart.destroy(); state.chart = null; }
  },
};
