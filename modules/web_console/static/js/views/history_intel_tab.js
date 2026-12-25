// Intel Hub tab: DB selector, rolling EWMA heatmap + SVG trend, facts/raw audit, emerging registry.
import { apiFetch, escapeHtml, showToast } from '../api_client.js';
import { closeHistoryModal, openBackfillModal, openManualIngestModal } from './history_modals.js';

let hostEl = null;
let dbs = [];
let availableSources = [];
let currentDbId = 'live';
let selectedMonth = null; // null = auto-select latest month on DB load; '' = explicit "all months"
let selectedSlug = '';
let selectedLayer = 'track';
let itemTab = 'facts';
let rawStatus = '';
let sourceFilter = '';
let keyword = '';
let boardData = null;
let onJobStartedCb = null;
let outerIsStale = () => !hostEl;
let reloadSeq = 0;
let itemsSeq = 0;
let emergingSeq = 0;

export function unmountIntelTab() {
  reloadSeq++;
  itemsSeq++;
  emergingSeq++;
  closeHistoryModal();
  hostEl = null;
}

function safeHref(url) {
  const s = String(url || '').trim();
  return /^https?:\/\//i.test(s) ? s : '';
}

function tierClass(tier, gap) {
  const map = { S: 'hm-s', A: 'hm-a', B: 'hm-b', C: 'hm-c', 'Risk-Alert': 'hm-risk', Watch: 'hm-watch' };
  return `${map[tier] || 'hm-watch'}${gap ? ' hm-gap' : ''}`;
}

function buildEwmaSvg(row, months) {
  if (!row || !months.length) return '';
  const pts = months.map((m, i) => ({ m, i, c: row.cells?.[m] })).filter((x) => x.c);
  if (!pts.length) return '<div class="hist-muted">暂无滚动序列</div>';
  const W = 680, H = 138, P = 28;
  const vals = pts.flatMap((p) => [p.c.ewma_net, p.c.raw_net].filter((v) => v != null && Number.isFinite(Number(v))).map(Number));
  const minV = Math.min(-20, ...vals), maxV = Math.max(40, ...vals);
  const span = Math.max(1, maxV - minV);
  const x = (idx) => pts.length === 1 ? W / 2 : P + (idx / (pts.length - 1)) * (W - P * 2);
  const y = (v) => H - 22 - ((v - minV) / span) * (H - 36);
  const line = pts.map((p, k) => `${k === 0 ? 'M' : 'L'}${x(k).toFixed(1)},${y(p.c.ewma_net).toFixed(1)}`).join(' ');
  const y0 = y(0).toFixed(1);
  const dots = pts.map((p, k) => {
    const cx = x(k).toFixed(1), cy = y(p.c.ewma_net).toFixed(1);
    const lbl = escapeHtml(`${p.m}: EWMA ${p.c.ewma_net} (${p.c.ewma_tier})${p.c.coverage_gap ? ' [gap]' : ''}`);
    return `<circle cx="${cx}" cy="${cy}" r="3.5" fill="${p.c.ewma_tier === 'Risk-Alert' ? '#ef4444' : '#3b82f6'}"><title>${lbl}</title></circle>
      <text x="${cx}" y="${H - 6}" text-anchor="middle" fill="#64748b" font-size="9">${escapeHtml(p.m.slice(2))}</text>`;
  }).join('');
  return `
    <div class="hist-chart-box">
      <div class="hist-muted" style="margin-bottom:4px">
        <strong>${escapeHtml(row.label_zh)}</strong>（${escapeHtml(row.wind_slug)}）EWMA Net 趋势 · 最新 ${escapeHtml(String(row.latest?.ewma_net ?? '—'))} (${escapeHtml(row.latest?.ewma_tier || '—')})
      </div>
      <svg viewBox="0 0 ${W} ${H}">
        <line x1="${P}" y1="${y0}" x2="${W - P}" y2="${y0}" stroke="#334155" stroke-dasharray="3,3" />
        <text x="4" y="${Number(y0) + 3}" fill="#64748b" font-size="9">0</text>
        <path d="${line}" fill="none" stroke="#3b82f6" stroke-width="2" />
        ${dots}
      </svg>
    </div>
  `;
}

