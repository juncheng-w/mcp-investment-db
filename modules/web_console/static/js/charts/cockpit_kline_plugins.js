// Shared KLineChart v9 custom indicator & overlay plugins (RFC-013, zero fetch()).
// Reused by Cycle Cockpit and future Quant visualization lens.

let registered = false;

export function formatMetricValue(rawValue, unit) {
  if (rawValue === null || rawValue === undefined || !Number.isFinite(Number(rawValue))) return '—';
  const num = Number(rawValue);
  if (unit === 'percent') {
    const sign = num > 0 ? '+' : '';
    return `${sign}${num.toFixed(1)}%`;
  }
  if (unit === 'days') return `${num.toFixed(1)} 天`;
  if (unit === 'price') return num.toFixed(2);
  if (unit === 'ratio') return num.toFixed(3);
  return num.toFixed(2);
}

function getLineDash(lineStyle) {
  if (lineStyle === 'dotted') return [2, 3];
  if (lineStyle === 'dashed') return [6, 4];
  return [];
}

function parseHexRgba(hex, alpha) {
  const s = String(hex || '').trim();
  if (!/^#[0-9a-fA-F]{6}$/.test(s)) return `rgba(56, 189, 248, ${alpha})`;
  const r = parseInt(s.slice(1, 3), 16);
  const g = parseInt(s.slice(3, 5), 16);
  const b = parseInt(s.slice(5, 7), 16);
  return `rgba(${r}, ${g}, ${b}, ${alpha})`;
}

export function ensureKlinePluginsRegistered(klinecharts) {
  if (!klinecharts || registered) return;
  registered = true;

  // 1. PoT Fundamental Step-Line Indicator (dedicated sub-pane, percent scaled x100)
  klinecharts.registerIndicator({
    name: 'POT_FUNDAMENTAL',
    shortName: 'PoT',
    precision: 1,
    series: 'normal',
    shouldFormatBigNumber: false,
    figures: [{ key: 'v', title: '', type: 'line' }],
    calc: (kLineDataList, indicator) => {
      const ext = indicator.extendData || {};
      const byTs = ext.byTs || {};
      const scale = ext.unit === 'percent' ? 100 : 1;
      return kLineDataList.map((bar) => {
        const hit = byTs[bar.timestamp];
        if (!hit || hit.value === null || hit.value === undefined || !Number.isFinite(Number(hit.value))) {
          return { v: undefined };
        }
        return {
          v: Number(hit.value) * scale,
          validDate: hit.validDate || '',
          knownAt: hit.knownAt || '',
          isStale: Boolean(hit.isStale),
        };
      });
    },
    createTooltipDataSource: ({ kLineDataList, indicator, crosshair }) => {
      const ext = indicator.extendData || {};
      const idx = crosshair && Number.isInteger(crosshair.dataIndex)
        ? crosshair.dataIndex
        : kLineDataList.length - 1;
      const row = (indicator.result && indicator.result[idx]) || null;
      const unitTag = ext.unit === 'percent' ? ' (%)' : (ext.unit === 'days' ? ' (天)' : '');
      const name = `${ext.label || indicator.shortName}${unitTag}`;
      const color = ext.color || '#a78bfa';
      if (!row || row.v === undefined || !Number.isFinite(row.v)) {
        return { name, values: [{ title: '', value: { text: '无PoT数据', color: '#94a3b8' } }] };
      }
      const valText = formatMetricValue(row.v, ext.unit || 'raw');
      const parts = [{ title: '', value: { text: valText, color } }];
      if (row.validDate) parts.push({ title: '期:', value: { text: row.validDate, color: '#cbd5e1' } });
      if (row.knownAt) parts.push({ title: '披露:', value: { text: row.knownAt, color: '#cbd5e1' } });
      if (row.isStale) parts.push({ title: '', value: { text: '[超期]', color: '#fbbf24' } });
      return { name, values: parts };
    },
    draw: ({ ctx, kLineDataList, indicator, visibleRange, bounding, xAxis, yAxis }) => {
      const ext = indicator.extendData || {};
      const res = indicator.result || [];
      if (!res.length || !bounding) return true;
      const from = Math.max(0, (visibleRange.from ?? 0) - 1);
      const to = Math.min(kLineDataList.length - 1, (visibleRange.to ?? (kLineDataList.length - 1)) + 1);

      // Optional zero reference dashed line
      if (ext.zeroLine) {
        const y0 = yAxis.convertToPixel(0);
        if (Number.isFinite(y0) && y0 >= 0 && y0 <= bounding.height) {
          ctx.save();
          ctx.strokeStyle = 'rgba(148, 163, 184, 0.38)';
          ctx.lineWidth = 1;
          ctx.setLineDash([4, 4]);
          ctx.beginPath();
          ctx.moveTo(0, y0);
          ctx.lineTo(bounding.width, y0);
          ctx.stroke();
          ctx.restore();
        }
      }

      // Crisp step line skipping missing/null points (never draws false zero)
      ctx.save();
      ctx.strokeStyle = ext.color || '#a78bfa';
      ctx.fillStyle = ext.color || '#a78bfa';
      ctx.lineWidth = 1.9;
      ctx.setLineDash([]);
      let started = false;
      let prevY = null;
      let ptsDrawn = 0;
      let lastX = 0;
      let lastY = 0;
      ctx.beginPath();
      for (let i = from; i <= to; i += 1) {
        const row = res[i];
        if (!row || row.v === undefined || !Number.isFinite(row.v)) {
          if (ptsDrawn === 1) {
            ctx.stroke();
            ctx.beginPath();
            ctx.arc(lastX, lastY, 2.5, 0, Math.PI * 2);
            ctx.fill();
            ctx.beginPath();
          }
          started = false;
          prevY = null;
          ptsDrawn = 0;
          continue;
        }
        const x = xAxis.convertToPixel(i);
        const y = yAxis.convertToPixel(row.v);
        if (!Number.isFinite(x) || !Number.isFinite(y)) continue;
        if (!started) {
          ctx.moveTo(x, y);
          started = true;
        } else {
          ctx.lineTo(x, prevY);
          ctx.lineTo(x, y);
        }
        prevY = y;
        lastX = x;
        lastY = y;
        ptsDrawn += 1;
      }
      ctx.stroke();
      if (ptsDrawn === 1) {
        ctx.beginPath();
        ctx.arc(lastX, lastY, 2.5, 0, Math.PI * 2);
        ctx.fill();
      }
      ctx.restore();
      return true;
    },
  });

  // 2. External Custom Series Indicator (main pane for price, sub-pane for others)
  klinecharts.registerIndicator({
    name: 'EXT_CUSTOM_SERIES',
    shortName: 'EXT',
    precision: 2,
    series: 'normal',
    shouldFormatBigNumber: false,
    figures: [{ key: 'v', title: '', type: 'line' }],
    calc: (kLineDataList, indicator) => {
      const ext = indicator.extendData || {};
      const byTs = ext.byTs || {};
      const scale = ext.unit === 'percent' ? 100 : 1;
      return kLineDataList.map((bar) => {
        const hit = byTs[bar.timestamp];
        if (!hit || hit.value === null || hit.value === undefined || !Number.isFinite(Number(hit.value))) {
          return { v: undefined };
        }
        return { v: Number(hit.value) * scale, knownAt: hit.knownAt || '' };
      });
    },
    createTooltipDataSource: ({ kLineDataList, indicator, crosshair }) => {
      const ext = indicator.extendData || {};
      const idx = crosshair && Number.isInteger(crosshair.dataIndex)
        ? crosshair.dataIndex
        : kLineDataList.length - 1;
      const row = (indicator.result && indicator.result[idx]) || null;
      const color = ext.color || '#38bdf8';
      const valText = row && row.v !== undefined ? formatMetricValue(row.v, ext.unit || 'raw') : '—';
      const values = [{ title: '', value: { text: valText, color } }];
      if (ext.sourceSystem) values.push({ title: '', value: { text: ext.sourceSystem, color: '#94a3b8' } });
      return { name: ext.label || 'EXT', values };
    },
    draw: ({ ctx, kLineDataList, indicator, visibleRange, xAxis, yAxis }) => {
      const ext = indicator.extendData || {};
      const res = indicator.result || [];
      if (!res.length) return true;
      const from = Math.max(0, (visibleRange.from ?? 0) - 1);
      const to = Math.min(kLineDataList.length - 1, (visibleRange.to ?? (kLineDataList.length - 1)) + 1);
      ctx.save();
      ctx.strokeStyle = ext.color || '#38bdf8';
      ctx.fillStyle = ext.color || '#38bdf8';
      ctx.lineWidth = 1.6;
      ctx.setLineDash(getLineDash(ext.lineType));
      let started = false;
      let ptsDrawn = 0;
      let lastX = 0;
      let lastY = 0;
      ctx.beginPath();
      for (let i = from; i <= to; i += 1) {
        const row = res[i];
        if (!row || row.v === undefined || !Number.isFinite(row.v)) {
          if (ptsDrawn === 1) {
            ctx.stroke();
            ctx.beginPath();
            ctx.arc(lastX, lastY, 2.5, 0, Math.PI * 2);
            ctx.fill();
            ctx.beginPath();
          }
          started = false;
          ptsDrawn = 0;
          continue;
        }
        const x = xAxis.convertToPixel(i);
        const y = yAxis.convertToPixel(row.v);
        if (!Number.isFinite(x) || !Number.isFinite(y)) continue;
        if (!started) {
          ctx.moveTo(x, y);
          started = true;
        } else {
          ctx.lineTo(x, y);
        }
        lastX = x;
        lastY = y;
        ptsDrawn += 1;
      }
      ctx.stroke();
      if (ptsDrawn === 1) {
        ctx.beginPath();
        ctx.arc(lastX, lastY, 2.5, 0, Math.PI * 2);
        ctx.fill();
      }
      ctx.restore();
      return true;
    },
  });

  // 3. External Reference Horizontal Level / Segment Overlay (locked read-only)
  klinecharts.registerOverlay({
    name: 'EXT_PRICE_LEVEL',
    totalStep: 2,
    lock: true,
    needDefaultPointFigure: false,
    needDefaultXAxisFigure: false,
    needDefaultYAxisFigure: false,
    createPointFigures: ({ coordinates, bounding, overlay }) => {
      if (!coordinates || !coordinates.length || !bounding) return [];
      const ext = overlay.extendData || {};
      const color = ext.color || '#f59e0b';
      const y = coordinates[0].y;
      if (!Number.isFinite(y)) return [];
      const bounded = Boolean(ext.bounded && coordinates.length >= 2);
      const rawX1 = bounded ? Math.min(coordinates[0].x, coordinates[1].x) : 0;
      const rawX2 = bounded ? Math.max(coordinates[0].x, coordinates[1].x) : bounding.width;
      if (bounded && (rawX2 < 0 || rawX1 > bounding.width)) return [];
      const x1 = Math.max(0, rawX1);
      const x2 = Math.min(bounding.width, Math.max(rawX1 + 4, rawX2));
      const dash = ext.lineStyle === 'solid' ? [] : (ext.lineStyle === 'dotted' ? [2, 3] : [6, 4]);
      const styleType = ext.lineStyle === 'solid' ? 'solid' : 'dashed';
      const labelText = `${ext.label || ext.kind || '参考位'} · ${Number(ext.price || 0).toFixed(2)}`;
      return [
        {
          type: 'line',
          attrs: { coordinates: [{ x: x1, y }, { x: x2, y }] },
          styles: { style: styleType, color, size: 1.4, dashedValue: dash },
        },
        {
          type: 'text',
          ignoreEvent: false,
          attrs: {
            x: Math.max(4, Math.min(bounding.width - 8, x2 - 6)),
            y: y - 4,
            text: labelText,
            align: 'right',
            baseline: 'bottom',
          },
          styles: {
            color: '#f8fafc',
            backgroundColor: parseHexRgba(color, 0.82),
            borderRadius: 3,
            paddingLeft: 5,
            paddingRight: 5,
            paddingTop: 2,
            paddingBottom: 2,
            size: 10,
          },
        },
      ];
    },
  });

  // 4. External Reference Price Zone Overlay (locked semi-transparent band)
  klinecharts.registerOverlay({
    name: 'EXT_PRICE_ZONE',
    totalStep: 3,
    lock: true,
    needDefaultPointFigure: false,
    needDefaultXAxisFigure: false,
    needDefaultYAxisFigure: false,
    createPointFigures: ({ coordinates, bounding, overlay }) => {
      if (!coordinates || coordinates.length < 2 || !bounding) return [];
      const ext = overlay.extendData || {};
      const color = ext.color || '#10b981';
      const rawX1 = ext.bounded ? Math.min(coordinates[0].x, coordinates[1].x) : 0;
      const rawX2 = ext.bounded ? Math.max(coordinates[0].x, coordinates[1].x) : bounding.width;
      if (ext.bounded && (rawX2 < 0 || rawX1 > bounding.width)) return [];
      const x1 = Math.max(0, rawX1);
      const x2 = Math.min(bounding.width, Math.max(rawX1 + 6, rawX2));
      const y1 = Math.min(coordinates[0].y, coordinates[1].y);
      const y2 = Math.max(coordinates[0].y, coordinates[1].y);
      if (!Number.isFinite(y1) || !Number.isFinite(y2) || x2 <= x1) return [];
      const labelText = `${ext.label || '参考区间'} [${Number(ext.priceLow || 0).toFixed(2)}–${Number(ext.priceHigh || 0).toFixed(2)}]`;
      return [
        {
          type: 'rect',
          attrs: { x: x1, y: y1, width: x2 - x1, height: Math.max(4, y2 - y1) },
          styles: {
            style: 'stroke_fill',
            color: parseHexRgba(color, 0.16),
            borderColor: parseHexRgba(color, 0.65),
            borderSize: 1,
          },
        },
        {
          type: 'text',
          ignoreEvent: false,
          attrs: { x: x1 + 6, y: y1 + 4, text: labelText, align: 'left', baseline: 'top' },
          styles: { color: '#f1f5f9', size: 10 },
        },
      ];
    },
  });
}
