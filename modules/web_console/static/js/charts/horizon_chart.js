// Pure data-driven native SVG Bitemporal Logic Horizon Chart (RFC-003 + UX polish).
// ZERO fetch() calls, ZERO external CDNs, ZERO build step. Uses tokens.css CSS variables.
import {
  ACTION_COLOR_VAR,
  BAR_GAP,
  BAR_H,
  BOTTOM_PAD,
  DAY_MS,
  DEP_GUTTER_W,
  IMPACT_COLOR_VAR,
  LABEL_COL_W,
  LANE_MIN_H,
  PLOT_X0,
  RIGHT_PAD,
  SVG_NS,
  TERMINAL_STATUSES,
  TOP_AXIS_H,
  barAlertBadge,
  barFillColor,
  barOpacity,
  classifyCommitKind,
  computeBarVisualSpec,
  fmtShortDay,
  isBarAlert,
  parseDayMs,
  stackBars,
  svgEl,
} from './horizon_geometry.js';

let _chartInstanceSeq = 0;

export class HorizonChart {
  constructor(containerEl, options = {}) {
    _chartInstanceSeq += 1;
    this._uid = `hz${_chartInstanceSeq}`;
    this.container = containerEl;
    this.options = options;
    this.data = null;
    this.asOfCursor = null;
    this.filters = {
      scopes: new Set(['macro', 'theme', 'ticker']),
      statuses: null,
      search: '',
      alertOnly: false,
      showAllDeps: false,
    };
    this.collapsedLanes = new Set();
    this.overlays = new Map();
    this.selected = null;
    this.focusedLane = null;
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
    if ('showAllDeps' in next) this.filters.showAllDeps = Boolean(next.showAllDeps);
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
    if (!d || !Array.isArray(d.lanes) || d.lanes.length === 0) {
      return {
        lanes: [], commitsByLane: new Map(), barsByLane: new Map(),
        impactsByLane: new Map(), edges: [], driftCountByLane: new Map(), totalBars: 0,
      };
    }
    const q = this.filters.search;
    const commitsByLane = new Map();
    for (const c of d.past_commits || []) {
      if (!commitsByLane.has(c.lane_id)) commitsByLane.set(c.lane_id, []);
      commitsByLane.get(c.lane_id).push(c);
    }
    const barsByLane = new Map();
    const claimToLane = new Map();
    let totalBars = 0;
    for (const b of d.future_bars || []) {
      if (this.filters.statuses && !this.filters.statuses.has(b.status)) continue;
      if (this.filters.alertOnly && !isBarAlert(b)) continue;
      totalBars += 1;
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
    const driftCountByLane = new Map();
    for (const e of d.dependency_edges || []) {
      if (e.is_drifted) driftCountByLane.set(e.to_lane, (driftCountByLane.get(e.to_lane) || 0) + 1);
    }
    const lanes = d.lanes.filter((ln) => {
      if (!this.filters.scopes.has(ln.scope)) return false;
      const laneBars = barsByLane.get(ln.lane_id) || [];
      if (this.filters.alertOnly && laneBars.length === 0 && !(driftCountByLane.get(ln.lane_id) > 0)) return false;
      if (q) {
        const barMatch = laneBars.some((b) => (b.short_label || '').toLowerCase().includes(q));
        const commitMatch = (commitsByLane.get(ln.lane_id) || []).some((c) => (c.display_title || '').toLowerCase().includes(q));
        if (!ln.target_id.toLowerCase().includes(q) && !ln.lane_id.toLowerCase().includes(q) && !barMatch && !commitMatch) return false;
      }
      return true;
    });
    const laneSet = new Set(lanes.map((l) => l.lane_id));
    const edges = (d.dependency_edges || []).filter((e) => laneSet.has(e.from_lane) && laneSet.has(e.to_lane));
    return { lanes, commitsByLane, barsByLane, impactsByLane, edges, driftCountByLane, totalBars };
  }

  _computeDomain(model, asOfMs) {
    let minMs = asOfMs - 30 * DAY_MS;
    let maxMs = asOfMs + 90 * DAY_MS;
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
    // Keep domain balanced around NOW so clustered recent commits have breathing room.
    const pad = Math.max(10 * DAY_MS, (maxMs - minMs) * 0.06);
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
    const totalDays = Math.max(60, (maxMs - minMs) / DAY_MS);
    const plotW = Math.max(760, Math.min(1800, Math.round(totalDays * 6.2)));
    const svgW = PLOT_X0 + plotW + RIGHT_PAD;
    const xScale = (ms) => PLOT_X0 + ((ms - minMs) / (maxMs - minMs)) * plotW;

    const layouts = [];
    let curY = TOP_AXIS_H;
    for (const ln of model.lanes) {
      const collapsed = this.collapsedLanes.has(ln.lane_id);
      const bars = model.barsByLane.get(ln.lane_id) || [];
      const stacked = collapsed ? { placed: [], rowCount: 0 } : stackBars(bars, asOfMs, { xScale, svgRight: svgW - 12 });
      const h = collapsed ? 36 : Math.max(LANE_MIN_H, 28 + stacked.rowCount * (BAR_H + BAR_GAP));
      layouts.push({ lane: ln, y: curY, h, collapsed, stacked });
      curY += h;
    }
    const svgH = curY + BOTTOM_PAD;
    const laneCenterY = new Map(layouts.map((l) => [l.lane.lane_id, l.y + l.h / 2]));
    const yForLane = (lid) => laneCenterY.get(lid) ?? null;
    const nowX = xScale(asOfMs);

    const svg = svgEl('svg', { class: 'horizon-svg', width: svgW, height: svgH, viewBox: `0 0 ${svgW} ${svgH}` });
    const defs = svgEl('defs');
    const neutralGrad = svgEl('linearGradient', { id: `${this._uid}-fade-neutral`, x1: '0%', y1: '0%', x2: '100%', y2: '0%' });
    neutralGrad.appendChild(svgEl('stop', { offset: '0%', 'stop-color': '#64748b', 'stop-opacity': '0.28' }));
    neutralGrad.appendChild(svgEl('stop', { offset: '68%', 'stop-color': '#64748b', 'stop-opacity': '0.16' }));
    neutralGrad.appendChild(svgEl('stop', { offset: '100%', 'stop-color': '#64748b', 'stop-opacity': '0.03' }));
    defs.appendChild(neutralGrad);
    svg.appendChild(defs);

    // 1. Dedicated header band: Lane col | Dependency gutter | Time zones (Past / NOW / Future)
    svg.appendChild(svgEl('rect', { class: 'hz-gutter-bg', x: LABEL_COL_W, y: TOP_AXIS_H, width: DEP_GUTTER_W, height: svgH - TOP_AXIS_H - BOTTOM_PAD }));
    svg.appendChild(svgEl('text', { class: 'hz-zone-label hz-gutter-label', x: LABEL_COL_W + DEP_GUTTER_W / 2, y: TOP_AXIS_H - 12, 'text-anchor': 'middle' }, '依赖'));
    svg.appendChild(svgEl('text', { class: 'hz-zone-label hz-zone-past', x: PLOT_X0 + 8, y: 20 }, '← 过去 · 逻辑提交 / 事件冲击'));
    svg.appendChild(svgEl('text', { class: 'hz-zone-label hz-zone-future', x: svgW - RIGHT_PAD - 8, y: 20, 'text-anchor': 'end' }, '未来 · 待验证预期窗口 →'));
    svg.appendChild(svgEl('line', { class: 'hz-gutter-sep', x1: PLOT_X0, y1: TOP_AXIS_H - 22, x2: PLOT_X0, y2: svgH - BOTTOM_PAD }));

    const tickCount = Math.min(10, Math.max(5, Math.floor(plotW / 120)));
    for (let i = 0; i <= tickCount; i += 1) {
      const ms = minMs + ((maxMs - minMs) * i) / tickCount;
      const x = xScale(ms);
      const anchor = i === 0 ? 'start' : (i === tickCount ? 'end' : 'middle');
      svg.appendChild(svgEl('line', { class: 'hz-grid-line', x1: x, y1: TOP_AXIS_H, x2: x, y2: svgH - BOTTOM_PAD }));
      svg.appendChild(svgEl('text', { class: 'hz-tick-label', x: i === 0 ? x + 4 : (i === tickCount ? x - 4 : x), y: TOP_AXIS_H - 12, 'text-anchor': anchor }, fmtShortDay(ms)));
    }
    svg.appendChild(svgEl('line', { class: 'hz-axis-line', x1: 0, y1: TOP_AXIS_H, x2: svgW - RIGHT_PAD, y2: TOP_AXIS_H }));

    // 2. Lane backgrounds, headers & per-lane drift badges
    const commitCoord = new Map();
    const claimBox = new Map();
    const edgeEls = [];
    const laneHeaderEls = [];
    for (const item of layouts) {
      const { lane, y, h, collapsed } = item;
      const driftCnt = model.driftCountByLane.get(lane.lane_id) || 0;
      svg.appendChild(svgEl('rect', { class: `hz-lane-bg-${lane.scope}`, x: PLOT_X0, y, width: plotW + RIGHT_PAD, height: h }));
      const hdr = svgEl('rect', { class: 'hz-lane-label-bg', x: 0, y, width: LABEL_COL_W, height: h });
      hdr.dataset.laneId = lane.lane_id;
      hdr.appendChild(svgEl('title', {}, `${lane.target_id}（悬停预览依赖 / 点击固定高亮）`));
      hdr.addEventListener('click', () => {
        this.focusedLane = this.focusedLane === lane.lane_id ? null : lane.lane_id;
        this._syncEdgeHighlights(edgeEls, laneHeaderEls);
      });
      hdr.addEventListener('mouseenter', () => {
        this.hoveredLane = lane.lane_id;
        this._syncEdgeHighlights(edgeEls, laneHeaderEls);
      });
      hdr.addEventListener('mouseleave', () => {
        this.hoveredLane = null;
        this._syncEdgeHighlights(edgeEls, laneHeaderEls);
      });
      svg.appendChild(hdr);
      laneHeaderEls.push(hdr);
      svg.appendChild(svgEl('line', { class: 'hz-lane-sep', x1: 0, y1: y + h, x2: svgW, y2: y + h }));
      svg.appendChild(svgEl('text', { class: `hz-lane-scope hz-lane-scope-${lane.scope}`, x: 12, y: y + 16 }, lane.scope));

      if (driftCnt > 0) {
        const bx = LABEL_COL_W - 72;
        svg.appendChild(svgEl('rect', { class: 'hz-drift-pill', x: bx, y: y + 5, width: 46, height: 14, rx: 7 }));
        svg.appendChild(svgEl('text', { class: 'hz-drift-pill-text', x: bx + 23, y: y + 15, 'text-anchor': 'middle' }, `漂移 ${driftCnt}`));
      }

      const shortName = lane.target_id.length > 23 ? `${lane.target_id.slice(0, 21)}..` : lane.target_id;
      const ttl = svgEl('text', { class: 'hz-lane-title', x: 12, y: y + (collapsed ? 29 : 34) }, shortName);
      ttl.appendChild(svgEl('title', {}, lane.target_id));
      svg.appendChild(ttl);

      const tglHit = svgEl('rect', { class: 'hz-lane-toggle-hit', x: LABEL_COL_W - 24, y: y + 2, width: 22, height: 22, rx: 4 });
      tglHit.appendChild(svgEl('title', {}, collapsed ? '展开泳道' : '折叠泳道'));
      tglHit.addEventListener('click', (ev) => {
        ev.stopPropagation();
        if (this.collapsedLanes.has(lane.lane_id)) this.collapsedLanes.delete(lane.lane_id);
        else this.collapsedLanes.add(lane.lane_id);
        this._render();
      });
      svg.appendChild(tglHit);
      svg.appendChild(svgEl('text', { class: 'hz-lane-toggle', x: LABEL_COL_W - 13, y: y + 17, 'text-anchor': 'middle' }, collapsed ? '▸' : '▾'));
    }

    // 3. Dependency arcs strictly inside the dedicated left gutter (never overlap the time axis!)
    const depGroup = svgEl('g', { class: 'hz-layer-deps' });
    for (const e of model.edges) {
      const y1 = yForLane(e.from_lane);
      const y2 = yForLane(e.to_lane);
      if (y1 === null || y2 === null) continue;
      const xAnchor = LABEL_COL_W + 2;
      const dist = Math.abs(y2 - y1);
      const span = Math.min(DEP_GUTTER_W - 6, Math.max(16, 12 + dist * 0.08));
      const dPath = `M ${xAnchor} ${y1} C ${xAnchor + span} ${y1}, ${xAnchor + span} ${y2}, ${xAnchor} ${y2}`;
      const arc = svgEl('path', { class: `hz-dep-arc${e.is_drifted ? ' drifted' : ''}`, d: dPath });
      arc.dataset.fromLane = e.from_lane;
      arc.dataset.toLane = e.to_lane;
      arc.appendChild(svgEl('title', {}, `${e.from_lane} → ${e.to_lane}${e.is_drifted ? '（上游已漂移）' : ''}`));
      depGroup.appendChild(arc);
      edgeEls.push(arc);
    }
    svg.appendChild(depGroup);

    // 4. Vertical NOW (as_of) line & subtle right-half shading
    const futureW = Math.max(0, svgW - RIGHT_PAD - nowX);
    if (futureW > 0) {
      svg.appendChild(svgEl('rect', { class: 'hz-future-tint', x: nowX, y: TOP_AXIS_H, width: futureW, height: svgH - TOP_AXIS_H - BOTTOM_PAD }));
    }
    const isVirt = this.data?.clock_mode && this.data.clock_mode !== 'live';
    const nowCls = isVirt ? 'virtual' : '';
    svg.appendChild(svgEl('line', { class: `hz-now-line ${nowCls}`, x1: nowX, y1: TOP_AXIS_H - 22, x2: nowX, y2: svgH - BOTTOM_PAD }));
    const pillLabel = `NOW · ${asOfStr}${isVirt ? ' · VIRTUAL' : ''}`;
    const pillW = Math.max(126, pillLabel.length * 6.8 + 18);
    svg.appendChild(svgEl('rect', { class: `hz-now-pill ${nowCls}`, x: nowX - pillW / 2, y: 24, width: pillW, height: 19, rx: 9 }));
    svg.appendChild(svgEl('text', { class: 'hz-now-text', x: nowX, y: 37, 'text-anchor': 'middle' }, pillLabel));

    // Empty-future helper card so users never wonder why the right half is blank.
    if (model.totalBars === 0 && futureW >= 220) {
      const boxW = Math.min(310, futureW - 40);
      const boxX = nowX + (futureW - boxW) / 2;
      const boxY = TOP_AXIS_H + 30;
      const ph = svgEl('g', { class: 'hz-future-empty' });
      ph.appendChild(svgEl('rect', { class: 'hz-future-empty-box', x: boxX, y: boxY, width: boxW, height: 74, rx: 10 }));
      ph.appendChild(svgEl('text', { class: 'hz-future-empty-title', x: boxX + boxW / 2, y: boxY + 30, 'text-anchor': 'middle' }, '暂无未来预期（0 条）'));
      ph.appendChild(svgEl('text', { class: 'hz-future-empty-sub', x: boxX + boxW / 2, y: boxY + 52, 'text-anchor': 'middle' }, '录入可验证的假设后，将在此绘制时间窗甘特条'));
      svg.appendChild(ph);
    }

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
        const cKind = classifyCommitKind(c);
        const kindCls = cKind.isSnapshot ? ' hz-commit-snapshot' : (cKind.isBaseline ? ' hz-commit-baseline' : '');
        const dotR = cKind.isSnapshot ? (sel ? 6.2 : 3.8) : (sel ? 7.2 : 5.2);
        const dot = svgEl('circle', {
          class: `hz-commit-node${kindCls}${sel ? ' selected' : ''}`,
          cx, cy, r: dotR, fill: ACTION_COLOR_VAR[c.action_type] || 'var(--blue)',
        });
        const priceTxt = c.context_anchor?.price !== null && c.context_anchor?.price !== undefined ? ` | $${Number(c.context_anchor.price).toFixed(2)}` : '';
        dot.appendChild(svgEl('title', {}, `${c.effective_date} [${cKind.label}] ${c.display_title}${priceTxt}`));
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
        const statusCol = barFillColor(bar);
        const badge = !isResolved ? barAlertBadge(bar) : null;
        const spec = computeBarVisualSpec({ bar, bx, bw, nowX, isResolved, badge, svgRight: svgW - 10 });
        const clipId = `${this._uid}-bc-${item.lane.lane_id.replace(/[^a-zA-Z0-9]/g, '_')}-${bar.claim_id.replace(/[^a-zA-Z0-9]/g, '_')}`;
        const cp = svgEl('clipPath', { id: clipId });
        cp.appendChild(svgEl('rect', { x: bx, y: by, width: bw, height: BAR_H, rx: 4, ry: 4 }));
        defs.appendChild(cp);

        const grp = svgEl('g', { class: `hz-claim-group${sel ? ' selected' : ''}` });
        const shellFill = isResolved ? statusCol : (isOpenEnded ? `url(#${this._uid}-fade-neutral)` : 'rgba(100,116,139,0.20)');
        grp.appendChild(svgEl('rect', {
          class: `hz-claim-bar hz-claim-shell${isResolved ? ' resolved' : ''}`,
          x: bx, y: by, width: bw, height: BAR_H, fill: shellFill, 'fill-opacity': isResolved ? barOpacity(bar) : 1,
        }));
        if (!isResolved && spec.elapsedW > 0) {
          grp.appendChild(svgEl('rect', {
            class: 'hz-claim-elapsed', x: bx, y: by, width: Math.min(bw, spec.elapsedW), height: BAR_H,
            fill: statusCol, 'fill-opacity': barOpacity(bar), 'clip-path': `url(#${clipId})`,
          }));
        } else if (spec.showStartCap) {
          grp.appendChild(svgEl('rect', {
            class: 'hz-claim-cap', x: bx, y: by, width: 5, height: BAR_H,
            fill: statusCol, 'clip-path': `url(#${clipId})`,
          }));
        }
        if (!isOpenEnded && (bar.horizon_precision === 'day' || bar.horizon_precision === 'event')) {
          grp.appendChild(svgEl('line', { class: 'hz-cap-solid', x1: bx + bw, y1: by + 2, x2: bx + bw, y2: by + BAR_H - 2 }));
        } else if (!isOpenEnded && (bar.horizon_precision === 'month' || bar.horizon_precision === 'quarter')) {
          grp.appendChild(svgEl('path', { class: 'hz-cap-dashed', d: `M ${bx + bw - 5} ${by} L ${bx + bw} ${by} L ${bx + bw} ${by + BAR_H} L ${bx + bw - 5} ${by + BAR_H}` }));
        }

        const labelAttrs = spec.labelInside
          ? { class: 'hz-claim-label', x: spec.labelX, y: by + 15, 'clip-path': `url(#${clipId})` }
          : { class: 'hz-claim-label hz-claim-label-ext', x: spec.labelX, y: by + 15 };
        grp.appendChild(svgEl('text', labelAttrs, spec.labelText));
        if (badge) {
          grp.appendChild(svgEl('text', { class: `hz-claim-badge ${badge.cls}`, x: spec.badgeX, y: by + 14 }, badge.text));
        }
        const labelText = spec.fullLabel;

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
        const ruleTxt = bar.rule_verdict ? ` · rule=${bar.rule_verdict}` : '';
        grp.appendChild(svgEl('title', {}, `${labelText} [${bar.status}/${bar.health_status}${ruleTxt}]${probTxt}`));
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

    this._syncEdgeHighlights(edgeEls, laneHeaderEls);
    this.container.appendChild(svg);
  }

  _syncEdgeHighlights(edgeEls, laneHeaderEls = []) {
    const focusLane = this.hoveredLane || this.focusedLane || this.selected?.laneId || null;
    for (const hdr of laneHeaderEls) {
      hdr.classList.toggle('focused', Boolean(focusLane && hdr.dataset.laneId === focusLane));
    }
    for (const el of edgeEls) {
      const hit = Boolean(focusLane && (el.dataset.fromLane === focusLane || el.dataset.toLane === focusLane));
      const hidden = !this.filters.showAllDeps && !hit;
      el.classList.toggle('hidden-edge', hidden);
      el.classList.toggle('highlighted', hit);
      el.classList.toggle('dimmed', Boolean(this.filters.showAllDeps && focusLane && !hit));
    }
  }
}
