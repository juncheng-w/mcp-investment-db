// Pure multi-pane synchronized renderer for Cycle Cockpit (RFC-013):
// Top panes: offline KLineChart v9.8.12 (main candles/area + MA/EMA + external overlays + independent VOL & PoT sub-panes).
// Middle & Bottom panes: native SVG synced with 0px offset to candle_pane main plot bounds.
// Strictly ZERO fetch() calls and explicit klinecharts.dispose() cleanup.

import { ensureKlinePluginsRegistered } from './cockpit_kline_plugins.js';
import {
  alignPointsToBars,
  buildChartStyles,
  mapSeriesToTimestamp,
  parseDateMs,
  renderRegimeSvg,
  renderTimelineSvg,
  updateSvgCursorLines,
} from './cockpit_svg_panes.js';

const POT_COLORS = ['#a78bfa', '#38bdf8'];

export class CockpitPanes {
  constructor({ priceHost, regimeSvg, timelineSvg, onSelectItem = null }) {
    this.priceHost = priceHost;
    this.regimeSvg = regimeSvg;
    this.timelineSvg = timelineSvg;
    this.onSelectItem = onSelectItem;
    this.chart = null;
    this.payload = null;
    this._kBars = [];
    this.logScale = false;
    this.showVolume = false;
    this.showOverlays = true;
    this.maConfig = { type: 'none', periods: [] };
    this.cursorX = null;
    this._resizeObserver = null;
    this._renderRaf = 0;
  }

  _scheduleSvgRender() {
    if (this._renderRaf) return;
    this._renderRaf = requestAnimationFrame(() => {
      this._renderRaf = 0;
      this._renderLinkedSvgs();
    });
  }

  _disposeChart() {
    if (this._renderRaf) {
      cancelAnimationFrame(this._renderRaf);
      this._renderRaf = 0;
    }
    if (this._resizeObserver) {
      this._resizeObserver.disconnect();
      this._resizeObserver = null;
    }
    if (this.chart && window.klinecharts && this.priceHost) {
      try { window.klinecharts.dispose(this.priceHost); } catch {}
    }
    this.chart = null;
  }

  _initChart(isLine) {
    const kc = window.klinecharts;
    if (!this.priceHost) return;
    if (!kc) {
      this.priceHost.innerHTML = '<div class="pipe-muted" style="padding:18px">离线图表库 KLineCharts 未加载</div>';
      return;
    }
    ensureKlinePluginsRegistered(kc);
    this.priceHost.innerHTML = '';
    this.priceHost.style.background = '#0f172a';
    this.chart = kc.init(this.priceHost, {
      locale: 'zh-CN',
      styles: buildChartStyles(isLine, this.logScale),
    });
    if (!this.chart) return;

    this.chart.subscribeAction('onScroll', () => this._scheduleSvgRender());
    this.chart.subscribeAction('onZoom', () => this._scheduleSvgRender());
    this.chart.subscribeAction('onVisibleRangeChange', () => this._scheduleSvgRender());
    this.chart.subscribeAction('onCrosshairChange', (data) => {
      const plot = this._getPlotBounds();
      if (!data || !Number.isFinite(data.x)) {
        this.cursorX = null;
      } else {
        const snapped = Number.isFinite(data.realX) ? data.realX : data.x;
        this.cursorX = plot.left + snapped;
      }
      updateSvgCursorLines([this.regimeSvg, this.timelineSvg], this.cursorX, plot);
    });

    if (typeof ResizeObserver === 'function') {
      this._resizeObserver = new ResizeObserver(() => {
        if (!this.chart) return;
        this.chart.resize();
        this._scheduleSvgRender();
      });
      this._resizeObserver.observe(this.priceHost);
    }
  }

  _hasNonPositiveBars() {
    return this._kBars.some((b) => !(b.low > 0 && b.high > 0 && b.close > 0));
  }

  _computeSubPaneCount() {
    const p = this.payload?.pane_price || {};
    const ov = this.payload?.pane_overlays || {};
    const funds = Array.isArray(p.fundamental_overlays)
      ? p.fundamental_overlays.filter((f) => Array.isArray(f.points) && f.points.length > 0)
      : [];
    const customSubs = this.showOverlays
      ? (ov.custom_series || []).filter((s) => s.pane !== 'main')
      : [];
    const hasVol = this.showVolume && p.series_kind === 'ohlcv';
    return (hasVol ? 1 : 0) + funds.length + customSubs.length;
  }

