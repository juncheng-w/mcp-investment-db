// Pure styling config & linked SVG pane renderers for Cycle Cockpit (RFC-013, zero fetch()).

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

function truncText(str, maxChars) {
  const s = String(str || '');
  return s.length > maxChars ? `${s.slice(0, Math.max(1, maxChars - 1))}…` : s;
}

export function parseDateMs(iso) {
  const t = Date.parse(`${String(iso || '').slice(0, 10)}T00:00:00Z`);
  return Number.isFinite(t) ? t : null;
}

export function mapSeriesToTimestamp(points) {
  const byTs = {};
  for (const pt of (points || [])) {
    if (!pt || pt.value === null || pt.value === undefined) continue;
    const ms = parseDateMs(pt.time);
    if (ms === null || !Number.isFinite(Number(pt.value))) continue;
    byTs[ms] = {
      value: Number(pt.value),
      validDate: pt.source_valid_date || '',
      knownAt: pt.source_known_at || pt.known_at || '',
      isStale: Boolean(pt.is_stale),
    };
  }
  return byTs;
}

// PoT LOCF alignment of daily/irregular external series onto weekly/monthly/daily kBars.
export function alignPointsToBars(kBars, points) {
  const byTs = {};
  const clean = (points || [])
    .map((pt) => {
      if (!pt || pt.value === null || pt.value === undefined) return null;
      const ms = parseDateMs(pt.time);
      const val = Number(pt.value);
      if (ms === null || !Number.isFinite(val)) return null;
      return { ms, value: val, knownAt: pt.known_at || pt.source_known_at || '' };
    })
    .filter(Boolean)
    .sort((a, b) => a.ms - b.ms);
  if (!clean.length || !(kBars || []).length) return byTs;
  let j = 0;
  let latest = null;
  for (const bar of kBars) {
    while (j < clean.length && clean[j].ms <= bar.timestamp) {
      latest = clean[j];
      j += 1;
    }
    if (latest !== null) {
      byTs[bar.timestamp] = { value: latest.value, validDate: '', knownAt: latest.knownAt, isStale: false };
    }
  }
  return byTs;
}

export function buildChartStyles(isLine, logScale) {
  return {
    grid: {
      show: true,
      horizontal: { show: true, size: 1, color: 'rgba(148, 163, 184, 0.10)', style: 'solid' },
      vertical: { show: true, size: 1, color: 'rgba(148, 163, 184, 0.08)', style: 'solid' },
    },
    candle: {
      type: isLine ? 'area' : 'candle_solid',
      bar: {
        upColor: '#10b981',
        downColor: '#ef4444',
        noChangeColor: '#94a3b8',
        upBorderColor: '#10b981',
        downBorderColor: '#ef4444',
        noChangeBorderColor: '#94a3b8',
        upWickColor: '#10b981',
        downWickColor: '#ef4444',
        noChangeWickColor: '#94a3b8',
      },
      area: {
        lineSize: 2,
        lineColor: '#38bdf8',
        value: 'close',
        backgroundColor: [
          { offset: 0, color: 'rgba(56, 189, 248, 0.02)' },
          { offset: 1, color: 'rgba(56, 189, 248, 0.22)' },
        ],
        point: { show: false },
      },
      priceMark: {
        high: { show: true, color: '#cbd5e1', textSize: 10 },
        low: { show: true, color: '#cbd5e1', textSize: 10 },
        last: {
          show: true,
          upColor: '#10b981',
          downColor: '#ef4444',
          noChangeColor: '#94a3b8',
          line: { show: true, style: 'dashed', size: 1, dashedValue: [3, 3] },
          text: { show: true, size: 10, color: '#f8fafc' },
        },
      },
      tooltip: {
        showRule: 'follow_cross',
        showType: 'standard',
        custom: [
          { title: '时 ', value: '{time}' },
          { title: '开 ', value: '{open}' },
          { title: '高 ', value: '{high}' },
          { title: '低 ', value: '{low}' },
          { title: '收 ', value: '{close}' },
        ],
        text: { size: 11, color: '#cbd5e1' },
      },
    },
    indicator: {
      tooltip: {
        showRule: 'always',
        showName: true,
        showParams: true,
        text: { size: 11, color: '#cbd5e1' },
      },
    },
    xAxis: {
      axisLine: { color: 'rgba(148, 163, 184, 0.25)' },
      tickLine: { color: 'rgba(148, 163, 184, 0.25)' },
      tickText: { color: '#94a3b8', size: 10 },
    },
    yAxis: {
      type: logScale ? 'log' : 'normal',
      position: 'right',
      inside: false,
      axisLine: { color: 'rgba(148, 163, 184, 0.25)' },
      tickLine: { color: 'rgba(148, 163, 184, 0.25)' },
      tickText: { color: '#94a3b8', size: 10 },
    },
    separator: {
      size: 1,
      color: 'rgba(148, 163, 184, 0.22)',
      fill: true,
      activeBackgroundColor: 'rgba(56, 189, 248, 0.16)',
    },
    crosshair: {
      show: true,
      horizontal: {
        line: { color: 'rgba(148, 163, 184, 0.55)', style: 'dashed', dashedValue: [3, 3] },
        text: { backgroundColor: '#1e293b', borderColor: '#475569', color: '#f8fafc', size: 10 },
      },
      vertical: {
        line: { color: 'rgba(148, 163, 184, 0.55)', style: 'dashed', dashedValue: [3, 3] },
        text: { backgroundColor: '#1e293b', borderColor: '#475569', color: '#f8fafc', size: 10 },
      },
    },
  };
}

