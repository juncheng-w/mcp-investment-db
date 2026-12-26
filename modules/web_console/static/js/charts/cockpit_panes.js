// Pure 3-pane synchronized renderer for Cycle Cockpit (RFC-012):
// Top pane: offline TradingView lightweight-charts (OHLCV or PoT line + optional fundamental step overlay).
// Middle & Bottom panes: native SVG synced to chart.timeScale() coordinates & crosshair.
// Strictly ZERO fetch() calls and explicit destroy() cleanup.

const SVG_NS = 'http://www.w3.org/2000/svg';

const TONE_COLOR = {
  positive: 'rgba(16, 185, 129, 0.34)',
  neutral: 'rgba(100, 116, 139, 0.28)',
  contested: 'rgba(245, 158, 11, 0.36)',
  restraint: 'rgba(239, 68, 68, 0.34)',
};

const TONE_STROKE = {
  positive: '#10b981',
  neutral: '#64748b',
  contested: '#f59e0b',
  restraint: '#ef4444',
};

const LIGHT_COLOR = {
  green: 'rgba(16, 185, 129, 0.50)',
  yellow: 'rgba(245, 158, 11, 0.50)',
  red: 'rgba(239, 68, 68, 0.50)',
  gray: 'rgba(100, 116, 139, 0.40)',
};

function elSvg(tag, attrs = {}, text = null) {
  const node = document.createElementNS(SVG_NS, tag);
  for (const [k, v] of Object.entries(attrs)) {
    if (v !== null && v !== undefined) node.setAttribute(k, String(v));
  }
  if (text !== null) node.textContent = String(text);
  return node;
}

function parseDateMs(iso) {
  const t = Date.parse(`${String(iso || '').slice(0, 10)}T00:00:00Z`);
  return Number.isFinite(t) ? t : null;
}

function truncText(str, maxChars) {
  const s = String(str || '');
  return s.length > maxChars ? `${s.slice(0, Math.max(1, maxChars - 1))}…` : s;
}

export class CockpitPanes {
  constructor({ priceHost, regimeSvg, timelineSvg, onSelectItem = null }) {
    this.priceHost = priceHost;
    this.regimeSvg = regimeSvg;
    this.timelineSvg = timelineSvg;
    this.onSelectItem = onSelectItem;
    this.chart = null;
    this.payload = null;
    this.logScale = false;
    this.cursorX = null;
    this._resizeObserver = null;
    this._initChart();
  }

  _initChart() {
    const lwc = window.LightweightCharts;
    if (!this.priceHost) return;
    if (!lwc) {
      this.priceHost.innerHTML = '<div class="pipe-muted" style="padding:18px">离线图表库 lightweight-charts 未加载</div>';
      return;
    }
    this.priceHost.innerHTML = '';
    const width = Math.max(320, this.priceHost.clientWidth || 720);
    const height = Math.max(240, this.priceHost.clientHeight || 310);
    this.chart = lwc.createChart(this.priceHost, {
      width,
      height,
      layout: {
        background: { type: 'solid', color: '#0f172a' },
        textColor: '#cbd5e1',
        fontSize: 11,
      },
      grid: {
        vertLines: { color: 'rgba(148, 163, 184, 0.10)' },
        horzLines: { color: 'rgba(148, 163, 184, 0.10)' },
      },
      rightPriceScale: { borderColor: 'rgba(148, 163, 184, 0.22)' },
      leftPriceScale: { visible: false, borderColor: 'rgba(148, 163, 184, 0.22)' },
      timeScale: { borderColor: 'rgba(148, 163, 184, 0.22)', timeVisible: false },
      crosshair: { mode: 0 },
    });

    this.chart.timeScale().subscribeVisibleLogicalRangeChange(() => this._renderLinkedSvgs());
    this.chart.subscribeCrosshairMove((param) => {
      this.cursorX = param && param.point && Number.isFinite(param.point.x) ? param.point.x : null;
      this._updateCursorLines();
    });

    if (typeof ResizeObserver === 'function') {
      this._resizeObserver = new ResizeObserver(() => {
        if (!this.chart || !this.priceHost) return;
        const w = Math.max(320, this.priceHost.clientWidth || 720);
        const h = Math.max(240, this.priceHost.clientHeight || 310);
        this.chart.applyOptions({ width: w, height: h });
        this._renderLinkedSvgs();
      });
      this._resizeObserver.observe(this.priceHost);
    }
  }

