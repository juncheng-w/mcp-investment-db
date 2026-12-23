// Entity Detail Workbench View (#entity/<scope>/<target_id>) — ADR-030 human direct-write UI.
import { apiFetch, escapeHtml, showToast } from '../api_client.js';
import { HorizonChart } from '../charts/horizon_chart.js';
import {
  openClaimFormModal,
  openEditNoteModal,
  openImpactModal,
  openObservationModal,
  openResolveModal,
  openRuleFormModal,
} from './entity_modals.js';

const VERDICT_ICON = { breached: '🔴', approaching: '🟡', safe: '🟢', unverified: '⚪', insufficient_data: '⚪' };
const MODE_META = [
  ['guardrail', '哨兵红线 (Guardrails)', '监控中，触线才报警'],
  ['forecast', '限时预期与必查项 (Forecasts)', '带截止日，到期强制结案'],
  ['standing', '演进态核心判断 (Standing)', '无截止日，随认知替代演进'],
];

const state = {
  mounted: false,
  mountEpoch: 0,
  reqId: 0,
  scope: 'ticker',
  targetId: 'GOOGL',
  asOf: '',
  activeTab: 'horizon',
  directory: [],
  workspace: null,
  horizonChart: null,
  expandedDiffId: null,
  diffCache: new Map(),
};

function fmtPct(v) { return (v === null || v === undefined) ? '—' : `${(Number(v) * 100).toFixed(1)}%`; }
function fmtPctile(v) { return (v === null || v === undefined) ? '—' : `${Math.round(Number(v) * 100)}%分位`; }
function fmtNum(v, sfx = '') { return (v === null || v === undefined) ? '—' : `${Number(v).toFixed(2)}${sfx}`; }
function fmtMoneyB(v) { return (v === null || v === undefined) ? '—' : `$${(Number(v) / 1e9).toFixed(2)}B`; }

function navTo(scope, targetId) {
  location.hash = `entity/${encodeURIComponent(scope)}/${encodeURIComponent(targetId)}`;
}

function buildSelectorHtml() {
  const groups = { macro: [], theme: [], ticker: [] };
  for (const e of state.directory) {
    (groups[e.scope] || (groups[e.scope] = [])).push(e);
  }
  const renderOpt = (e) => {
    const sel = (e.scope === state.scope && e.target_id === state.targetId) ? ' selected' : '';
    const badges = [];
    if (e.rules_breached) badges.push(`🔴${e.rules_breached}`);
    if (e.rules_approaching) badges.push(`🟡${e.rules_approaching}`);
    if (e.is_drifted) badges.push('漂');
    const tail = badges.length ? ` [${badges.join(' ')}]` : '';
    const name = e.scope === 'ticker' ? `${e.target_id}${e.display_name ? ` · ${e.display_name}` : ''}` : e.target_id;
    return `<option value="${escapeHtml(e.scope)}|${escapeHtml(e.target_id)}"${sel}>${escapeHtml(name)}${escapeHtml(tail)}</option>`;
  };
  return [
    ['macro', '宏观 (Macro)'],
    ['theme', '主题 (Theme)'],
    ['ticker', '标的 (Ticker)'],
  ].filter(([k]) => (groups[k] || []).length).map(([k, lbl]) =>
    `<optgroup label="${lbl}">${groups[k].map(renderOpt).join('')}</optgroup>`
  ).join('');
}