function renderMatrixHtml(data) {
  if (!data || !data.exists) return '<div class="hist-panel hist-muted">当前情报库文件尚不存在。</div>';
  if (data.has_rolling && (data.rolling_tracks?.length || data.rolling_exogenous?.length)) {
    const months = data.rolling_months || [];
    const renderSection = (title, rows) => {
      if (!rows.length) return '';
      const head = months.map((m) => `<th style="text-align:center">${escapeHtml(m.slice(2))}</th>`).join('');
      const body = rows.map((r) => {
        const tds = months.map((m) => {
          const c = r.cells?.[m];
          if (!c) return '<td class="hist-dim" style="text-align:center">—</td>';
          const sel = (r.wind_slug === selectedSlug && m === selectedMonth) ? ' selected' : '';
          return `<td><div class="hm-cell ${tierClass(c.ewma_tier, c.coverage_gap)}${sel}" data-hm-slug="${escapeHtml(r.wind_slug)}" data-hm-layer="${escapeHtml(r.entity_layer)}" data-hm-month="${escapeHtml(m)}" title="${escapeHtml(`${m} | EWMA=${c.ewma_net} TW=${c.ewma_tw} HW=${c.ewma_hw} Tier=${c.ewma_tier}${c.coverage_gap ? ' (coverage gap)' : ''}`)}">${escapeHtml(c.ewma_tier)}<br/>${escapeHtml(String(c.ewma_net))}</div></td>`;
        }).join('');
        return `<tr><td style="white-space:nowrap"><strong>${escapeHtml(r.label_zh)}</strong><div class="hist-dim">${escapeHtml(r.wind_slug)}</div></td>${tds}</tr>`;
      }).join('');
      return `<div class="hist-muted" style="margin:8px 0 4px;font-weight:600">${escapeHtml(title)}</div><div class="hist-table-wrap"><table class="hist-table"><thead><tr><th>赛道 / 雷达</th>${head}</tr></thead><tbody>${body}</tbody></table></div>`;
    };
    const focusRow = [...(data.rolling_tracks || []), ...(data.rolling_exogenous || [])].find((r) => r.wind_slug === selectedSlug)
      || data.rolling_tracks?.[0] || data.rolling_exogenous?.[0];
    return `
      <div class="hist-panel">
        <div class="hist-panel-head">
          <h3>滚动风向热力矩阵（点击单元格钻取对应月份证据）</h3>
          <span class="hist-muted">虚线格 = coverage gap（纯衰减）</span>
        </div>
        ${renderSection('可投资赛道 (Track)', data.rolling_tracks || [])}
        ${renderSection('外生雷达 (Exogenous)', data.rolling_exogenous || [])}
        ${focusRow ? buildEwmaSvg(focusRow, months) : ''}
      </div>
    `;
  }
  const mt = [...(data.monthly_tracks || []), ...(data.monthly_exogenous || [])];
  if (!mt.length) {
    return '<div class="hist-panel hist-muted">该库暂无 rolling_wind_state 或当月 atomic_facts 汇总，可在下方直接浏览原文与事实。</div>';
  }
  return `
    <div class="hist-panel">
      <div class="hist-panel-head">
        <h3>单月事实聚合看板（${escapeHtml(data.selected_month || '—')}）</h3>
        <span class="hist-muted">此库尚未生成滚动 EWMA，已自动展示当月事实计数；点击行筛选明细</span>
      </div>
      <div class="hist-table-wrap">
        <table class="hist-table">
          <thead><tr><th>层级</th><th>赛道 / 雷达</th><th class="hist-num">顺风</th><th class="hist-num">逆风</th><th class="hist-num">中性</th><th class="hist-num">总计</th><th class="hist-num">独立源</th></tr></thead>
          <tbody>
            ${mt.map((r) => `<tr class="clickable${r.wind_slug === selectedSlug ? ' selected' : ''}" data-hm-slug="${escapeHtml(r.wind_slug)}" data-hm-layer="${escapeHtml(r.entity_layer)}" data-hm-month="${escapeHtml(data.selected_month || '')}">
              <td><span class="hist-pill static">${escapeHtml(r.entity_layer)}</span></td>
              <td><strong>${escapeHtml(r.label_zh)}</strong> <span class="hist-dim">${escapeHtml(r.wind_slug)}</span></td>
              <td class="hist-num" style="color:var(--green-light)">${r.tailwind_count}</td>
              <td class="hist-num" style="color:var(--red-light)">${r.headwind_count}</td>
              <td class="hist-num">${r.neutral_count}</td>
              <td class="hist-num"><strong>${r.total_count}</strong></td>
              <td class="hist-num">${r.source_count}</td>
            </tr>`).join('')}
          </tbody>
        </table>
      </div>
    </div>
  `;
}