  setLogScale(enabled) {
    this.logScale = Boolean(enabled);
    if (!this.chart || !window.LightweightCharts) return;
    const mode = this.logScale
      ? window.LightweightCharts.PriceScaleMode.Logarithmic
      : window.LightweightCharts.PriceScaleMode.Normal;
    this.chart.priceScale('right').applyOptions({ mode });
  }

  setData(payload) {
    this.payload = payload;
    this._rebuildPriceSeries();
    this._renderLinkedSvgs();
  }

  _rebuildPriceSeries() {
    if (!this.priceHost) return;
    if (this.chart) {
      try { this.chart.remove(); } catch {}
      this.chart = null;
    }
    if (this._resizeObserver) {
      this._resizeObserver.disconnect();
      this._resizeObserver = null;
    }
    this._initChart();
    if (!this.chart || !this.payload) return;

    const p = this.payload.pane_price || {};
    const bars = Array.isArray(p.bars) ? p.bars : [];
    const lwc = window.LightweightCharts;
    if (p.series_kind === 'ohlcv' && bars.length) {
      const candle = this.chart.addCandlestickSeries({
        upColor: '#10b981',
        downColor: '#ef4444',
        borderVisible: false,
        wickUpColor: '#10b981',
        wickDownColor: '#ef4444',
      });
      candle.setData(bars.map((b) => ({
        time: b.time,
        open: b.open,
        high: b.high,
        low: b.low,
        close: b.close,
      })));
    } else if (bars.length) {
      const line = this.chart.addLineSeries({ color: '#38bdf8', lineWidth: 2 });
      line.setData(bars.map((b) => ({ time: b.time, value: b.value })));
    }

    const overlay = p.fundamental_overlay;
    if (overlay && Array.isArray(overlay.points)) {
      const pts = overlay.points.filter((pt) => pt.value !== null && pt.value !== undefined && Number.isFinite(Number(pt.value)));
      if (pts.length) {
        this.chart.priceScale('left').applyOptions({ visible: true });
        const ovSeries = this.chart.addLineSeries({
          priceScaleId: 'left',
          color: '#a78bfa',
          lineWidth: 2,
          lineType: lwc ? lwc.LineType.WithSteps : 1,
        });
        ovSeries.setData(pts.map((pt) => ({ time: pt.time, value: Number(pt.value) })));
      }
    }
    this.setLogScale(this.logScale);
    this.chart.timeScale().fitContent();
  }