export function renderRegimeSvg(svg, payload, plot, dateToX, onSelectItem) {
  if (!svg) return;
  const width = plot.containerW;
  const height = 74;
  svg.setAttribute('viewBox', `0 0 ${width} ${height}`);
  svg.setAttribute('height', String(height));
  svg.innerHTML = '';
  svg.appendChild(elSvg('rect', { x: 0, y: 0, width, height, fill: '#0f172a' }));
  svg.appendChild(elSvg('line', { x1: plot.right, y1: 0, x2: plot.right, y2: height, stroke: 'rgba(148, 163, 184, 0.20)', 'stroke-width': 1 }));

  const bands = (payload?.pane_regime?.bands) || [];
  if (!bands.length) {
    svg.appendChild(elSvg('text', { x: plot.left + 12, y: 40, fill: '#64748b', 'font-size': 11 }, '当前模式/截点暂无主导因子色带'));
    return;
  }

  for (const band of bands) {
    const x1 = dateToX(band.start, plot);
    const x2 = dateToX(band.end, plot);
    if (x1 === null || x2 === null) continue;
    const lx = Math.max(plot.left, Math.min(x1, x2));
    const rx = Math.min(plot.right, Math.max(x1, x2));
    if (rx <= plot.left || lx >= plot.right) continue;
    const bw = Math.max(4, rx - lx);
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
    g.addEventListener('click', () => onSelectItem?.({ kind: 'regime_band', data: band }));
    svg.appendChild(g);
  }
  svg.appendChild(elSvg('line', { class: 'ck-cursor-line', x1: -10, y1: 0, x2: -10, y2: height, stroke: '#94a3b8', 'stroke-dasharray': '3,3', 'stroke-width': 1, opacity: 0 }));
}

export function renderTimelineSvg(svg, payload, plot, dateToX, onSelectItem) {
  if (!svg) return;
  const width = plot.containerW;
  const bunits = (payload?.pane_timeline?.business_units) || [];
  const claims = (payload?.pane_timeline?.claims) || [];
  const pulses = (payload?.pane_timeline?.event_pulses) || [];
  const lanes = bunits.length ? bunits : claims;
  const rowH = 22;
  const topPad = 24;
  const height = Math.max(82, topPad + Math.max(1, lanes.slice(0, 6).length) * rowH + 14);
  svg.setAttribute('viewBox', `0 0 ${width} ${height}`);
  svg.setAttribute('height', String(height));
  svg.innerHTML = '';
  svg.appendChild(elSvg('rect', { x: 0, y: 0, width, height, fill: '#0f172a' }));
  svg.appendChild(elSvg('line', { x1: plot.right, y1: 0, x2: plot.right, y2: height, stroke: 'rgba(148, 163, 184, 0.20)', 'stroke-width': 1 }));

  for (const ev of pulses) {
    const ex = dateToX(ev.date, plot);
    if (ex === null || ex < plot.left || ex > plot.right) continue;
    const color = ev.direction === 'tailwind' ? '#10b981' : (ev.direction === 'headwind' ? '#ef4444' : '#38bdf8');
    const d = elSvg('circle', { class: 'ck-svg-item', cx: ex, cy: 11, r: 4.5, fill: color, stroke: '#0f172a', 'stroke-width': 1 });
    d.addEventListener('click', () => onSelectItem?.({ kind: 'event_pulse', data: ev }));
    svg.appendChild(d);
  }

  if (!lanes.length) {
    svg.appendChild(elSvg('text', { x: plot.left + 12, y: 52, fill: '#64748b', 'font-size': 11 }, '当前对象暂无业务版图 / 预期甘特条'));
  } else {
    lanes.slice(0, 6).forEach((item, idx) => {
      const x1 = dateToX(item.start, plot);
      const x2 = dateToX(item.end, plot);
      if (x1 === null || x2 === null) return;
      const lx = Math.max(plot.left, Math.min(x1, x2));
      const rx = Math.min(plot.right, Math.max(x1, x2));
      if (rx <= plot.left || lx >= plot.right) return;
      const bw = Math.max(6, rx - lx);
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
      g.addEventListener('click', () => onSelectItem?.({ kind: isClaim ? 'claim' : 'business_unit', data: item }));
      svg.appendChild(g);
    });
  }
  svg.appendChild(elSvg('line', { class: 'ck-cursor-line', x1: -10, y1: 0, x2: -10, y2: height, stroke: '#94a3b8', 'stroke-dasharray': '3,3', 'stroke-width': 1, opacity: 0 }));
}

export function updateSvgCursorLines(svgs, cursorX, plot) {
  const visible = cursorX !== null && cursorX >= plot.left && cursorX <= plot.right;
  for (const svg of svgs) {
    if (!svg) continue;
    const line = svg.querySelector('.ck-cursor-line');
    if (!line) continue;
    if (!visible) {
      line.setAttribute('opacity', '0');
    } else {
      line.setAttribute('x1', String(cursorX));
      line.setAttribute('x2', String(cursorX));
      line.setAttribute('opacity', '0.85');
    }
  }
}
