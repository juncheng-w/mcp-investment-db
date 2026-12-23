// Pure geometry, date, color, and SVG DOM helpers for HorizonChart (zero fetch, zero deps).

export const SVG_NS = 'http://www.w3.org/2000/svg';
export const DAY_MS = 86400000;
export const LABEL_COL_W = 216;
export const DEP_GUTTER_W = 60;
export const PLOT_X0 = LABEL_COL_W + DEP_GUTTER_W;
export const RIGHT_PAD = 44;
export const TOP_AXIS_H = 66;
export const BOTTOM_PAD = 24;
export const LANE_MIN_H = 54;
export const BAR_H = 22;
export const BAR_GAP = 7;

export const ACTION_COLOR_VAR = {
  create: 'var(--act-create)',
  add: 'var(--act-add)',
  revise: 'var(--act-revise)',
  overturn: 'var(--act-overturn)',
  confirm_review: 'var(--act-confirm)',
  revert: 'var(--act-revert)',
  genesis_import: 'var(--act-genesis)',
};
export const IMPACT_COLOR_VAR = {
  reinforces: 'var(--impact-reinforces)',
  challenges: 'var(--impact-challenges)',
  invalidates: 'var(--impact-invalidates)',
  inconclusive: 'var(--impact-inconclusive)',
};
export const HEALTH_COLOR_VAR = {
  fresh: 'var(--health-fresh)',
  due_for_review: 'var(--health-due)',
  stale: 'var(--health-stale)',
  horizon_expired: 'var(--health-expired)',
  upstream_drifted: 'var(--health-drifted)',
  rule_breached: 'var(--health-expired)',
  rule_approaching: 'var(--health-due)',
  resolved: 'var(--status-superseded)',
};
export const LIFECYCLE_TAG = {
  guardrail: '哨兵',
  forecast: '赌注',
  standing: '演进',
};
export const STATUS_COLOR_VAR = {
  confirmed: 'var(--status-confirmed)',
  partially_confirmed: 'var(--status-partial)',
  falsified: 'var(--status-falsified)',
  expired_unresolved: 'var(--status-expired)',
  superseded: 'var(--status-superseded)',
};
export const TERMINAL_STATUSES = new Set([
  'confirmed', 'partially_confirmed', 'falsified', 'expired_unresolved', 'superseded',
]);
export const ALERT_HEALTHS = new Set(['due_for_review', 'horizon_expired', 'upstream_drifted']);

export function parseDayMs(iso) {
  if (!iso || typeof iso !== 'string') return NaN;
  const part = iso.slice(0, 10);
  if (!/^\d{4}-\d{2}-\d{2}$/.test(part)) return NaN;
  const [y, m, d] = part.split('-').map(Number);
  return Date.UTC(y, m - 1, d);
}

export function fmtShortDay(ms) {
  const dt = new Date(ms);
  const y = dt.getUTCFullYear();
  const m = String(dt.getUTCMonth() + 1).padStart(2, '0');
  const d = String(dt.getUTCDate()).padStart(2, '0');
  return `${y}-${m}-${d}`;
}

export function svgEl(tag, attrs = {}, text = null) {
  const el = document.createElementNS(SVG_NS, tag);
  for (const [k, v] of Object.entries(attrs)) {
    if (v !== null && v !== undefined) el.setAttribute(k, String(v));
  }
  if (text !== null) el.textContent = String(text);
  return el;
}

export function estimateTextWidth(text) {
  if (!text) return 0;
  let w = 0;
  for (const ch of String(text)) {
    const code = ch.codePointAt(0);
    if (code > 0x7f) w += 11.5;
    else if ('il1.,:;|!()[] '.includes(ch)) w += 4.2;
    else if (/[A-Z]/.test(ch)) w += 7.6;
    else w += 6.5;
  }
  return Math.ceil(w * 1.05);
}

export function truncateTextToWidth(text, maxPx) {
  const s = String(text || '');
  if (maxPx <= 14) return '';
  if (estimateTextWidth(s) <= maxPx) return s;
  let out = '';
  for (const ch of s) {
    if (estimateTextWidth(`${out}${ch}…`) > maxPx) break;
    out += ch;
  }
  return out ? `${out}…` : '…';
}

export function formatBarLabel(bar) {
  const tag = LIFECYCLE_TAG[bar?.lifecycle_mode] ? `[${LIFECYCLE_TAG[bar.lifecycle_mode]}] ` : '';
  return `${tag}${bar?.short_label || bar?.claim_id || ''}`;
}

export function barVisualEndPx(bar, startMs, endMs, xScale) {
  const bx = xScale(startMs);
  const bw = Math.max(28, xScale(endMs) - bx);
  const fullLabel = formatBarLabel(bar);
  const textW = estimateTextWidth(fullLabel);
  const labelInside = bw >= textW + 18;
  const badge = !TERMINAL_STATUSES.has(bar.status) ? barAlertBadge(bar) : null;
  const badgeW = badge ? estimateTextWidth(badge.text) + 10 : 0;
  if (labelInside) return bx + bw + badgeW;
  return bx + bw + badgeW + Math.min(textW, 240) + 16;
}