function renderItemsTableHtml(res) {
  const items = res.items || [];
  if (!items.length) return '<div class="hist-muted" style="padding:12px 0">无匹配记录。</div>';
  if (res.tab === 'raw') {
    const tone = { extracted: 'ok', pending: 'warn', discarded: '', rejected: 'err' };
    return `<div class="hist-table-wrap"><table class="hist-table">
      <thead><tr><th>日期</th><th>状态</th><th>来源</th><th>标题 / 摘要</th><th>丢弃或拒绝原因</th></tr></thead>
      <tbody>${items.map((it) => {
        const href = safeHref(it.url);
        const titleHtml = href ? `<a class="hist-link" href="${escapeHtml(href)}" target="_blank" rel="noopener noreferrer">${escapeHtml(it.title)}</a>` : escapeHtml(it.title);
        return `<tr>
          <td class="hist-mono" style="white-space:nowrap">${escapeHtml(it.published_at || '')}</td>
          <td><span class="hist-pill static ${tone[it.triage_status] || ''}">${escapeHtml(it.triage_status || '')}</span></td>
          <td class="hist-mono">${escapeHtml(it.source_provider || '')} <span class="hist-dim">(${escapeHtml(it.source_grade || '')})</span></td>
          <td><div><strong>${titleHtml}</strong></div><div class="hist-dim">${escapeHtml(it.excerpt || '')}</div></td>
          <td class="hist-muted">${escapeHtml(it.discard_reason || '—')}</td>
        </tr>`;
      }).join('')}</tbody>
    </table></div>`;
  }
  const dirTone = { tailwind: 'ok', headwind: 'err', neutral: '' };
  return `<div class="hist-table-wrap"><table class="hist-table">
    <thead><tr><th>日期</th><th>层级 / 赛道</th><th>方向 / 维度</th><th>事实摘要与原文</th><th>来源</th></tr></thead>
    <tbody>${items.map((it) => {
      const href = safeHref(it.url);
      const link = href ? ` <a class="hist-link" href="${escapeHtml(href)}" target="_blank" rel="noopener noreferrer">[原文]</a>` : '';
      const em = it.emerging_theme_tag ? ` <span class="hist-pill static purple">${escapeHtml(it.emerging_theme_tag)}</span>` : '';
      return `<tr>
        <td class="hist-mono" style="white-space:nowrap">${escapeHtml(it.published_at || '')}</td>
        <td><div class="hist-mono">${escapeHtml(it.wind_slug || '')}</div><div class="hist-dim">${escapeHtml(it.entity_layer || '')} · ${escapeHtml(it.materiality_tier || '')}${em}</div></td>
        <td><span class="hist-pill static ${dirTone[it.direction_for_wind] || ''}">${escapeHtml(it.direction_for_wind || '')}</span><div class="hist-dim">${escapeHtml(it.signal_dimension || '')}</div></td>
        <td><div>${escapeHtml(it.one_line_fact || '')}${link}</div>${it.raw_title ? `<div class="hist-dim">${escapeHtml(it.raw_title)}</div>` : ''}</td>
        <td class="hist-mono">${escapeHtml(it.source_provider || '')} (${escapeHtml(it.source_grade || '')})</td>
      </tr>`;
    }).join('')}</tbody>
  </table></div>`;
}

