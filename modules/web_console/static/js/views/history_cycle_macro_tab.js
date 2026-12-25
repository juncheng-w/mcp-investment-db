// Cycle Lab PoT slice browser & Macro bitemporal PoT series viewer (native SVG charts).
import { apiFetch, escapeHtml } from '../api_client.js';

function fmtNum(v, digits = 2) {
  if (v === null || v === undefined || !Number.isFinite(Number(v))) return '—';
  return Number(v).toLocaleString('en-US', { minimumFractionDigits: 0, maximumFractionDigits: digits });
}
function fmtPct(v) {
  if (v === null || v === undefined || !Number.isFinite(Number(v))) return '—';
  return `${(Number(v) * 100).toFixed(1)}%`;
}
function fmtUsdB(v) {
  if (v === null || v === undefined || !Number.isFinite(Number(v))) return '—';
  return `$${(Number(v) / 1e9).toFixed(2)}B`;
}

function buildLineChartSvg(points, { xKey, yKey, color = '#3b82f6', title = '', yFmt = (v) => v.toFixed(2) }) {
  if (!points || !points.length) return '<div class="hist-muted">暂无序列数据</div>';
  const valid = points.filter((p) => p[yKey] !== null && p[yKey] !== undefined && Number.isFinite(Number(p[yKey])));
  if (!valid.length) return '<div class="hist-muted">暂无有效数值</div>';
  const W = 720, H = 180, P = 46;
  const vals = valid.map((p) => Number(p[yKey]));
  const minV = Math.min(...vals), maxV = Math.max(...vals);
  const pad = (maxV - minV) * 0.08 || 1;
  const lo = minV - pad, hi = maxV + pad;
  const x = (i) => valid.length === 1 ? W / 2 : P + (i / (valid.length - 1)) * (W - P - 18);
  const y = (v) => H - 24 - ((v - lo) / Math.max(1e-9, hi - lo)) * (H - 42);
  const dPath = valid.map((p, i) => `${i === 0 ? 'M' : 'L'}${x(i).toFixed(1)},${y(Number(p[yKey])).toFixed(1)}`).join(' ');
  const ticks = [lo, (lo + hi) / 2, hi].map((tv) => `
    <line x1="${P}" y1="${y(tv).toFixed(1)}" x2="${W - 18}" y2="${y(tv).toFixed(1)}" stroke="#1e293b" />
    <text x="${P - 6}" y="${(y(tv) + 3).toFixed(1)}" text-anchor="end" fill="#64748b" font-size="9">${escapeHtml(yFmt(tv))}</text>
  `).join('');
  const firstLbl = String(valid[0][xKey] || '').slice(0, 10);
  const lastLbl = String(valid[valid.length - 1][xKey] || '').slice(0, 10);
  return `
    <div class="hist-chart-box">
      ${title ? `<div class="hist-muted" style="margin-bottom:6px">${escapeHtml(title)}</div>` : ''}
      <svg viewBox="0 0 ${W} ${H}">
        ${ticks}
        <path d="${dPath}" fill="none" stroke="${escapeHtml(color)}" stroke-width="2" />
        <text x="${P}" y="${H - 6}" fill="#64748b" font-size="9">${escapeHtml(firstLbl)}</text>
        <text x="${W - 18}" y="${H - 6}" text-anchor="end" fill="#64748b" font-size="9">${escapeHtml(lastLbl)}</text>
      </svg>
    </div>
  `;
}