  _dateToX(isoDate, width) {
    if (!this.chart) return null;
    const dStr = String(isoDate || '').slice(0, 10);
    if (!dStr) return null;
    const ts = this.chart.timeScale();
    const direct = ts.timeToCoordinate(dStr);
    if (direct !== null && Number.isFinite(direct)) return direct;

    const bars = (this.payload?.pane_price?.bars) || [];
    if (!bars.length) return null;
    const targetMs = parseDateMs(dStr);
    if (targetMs === null) return null;
    if (bars.length === 1) {
      const onlyX = ts.logicalToCoordinate(0);
      return (onlyX !== null && Number.isFinite(onlyX)) ? onlyX : Math.round(width / 2);
    }

    // Binary search nearest bar index <= dStr for exact visible-range logical coordinate interpolation
    let lo = 0;
    let hi = bars.length - 1;
    const firstMs = parseDateMs(bars[0].time);
    const lastMs = parseDateMs(bars[bars.length - 1].time);
    if (firstMs === null || lastMs === null || lastMs <= firstMs) return null;
    if (targetMs <= firstMs) {
      const x0 = ts.logicalToCoordinate(0);
      const x1 = ts.logicalToCoordinate(1);
      const step = (x0 !== null && x1 !== null && x1 > x0) ? (x1 - x0) : 6;
      return x0 !== null ? x0 - ((firstMs - targetMs) / Math.max(86400000, parseDateMs(bars[1].time) - firstMs)) * step : 0;
    }
    if (targetMs >= lastMs) {
      const xl = ts.logicalToCoordinate(bars.length - 1);
      const xp = ts.logicalToCoordinate(bars.length - 2);
      const step = (xl !== null && xp !== null && xl > xp) ? (xl - xp) : 6;
      const dtTail = Math.max(86400000, lastMs - parseDateMs(bars[bars.length - 2].time));
      return xl !== null ? xl + ((targetMs - lastMs) / dtTail) * step : Math.max(10, width - 64);
    }
    while (lo + 1 < hi) {
      const mid = (lo + hi) >> 1;
      const ms = parseDateMs(bars[mid].time);
      if (ms !== null && ms <= targetMs) lo = mid; else hi = mid;
    }
    const msLo = parseDateMs(bars[lo].time);
    const msHi = parseDateMs(bars[hi].time);
    const xLo = ts.logicalToCoordinate(lo);
    const xHi = ts.logicalToCoordinate(hi);
    if (xLo === null || xHi === null || msLo === null || msHi === null || msHi <= msLo) return null;
    return xLo + ((targetMs - msLo) / (msHi - msLo)) * (xHi - xLo);
  }

  _renderLinkedSvgs() {
    this._renderRegimeSvg();
    this._renderTimelineSvg();
    this._updateCursorLines();
  }

  _renderRegimeSvg() {
    const svg = this.regimeSvg;
    if (!svg) return;
    const width = Math.max(320, this.priceHost?.clientWidth || 720);
    const height = 74;
    svg.setAttribute('viewBox', `0 0 ${width} ${height}`);
    svg.setAttribute('height', String(height));
    svg.innerHTML = '';
    svg.appendChild(elSvg('rect', { x: 0, y: 0, width, height, fill: '#0f172a' }));

    const bands = (this.payload?.pane_regime?.bands) || [];
    if (!bands.length) {
      svg.appendChild(elSvg('text', { x: 12, y: 40, fill: '#64748b', 'font-size': 11 }, '当前模式/截点暂无主导因子色带'));
      return;
    }

    for (const band of bands) {
      const x1 = this._dateToX(band.start, width);
      const x2 = this._dateToX(band.end, width);
      if (x1 === null || x2 === null) continue;
      const lx = Math.max(0, Math.min(x1, x2));
      const rx = Math.min(width, Math.max(x1, x2));
      const bw = Math.max(4, rx - lx);
      if (rx < 0 || lx > width) continue;
      const g = elSvg('g', { class: 'ck-svg-item' });
      g.appendChild(elSvg('rect', {
        x: lx, y: 12, width: bw, height: 48, rx: 4,
        fill: TONE_COLOR[band.tone] || TONE_COLOR.neutral,
        stroke: TONE_STROKE[band.tone] || TONE_STROKE.neutral,
        'stroke-width': 1,
      }));
      if (bw >= 44) {
        g.appendChild(elSvg('text', { x: lx + 6, y: 31, fill: '#f8fafc', 'font-size': 10, 'font-weight': 600 }, truncText(band.primary_label || band.checkpoint_id, Math.floor(bw / 6.5))));
        g.appendChild(elSvg('text', { x: lx + 6, y: 48, fill: '#cbd5e1', 'font-size': 9 }, truncText(`[${band.epistemic_domain || 'world'}] ${band.verdict_tier || ''}`, Math.floor(bw / 5.5))));
      }
      g.addEventListener('click', () => this.onSelectItem?.({ kind: 'regime_band', data: band }));
      svg.appendChild(g);
    }
    svg.appendChild(elSvg('line', { class: 'ck-cursor-line', x1: -10, y1: 0, x2: -10, y2: height, stroke: '#94a3b8', 'stroke-dasharray': '3,3', 'stroke-width': 1, opacity: 0 }));
  }