async function refreshItemsPanel() {
  if (!hostEl || outerIsStale()) return;
  const slot = hostEl.querySelector('#hi-items-slot');
  if (!slot) return;
  const mySeq = ++itemsSeq;
  const qs = new URLSearchParams({ db_id: currentDbId, tab: itemTab, limit: '80' });
  if (selectedSlug && itemTab === 'facts') qs.set('slug', selectedSlug);
  if (selectedMonth) {
    qs.set('start_date', `${selectedMonth}-01`);
    const [y, m] = selectedMonth.split('-').map(Number);
    const last = new Date(Date.UTC(y, m, 0)).getUTCDate();
    qs.set('end_date', `${selectedMonth}-${String(last).padStart(2, '0')}`);
  }
  if (rawStatus && itemTab === 'raw') qs.set('status', rawStatus);
  if (sourceFilter) qs.set('source', sourceFilter);
  if (keyword) qs.set('q', keyword);
  slot.innerHTML = '<div class="hist-muted">加载明细中...</div>';
  const res = await apiFetch(`/api/ui/history/intel/items?${qs.toString()}`);
  if (!hostEl || outerIsStale() || mySeq !== itemsSeq) return;
  const stCounts = res.facets?.statuses || {};
  const srcs = Object.keys(res.facets?.sources || {});
  const statusPills = itemTab === 'raw'
    ? ['', 'extracted', 'pending', 'discarded', 'rejected'].map((st) => {
        const cnt = st ? (stCounts[st] || 0) : Object.values(stCounts).reduce((a, b) => a + b, 0);
        return `<button type="button" class="hist-pill${rawStatus === st ? ' active' : ''}" data-raw-st="${escapeHtml(st)}">${escapeHtml(st || '全部')} (${cnt})</button>`;
      }).join('')
    : '';
  slot.innerHTML = `
    <div class="hist-toolbar" style="margin-bottom:8px;padding:8px 10px">
      <div class="hist-toolbar-group">
        <button type="button" class="hist-pill${itemTab === 'facts' ? ' active' : ''}" data-it-tab="facts">已抽取事实</button>
        <button type="button" class="hist-pill${itemTab === 'raw' ? ' active' : ''}" data-it-tab="raw">原始条目 (含丢弃/拒绝)</button>
        ${statusPills}
        ${selectedSlug && itemTab === 'facts' ? `<button type="button" class="hist-pill active" id="hi-clear-slug">赛道: ${escapeHtml(selectedSlug)} ✕</button>` : ''}
      </div>
      <div class="hist-toolbar-group">
        <select class="hist-select" id="hi-src-sel">
          <option value="">全部来源</option>
          ${srcs.map((s) => `<option value="${escapeHtml(s)}"${sourceFilter === s ? ' selected' : ''}>${escapeHtml(s)}</option>`).join('')}
        </select>
        <input class="hist-input" id="hi-kw" placeholder="搜索关键词..." value="${escapeHtml(keyword)}" style="width:150px" />
        <button type="button" class="btn hist-btn-sm" id="hi-kw-go">筛选</button>
        <span class="hist-muted">共 ${escapeHtml(String(res.total || 0))} 条</span>
      </div>
    </div>
    ${renderItemsTableHtml(res)}
  `;
  slot.querySelectorAll('[data-it-tab]').forEach((b) => b.addEventListener('click', () => { itemTab = b.dataset.itTab; refreshItemsPanel(); }));
  slot.querySelectorAll('[data-raw-st]').forEach((b) => b.addEventListener('click', () => { rawStatus = b.dataset.rawSt; refreshItemsPanel(); }));
  slot.querySelector('#hi-clear-slug')?.addEventListener('click', () => { selectedSlug = ''; refreshItemsPanel(); });
  slot.querySelector('#hi-src-sel')?.addEventListener('change', (e) => { sourceFilter = e.target.value; refreshItemsPanel(); });
  slot.querySelector('#hi-kw-go')?.addEventListener('click', () => { keyword = slot.querySelector('#hi-kw').value.trim(); refreshItemsPanel(); });
  slot.querySelector('#hi-kw')?.addEventListener('keydown', (e) => { if (e.key === 'Enter') { keyword = e.target.value.trim(); refreshItemsPanel(); } });
}