export async function renderCycleLabTab(host, { isStale = () => false } = {}) {
  let reqSeq = 0;
  const overview = await apiFetch('/api/ui/history/cycle-lab/overview');
  if (isStale()) return;
  if (!overview.exists) {
    host.innerHTML = '<div class="hist-panel hist-muted">未检测到 Cycle Lab 实验库（data/_cycle_lab/02_metrics_db/metrics.sqlite）。</div>';
    return;
  }
  const checkpoints = overview.checkpoints || [];
  let asOf = checkpoints[4]?.as_of || checkpoints[checkpoints.length - 1]?.as_of || '2023-04-01';
  let focusTicker = '';

  async function loadSlice() {
    const mySeq = ++reqSeq;
    const qs = new URLSearchParams({ as_of: asOf });
    if (focusTicker) qs.set('ticker', focusTicker);
    const slice = await apiFetch(`/api/ui/history/cycle-lab/slice?${qs.toString()}`);
    if (isStale() || mySeq !== reqSeq) return;
    const cpMeta = checkpoints.find((c) => c.as_of === asOf);
    const rows = slice.rows || [];
    const detail = slice.detail;

    host.innerHTML = `
      <div class="hist-toolbar">
        <div class="hist-toolbar-group">
          <span class="hist-muted">8 个历史检查点：</span>
          ${checkpoints.map((cp) => `<button type="button" class="hist-pill${cp.as_of === asOf ? ' active' : ''}" data-cp-date="${escapeHtml(cp.as_of)}" title="${escapeHtml(cp.description)}">${escapeHtml(cp.checkpoint_id)}</button>`).join('')}
        </div>
        <div class="hist-toolbar-group">
          <label class="hist-muted">自定义 as_of</label>
          <input type="date" class="hist-input" id="cl-asof" value="${escapeHtml(asOf)}" />
          <button type="button" class="btn hist-btn-sm" id="cl-go">穿越查看</button>
        </div>
      </div>
      ${cpMeta ? `<div class="hist-panel" style="padding:10px 14px"><span class="hist-pill static purple">${escapeHtml(cpMeta.polarity)}</span> <strong style="margin-left:6px">${escapeHtml(cpMeta.checkpoint_id)} (${escapeHtml(cpMeta.as_of)})</strong> <span class="hist-muted" style="margin-left:8px">${escapeHtml(cpMeta.description)}</span></div>` : ''}
      <div class="hist-panel">
        <div class="hist-panel-head">
          <h3>Cycle Lab 严格时点切片（as_of = ${escapeHtml(slice.as_of)}，共 ${rows.length} 只标的）</h3>
          <span class="hist-muted">点击任意标的展开 <= ${escapeHtml(slice.as_of)} 的历史股价与毛利率序列</span>
        </div>
        <div class="hist-table-wrap">
          <table class="hist-table">
            <thead><tr><th>Ticker</th><th>最新季报期</th><th>首次申报日</th><th class="hist-num">营收</th><th class="hist-num">毛利率</th><th class="hist-num">营业利润率</th><th class="hist-num">ROIC</th><th class="hist-num">DIO</th><th class="hist-num">CapEx/Dep</th><th class="hist-num">股价</th><th class="hist-num">已屏蔽未来期</th></tr></thead>
            <tbody>${rows.map((r) => `<tr class="clickable${r.ticker === focusTicker ? ' selected' : ''}" data-cl-ticker="${escapeHtml(r.ticker)}">
              <td><strong>${escapeHtml(r.ticker)}</strong></td>
              <td class="hist-mono">${escapeHtml(r.latest_period_end_date || '—')}</td>
              <td class="hist-mono">${escapeHtml(r.latest_filing_date || '—')}</td>
              <td class="hist-num">${escapeHtml(fmtUsdB(r.revenue))}</td>
              <td class="hist-num">${escapeHtml(fmtPct(r.gross_margin))}</td>
              <td class="hist-num">${escapeHtml(fmtPct(r.operating_margin))}</td>
              <td class="hist-num">${escapeHtml(fmtPct(r.roic))}</td>
              <td class="hist-num">${escapeHtml(fmtNum(r.dio, 1))}</td>
              <td class="hist-num">${escapeHtml(fmtNum(r.capex_to_dep, 2))}</td>
              <td class="hist-num">${r.latest_price != null ? `$${escapeHtml(fmtNum(r.latest_price, 2))}` : '—'}<div class="hist-dim">${escapeHtml(r.latest_price_date || '')}</div></td>
              <td class="hist-num"><span class="hist-pill static warn">${escapeHtml(String(r.excluded_future_filed))}</span></td>
            </tr>`).join('')}</tbody>
          </table>
        </div>
      </div>
      ${detail ? `
        <div class="hist-panel">
          <div class="hist-panel-head">
            <h3>${escapeHtml(detail.ticker)} 时点历史曲线（严格 <= ${escapeHtml(detail.as_of)}）</h3>
            <button type="button" class="btn hist-btn-sm" id="cl-close-detail">收起</button>
          </div>
          ${buildLineChartSvg(detail.price_series, { xKey: 'date', yKey: 'close', color: '#10b981', title: '收盘价历史（美元）', yFmt: (v) => `$${v.toFixed(0)}` })}
          ${buildLineChartSvg(detail.quarterly_series, { xKey: 'period_end_date', yKey: 'gross_margin', color: '#3b82f6', title: '季度毛利率走势', yFmt: (v) => `${(v * 100).toFixed(0)}%` })}
          <div class="hist-table-wrap" style="margin-top:10px">
            <table class="hist-table">
              <thead><tr><th>报告期</th><th>首次申报日</th><th class="hist-num">营收</th><th class="hist-num">毛利率</th><th class="hist-num">营业利润率</th><th class="hist-num">FCF</th><th class="hist-num">ROIC</th></tr></thead>
              <tbody>${(detail.quarterly_series || []).slice().reverse().slice(0, 12).map((q) => `<tr>
                <td class="hist-mono">${escapeHtml(q.period_end_date || '')}</td>
                <td class="hist-mono">${escapeHtml(q.effective_first_filing_date || '')}</td>
                <td class="hist-num">${escapeHtml(fmtUsdB(q.revenue))}</td>
                <td class="hist-num">${escapeHtml(fmtPct(q.gross_margin))}</td>
                <td class="hist-num">${escapeHtml(fmtPct(q.operating_margin))}</td>
                <td class="hist-num">${escapeHtml(fmtUsdB(q.fcf_standard))}</td>
                <td class="hist-num">${escapeHtml(fmtPct(q.roic))}</td>
              </tr>`).join('')}</tbody>
            </table>
          </div>
        </div>
      ` : ''}
      ${(overview.audits || []).length ? `<div class="hist-panel"><div class="hist-panel-head"><h3>隔离审计记录</h3></div><div class="hist-pills">${overview.audits.map((a) => `<span class="hist-pill static ${a.status === 'ok' ? 'ok' : 'warn'}">${escapeHtml(a.name)} · ${escapeHtml(a.status || '?')} · 泄露 ${escapeHtml(String(a.leak_count ?? 0))}</span>`).join('')}</div></div>` : ''}
    `;

    host.querySelectorAll('[data-cp-date]').forEach((b) => b.addEventListener('click', () => { asOf = b.dataset.cpDate; loadSlice(); }));
    host.querySelector('#cl-go').addEventListener('click', () => { const v = host.querySelector('#cl-asof').value; if (v) { asOf = v; loadSlice(); } });
    host.querySelectorAll('[data-cl-ticker]').forEach((tr) => tr.addEventListener('click', () => { focusTicker = tr.dataset.clTicker; loadSlice(); }));
    host.querySelector('#cl-close-detail')?.addEventListener('click', () => { focusTicker = ''; loadSlice(); });
  }

  await loadSlice();
}