  _rebuildAll() {
    this._disposeChart();
    if (!this.payload) {
      this._renderLinkedSvgs();
      return;
    }
    const p = this.payload.pane_price || {};
    const bars = Array.isArray(p.bars) ? p.bars : [];
    const isLine = p.series_kind !== 'ohlcv';
    const subCount = this._computeSubPaneCount();
    const totalH = 310 + subCount * 108;
    if (this.priceHost) this.priceHost.style.height = `${totalH}px`;

    this._initChart(isLine);
    if (!this.chart) return;

    this._kBars = bars
      .map((b) => {
        const ts = parseDateMs(b.time);
        if (ts === null) return null;
        if (isLine) {
          const val = Number(b.value);
          if (!Number.isFinite(val)) return null;
          return { timestamp: ts, open: val, high: val, low: val, close: val };
        }
        const row = {
          timestamp: ts,
          open: Number(b.open),
          high: Number(b.high),
          low: Number(b.low),
          close: Number(b.close),
        };
        if (b.volume !== null && b.volume !== undefined && Number.isFinite(Number(b.volume))) {
          row.volume = Number(b.volume);
        }
        return row;
      })
      .filter(Boolean);

    if (this.logScale && this._hasNonPositiveBars()) {
      this.logScale = false;
      this.chart.setStyles({ yAxis: { type: 'normal' } });
    }
    this.chart.setPriceVolumePrecision(2, 0);
    this.chart.applyNewData(this._kBars);
    this._applyMainMa();

    if (this.showVolume && !isLine) {
      this.chart.createIndicator('VOL', false, { id: 'vol_pane', height: 78, minHeight: 54, dragEnabled: true });
    }

    const funds = Array.isArray(p.fundamental_overlays) ? p.fundamental_overlays : [];
    funds.forEach((f, idx) => {
      const pts = Array.isArray(f.points) ? f.points : [];
      if (!pts.length) return;
      this.chart.createIndicator(
        {
          name: 'POT_FUNDAMENTAL',
          shortName: f.label || f.metric || 'PoT',
          precision: 1,
          extendData: {
            label: f.label || f.metric,
            unit: f.unit || 'raw',
            zeroLine: Boolean(f.zero_line),
            color: POT_COLORS[idx % POT_COLORS.length],
            byTs: mapSeriesToTimestamp(pts),
          },
        },
        false,
        { id: `pot_pane_${idx}`, height: 112, minHeight: 72, dragEnabled: true }
      );
    });

    this._applyExternalOverlays();
    this.fitAll();
  }

  _applyMainMa() {
    if (!this.chart) return;
    try { this.chart.removeIndicator('candle_pane', 'MA'); } catch {}
    try { this.chart.removeIndicator('candle_pane', 'EMA'); } catch {}
    const { type, periods } = this.maConfig || { type: 'none', periods: [] };
    if ((type === 'MA' || type === 'EMA') && Array.isArray(periods) && periods.length) {
      this.chart.createIndicator({ name: type, calcParams: periods }, true, { id: 'candle_pane' });
    }
  }

  _resolveBarAnchor(isoDate, isEnd) {
    const n = this._kBars.length;
    if (!n) return null;
    if (!isoDate) {
      const idx = isEnd ? n - 1 : 0;
      return { dataIndex: idx, timestamp: this._kBars[idx].timestamp };
    }
    const targetMs = parseDateMs(isoDate);
    if (targetMs === null) {
      const idx = isEnd ? n - 1 : 0;
      return { dataIndex: idx, timestamp: this._kBars[idx].timestamp };
    }
    if (targetMs <= this._kBars[0].timestamp) return { dataIndex: 0, timestamp: this._kBars[0].timestamp };
    if (targetMs >= this._kBars[n - 1].timestamp) return { dataIndex: n - 1, timestamp: this._kBars[n - 1].timestamp };
    let lo = 0;
    let hi = n - 1;
    while (lo + 1 < hi) {
      const mid = (lo + hi) >> 1;
      if (this._kBars[mid].timestamp <= targetMs) lo = mid; else hi = mid;
    }
    const idx = isEnd ? lo : (this._kBars[lo].timestamp === targetMs ? lo : hi);
    return { dataIndex: Math.min(n - 1, idx), timestamp: this._kBars[Math.min(n - 1, idx)].timestamp };
  }