async function refreshEmergingPanel() {
  if (!hostEl || outerIsStale()) return;
  const slot = hostEl.querySelector('#hi-emerging-slot');
  if (!slot) return;
  const mySeq = ++emergingSeq;
  const res = await apiFetch(`/api/ui/history/intel/emerging?db_id=${encodeURIComponent(currentDbId)}`);
  if (!hostEl || outerIsStale() || mySeq !== emergingSeq) return;
  const entries = res.entries || [];
  const tracks = res.tracks || [];
  if (!res.has_table || !entries.length) {
    slot.innerHTML = `<div class="hist-muted">${res.has_table ? '当前库暂无新兴候选主题。' : '当前库尚无 emerging_theme_registry 表（进行写操作时将自动初始化）。'}</div>`;
    return;
  }
  const trackOpts = tracks.map((t) => `<option value="${escapeHtml(t.slug)}">${escapeHtml(t.label_zh)}</option>`).join('');
  slot.innerHTML = `<div class="hist-table-wrap"><table class="hist-table">
    <thead><tr><th>主标签 / 名称</th><th>状态</th><th>别名</th><th>出现月份</th><th class="hist-num">命中事实</th><th>Owner 管理操作</th></tr></thead>
    <tbody>${entries.map((e) => {
      const tone = e.status === 'promoted' ? 'ok' : (e.status === 'dismissed' ? 'err' : 'warn');
      return `<tr>
        <td><strong class="hist-mono">${escapeHtml(e.canonical_tag)}</strong><div class="hist-dim">${escapeHtml(e.display_label || '')}</div></td>
        <td><span class="hist-pill static ${tone}">${escapeHtml(e.status)}</span>${e.promoted_track_slug ? `<div class="hist-dim">→ ${escapeHtml(e.promoted_track_slug)}</div>` : ''}</td>
        <td class="hist-mono">${escapeHtml((e.aliases || []).join(', ') || '—')}</td>
        <td class="hist-mono">${escapeHtml((e.seen_months || []).join(', ') || '—')}</td>
        <td class="hist-num">${escapeHtml(String(e.fact_count || 0))}</td>
        <td>
          <div style="display:flex;flex-wrap:wrap;gap:4px;align-items:center">
            <input class="hist-input" data-alias-for="${escapeHtml(e.canonical_tag)}" placeholder="输入别名..." style="width:105px;padding:3px 6px" />
            <button type="button" class="btn hist-btn-sm" data-merge-btn="${escapeHtml(e.canonical_tag)}">合并别名</button>
            <select class="hist-select" data-track-for="${escapeHtml(e.canonical_tag)}" style="padding:3px 5px;max-width:130px">${trackOpts}</select>
            <button type="button" class="btn hist-btn-sm hist-btn-ok" data-status-btn="${escapeHtml(e.canonical_tag)}" data-new-status="promoted">转正</button>
            <button type="button" class="btn hist-btn-sm hist-btn-danger" data-status-btn="${escapeHtml(e.canonical_tag)}" data-new-status="dismissed">忽略</button>
            ${e.status !== 'candidate' ? `<button type="button" class="btn hist-btn-sm" data-status-btn="${escapeHtml(e.canonical_tag)}" data-new-status="candidate">恢复</button>` : ''}
          </div>
        </td>
      </tr>`;
    }).join('')}</tbody>
  </table></div>`;
  slot.querySelectorAll('[data-merge-btn]').forEach((btn) => btn.addEventListener('click', async () => {
    const canon = btn.dataset.mergeBtn;
    const aliasInput = slot.querySelector(`[data-alias-for="${CSS.escape(canon)}"]`);
    const alias = aliasInput?.value.trim();
    if (!alias) { showToast('请输入待合并的别名', 'err'); return; }
    try {
      await apiFetch('/api/ui/history/intel/emerging/alias', {
        method: 'POST', body: JSON.stringify({ db_id: currentDbId, canonical_tag: canon, alias_tag: alias }),
      });
      showToast(`已将 ${alias} 合并到 ${canon}`, 'ok');
      await refreshEmergingPanel();
    } catch (err) { showToast(`合并失败：${err.message || err}`, 'err'); }
  }));
  slot.querySelectorAll('[data-status-btn]').forEach((btn) => btn.addEventListener('click', async () => {
    const canon = btn.dataset.statusBtn;
    const status = btn.dataset.newStatus;
    const trackSel = slot.querySelector(`[data-track-for="${CSS.escape(canon)}"]`);
    try {
      await apiFetch('/api/ui/history/intel/emerging/status', {
        method: 'POST',
        body: JSON.stringify({
          db_id: currentDbId, canonical_tag: canon, status,
          promoted_track_slug: status === 'promoted' ? (trackSel?.value || null) : null,
        }),
      });
      showToast(`${canon} 已更新为 ${status}`, 'ok');
      await refreshEmergingPanel();
    } catch (err) { showToast(`更新失败：${err.message || err}`, 'err'); }
  }));
}