function domainPill(domain) {
  if (domain === 'world') return '<span class="hist-pill static ok">world</span>';
  if (domain === 'market') return '<span class="hist-pill static" style="border-color:var(--blue);color:var(--blue-text);background:var(--blue-soft)">market</span>';
  if (domain === 'mixed') return '<span class="hist-pill static purple">mixed</span>';
  return '';
}

function stageLabel(s) {
  if (!s || !s.derivation_stage) return '';
  if (s.derivation_stage === 'observed') return 'observed';
  return `${s.derivation_stage}(${s.computation_site === 'local' ? 'local' : 'ext'})`;
}

export async function renderMacroTab(host, { isStale = () => false } = {}) {
  let reqSeq = 0;
  let asOf = new Date().toISOString().slice(0, 10);
  let selectedId = '';

  async function loadAll() {
    const mySeq = ++reqSeq;
    const summary = await apiFetch(`/api/ui/history/macro/series?as_of=${encodeURIComponent(asOf)}`);
    if (isStale() || mySeq !== reqSeq) return;
    if (!summary.exists) {
      host.innerHTML = '<div class="hist-panel hist-muted">未检测到 macro_series.sqlite。</div>';
      return;
    }
    const list = summary.series || [];
    if (!selectedId && list.length) selectedId = list[0].canonical_id;
    const detail = selectedId
      ? await apiFetch(`/api/ui/history/macro/points?id=${encodeURIComponent(selectedId)}&as_of=${encodeURIComponent(asOf)}`)
      : null;
    if (isStale() || mySeq !== reqSeq) return;

    host.innerHTML = `
      <div class="hist-toolbar">
        <div class="hist-toolbar-group">
          <strong style="font-size:13px">宏观双时态序列（vintage_date &lt;= as_of）</strong>
          <span class="hist-muted">共 ${list.length} 条序列</span>
        </div>
        <div class="hist-toolbar-group">
          <label class="hist-muted">as_of 时点</label>
          <input type="date" class="hist-input" id="mc-asof" value="${escapeHtml(asOf)}" />
          <button type="button" class="btn hist-btn-sm" id="mc-go">应用时点</button>
          <button type="button" class="hist-pill" data-mc-preset="2020-03-31">2020-03</button>
          <button type="button" class="hist-pill" data-mc-preset="2022-09-30">2022-09</button>
          <button type="button" class="hist-pill" data-mc-preset="${escapeHtml(new Date().toISOString().slice(0, 10))}">最新</button>
        </div>
      </div>
      <div class="hist-split">
        <div class="hist-panel" style="padding:10px">
          <div class="hist-series-list">
            ${list.map((s) => `<div class="hist-series-card${s.canonical_id === selectedId ? ' active' : ''}" data-mc-id="${escapeHtml(s.canonical_id)}">
              <div class="hist-series-top">
                <span class="hist-series-title">${escapeHtml(s.title)}</span>
                <span class="hist-series-val">${s.latest_value != null ? escapeHtml(fmtNum(s.latest_value, 2)) : '—'}</span>
              </div>
              <div class="hist-dim" style="display:flex;justify-content:space-between;align-items:center;margin-top:4px;gap:4px">
                <span style="display:inline-flex;gap:4px;align-items:center">${domainPill(s.epistemic_domain)}<span>${escapeHtml(stageLabel(s))}</span>${s.tradable ? '<span class="hist-pill static warn" style="padding:0 5px">tradable</span>' : ''}</span>
                <span class="${s.stale ? 'hist-pill static err' : ''}" style="${s.stale ? 'padding:0 5px' : ''}">${escapeHtml(s.latest_obs_date || '无数据')}${s.stale ? ' 超期' : ''}</span>
              </div>
              <div class="hist-dim" style="margin-top:2px">${escapeHtml(s.canonical_id)} · ${escapeHtml(s.frequency)} · 行 ${escapeHtml(String(s.total_rows))} · 修订 ${escapeHtml(String(s.revision_rows))}</div>
            </div>`).join('')}
          </div>
        </div>
        <div class="hist-panel">
          ${detail && detail.series ? `
            <div class="hist-panel-head">
              <h3>${escapeHtml(detail.series.title)} <span class="hist-dim">${escapeHtml(detail.series.canonical_id)}</span></h3>
              <div class="hist-pills">
                ${domainPill(detail.series.epistemic_domain)}
                <span class="hist-pill static">${escapeHtml(stageLabel(detail.series))}</span>
                ${detail.series.tradable ? '<span class="hist-pill static warn">tradable</span>' : ''}
                <span class="hist-pill static">${escapeHtml(detail.series.unit)} · ${escapeHtml(detail.series.category)}</span>
              </div>
            </div>
            ${detail.series.proxy_note ? `<div class="hist-dim" style="margin-bottom:8px;padding:6px 10px;border-radius:6px;background:var(--amber-soft);border:1px solid var(--amber-border);color:var(--amber-light)">代理口径提示：${escapeHtml(detail.series.proxy_note)}</div>` : ''}
            <div class="hist-kpis">
              <div class="hist-kpi"><div class="hist-kpi-label">最新值</div><div class="hist-kpi-val">${escapeHtml(fmtNum(detail.stats?.latest, 3))}</div></div>
              <div class="hist-kpi"><div class="hist-kpi-label">区间最小</div><div class="hist-kpi-val">${escapeHtml(fmtNum(detail.stats?.min, 3))}</div></div>
              <div class="hist-kpi"><div class="hist-kpi-label">区间最大</div><div class="hist-kpi-val">${escapeHtml(fmtNum(detail.stats?.max, 3))}</div></div>
              <div class="hist-kpi"><div class="hist-kpi-label">有效观测 / 修订</div><div class="hist-kpi-val">${escapeHtml(`${detail.stats?.count ?? 0} / ${detail.stats?.revision_rows ?? 0}`)}</div></div>
            </div>
            ${buildLineChartSvg(detail.chart_points, { xKey: 'obs_date', yKey: 'value', color: '#a855f7', title: `双时态历史走势（as_of <= ${detail.as_of}）`, yFmt: (v) => fmtNum(v, 2) })}
            <div class="hist-table-wrap" style="margin-top:10px;max-height:280px;overflow-y:auto">
              <table class="hist-table">
                <thead><tr><th>obs_date</th><th>vintage_date</th><th class="hist-num">数值</th><th>来源</th><th>精度</th></tr></thead>
                <tbody>${(detail.recent_rows || []).map((r) => `<tr>
                  <td class="hist-mono">${escapeHtml(r.obs_date)}</td>
                  <td class="hist-mono">${escapeHtml(r.vintage_date)}</td>
                  <td class="hist-num">${escapeHtml(fmtNum(r.value, 4))}</td>
                  <td class="hist-mono">${escapeHtml(r.source_provider || '')}</td>
                  <td class="hist-dim">${escapeHtml(r.vintage_precision || '')}</td>
                </tr>`).join('')}</tbody>
              </table>
            </div>
          ` : '<div class="hist-muted">请选择左侧序列查看双时态历史。</div>'}
        </div>
      </div>
    `;

    host.querySelector('#mc-go').addEventListener('click', () => { const v = host.querySelector('#mc-asof').value; if (v) { asOf = v; loadAll(); } });
    host.querySelectorAll('[data-mc-preset]').forEach((b) => b.addEventListener('click', () => { asOf = b.dataset.mcPreset; loadAll(); }));
    host.querySelectorAll('[data-mc-id]').forEach((el) => el.addEventListener('click', () => { selectedId = el.dataset.mcId; loadAll(); }));
  }

  await loadAll();
}