  _applyExternalOverlays() {
    if (!this.chart || !this.showOverlays || !this._kBars.length) return;
    const ov = this.payload?.pane_overlays || {};
    const customList = Array.isArray(ov.custom_series) ? ov.custom_series : [];
    customList.forEach((s, idx) => {
      const byTs = alignPointsToBars(this._kBars, s.points);
      const isMain = s.pane === 'main' && s.unit === 'price';
      this.chart.createIndicator(
        {
          name: 'EXT_CUSTOM_SERIES',
          shortName: s.label || s.series_id,
          precision: 2,
          extendData: {
            label: s.label || s.series_id,
            unit: s.unit || 'raw',
            lineType: s.line_type || 'solid',
            color: s.color || '#38bdf8',
            sourceSystem: s.source_system || '',
            byTs,
          },
        },
        isMain,
        isMain ? { id: 'candle_pane' } : { id: `ext_pane_${idx}`, height: 100, minHeight: 68, dragEnabled: true }
      );
    });

    (ov.price_levels || []).forEach((lvl) => {
      const bounded = Boolean(lvl.start_date || lvl.end_date);
      const a1 = this._resolveBarAnchor(lvl.start_date, false);
      const a2 = this._resolveBarAnchor(lvl.end_date, true);
      const points = bounded
        ? [{ dataIndex: a1.dataIndex, timestamp: a1.timestamp, value: Number(lvl.price) }, { dataIndex: a2.dataIndex, timestamp: a2.timestamp, value: Number(lvl.price) }]
        : [{ dataIndex: a2.dataIndex, timestamp: a2.timestamp, value: Number(lvl.price) }];
      this.chart.createOverlay({
        name: 'EXT_PRICE_LEVEL',
        id: `lvl_${lvl.overlay_id}`,
        lock: true,
        points,
        extendData: {
          label: lvl.label,
          kind: lvl.kind,
          price: lvl.price,
          lineStyle: lvl.line_style,
          color: lvl.color,
          bounded,
        },
        onClick: () => this.onSelectItem?.({ kind: 'price_level', data: lvl }),
      }, 'candle_pane');
    });

    (ov.price_zones || []).forEach((z) => {
      const bounded = Boolean(z.start_date || z.end_date);
      const a1 = this._resolveBarAnchor(z.start_date, false);
      const a2 = this._resolveBarAnchor(z.end_date, true);
      this.chart.createOverlay({
        name: 'EXT_PRICE_ZONE',
        id: `zone_${z.overlay_id}`,
        lock: true,
        points: [
          { dataIndex: a1.dataIndex, timestamp: a1.timestamp, value: Number(z.price_high) },
          { dataIndex: a2.dataIndex, timestamp: a2.timestamp, value: Number(z.price_low) },
        ],
        extendData: {
          label: z.label,
          kind: z.kind,
          priceLow: z.price_low,
          priceHigh: z.price_high,
          color: z.color,
          bounded,
        },
        onClick: () => this.onSelectItem?.({ kind: 'price_zone', data: z }),
      }, 'candle_pane');
    });
  }

  setLogScale(enabled) {
    const wantsLog = Boolean(enabled);
    this.logScale = wantsLog && !this._hasNonPositiveBars();
    if (!this.chart) return false;
    this.chart.setStyles({ yAxis: { type: this.logScale ? 'log' : 'normal' } });
    this._scheduleSvgRender();
    return this.logScale;
  }

  setMaConfig(cfg) {
    this.maConfig = cfg || { type: 'none', periods: [] };
    this._applyMainMa();
  }

  setShowVolume(enabled) {
    this.showVolume = Boolean(enabled);
    if (this.payload) this._rebuildAll();
  }