function renderKpisHtml(mc) {
  if (!mc) return '';
  return `
    <div class="ent-kpi-strip">
      <div class="ent-kpi"><div class="ent-kpi-k">最新股价</div><div class="ent-kpi-v">${mc.price !== null ? `$${Number(mc.price).toFixed(2)}` : '—'}</div><div class="ent-kpi-s">${escapeHtml(mc.snapshot_date || '—')}</div></div>
      <div class="ent-kpi"><div class="ent-kpi-k">EV / EBITDA</div><div class="ent-kpi-v">${fmtNum(mc.ev_ebitda, 'x')}</div><div class="ent-kpi-s">${fmtPctile(mc.ev_ebitda_hist_percentile)}</div></div>
      <div class="ent-kpi"><div class="ent-kpi-k">P / B</div><div class="ent-kpi-v">${fmtNum(mc.pb, 'x')}</div><div class="ent-kpi-s">${fmtPctile(mc.pb_hist_percentile)}</div></div>
      <div class="ent-kpi"><div class="ent-kpi-k">扣SBC FCF Yield</div><div class="ent-kpi-v">${fmtPct(mc.fcf_yield_ex_sbc)}</div><div class="ent-kpi-s">净回购 ${fmtPct(mc.net_buyback_yield)}</div></div>
      <div class="ent-kpi"><div class="ent-kpi-k">${escapeHtml(mc.latest_period_label || '最新季')} 利润率/ROIC</div><div class="ent-kpi-v">${fmtPct(mc.operating_margin)} / ${fmtPct(mc.roic)}</div><div class="ent-kpi-s">披露 ${escapeHtml(mc.latest_filing_date || '—')}</div></div>
      <div class="ent-kpi"><div class="ent-kpi-k">单季 FCF / CapEx÷折旧</div><div class="ent-kpi-v">${fmtMoneyB(mc.fcf_ex_sbc)}</div><div class="ent-kpi-s">CapEx/Dep ${fmtNum(mc.capex_to_dep, 'x')}</div></div>
    </div>
  `;
}

function renderRuleRow(r) {
  const icon = VERDICT_ICON[r.verdict] || '⚪';
  const cls = (r.verdict === 'breached' || r.verdict === 'approaching') ? ` ${r.verdict}` : '';
  const obsBtn = r.rule_kind === 'filing_fact'
    ? `<button class="btn btn-sm" type="button" data-act="obs" data-rule-id="${escapeHtml(r.rule_id)}">更新观测</button>`
    : '';
  return `<div class="ent-rule-row${cls}">
    <div class="ent-rule-main">${icon} <strong>${escapeHtml(r.label)}</strong><span class="ent-rule-detail">${escapeHtml(r.detail || '')}</span></div>
    <div class="ent-rule-actions">${obsBtn}<button class="btn btn-sm" type="button" data-act="deact-rule" data-rule-id="${escapeHtml(r.rule_id)}" title="停用该规则">停用</button></div>
  </div>`;
}

function renderClaimCard(c, mode) {
  const vCls = c.rule_verdict === 'breached' ? ' verdict-breached' : '';
  const rulesHtml = (c.rules && c.rules.length)
    ? `<div class="ent-rules-box">${c.rules.map(renderRuleRow).join('')}</div>`
    : `<div class="ent-empty">尚未挂接结构化验证规则</div>`;
  const winTxt = c.horizon_end_date ? `${c.horizon_start_date || '—'} → ${c.horizon_end_date}` : 'open-ended';
  return `
    <div class="ent-claim-card mode-${escapeHtml(mode)}${vCls}" data-claim-id="${escapeHtml(c.claim_id)}">
      <div class="ent-claim-top">
        <div class="ent-claim-label">${escapeHtml(c.short_label)}</div>
        <span class="ent-badge${c.health_status === 'horizon_expired' ? ' danger' : ''}">${escapeHtml(c.lifecycle_status || c.status)}</span>
      </div>
      <div class="ent-claim-meta">
        <span>窗口: ${escapeHtml(winTxt)}</span>
        <span>复核日: ${escapeHtml(c.review_date || '—')}</span>
        ${c.impacts_count ? `<span>关联事件: ${c.impacts_count}</span>` : ''}
      </div>
      <div class="ent-claim-text">${escapeHtml(c.claim_text)}</div>
      ${c.falsification_rule ? `<div class="ent-claim-rule-txt">判定口径: ${escapeHtml(c.falsification_rule)}</div>` : ''}
      ${rulesHtml}
      <div class="ent-card-actions">
        <button class="btn btn-sm" type="button" data-act="add-rule" data-claim-id="${escapeHtml(c.claim_id)}">+ 挂规则</button>
        <button class="btn btn-sm" type="button" data-act="add-impact" data-claim-id="${escapeHtml(c.claim_id)}">记冲击</button>
        <button class="btn btn-sm" type="button" data-act="supersede" data-claim-id="${escapeHtml(c.claim_id)}">演进替代</button>
        <button class="btn btn-sm btn-primary" type="button" data-act="resolve" data-claim-id="${escapeHtml(c.claim_id)}">${mode === 'guardrail' ? '触发/解除' : '结案'}</button>
      </div>
    </div>
  `;
}