async function reloadAllForDb() {
  if (!hostEl || outerIsStale()) return;
  const mySeq = ++reloadSeq;
  const qs = new URLSearchParams({ db_id: currentDbId });
  if (selectedMonth) qs.set('month', selectedMonth);
  const nextBoard = await apiFetch(`/api/ui/history/intel/board?${qs.toString()}`);
  if (!hostEl || outerIsStale() || mySeq !== reloadSeq) return;
  boardData = nextBoard;
  if (selectedMonth === null && boardData.selected_month) selectedMonth = boardData.selected_month;
  const curDb = dbs.find((d) => d.db_id === currentDbId) || dbs[0];
  const months = boardData.months || [];
  hostEl.innerHTML = `
    <div class="hist-toolbar">
      <div class="hist-toolbar-group">
        <label class="hist-muted">情报库</label>
        <select class="hist-select" id="hi-db-sel">
          ${dbs.map((d) => `<option value="${escapeHtml(d.db_id)}"${d.db_id === currentDbId ? ' selected' : ''}>${escapeHtml(d.label)} · 原文 ${d.raw_count} / 事实 ${d.fact_count}</option>`).join('')}
        </select>
        <label class="hist-muted">月份</label>
        <select class="hist-select" id="hi-month-sel">
          <option value=""${selectedMonth === '' ? ' selected' : ''}>全部月份</option>
          ${months.slice().reverse().map((m) => `<option value="${escapeHtml(m)}"${selectedMonth === m ? ' selected' : ''}>${escapeHtml(m)}</option>`).join('')}
        </select>
        <span class="hist-pill static ${curDb?.is_lab ? 'purple' : 'ok'}">${curDb?.is_lab ? '隔离实验库' : '实盘库'}</span>
      </div>
      <div class="hist-toolbar-group">
        <button type="button" class="btn hist-btn-sm" id="hi-manual-btn">+ 手工入库</button>
        <button type="button" class="btn hist-btn-sm hist-btn-ok" id="hi-backfill-btn">按月补采 / 重算</button>
        <button type="button" class="btn hist-btn-sm" id="hi-refresh-btn">刷新</button>
      </div>
    </div>
    <div class="hist-kpis">
      <div class="hist-kpi"><div class="hist-kpi-label">原始条目</div><div class="hist-kpi-val">${escapeHtml(String(curDb?.raw_count ?? 0))}</div></div>
      <div class="hist-kpi"><div class="hist-kpi-label">原子事实</div><div class="hist-kpi-val">${escapeHtml(String(curDb?.fact_count ?? 0))}</div></div>
      <div class="hist-kpi"><div class="hist-kpi-label">新兴主题</div><div class="hist-kpi-val">${escapeHtml(String(curDb?.emerging_count ?? 0))}</div></div>
      <div class="hist-kpi"><div class="hist-kpi-label">滚动月份数</div><div class="hist-kpi-val">${escapeHtml(String(curDb?.rolling_months?.length ?? 0))}</div></div>
      <div class="hist-kpi"><div class="hist-kpi-label">时间跨度</div><div class="hist-kpi-val" style="font-size:13px;padding-top:4px">${escapeHtml(curDb?.min_date ? `${curDb.min_date.slice(0,7)} ~ ${(curDb.max_date || '').slice(0,7)}` : '—')}</div></div>
    </div>
    <div id="hi-matrix-slot">${renderMatrixHtml(boardData)}</div>
    <div class="hist-panel">
      <div class="hist-panel-head"><h3>事实明细与原文审阅</h3></div>
      <div id="hi-items-slot"></div>
    </div>
    <div class="hist-panel">
      <div class="hist-panel-head"><h3>新兴主题注册表 (emerging_theme_registry)</h3></div>
      <div id="hi-emerging-slot"></div>
    </div>
  `;
  hostEl.querySelector('#hi-db-sel').addEventListener('change', (e) => {
    currentDbId = e.target.value;
    selectedMonth = null;
    selectedSlug = '';
    itemTab = 'facts';
    rawStatus = '';
    sourceFilter = '';
    keyword = '';
    reloadAllForDb();
  });
  hostEl.querySelector('#hi-month-sel').addEventListener('change', (e) => {
    selectedMonth = e.target.value;
    reloadAllForDb();
  });
  hostEl.querySelector('#hi-refresh-btn').addEventListener('click', async () => {
    await loadDbList();
    await reloadAllForDb();
  });
  hostEl.querySelector('#hi-manual-btn').addEventListener('click', () => openManualIngestModal({
    dbId: currentDbId, dbLabel: curDb?.label, defaultDate: selectedMonth ? `${selectedMonth}-15` : new Date().toISOString().slice(0, 10),
    onSuccess: async () => { await loadDbList(); await reloadAllForDb(); },
  }));
  hostEl.querySelector('#hi-backfill-btn').addEventListener('click', () => openBackfillModal({
    dbId: currentDbId, dbLabel: curDb?.label, availableSources, defaultMonth: selectedMonth || new Date().toISOString().slice(0, 7),
    onSubmitted: (job) => { if (typeof onJobStartedCb === 'function') onJobStartedCb(job); },
  }));
  bindMatrixClicks();
  await Promise.all([refreshItemsPanel(), refreshEmergingPanel()]);
}

