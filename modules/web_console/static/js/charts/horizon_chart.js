// Pure data-driven native SVG Bitemporal Logic Horizon Chart (RFC-003 Slice 3).
// ZERO fetch() calls, ZERO external CDNs, ZERO build step. Uses tokens.css CSS variables.

const SVG_NS = 'http://www.w3.org/2000/svg';
const DAY_MS = 86400000;
const LABEL_COL_W = 204;
const RIGHT_PAD = 44;
const TOP_AXIS_H = 50;
const BOTTOM_PAD = 24;
const LANE_MIN_H = 54;
const BAR_H = 22;
const BAR_GAP = 7;

const ACTION_COLOR_VAR = {
  create: 'var(--act-create)',
  add: 'var(--act-add)',
  revise: 'var(--act-revise)',
  overturn: 'var(--act-overturn)',
  confirm_review: 'var(--act-confirm)',
  revert: 'var(--act-revert)',
  genesis_import: 'var(--act-genesis)',
};
const IMPACT_COLOR_VAR = {
  reinforces: 'var(--impact-reinforces)',
  challenges: 'var(--impact-challenges)',
  invalidates: 'var(--impact-invalidates)',
  inconclusive: 'var(--impact-inconclusive)',
};
const HEALTH_COLOR_VAR = {
  fresh: 'var(--health-fresh)',
  due_for_review: 'var(--health-due)',
  stale: 'var(--health-stale)',
  horizon_expired: 'var(--health-expired)',
  upstream_drifted: 'var(--health-drifted)',
  resolved: 'var(--status-superseded)',
};
const STATUS_COLOR_VAR = {
  confirmed: 'var(--status-confirmed)',
  partially_confirmed: 'var(--status-partial)',
  falsified: 'var(--status-falsified)',
  expired_unresolved: 'var(--status-expired)',
  superseded: 'var(--status-superseded)',
};
const TERMINAL_STATUSES = new Set([
  'confirmed', 'partially_confirmed', 'falsified', 'expired_unresolved', 'superseded',
]);
const ALERT_HEALTHS = new Set(['due_for_review', 'horizon_expired', 'upstream_drifted']);

function parseDayMs(iso) {
  if (!iso || typeof iso !== 'string') return NaN;
  const part = iso.slice(0, 10);
  if (!/^\d{4}-\d{2}-\d{2}$/.test(part)) return NaN;
  const [y, m, d] = part.split('-').map(Number);
  return Date.UTC(y, m - 1, d);
}

function fmtShortDay(ms) {
  const dt = new Date(ms);
  const y = dt.getUTCFullYear();
  const m = String(dt.getUTCMonth() + 1).padStart(2, '0');
  const d = String(dt.getUTCDate()).padStart(2, '0');
  return `${y}-${m}-${d}`;
}

function svgEl(tag, attrs = {}, text = null) {
  const el = document.createElementNS(SVG_NS, tag);
  for (const [k, v] of Object.entries(attrs)) {
    if (v !== null && v !== undefined) el.setAttribute(k, String(v));
  }
  if (text !== null) el.textContent = String(text);
  return el;
}

function stackBars(bars, fallbackMs) {
  const sorted = [...bars].sort((a, b) => String(a.horizon_start_date || a.as_of_date || '').localeCompare(String(b.horizon_start_date || b.as_of_date || '')));
  const rowEnds = [];
  const placed = [];
  for (const bar of sorted) {
    const rawStart = parseDayMs(bar.horizon_start_date || bar.as_of_date);
    const startMs = Number.isFinite(rawStart) ? rawStart : fallbackMs;
    const endRaw = parseDayMs(bar.horizon_end_date || bar.review_date);
    const endMs = Number.isFinite(endRaw) ? Math.max(endRaw, startMs + 14 * DAY_MS) : startMs + 90 * DAY_MS;
    let rowIdx = rowEnds.findIndex((lastEnd) => startMs > lastEnd + 7 * DAY_MS);
    if (rowIdx === -1) { rowIdx = rowEnds.length; rowEnds.push(endMs); }
    else { rowEnds[rowIdx] = endMs; }
    placed.push({ bar, rowIdx, startMs, endMs });
  }
  return { placed, rowCount: Math.max(1, rowEnds.length) };
}