function findClaimById(claimId) {
  const ws = state.workspace;
  if (!ws) return null;
  const byMode = ws.entity_view.claims_by_lifecycle || {};
  for (const list of Object.values(byMode)) {
    const hit = list.find((c) => c.claim_id === claimId);
    if (hit) return hit;
  }
  return (ws.entity_view.resolved_claims || []).find((c) => c.claim_id === claimId) || null;
}

function findRuleById(ruleId) {
  const ws = state.workspace;
  if (!ws) return null;
  const byMode = ws.entity_view.claims_by_lifecycle || {};
  for (const list of Object.values(byMode)) {
    for (const c of list) {
      const hit = (c.rules || []).find((r) => r.rule_id === ruleId);
      if (hit) return hit;
    }
  }
  return null;
}

function renderWorkspace(root) {
  const ws = state.workspace;
  if (!ws) {
    root.innerHTML = `<div class="ent-panel">加载实体工作台...</div>`;
    return;
  }
  const ev = ws.entity_view;
  const hc = ev.head_commit || {};
  const cnt = ev.counts || {};
  const mc = ws.metrics_card;
  const displayTitle = mc?.company_name ? `${ev.target_id} (${mc.company_name})` : ev.target_id;
  const themesHtml = (hc.linked_themes || []).map((t) =>
    `<span class="ent-badge theme-link" data-nav-scope="theme" data-nav-id="${escapeHtml(t)}">${escapeHtml(t)}</span>`
  ).join('');
  const driftHtml = ev.is_drifted
    ? `<div class="ent-drift-banner">⚠ 上游存在漂移（${(ev.drifted_upstreams || []).length} 项待复核）：${(ev.drifted_upstreams || []).map((d) => escapeHtml(`${d.upstream_scope}:${d.upstream_target_id}`)).join('、')}</div>`
    : '';
  const byMode = ev.claims_by_lifecycle || {};
  const sectionsHtml = MODE_META.map(([mode, title, hint]) => {
    const items = byMode[mode] || [];
    return `<div class="ent-panel">
      <div class="ent-section-head"><h4 class="ent-section-title">${title} (${items.length})</h4><span class="ent-kpi-s">${hint}</span></div>
      ${items.length ? items.map((c) => renderClaimCard(c, mode)).join('') : '<div class="ent-empty">暂无活跃条目</div>'}
    </div>`;
  }).join('');

  const resolved = ev.resolved_claims || [];
  const resolvedHtml = resolved.length
    ? `<details class="ent-panel"><summary class="ent-section-title" style="cursor:pointer;">已结案 / 已替代历史 (${resolved.length})</summary><div style="margin-top:10px;">${resolved.map((c) => `<div class="ent-commit-item"><div class="ent-commit-top"><span>${escapeHtml(c.lifecycle_status || c.status)}</span><span>${escapeHtml(c.resolved_at || '—')}</span></div><div class="ent-commit-msg"><strong>${escapeHtml(c.short_label)}</strong> — ${escapeHtml(c.resolution_note || '')}</div></div>`).join('')}</div></details>`
    : '';

  const commitsHtml = (ev.recent_commits || []).map((c) => {
    const expanded = state.expandedDiffId === c.commit_id;
    const diffTxt = expanded ? `<pre class="ent-diff-pre">${escapeHtml(state.diffCache.get(c.commit_id) ?? '加载 Diff...')}</pre>` : '';
    return `<div class="ent-commit-item" data-commit-id="${escapeHtml(c.commit_id)}">
      <div class="ent-commit-top"><span>${escapeHtml(c.effective_date)} · ${escapeHtml(c.action_type)}</span><span>${escapeHtml(c.commit_id.slice(0, 10))}</span></div>
      <div class="ent-commit-msg">${escapeHtml(c.display_title || c.commit_message)}</div>
      ${diffTxt}
    </div>`;
  }).join('');

  root.innerHTML = `
    <div class="ent-toolbar">
      <div class="ent-toolbar-group">
        <select class="ent-select" id="ent-switcher">${buildSelectorHtml()}</select>
        <button class="btn btn-sm" type="button" id="ent-refresh">刷新</button>
      </div>
      <div class="ent-toolbar-group">
        <input class="date-box" type="date" id="ent-as-of" value="${escapeHtml(state.asOf)}" title="只读 as_of 预览" />
        <button class="btn btn-sm" type="button" id="ent-btn-preview">PoT 预览</button>
        ${state.asOf ? '<button class="btn btn-sm" type="button" id="ent-btn-live">回 LIVE</button>' : ''}
        <button class="btn btn-sm" type="button" id="ent-btn-edit-note">编辑底盘与立场</button>
        <button class="btn btn-sm btn-primary" type="button" id="ent-btn-new-claim">+ 新建判断</button>
      </div>
    </div>
    <div class="ent-header-card">
      <div class="ent-header-top">
        <div>
          <h2 class="ent-title"><span class="ent-scope-chip ${escapeHtml(ev.scope)}">${escapeHtml(ev.scope)}</span>${escapeHtml(displayTitle)}</h2>
          <div class="ent-badges">
            <span class="ent-badge">stance: <strong>${escapeHtml(hc.stance || '未设')}</strong></span>
            <span class="ent-badge">confidence: ${escapeHtml(hc.confidence || '—')}</span>
            <span class="ent-badge">horizon: ${escapeHtml(hc.holding_horizon || '—')}</span>
            <span class="ent-badge">复核日: ${escapeHtml(hc.next_review_date || '—')}</span>
            ${cnt.rules_breached ? `<span class="ent-badge danger">🔴 ${cnt.rules_breached} 规则触线</span>` : ''}
            ${cnt.rules_approaching ? `<span class="ent-badge alert">🟡 ${cnt.rules_approaching} 规则预警</span>` : ''}
            ${themesHtml}
          </div>
        </div>
        <span class="ent-kpi-s">${escapeHtml(ev.clock_mode)} · ${escapeHtml(ev.as_of)}</span>
      </div>
      ${driftHtml}
      ${renderKpisHtml(mc)}
    </div>
    <div class="ent-grid">
      <div>${sectionsHtml}${resolvedHtml}</div>
      <div>
        <div class="ent-panel">
          <div class="ent-section-head"><h4 class="ent-section-title">极薄核心底盘 (Thesis)</h4><button class="btn btn-sm" type="button" data-act="edit-note-inline">编辑</button></div>
          <pre class="ent-thesis-pre">${escapeHtml(ws.thesis_markdown || '（暂无底盘正文，点击编辑创建）')}</pre>
        </div>
        <div class="ent-panel">
          <div class="ent-section-head"><h4 class="ent-section-title">最近演进记录 (Logic VCS)</h4><span class="ent-kpi-s">点击展开 Diff</span></div>
          ${commitsHtml || '<div class="ent-empty">暂无提交历史</div>'}
        </div>
      </div>
    </div>
    <div class="ent-panel">
      <div class="ent-tabs">
        <button class="ent-tab${state.activeTab === 'horizon' ? ' active' : ''}" type="button" data-tab="horizon">本实体双态时空图</button>
        <button class="ent-tab${state.activeTab === 'ext' ? ' active' : ''}" type="button" data-tab="ext">行情 K 线 / 新闻事件流（预留槽）</button>
      </div>
      ${state.activeTab === 'horizon'
        ? '<div class="horizon-scroll" id="ent-horizon-slot" style="max-height:360px;"></div>'
        : '<div class="ent-placeholder-slot">预留扩展槽：未来可在此直接挂载 K 线估值叠加图与新闻事件流，与三态生命周期主工作台完全解耦。</div>'}
    </div>
  `;
  bindWorkspaceEvents(root);
  if (state.activeTab === 'horizon') mountMiniHorizon();
}