function bindMatrixClicks() {
  if (!hostEl) return;
  hostEl.querySelectorAll('[data-hm-slug]').forEach((el) => el.addEventListener('click', () => {
    selectedSlug = el.dataset.hmSlug; selectedLayer = el.dataset.hmLayer || 'track';
    if (el.dataset.hmMonth) {
      selectedMonth = el.dataset.hmMonth;
      const mSel = hostEl.querySelector('#hi-month-sel');
      if (mSel) mSel.value = selectedMonth;
    }
    itemTab = 'facts';
    hostEl.querySelector('#hi-matrix-slot').innerHTML = renderMatrixHtml(boardData);
    bindMatrixClicks();
    refreshItemsPanel();
  }));
}

async function loadDbList() {
  const meta = await apiFetch('/api/ui/history/intel/dbs');
  dbs = meta.databases || [];
  availableSources = meta.available_sources || [];
  if (!dbs.some((d) => d.db_id === currentDbId) && dbs.length) currentDbId = dbs[0].db_id;
}

export async function renderIntelTab(host, { onJobStarted, isStale } = {}) {
  hostEl = host;
  onJobStartedCb = onJobStarted || null;
  outerIsStale = typeof isStale === 'function' ? isStale : (() => !hostEl);
  await loadDbList();
  if (outerIsStale()) return;
  await reloadAllForDb();
}
