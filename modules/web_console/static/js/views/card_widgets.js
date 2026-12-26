// Registry-driven declarative Live Card widget renderers (RFC-015, strictly XSS-safe).
import { escapeHtml } from '../api_client.js';

function fmtMetricVal(val, format) {
  if (val === null || val === undefined || Number.isNaN(Number(val))) return '—';
  const n = Number(val);
  if (format === 'pct') return `${n >= 0 ? '+' : ''}${(n * 100).toFixed(2)}%`;
  if (format === 'bps') return `${(n * 10000).toFixed(0)}bp`;
  if (format === 'price') return `$${n.toLocaleString('en-US', { maximumFractionDigits: 2 })}`;
  if (format === 'ratio') return `${n.toFixed(2)}x`;
  return Math.abs(n) >= 100 ? n.toLocaleString('en-US', { maximumFractionDigits: 2 }) : n.toFixed(4).replace(/\.?0+$/, '');
}

function fmtInlineMd(raw) {
  let s = escapeHtml(raw);
  s = s.replace(/\*\*([^*]+)\*\*/g, '<strong>$1</strong>');
  s = s.replace(/`([^`]+)`/g, '<code>$1</code>');
  return s;
}

export function renderSafeMarkdown(text) {
  const lines = String(text || '').split(/\r?\n/);
  const out = [];
  let inList = false;
  const closeList = () => { if (inList) { out.push('</ul>'); inList = false; } };
  for (const rawLine of lines) {
    const line = rawLine.trimEnd();
    if (!line.trim()) { closeList(); continue; }
    if (line.startsWith('### ')) { closeList(); out.push(`<h4>${fmtInlineMd(line.slice(4))}</h4>`); continue; }
    if (line.startsWith('## ')) { closeList(); out.push(`<h3>${fmtInlineMd(line.slice(3))}</h3>`); continue; }
    if (line.startsWith('# ')) { closeList(); out.push(`<h2>${fmtInlineMd(line.slice(2))}</h2>`); continue; }
    if (/^[-*]\s+/.test(line.trim())) {
      if (!inList) { out.push('<ul>'); inList = true; }
      out.push(`<li>${fmtInlineMd(line.trim().replace(/^[-*]\s+/, ''))}</li>`);
      continue;
    }
    if (/^<!--.*-->$/.test(line.trim())) { continue; }
    closeList();
    out.push(`<p style="margin:4px 0">${fmtInlineMd(line)}</p>`);
  }
  closeList();
  return out.join('\n');
}

function renderMetricStrip(w) {
  const tiles = (w.items || []).map((it) => {
    const win = it.windows || {};
    const parts = [];
    if (win['5d'] !== null && win['5d'] !== undefined) parts.push(`5D ${(win['5d'] * 100 >= 0 ? '+' : '')}${(win['5d'] * 100).toFixed(1)}%`);
    if (win['20d'] !== null && win['20d'] !== undefined) parts.push(`20D ${(win['20d'] * 100 >= 0 ? '+' : '')}${(win['20d'] * 100).toFixed(1)}%`);
    if (win.vol_ratio_5_20 !== null && win.vol_ratio_5_20 !== undefined) parts.push(`量比${Number(win.vol_ratio_5_20).toFixed(2)}x`);
    return `
      <div class="lc-metric-tile${it.highlighted ? ' highlighted' : ''}" title="${escapeHtml(it.ref || '')}">
        <div class="lc-metric-label">${escapeHtml(it.label)} (${escapeHtml(it.alias)})</div>
        <div class="lc-metric-val">${escapeHtml(fmtMetricVal(it.value, it.format))}</div>
        <div class="lc-metric-sub">${escapeHtml(parts.join(' · ') || (it.obs_date || '缺失'))}</div>
      </div>`;
  }).join('');
  return `<section class="lc-widget"><div class="lc-widget-title"><span>${escapeHtml(w.title || '核心指标')}</span></div><div class="lc-metrics-grid">${tiles}</div></section>`;
}

function renderSignalMatrix(w) {
  const rows = (w.signals || []).map((s) => {
    const conds = (s.conditions || []).map((c) => {
      const icon = c.state === 'hit' ? '●' : (c.state === 'unverified' ? '?' : '○');
      return `<li class="lc-cond-item ${escapeHtml(c.state)}"><span>${icon}</span><span>${escapeHtml(c.label)}</span><code style="font-size:10.5px;color:var(--dim)">${escapeHtml(c.expr)}</code></li>`;
    }).join('');
    return `
      <div class="lc-signal-card">
        <div class="lc-signal-head">
          <strong>${escapeHtml(s.label)}</strong>
          <span class="lc-badge ${escapeHtml(s.light)}">${escapeHtml(s.light.toUpperCase())} · ${s.hits}/${s.total}</span>
        </div>
        ${s.description ? `<div style="font-size:12px;color:var(--muted)">${escapeHtml(s.description)}</div>` : ''}
        <ul class="lc-cond-list">${conds}</ul>
      </div>`;
  }).join('');
  return `<section class="lc-widget"><div class="lc-widget-title"><span>${escapeHtml(w.title || '反应函数信号灯')}</span></div>${rows}</section>`;
}

function renderCatalystTimeline(w) {
  const trs = (w.events || []).map((e) => `
    <tr class="${escapeHtml(e.window_state || '')}">
      <td style="white-space:nowrap;font-family:var(--font-mono)">${escapeHtml(e.start_date)}${e.end_date ? `<br/>~${escapeHtml(e.end_date)}` : ''}</td>
      <td><span class="lc-badge ${e.window_state === 'active_window' ? 'watch' : ''}">${escapeHtml(e.countdown || '')}</span></td>
      <td><strong>${escapeHtml(e.title)}</strong></td>
      <td style="color:var(--green-light)">${escapeHtml(e.bull_case || '—')}</td>
      <td style="color:var(--amber-light)">${escapeHtml(e.falsification_trigger || '—')}</td>
    </tr>`).join('');
  return `
    <section class="lc-widget">
      <div class="lc-widget-title"><span>${escapeHtml(w.title || '关键证伪日历')}</span></div>
      <div style="overflow-x:auto">
        <table class="lc-tl-table">
          <thead><tr><th>日期窗口</th><th>倒计时</th><th>核心事件</th><th>延续条件</th><th>证伪触发点</th></tr></thead>
          <tbody>${trs}</tbody>
        </table>
      </div>
    </section>`;
}

function renderDominoTracker(w) {
  const origin = w.origin_event || {};
  const originHtml = origin.title
    ? `<div style="font-size:12px;color:var(--blue-text);margin-bottom:8px">起点 ${escapeHtml(origin.date || '')}：<strong>${escapeHtml(origin.title)}</strong>${origin.mechanism ? ` — ${escapeHtml(origin.mechanism)}` : ''}</div>`
    : '';
  const rows = (w.dominoes || []).map((d) => {
    const facts = (d.matched_facts || []).map((f) => `
      <div class="lc-fact-chip">
        <code>${escapeHtml(f.fact_id)}</code> · ${escapeHtml(f.published_at || '')} [${escapeHtml(f.match_verdict || '')}${f.secondary_media_capped ? ' · 二手上限' : ''}] — ${escapeHtml(f.text || '')}
        ${f.rationale ? `<div style="color:var(--muted);margin-top:2px">${escapeHtml(f.rationale)}</div>` : ''}
      </div>`).join('');
    return `
      <div class="lc-domino-row ${escapeHtml(d.effective_status || 'pending')}">
        <div style="display:flex;justify-content:space-between;align-items:center;gap:8px">
          <strong>#${Number(d.order)} ${escapeHtml(d.title)}</strong>
          <span class="lc-badge ${escapeHtml(d.effective_status || 'pending')}">${escapeHtml(d.effective_status || 'pending')}${d.manual_override ? ' (人工)' : ''}</span>
        </div>
        ${d.expected_evidence ? `<div style="font-size:12px;color:var(--muted);margin-top:2px">${escapeHtml(d.expected_evidence)}</div>` : ''}
        ${facts}
      </div>`;
  }).join('');
  return `<section class="lc-widget"><div class="lc-widget-title"><span>${escapeHtml(w.title || '骨牌 / 事件链追踪')}</span></div>${originHtml}${rows}</section>`;
}

function renderLiveMarkdown(w, state) {
  const logs = (state && state.observation_log) || [];
  const items = logs.slice(0, 10).map((o) => `<li class="lc-log-item"><code style="color:var(--blue-light)">${escapeHtml(o.date)}</code> ${escapeHtml(o.summary)}</li>`).join('');
  return `
    <section class="lc-widget">
      <div class="lc-widget-title"><span>${escapeHtml(w.title || '自动观察日志')}</span><span class="lc-badge">${w.auto_log_enabled ? '自动追加' : '已暂停'}</span></div>
      ${items ? `<ul class="lc-log-list">${items}</ul>` : '<div style="font-size:12px;color:var(--muted)">暂无自动观察记录</div>'}
    </section>`;
}

export const WIDGET_RENDERERS = {
  metric_strip: renderMetricStrip,
  signal_matrix: renderSignalMatrix,
  catalyst_timeline: renderCatalystTimeline,
  domino_tracker: renderDominoTracker,
  live_markdown: renderLiveMarkdown,
};