async function mountMiniHorizon() {
  const slot = document.getElementById('ent-horizon-slot');
  if (!slot) return;
  if (state.horizonChart) { state.horizonChart.destroy(); state.horizonChart = null; }
  const params = new URLSearchParams({ include_resolved: 'true' });
  if (state.asOf) params.set('as_of', state.asOf);
  if (state.scope === 'ticker') params.set('tickers', state.targetId);
  try {
    const data = await apiFetch(`/api/ui/logic-horizon?${params.toString()}`);
    if (!state.mounted || !document.getElementById('ent-horizon-slot')) return;
    const laneId = `${state.scope}:${state.targetId}`;
    data.lanes = (data.lanes || []).filter((l) => l.lane_id === laneId);
    data.past_commits = (data.past_commits || []).filter((c) => c.lane_id === laneId);
    data.future_bars = (data.future_bars || []).filter((b) => b.lane_id === laneId);
    const keepClaims = new Set(data.future_bars.map((b) => b.claim_id));
    data.event_impacts = (data.event_impacts || []).filter((i) => keepClaims.has(i.claim_id));
    data.dependency_edges = [];
    state.horizonChart = new HorizonChart(slot, {});
    state.horizonChart.setData(data);
  } catch (e) {
    slot.innerHTML = `<div class="ent-empty">加载时空图失败: ${escapeHtml(e.message)}</div>`;
  }
}