  _renderTimelineSvg() {
    const svg = this.timelineSvg;
    if (!svg) return;
    const width = Math.max(320, this.priceHost?.clientWidth || 720);
    const bunits = (this.payload?.pane_timeline?.business_units) || [];
    const claims = (this.payload?.pane_timeline?.claims) || [];
    const pulses = (this.payload?.pane_timeline?.event_pulses) || [];
    const lanes = bunits.length ? bunits : claims;
    const rowH = 22;
    const topPad = 24;
    const height = Math.max(82, topPad + Math.max(1, lanes.slice(0, 6).length) * rowH + 14);
    svg.setAttribute('viewBox', `0 0 ${width} ${height}`);
    svg.setAttribute('height', String(height));
    svg.innerHTML = '';
    svg.appendChild(elSvg('rect', { x: 0, y: 0, width, height, fill: '#0f172a' }));

    // Event pulses along top track
    for (const ev of pulses) {
      const ex = this._dateToX(ev.date, width);
      if (ex === null || ex < 0 || ex > width) continue;
      const color = ev.direction === 'tailwind' ? '#10b981' : (ev.direction === 'headwind' ? '#ef4444' : '#38bdf8');
      const d = elSvg('circle', { class: 'ck-svg-item', cx: ex, cy: 11, r: 4.5, fill: color, stroke: '#0f172a', 'stroke-width': 1 });
      d.addEventListener('click', () => this.onSelectItem?.({ kind: 'event_pulse', data: ev }));
      svg.appendChild(d);
    }

    if (!lanes.length) {
      svg.appendChild(elSvg('text', { x: 12, y: 52, fill: '#64748b', 'font-size': 11 }, '当前对象暂无业务版图 / 预期甘特条'));
    } else {
      lanes.slice(0, 6).forEach((item, idx) => {
        const x1 = this._dateToX(item.start, width);
        const x2 = this._dateToX(item.end, width);
        if (x1 === null || x2 === null) return;
        const lx = Math.max(0, Math.min(x1, x2));
        const rx = Math.min(width, Math.max(x1, x2));
        const bw = Math.max(6, rx - lx);
        if (rx < 0 || lx > width) return;
        const y = topPad + idx * rowH;
        const isClaim = Boolean(item.claim_id);
        const fill = isClaim ? (LIGHT_COLOR[item.light] || LIGHT_COLOR.gray) : 'rgba(56, 189, 248, 0.34)';
        const stroke = isClaim ? '#cbd5e1' : '#38bdf8';
        const g = elSvg('g', { class: 'ck-svg-item' });
        g.appendChild(elSvg('rect', { x: lx, y, width: bw, height: 16, rx: 3, fill, stroke, 'stroke-width': 1 }));
        if (bw >= 40) {
          const txt = isClaim ? item.label : item.unit_label;
          g.appendChild(elSvg('text', { x: lx + 5, y: y + 11.5, fill: '#f1f5f9', 'font-size': 9.5 }, truncText(txt, Math.floor(bw / 5.8))));
        }
        g.addEventListener('click', () => this.onSelectItem?.({ kind: isClaim ? 'claim' : 'business_unit', data: item }));
        svg.appendChild(g);
      });
    }
    svg.appendChild(elSvg('line', { class: 'ck-cursor-line', x1: -10, y1: 0, x2: -10, y2: height, stroke: '#94a3b8', 'stroke-dasharray': '3,3', 'stroke-width': 1, opacity: 0 }));
  }

  _updateCursorLines() {
    for (const svg of [this.regimeSvg, this.timelineSvg]) {
      if (!svg) continue;
      const line = svg.querySelector('.ck-cursor-line');
      if (!line) continue;
      if (this.cursorX === null) {
        line.setAttribute('opacity', '0');
      } else {
        line.setAttribute('x1', String(this.cursorX));
        line.setAttribute('x2', String(this.cursorX));
        line.setAttribute('opacity', '0.85');
      }
    }
  }

  destroy() {
    if (this._resizeObserver) {
      this._resizeObserver.disconnect();
      this._resizeObserver = null;
    }
    if (this.chart) {
      try { this.chart.remove(); } catch {}
      this.chart = null;
    }
    this.payload = null;
  }
}