function barFillColor(bar) {
  if (TERMINAL_STATUSES.has(bar.status)) return STATUS_COLOR_VAR[bar.status] || 'var(--status-superseded)';
  return HEALTH_COLOR_VAR[bar.health_status] || 'var(--blue)';
}

function barOpacity(bar) {
  if (TERMINAL_STATUSES.has(bar.status)) return 0.55;
  if (typeof bar.prob_estimate === 'number') return Math.max(0.32, Math.min(0.92, 0.28 + bar.prob_estimate * 0.65));
  const bandMap = { low: 0.85, medium: 0.68, high: 0.5, extreme: 0.36 };
  return bandMap[bar.uncertainty_band] || 0.68;
}

let _chartInstanceSeq = 0;

export class HorizonChart {
  constructor(containerEl, options = {}) {
    _chartInstanceSeq += 1;
    this._uid = `hz${_chartInstanceSeq}`;
    this.container = containerEl;
    this.options = options;
    this.data = null;
    this.asOfCursor = null;
    this.filters = { scopes: new Set(['macro', 'theme', 'ticker']), statuses: null, search: '', alertOnly: false };
    this.collapsedLanes = new Set();
    this.overlays = new Map();
    this.selected = null;
    this.hoveredLane = null;
    this._render();
  }

  setData(horizonViewJson) {
    this.data = horizonViewJson || null;
    this.asOfCursor = horizonViewJson?.as_of || this.asOfCursor;
    this._render();
  }

  setFilters(next = {}) {
    if (next.scopes) this.filters.scopes = next.scopes instanceof Set ? next.scopes : new Set(next.scopes);
    if ('statuses' in next) this.filters.statuses = next.statuses ? new Set(next.statuses) : null;
    if ('search' in next) this.filters.search = String(next.search || '').trim().toLowerCase();
    if ('alertOnly' in next) this.filters.alertOnly = Boolean(next.alertOnly);
    this._render();
  }

  setAsOfCursor(dateStr) {
    this.asOfCursor = dateStr || this.data?.as_of || null;
    this._render();
  }

  registerOverlay(name, renderFn) {
    if (name && typeof renderFn === 'function') this.overlays.set(name, renderFn);
    this._render();
  }

  setSelected(sel) {
    this.selected = sel;
    this._render();
  }

  destroy() {
    this.overlays.clear();
    if (this.container) this.container.innerHTML = '';
  }

  _visibleModel() {
    const d = this.data;
    if (!d || !Array.isArray(d.lanes) || d.lanes.length === 0) return { lanes: [], commitsByLane: new Map(), barsByLane: new Map(), impactsByLane: new Map(), edges: [] };

    const q = this.filters.search;
    const commitsByLane = new Map();
    for (const c of d.past_commits || []) {
      if (!commitsByLane.has(c.lane_id)) commitsByLane.set(c.lane_id, []);
      commitsByLane.get(c.lane_id).push(c);
    }
    const barsByLane = new Map();
    const claimToLane = new Map();
    for (const b of d.future_bars || []) {
      if (this.filters.statuses && !this.filters.statuses.has(b.status)) continue;
      if (this.filters.alertOnly && !ALERT_HEALTHS.has(b.health_status)) continue;
      claimToLane.set(b.claim_id, b.lane_id);
      if (!barsByLane.has(b.lane_id)) barsByLane.set(b.lane_id, []);
      barsByLane.get(b.lane_id).push(b);
    }
    const impactsByLane = new Map();
    for (const imp of d.event_impacts || []) {
      const lid = claimToLane.get(imp.claim_id);
      if (!lid) continue;
      if (!impactsByLane.has(lid)) impactsByLane.set(lid, []);
      impactsByLane.get(lid).push(imp);
    }
    const driftedEdgeLanes = new Set();
    for (const e of d.dependency_edges || []) {
      if (e.is_drifted) { driftedEdgeLanes.add(e.to_lane); }
    }

    const lanes = d.lanes.filter((ln) => {
      if (!this.filters.scopes.has(ln.scope)) return false;
      const laneBars = barsByLane.get(ln.lane_id) || [];
      if (this.filters.alertOnly && laneBars.length === 0 && !driftedEdgeLanes.has(ln.lane_id)) return false;
      if (q) {
        const barMatch = laneBars.some((b) => (b.short_label || '').toLowerCase().includes(q));
        const commitMatch = (commitsByLane.get(ln.lane_id) || []).some((c) => (c.display_title || '').toLowerCase().includes(q));
        if (!ln.target_id.toLowerCase().includes(q) && !ln.lane_id.toLowerCase().includes(q) && !barMatch && !commitMatch) return false;
      }
      return true;
    });
    const laneSet = new Set(lanes.map((l) => l.lane_id));
    const edges = (d.dependency_edges || []).filter((e) => laneSet.has(e.from_lane) && laneSet.has(e.to_lane));
    return { lanes, commitsByLane, barsByLane, impactsByLane, edges };
  }