function bindWorkspaceEvents(root) {
  const reload = () => loadEntity(root, state.scope, state.targetId);
  root.querySelector('#ent-switcher')?.addEventListener('change', (ev) => {
    const [sc, tid] = String(ev.target.value || '').split('|');
    if (sc && tid) navTo(sc, tid);
  });
  root.querySelector('#ent-refresh')?.addEventListener('click', reload);
  root.querySelector('#ent-btn-preview')?.addEventListener('click', () => {
    state.asOf = String(root.querySelector('#ent-as-of')?.value || '').trim();
    reload();
  });
  root.querySelector('#ent-btn-live')?.addEventListener('click', () => { state.asOf = ''; reload(); });

  const openNote = () => openEditNoteModal({
    scope: state.scope,
    targetId: state.targetId,
    headCommit: state.workspace?.entity_view?.head_commit,
    rawMarkdown: state.workspace?.raw_markdown,
    vocab: state.workspace?.vocab || {},
    onSaved: reload,
  });
  root.querySelector('#ent-btn-edit-note')?.addEventListener('click', openNote);
  root.querySelector('[data-act="edit-note-inline"]')?.addEventListener('click', openNote);
  root.querySelector('#ent-btn-new-claim')?.addEventListener('click', () => openClaimFormModal({
    scope: state.scope, targetId: state.targetId, vocab: state.workspace?.vocab || {}, onSaved: reload,
  }));
  root.querySelectorAll('[data-nav-scope]').forEach((el) => {
    el.addEventListener('click', () => navTo(el.dataset.navScope, el.dataset.navId));
  });
  root.querySelectorAll('[data-tab]').forEach((btn) => {
    btn.addEventListener('click', () => { state.activeTab = btn.dataset.tab; renderWorkspace(root); });
  });
  root.querySelectorAll('[data-act="obs"]').forEach((btn) => {
    btn.addEventListener('click', () => {
      const rule = findRuleById(btn.dataset.ruleId);
      if (rule) openObservationModal(rule, reload);
    });
  });
  root.querySelectorAll('[data-act="deact-rule"]').forEach((btn) => {
    btn.addEventListener('click', async () => {
      try {
        await apiFetch('/api/ui/entity/rule', { method: 'POST', body: JSON.stringify({ action: 'deactivate', rule_id: btn.dataset.ruleId }) });
        showToast('规则已停用');
        reload();
      } catch (e) { showToast(`停用失败: ${e.message}`, 'err'); }
    });
  });
  root.querySelectorAll('[data-act="add-rule"]').forEach((btn) => {
    btn.addEventListener('click', () => {
      const claim = findClaimById(btn.dataset.claimId);
      if (claim) openRuleFormModal({ claim, vocab: state.workspace?.vocab || {}, onSaved: reload });
    });
  });
  root.querySelectorAll('[data-act="add-impact"]').forEach((btn) => {
    btn.addEventListener('click', () => {
      const claim = findClaimById(btn.dataset.claimId);
      if (claim) openImpactModal({ claim, vocab: state.workspace?.vocab || {}, onSaved: reload });
    });
  });
  root.querySelectorAll('[data-act="supersede"]').forEach((btn) => {
    btn.addEventListener('click', () => {
      const claim = findClaimById(btn.dataset.claimId);
      if (claim) openClaimFormModal({ scope: state.scope, targetId: state.targetId, supersedeClaim: claim, vocab: state.workspace?.vocab || {}, onSaved: reload });
    });
  });
  root.querySelectorAll('[data-act="resolve"]').forEach((btn) => {
    btn.addEventListener('click', () => {
      const claim = findClaimById(btn.dataset.claimId);
      if (claim) openResolveModal({ scope: state.scope, targetId: state.targetId, claim, onSaved: reload });
    });
  });
  root.querySelectorAll('[data-commit-id]').forEach((el) => {
    el.addEventListener('click', async () => {
      const cid = el.dataset.commitId;
      if (state.expandedDiffId === cid) { state.expandedDiffId = null; renderWorkspace(root); return; }
      state.expandedDiffId = cid;
      renderWorkspace(root);
      if (!state.diffCache.has(cid)) {
        try {
          const det = await apiFetch(`/api/ui/logic-commit/${encodeURIComponent(cid)}`);
          state.diffCache.set(cid, det.diff_from_parent || '(无文本差异)');
          if (state.mounted && state.expandedDiffId === cid) renderWorkspace(root);
        } catch (e) {
          state.diffCache.set(cid, `加载失败: ${e.message}`);
          if (state.mounted && state.expandedDiffId === cid) renderWorkspace(root);
        }
      }
    });
  });
}