export function stackBars(bars, fallbackMs, opts = null) {
  const sorted = [...bars].sort((a, b) => String(a.horizon_start_date || a.as_of_date || '').localeCompare(String(b.horizon_start_date || b.as_of_date || '')));
  const rowEnds = [];
  const placed = [];
  const usePx = Boolean(opts && typeof opts.xScale === 'function');
  for (const bar of sorted) {
    const rawStart = parseDayMs(bar.horizon_start_date || bar.as_of_date);
    const startMs = Number.isFinite(rawStart) ? rawStart : fallbackMs;
    const endRaw = parseDayMs(bar.horizon_end_date || bar.review_date);
    const endMs = Number.isFinite(endRaw) ? Math.max(endRaw, startMs + 14 * DAY_MS) : startMs + 90 * DAY_MS;
    const startEdge = usePx ? opts.xScale(startMs) : startMs;
    const endEdge = usePx ? barVisualEndPx(bar, startMs, endMs, opts.xScale) : endMs;
    const gap = usePx ? 10 : 7 * DAY_MS;
    let rowIdx = rowEnds.findIndex((lastEnd) => startEdge > lastEnd + gap);
    if (rowIdx === -1) { rowIdx = rowEnds.length; rowEnds.push(endEdge); }
    else { rowEnds[rowIdx] = endEdge; }
    placed.push({ bar, rowIdx, startMs, endMs });
  }
  return { placed, rowCount: Math.max(1, rowEnds.length) };
}

export function computeBarVisualSpec({ bar, bx, bw, nowX, isResolved, badge, svgRight }) {
  const fullLabel = formatBarLabel(bar);
  const rawElapsed = isResolved ? bw : Math.max(0, Math.min(bw, nowX - bx));
  const elapsedW = Math.round(rawElapsed * 10) / 10;
  const showStartCap = !isResolved && elapsedW < 5;
  const textPadLeft = showStartCap ? 10 : 7;
  const textW = estimateTextWidth(fullLabel);
  const labelInside = bw >= textW + textPadLeft + 8;
  const badgeX = bx + bw + 5;
  const badgeW = badge ? Math.max(30, estimateTextWidth(badge.text) + 8) : 0;
  if (labelInside) {
    return {
      fullLabel, elapsedW, showStartCap, labelInside: true,
      labelText: fullLabel, labelX: bx + textPadLeft, badgeX,
      maxTextW: Math.max(12, bw - textPadLeft - 6),
    };
  }
  const labelX = badge ? badgeX + badgeW + 4 : bx + bw + 7;
  const availW = Math.max(24, (svgRight ?? (labelX + 260)) - labelX);
  return {
    fullLabel, elapsedW, showStartCap, labelInside: false,
    labelText: truncateTextToWidth(fullLabel, availW),
    labelX, badgeX, maxTextW: availW,
  };
}

export function effectiveBarColorKey(bar) {
  if (TERMINAL_STATUSES.has(bar.status)) return bar.status;
  if (bar.rule_verdict === 'breached') return 'rule_breached';
  if (bar.rule_verdict === 'approaching') return 'rule_approaching';
  return bar.health_status || 'default';
}

export function isBarAlert(bar) {
  if (!bar || TERMINAL_STATUSES.has(bar.status)) return false;
  return ALERT_HEALTHS.has(bar.health_status)
    || bar.rule_verdict === 'breached'
    || bar.rule_verdict === 'approaching';
}

export function barAlertBadge(bar) {
  if (bar.rule_verdict === 'breached') return { text: 'BREACH', cls: 'expired' };
  if (bar.health_status === 'horizon_expired') return { text: 'EXP', cls: 'expired' };
  if (bar.rule_verdict === 'approaching') return { text: 'WARN', cls: '' };
  if (bar.health_status === 'upstream_drifted') return { text: 'DRIFT', cls: 'drifted' };
  if (bar.health_status === 'due_for_review') return { text: 'DUE', cls: '' };
  return null;
}

export function barFillColor(bar) {
  const key = effectiveBarColorKey(bar);
  if (TERMINAL_STATUSES.has(bar.status)) return STATUS_COLOR_VAR[key] || 'var(--status-superseded)';
  return HEALTH_COLOR_VAR[key] || 'var(--blue)';
}

export function barOpacity(bar) {
  if (TERMINAL_STATUSES.has(bar.status)) return 0.55;
  if (typeof bar.prob_estimate === 'number') return Math.max(0.32, Math.min(0.92, 0.28 + bar.prob_estimate * 0.65));
  const bandMap = { low: 0.85, medium: 0.68, high: 0.5, extreme: 0.36 };
  return bandMap[bar.uncertainty_band] || 0.68;
}

export function classifyCommitKind(c) {
  const act = c?.action_type || '';
  if (act !== 'genesis_import') {
    return { kind: act || 'commit', label: act || 'commit', isSnapshot: false, isBaseline: false };
  }
  const text = `${c?.commit_message || ''} ${c?.display_title || ''}`;
  if (text.includes('Genesis import (history snapshot):')) {
    return { kind: 'history_snapshot', label: '历史快照', isSnapshot: true, isBaseline: false };
  }
  if (text.includes('Genesis import (live baseline):')) {
    return { kind: 'live_baseline', label: '基线导入', isSnapshot: false, isBaseline: true };
  }
  return { kind: 'genesis_import', label: '创世导入', isSnapshot: false, isBaseline: false };
}