  _computeDomain(model, asOfMs) {
    let minMs = asOfMs - 60 * DAY_MS;
    let maxMs = asOfMs + 120 * DAY_MS;
    const expand = (ms) => {
      if (!Number.isFinite(ms)) return;
      if (ms < minMs) minMs = ms;
      if (ms > maxMs) maxMs = ms;
    };
    for (const ln of model.lanes) {
      for (const c of model.commitsByLane.get(ln.lane_id) || []) expand(parseDayMs(c.effective_date));
      for (const imp of model.impactsByLane.get(ln.lane_id) || []) expand(parseDayMs(imp.event_published_at));
      for (const b of model.barsByLane.get(ln.lane_id) || []) {
        expand(parseDayMs(b.horizon_start_date || b.as_of_date));
        expand(parseDayMs(b.horizon_end_date || b.review_date));
        for (const m of b.milestones || []) expand(parseDayMs(m.date));
      }
    }
    const pad = Math.max(21 * DAY_MS, (maxMs - minMs) * 0.06);
    return { minMs: minMs - pad, maxMs: maxMs + pad };
  }

  _render() {
    if (!this.container) return;
    this.container.innerHTML = '';
    const model = this._visibleModel();
    if (!model.lanes.length) {
      const empty = document.createElement('div');
      empty.className = 'horizon-empty';
      const hasRaw = Boolean(this.data?.lanes?.length);
      empty.innerHTML = hasRaw
        ? '<strong>当前筛选条件下无可显示泳道</strong><div>请放宽 Scope、搜索词或取消「仅看预警」筛选后重试。</div>'
        : '<strong>暂无逻辑版本或未来预期数据</strong><div>可先通过 MCP 工具完成逻辑提交或新建预期，再刷新本视图。</div>';
      this.container.appendChild(empty);
      return;
    }

    const asOfStr = this.asOfCursor || this.data?.as_of || fmtShortDay(Date.now());
    const asOfMs = Number.isFinite(parseDayMs(asOfStr)) ? parseDayMs(asOfStr) : Date.now();
    const { minMs, maxMs } = this._computeDomain(model, asOfMs);
    const totalDays = Math.max(90, (maxMs - minMs) / DAY_MS);
    const plotW = Math.max(760, Math.min(1800, Math.round(totalDays * 3.1)));
    const svgW = LABEL_COL_W + plotW + RIGHT_PAD;
    const xScale = (ms) => LABEL_COL_W + ((ms - minMs) / (maxMs - minMs)) * plotW;

    const layouts = [];
    let curY = TOP_AXIS_H;
    for (const ln of model.lanes) {
      const collapsed = this.collapsedLanes.has(ln.lane_id);
      const bars = model.barsByLane.get(ln.lane_id) || [];
      const stacked = collapsed ? { placed: [], rowCount: 0 } : stackBars(bars, asOfMs);
      const h = collapsed ? 36 : Math.max(LANE_MIN_H, 28 + stacked.rowCount * (BAR_H + BAR_GAP));
      layouts.push({ lane: ln, y: curY, h, collapsed, stacked });
      curY += h;
    }
    const svgH = curY + BOTTOM_PAD;
    const laneCenterY = new Map(layouts.map((l) => [l.lane.lane_id, l.y + l.h / 2]));
    const yForLane = (lid) => laneCenterY.get(lid) ?? null;

    const svg = svgEl('svg', { class: 'horizon-svg', width: svgW, height: svgH, viewBox: `0 0 ${svgW} ${svgH}` });
    const defs = svgEl('defs');
    for (const [key, col] of Object.entries({ ...HEALTH_COLOR_VAR, ...STATUS_COLOR_VAR, default: 'var(--blue)' })) {
      const grad = svgEl('linearGradient', { id: `${this._uid}-fade-${key}`, x1: '0%', y1: '0%', x2: '100%', y2: '0%' });
      grad.appendChild(svgEl('stop', { offset: '0%', 'stop-color': col, 'stop-opacity': '0.82' }));
      grad.appendChild(svgEl('stop', { offset: '65%', 'stop-color': col, 'stop-opacity': '0.45' }));
      grad.appendChild(svgEl('stop', { offset: '100%', 'stop-color': col, 'stop-opacity': '0.04' }));
      defs.appendChild(grad);
    }
    svg.appendChild(defs);

    // 1. Time grid & axis ticks
    const tickCount = Math.min(10, Math.max(5, Math.floor(plotW / 120)));
    for (let i = 0; i <= tickCount; i += 1) {
      const ms = minMs + ((maxMs - minMs) * i) / tickCount;
      const x = xScale(ms);
      svg.appendChild(svgEl('line', { class: 'hz-grid-line', x1: x, y1: TOP_AXIS_H, x2: x, y2: svgH - BOTTOM_PAD }));
      svg.appendChild(svgEl('text', { class: 'hz-tick-label', x, y: TOP_AXIS_H - 12, 'text-anchor': 'middle' }, fmtShortDay(ms)));
    }
    svg.appendChild(svgEl('line', { class: 'hz-axis-line', x1: LABEL_COL_W, y1: TOP_AXIS_H, x2: svgW - RIGHT_PAD, y2: TOP_AXIS_H }));

    // 2. Lane backgrounds & headers
    const commitCoord = new Map();
    const claimBox = new Map();
    const edgeEls = [];
    for (const item of layouts) {
      const { lane, y, h, collapsed } = item;
      svg.appendChild(svgEl('rect', { class: `hz-lane-bg-${lane.scope}`, x: LABEL_COL_W, y, width: plotW + RIGHT_PAD, height: h }));
      const hdr = svgEl('rect', { class: 'hz-lane-label-bg', x: 0, y, width: LABEL_COL_W, height: h });
      hdr.addEventListener('click', () => {
        if (this.collapsedLanes.has(lane.lane_id)) this.collapsedLanes.delete(lane.lane_id);
        else this.collapsedLanes.add(lane.lane_id);
        this._render();
      });
      hdr.addEventListener('mouseenter', () => { this.hoveredLane = lane.lane_id; this._syncEdgeHighlights(edgeEls); });
      hdr.addEventListener('mouseleave', () => { this.hoveredLane = null; this._syncEdgeHighlights(edgeEls); });
      svg.appendChild(hdr);
      svg.appendChild(svgEl('line', { class: 'hz-lane-sep', x1: 0, y1: y + h, x2: svgW, y2: y + h }));
      svg.appendChild(svgEl('text', { class: `hz-lane-scope hz-lane-scope-${lane.scope}`, x: 12, y: y + 16 }, lane.scope));
      const shortName = lane.target_id.length > 22 ? `${lane.target_id.slice(0, 20)}..` : lane.target_id;
      const ttl = svgEl('text', { class: 'hz-lane-title', x: 12, y: y + (collapsed ? 29 : 34) }, shortName);
      ttl.appendChild(svgEl('title', {}, lane.target_id));
      svg.appendChild(ttl);
      svg.appendChild(svgEl('text', { class: 'hz-lane-toggle', x: LABEL_COL_W - 18, y: y + 16 }, collapsed ? '▸' : '▾'));
    }

    // 3. Dependency arcs (under nodes/bars)
    const depGroup = svgEl('g', { class: 'hz-layer-deps' });
    for (const e of model.edges) {
      const y1 = yForLane(e.from_lane);
      const y2 = yForLane(e.to_lane);
      if (y1 === null || y2 === null) continue;
      const xStart = LABEL_COL_W + 4;
      const span = Math.min(72, Math.max(22, Math.abs(y2 - y1) * 0.35));
      const dPath = `M ${xStart} ${y1} C ${xStart + span} ${y1}, ${xStart + span} ${y2}, ${xStart} ${y2}`;
      const arc = svgEl('path', { class: `hz-dep-arc${e.is_drifted ? ' drifted' : ''}`, d: dPath });
      arc.dataset.fromLane = e.from_lane;
      arc.dataset.toLane = e.to_lane;
      arc.appendChild(svgEl('title', {}, `${e.from_lane} -> ${e.to_lane}${e.is_drifted ? ' (DRIFTED)' : ''}`));
      depGroup.appendChild(arc);
      edgeEls.push(arc);
    }
    svg.appendChild(depGroup);

    // 4. Vertical NOW (as_of) reference line
    const nowX = xScale(asOfMs);
    const isVirt = this.data?.clock_mode && this.data.clock_mode !== 'live';
    const nowCls = isVirt ? 'virtual' : '';
    svg.appendChild(svgEl('line', { class: `hz-now-line ${nowCls}`, x1: nowX, y1: TOP_AXIS_H - 4, x2: nowX, y2: svgH - BOTTOM_PAD }));
    const pillLabel = `NOW · ${asOfStr}${isVirt ? ' · VIRTUAL' : ''}`;
    const pillW = Math.max(122, pillLabel.length * 6.8 + 18);
    svg.appendChild(svgEl('rect', { class: `hz-now-pill ${nowCls}`, x: nowX - pillW / 2, y: 6, width: pillW, height: 19, rx: 9 }));
    svg.appendChild(svgEl('text', { class: 'hz-now-text', x: nowX, y: 19, 'text-anchor': 'middle' }, pillLabel));

    // 5. Past commits & event impacts
    const pastGroup = svgEl('g', { class: 'hz-layer-past' });
    for (const item of layouts) {
      if (item.collapsed) continue;
      const laneY = item.y + item.h / 2;
      const commits = [...(model.commitsByLane.get(item.lane.lane_id) || [])].sort((a, b) => String(a.effective_date || '').localeCompare(String(b.effective_date || '')));
      let prevPt = null;
      for (const c of commits) {
        const cMs = parseDayMs(c.effective_date);
        if (!Number.isFinite(cMs)) continue;
        const cx = xScale(cMs);
        const cy = laneY;
        commitCoord.set(c.commit_id, { x: cx, y: cy });
        if (prevPt) pastGroup.appendChild(svgEl('line', { class: 'hz-commit-chain', x1: prevPt.x, y1: prevPt.y, x2: cx, y2: cy }));
        prevPt = { x: cx, y: cy };
        const sel = this.selected?.kind === 'commit' && this.selected.id === c.commit_id;
        const dot = svgEl('circle', {
          class: `hz-commit-node${sel ? ' selected' : ''}`,
          cx, cy, r: sel ? 7.5 : 5.5, fill: ACTION_COLOR_VAR[c.action_type] || 'var(--blue)',
        });
        const priceTxt = c.context_anchor?.price !== null && c.context_anchor?.price !== undefined ? ` | $${Number(c.context_anchor.price).toFixed(2)}` : '';
        dot.appendChild(svgEl('title', {}, `${c.effective_date} [${c.action_type}] ${c.display_title}${priceTxt}`));
        dot.addEventListener('click', (ev) => {
          ev.stopPropagation();
          this.selected = { kind: 'commit', id: c.commit_id, laneId: item.lane.lane_id };
          if (typeof this.options.onSelectCommit === 'function') this.options.onSelectCommit(c.commit_id, c);
          this._render();
        });
        pastGroup.appendChild(dot);
      }

      for (const imp of model.impactsByLane.get(item.lane.lane_id) || []) {
        const iMs = parseDayMs(imp.event_published_at);
        if (!Number.isFinite(iMs)) continue;
        const ix = xScale(iMs);
        const iy = item.y + 13;
        const sz = imp.impact_weight === 'high' ? 7 : (imp.impact_weight === 'low' ? 4.5 : 5.8);
        if (imp.resulting_commit_id && commitCoord.has(imp.resulting_commit_id)) {
          const tgt = commitCoord.get(imp.resulting_commit_id);
          pastGroup.appendChild(svgEl('line', { class: 'hz-impact-link', x1: ix, y1: iy, x2: tgt.x, y2: tgt.y }));
        }
        const sel = this.selected?.kind === 'impact' && this.selected.id === imp.impact_id;
        const pts = `${ix},${iy - sz} ${ix + sz},${iy} ${ix},${iy + sz} ${ix - sz},${iy}`;
        const dm = svgEl('polygon', {
          class: `hz-impact-node${sel ? ' selected' : ''}`, points: pts,
          fill: IMPACT_COLOR_VAR[imp.impact_direction] || 'var(--impact-inconclusive)',
        });
        dm.appendChild(svgEl('title', {}, `[${imp.impact_direction}/${imp.impact_weight}] ${String(imp.event_published_at || '').slice(0, 10)}: ${imp.summary}`));
        dm.addEventListener('click', (ev) => {
          ev.stopPropagation();
          this.selected = { kind: 'impact', id: imp.impact_id, laneId: item.lane.lane_id };
          if (typeof this.options.onSelectImpact === 'function') this.options.onSelectImpact(imp.impact_id, imp);
          this._render();
        });
        pastGroup.appendChild(dm);
      }
    }
    svg.appendChild(pastGroup);

    // 6. Future uncertainty Gantt bars & milestones
    const futureGroup = svgEl('g', { class: 'hz-layer-future' });
    for (const item of layouts) {
      if (item.collapsed) continue;
      for (const { bar, rowIdx, startMs, endMs } of item.stacked.placed) {
        const bx = xScale(startMs);
        const bw = Math.max(28, xScale(endMs) - bx);
        const by = item.y + 14 + rowIdx * (BAR_H + BAR_GAP);
        claimBox.set(bar.claim_id, { x: bx, y: by, w: bw, h: BAR_H });

        const sel = this.selected?.kind === 'claim' && this.selected.id === bar.claim_id;
        const isResolved = TERMINAL_STATUSES.has(bar.status);
        const isOpenEnded = bar.horizon_precision === 'open_ended' || !bar.horizon_end_date;
        const gradKey = isResolved ? bar.status : (bar.health_status || 'default');
        const fill = isOpenEnded ? `url(#${this._uid}-fade-${HEALTH_COLOR_VAR[gradKey] || STATUS_COLOR_VAR[gradKey] ? gradKey : 'default'})` : barFillColor(bar);
        const alertCls = !isResolved && ALERT_HEALTHS.has(bar.health_status) ? `alert-${bar.health_status}` : '';
        const grp = svgEl('g', { class: `hz-claim-group${sel ? ' selected' : ''}` });
        grp.appendChild(svgEl('rect', {
          class: `hz-claim-bar ${alertCls}${isResolved ? ' resolved' : ''}`,
          x: bx, y: by, width: bw, height: BAR_H, fill, 'fill-opacity': isOpenEnded ? 1 : barOpacity(bar),
          stroke: barFillColor(bar),
        }));
        if (!isOpenEnded && (bar.horizon_precision === 'day' || bar.horizon_precision === 'event')) {
          grp.appendChild(svgEl('line', { class: 'hz-cap-solid', x1: bx + bw, y1: by + 2, x2: bx + bw, y2: by + BAR_H - 2 }));
        } else if (!isOpenEnded && (bar.horizon_precision === 'month' || bar.horizon_precision === 'quarter')) {
          grp.appendChild(svgEl('path', { class: 'hz-cap-dashed', d: `M ${bx + bw - 5} ${by} L ${bx + bw} ${by} L ${bx + bw} ${by + BAR_H} L ${bx + bw - 5} ${by + BAR_H}` }));
        }

        const labelText = bar.short_label || bar.claim_id;
        grp.appendChild(svgEl('text', { class: 'hz-claim-label', x: bx + 7, y: by + 15 }, labelText.length > 26 && bw < 180 ? `${labelText.slice(0, 22)}..` : labelText));
        if (!isResolved && ALERT_HEALTHS.has(bar.health_status)) {
          const badgeTxt = bar.health_status === 'horizon_expired' ? 'EXP' : (bar.health_status === 'upstream_drifted' ? 'DRIFT' : 'DUE');
          const bCls = bar.health_status === 'horizon_expired' ? 'expired' : (bar.health_status === 'upstream_drifted' ? 'drifted' : '');
          grp.appendChild(svgEl('text', { class: `hz-claim-badge ${bCls}`, x: bx + bw + 4, y: by + 14 }, badgeTxt));
        }

        for (const ms of bar.milestones || []) {
          const mMs = parseDayMs(ms.date);
          if (!Number.isFinite(mMs)) continue;
          const mx = xScale(mMs);
          const my = by + BAR_H;
          const flag = svgEl('polygon', { class: 'hz-milestone', points: `${mx},${my - 5} ${mx + 4.5},${my} ${mx},${my + 4} ${mx - 4.5},${my}` });
          flag.appendChild(svgEl('title', {}, `Milestone ${ms.date}: ${ms.label}`));
          grp.appendChild(flag);
        }

        const probTxt = typeof bar.prob_estimate === 'number' ? ` · p=${Math.round(bar.prob_estimate * 100)}%` : '';
        grp.appendChild(svgEl('title', {}, `${bar.short_label} [${bar.status}/${bar.health_status}]${probTxt}`));
        grp.addEventListener('click', (ev) => {
          ev.stopPropagation();
          this.selected = { kind: 'claim', id: bar.claim_id, laneId: item.lane.lane_id };
          if (typeof this.options.onSelectClaim === 'function') this.options.onSelectClaim(bar.claim_id, bar);
          this._render();
        });
        futureGroup.appendChild(grp);
      }
    }
    for (const bar of this.data?.future_bars || []) {
      if (bar.supersedes_claim_id && claimBox.has(bar.supersedes_claim_id) && claimBox.has(bar.claim_id)) {
        const a = claimBox.get(bar.supersedes_claim_id);
        const b = claimBox.get(bar.claim_id);
        futureGroup.appendChild(svgEl('path', {
          class: 'hz-supersede-arc',
          d: `M ${a.x + 8} ${a.y + a.h} C ${a.x + 8} ${b.y}, ${b.x - 10} ${b.y + b.h / 2}, ${b.x} ${b.y + b.h / 2}`,
        }));
      }
    }
    svg.appendChild(futureGroup);

    // 7. 5.0+ Overlay slot
    const overlayGroup = svgEl('g', { class: 'hz-layer-overlays' });
    for (const [, fn] of this.overlays.entries()) {
      try { fn(overlayGroup, { xScale, yForLane, asOf: asOfStr, data: this.data, svgNs: SVG_NS }); }
      catch { /* isolate third-party/future overlay errors */ }
    }
    svg.appendChild(overlayGroup);

    this._syncEdgeHighlights(edgeEls);
    this.container.appendChild(svg);
  }

  _syncEdgeHighlights(edgeEls) {
    const focusLane = this.hoveredLane || this.selected?.laneId || null;
    for (const el of edgeEls) {
      const hit = Boolean(focusLane && (el.dataset.fromLane === focusLane || el.dataset.toLane === focusLane));
      el.classList.toggle('highlighted', hit);
    }
  }
}