  setShowOverlays(enabled) {
    this.showOverlays = Boolean(enabled);
    if (this.payload) this._rebuildAll();
  }

  fitAll() {
    if (!this.chart) return;
    const plot = this._getPlotBounds();
    const count = this._kBars.length;
    if (count > 0) {
      const usableW = Math.max(120, plot.width - 18);
      const barSpace = Math.max(1, Math.min(28, usableW / Math.max(1, count)));
      this.chart.setBarSpace(barSpace);
      this.chart.setOffsetRightDistance(10);
      this.chart.scrollToRealTime(0);
    }
    this._scheduleSvgRender();
  }

  setData(payload) {
    this.payload = payload;
    this._rebuildAll();
  }

  _getPlotBounds() {
    const containerW = Math.max(320, this.priceHost?.clientWidth || 720);
    if (this.chart && typeof this.chart.getSize === 'function') {
      const sz = this.chart.getSize('candle_pane', 'main');
      if (sz && Number.isFinite(sz.width) && sz.width > 0) {
        const left = Number.isFinite(sz.left) ? sz.left : 0;
        return { containerW, left, width: sz.width, right: left + sz.width };
      }
    }
    const rightPad = 62;
    return { containerW, left: 0, width: Math.max(120, containerW - rightPad), right: Math.max(120, containerW - rightPad) };
  }

  _idxToPlotX(idx) {
    if (!this.chart) return null;
    const px = this.chart.convertToPixel({ dataIndex: idx }, { paneId: 'candle_pane' });
    return (px && Number.isFinite(px.x)) ? px.x : null;
  }

  _dateToX(isoDate, plot) {
    if (!this.chart || !this._kBars.length) return null;
    const targetMs = parseDateMs(isoDate);
    if (targetMs === null) return null;
    const n = this._kBars.length;
    if (n === 1) {
      const only = this._idxToPlotX(0);
      return only !== null ? plot.left + only : plot.left + Math.round(plot.width / 2);
    }
    const firstMs = this._kBars[0].timestamp;
    const lastMs = this._kBars[n - 1].timestamp;
    if (targetMs <= firstMs) {
      const x0 = this._idxToPlotX(0);
      const x1 = this._idxToPlotX(1);
      const step = (x0 !== null && x1 !== null && x1 > x0) ? (x1 - x0) : 6;
      const dt = Math.max(86400000, this._kBars[1].timestamp - firstMs);
      return x0 !== null ? plot.left + x0 - ((firstMs - targetMs) / dt) * step : plot.left;
    }
    if (targetMs >= lastMs) {
      const xl = this._idxToPlotX(n - 1);
      const xp = this._idxToPlotX(n - 2);
      const step = (xl !== null && xp !== null && xl > xp) ? (xl - xp) : 6;
      const dt = Math.max(86400000, lastMs - this._kBars[n - 2].timestamp);
      return xl !== null ? plot.left + xl + ((targetMs - lastMs) / dt) * step : plot.right;
    }
    let lo = 0;
    let hi = n - 1;
    while (lo + 1 < hi) {
      const mid = (lo + hi) >> 1;
      if (this._kBars[mid].timestamp <= targetMs) lo = mid; else hi = mid;
    }
    const msLo = this._kBars[lo].timestamp;
    const msHi = this._kBars[hi].timestamp;
    const xLo = this._idxToPlotX(lo);
    const xHi = this._idxToPlotX(hi);
    if (xLo === null || xHi === null || msHi <= msLo) return null;
    const ratio = (targetMs - msLo) / (msHi - msLo);
    return plot.left + xLo + ratio * (xHi - xLo);
  }

  _renderLinkedSvgs() {
    const plot = this._getPlotBounds();
    const fn = (d, p) => this._dateToX(d, p);
    renderRegimeSvg(this.regimeSvg, this.payload, plot, fn, this.onSelectItem);
    renderTimelineSvg(this.timelineSvg, this.payload, plot, fn, this.onSelectItem);
    updateSvgCursorLines([this.regimeSvg, this.timelineSvg], this.cursorX, plot);
  }

  destroy() {
    this._disposeChart();
    this.payload = null;
    this._kBars = [];
  }
}