async function loadEntity(root, scope, targetId) {
  const reqId = ++state.reqId;
  const epoch = state.mountEpoch;
  state.scope = scope;
  state.targetId = targetId;
  try {
    const dirParams = state.asOf ? `?as_of=${encodeURIComponent(state.asOf)}` : '';
    const entParams = new URLSearchParams({ include_resolved: 'true' });
    if (state.asOf) entParams.set('as_of', state.asOf);
    const [dirRes, wsRes] = await Promise.all([
      apiFetch(`/api/ui/entities${dirParams}`),
      apiFetch(`/api/ui/entity/${encodeURIComponent(scope)}/${encodeURIComponent(targetId)}?${entParams.toString()}`),
    ]);
    if (!state.mounted || epoch !== state.mountEpoch || reqId !== state.reqId) return;
    state.directory = dirRes.entities || [];
    state.workspace = wsRes;
    renderWorkspace(root);
  } catch (e) {
    if (!state.mounted || epoch !== state.mountEpoch || reqId !== state.reqId) return;
    root.innerHTML = `<div class="ent-panel">加载实体工作台失败：${escapeHtml(e.message)}</div>`;
    showToast(`加载失败: ${e.message}`, 'err');
  }
}

export const entityView = {
  id: 'entity',
  label: '实体工作台 (Entity)',
  mount(root, params = {}) {
    state.mounted = true;
    state.mountEpoch += 1;
    state.expandedDiffId = null;
    const sc = params.scope || 'ticker';
    const tid = params.targetId || 'GOOGL';
    root.innerHTML = `<div class="ent-panel">加载实体工作台...</div>`;
    loadEntity(root, sc, tid);
  },
  unmount() {
    state.mounted = false;
    if (state.horizonChart) { state.horizonChart.destroy(); state.horizonChart = null; }
  },
};
