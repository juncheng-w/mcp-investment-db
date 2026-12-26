// V3.4 Cycle Cockpit multi-pane workspace view (RFC-013): KLineCharts, MA/EMA, VOL, 2 PoT sub-panes & external overlays.
import { apiFetch, escapeHtml, showToast } from '../api_client.js';
import { CockpitPanes } from '../charts/cockpit_panes.js';

let hostEl = null;
let panes = null;
let loadSeq = 0;
let catalogCache = {};
let state = {
  mode: 'lab',
  instrument_type: 'equity',
  symbol: 'NVDA',
  granularity: 'weekly',
  sub1: 'revenue_yoy',
  sub2: 'none',
  maPreset: 'none',
  maCustom: '10,30,120',
  showVolume: false,
  showOverlays: true,
  as_of: '',
  logScale: false,
};

function parseMaConfig() {
  if (state.maPreset === 'ma_std') return { type: 'MA', periods: [20, 60, 120] };
  if (state.maPreset === 'ema_std') return { type: 'EMA', periods: [12, 26] };
  if (state.maPreset === 'custom') {
    const nums = String(state.maCustom || '')
      .split(',')
      .map((s) => parseInt(s.trim(), 10))
      .filter((n) => Number.isInteger(n) && n >= 2 && n <= 500);
    const uniq = Array.from(new Set(nums)).slice(0, 6);
    return uniq.length ? { type: 'MA', periods: uniq } : { type: 'none', periods: [] };
  }
  return { type: 'none', periods: [] };
}

function getFundamentalMetricsList() {
  if (state.instrument_type !== 'equity') return [];
  const out = [];
  if (state.sub1 && state.sub1 !== 'none') out.push(state.sub1);
  if (state.sub2 && state.sub2 !== 'none' && !out.includes(state.sub2)) out.push(state.sub2);
  return out;
}

function renderDrawer(item) {
  const drawer = hostEl?.querySelector('#ck-drawer');
  if (!drawer) return;
  if (!item) {
    drawer.innerHTML = '<h4>证据溯源抽屉</h4><div class="pipe-muted">点击中舱主导色带、底舱业务版图/预期条、顶部事件圆点或主图外部参考位查看 PoT 详情。</div>';
    return;
  }
  const d = item.data || {};
  let html = '';
  if (item.kind === 'regime_band') {
    html = `
      <h4>主导色带 · ${escapeHtml(d.checkpoint_id || '')}</h4>
      <div class="ck-kv">
        <span class="k">区间</span><span>${escapeHtml(d.start)} → ${escapeHtml(d.end)}</span>
        <span class="k">认识论域</span><span>${escapeHtml(d.epistemic_domain || 'world')}</span>
        <span class="k">研究档位</span><span>${escapeHtml(d.verdict_tier || '—')}</span>
        <span class="k">主因子</span><span>${escapeHtml(d.primary_factor || '—')}</span>
        <span class="k">次因子/领跑</span><span>${escapeHtml(d.secondary_factor || '—')}</span>
      </div>
      <div>${escapeHtml(d.summary || '')}</div>
    `;
  } else if (item.kind === 'business_unit') {
    const share = d.revenue_share != null ? `${(Number(d.revenue_share) * 100).toFixed(1)}%` : '未披露 (null)';
    const nodes = (d.mounted_node_ids || []).map((n) => `<li><code>${escapeHtml(n)}</code></li>`).join('');
    html = `
      <h4>业务单元 · ${escapeHtml(d.unit_label || '')}</h4>
      <div class="ck-kv">
        <span class="k">映射 ID</span><span><code>${escapeHtml(d.mapping_id || '')}</code></span>
        <span class="k">暴露角色</span><span>${escapeHtml(d.exposure_role || '')}</span>
        <span class="k">生效区间</span><span>${escapeHtml(d.start)} → ${escapeHtml(d.end)}</span>
        <span class="k">首报披露日</span><span>${escapeHtml(d.disclosed_at || '—')}</span>
        <span class="k">分部占比</span><span>${escapeHtml(share)}</span>
      </div>
      <div><strong>挂载物理节点</strong><ul style="margin:4px 0 0 16px;padding:0">${nodes || '<li>—</li>'}</ul></div>
    `;
  } else if (item.kind === 'claim') {
    html = `
      <h4>预期条款 · ${escapeHtml(d.label || '')}</h4>
      <div class="ck-kv">
        <span class="k">生命周期</span><span>${escapeHtml(d.lifecycle_mode || '—')}</span>
        <span class="k">状态/灯色</span><span>${escapeHtml(d.status || '')} / ${escapeHtml(d.light || '')}</span>
        <span class="k">时间窗</span><span>${escapeHtml(d.start)} → ${escapeHtml(d.end)}</span>
      </div>
    `;
  } else if (item.kind === 'price_level' || item.kind === 'price_zone') {
    const isZone = item.kind === 'price_zone';
    const rng = isZone
      ? `${Number(d.price_low || 0).toFixed(2)} – ${Number(d.price_high || 0).toFixed(2)}`
      : `${Number(d.price || 0).toFixed(2)}`;
    const dates = d.start_date || d.end_date ? `${d.start_date || '—'} → ${d.end_date || '—'}` : '全图水平线';
    html = `
      <h4>外部参考${isZone ? '区间' : '位'} · ${escapeHtml(d.label || '')}</h4>
      <div class="ck-kv">
        <span class="k">类型</span><span>${escapeHtml(d.kind || '')}</span>
        <span class="k">价格</span><span>${escapeHtml(rng)}</span>
        <span class="k">有效区间</span><span>${escapeHtml(dates)}</span>
        <span class="k">可见日</span><span>${escapeHtml(d.known_at || '—')}</span>
        <span class="k">认识论域</span><span>${escapeHtml(d.epistemic_domain || '')} / ${escapeHtml(d.derivation_stage || '')}</span>
        <span class="k">来源系统</span><span><code>${escapeHtml(d.source_system || '')}</code></span>
      </div>
      <div>${escapeHtml(d.note || '')}</div>
      <div class="ck-disclaimer">外部量化参考位，仅供客观对照，非买卖建议。</div>
    `;
  } else {
    html = `
      <h4>事件节点 · ${escapeHtml(d.title || '')}</h4>
      <div class="ck-kv">
        <span class="k">日期</span><span>${escapeHtml(d.date || '—')}</span>
        <span class="k">类型</span><span>${escapeHtml(d.kind || '')}</span>
        <span class="k">方向</span><span>${escapeHtml(d.direction || 'neutral')}</span>
      </div>
      <div>${escapeHtml(d.summary || '')}</div>
    `;
  }
  if (state.instrument_type === 'equity') {
    html += `<div style="margin-top:10px"><a class="btn" href="#entity/ticker/${encodeURIComponent(state.symbol)}">跳转卡片工作台 (${escapeHtml(state.symbol)})</a></div>`;
  }
  drawer.innerHTML = html;
}

async function fetchCatalog(mode) {
  if (catalogCache[mode]) return catalogCache[mode];
  const cat = await apiFetch(`/api/ui/cockpit/catalog?mode=${encodeURIComponent(mode)}`);
  catalogCache[mode] = cat;
  return cat;
}

function buildSymbolOptions(cat) {
  const eqOpts = (cat.equities || []).map((e) => {
    const val = `equity:${e.symbol}`;
    const sel = state.instrument_type === 'equity' && state.symbol === e.symbol ? 'selected' : '';
    return `<option value="${escapeHtml(val)}" ${sel}>[股] ${escapeHtml(e.label)}</option>`;
  }).join('');
  const macroOpts = (cat.macro_series || []).map((m) => {
    const val = `macro_series:${m.symbol}`;
    const sel = state.instrument_type === 'macro_series' && state.symbol === m.symbol ? 'selected' : '';
    return `<option value="${escapeHtml(val)}" ${sel}>[${escapeHtml(m.epistemic_domain)}] ${escapeHtml(m.label)}</option>`;
  }).join('');
  return `<optgroup label="个股">${eqOpts}</optgroup><optgroup label="宽基 / 宏观序列">${macroOpts}</optgroup>`;
}

function buildFundOptions(selected, allowNone) {
  const opts = [];
  if (allowNone) opts.push(['none', '无']);
  opts.push(['revenue_yoy', 'PoT 营收YoY']);
  opts.push(['gross_margin', 'PoT 毛利率']);
  opts.push(['dio', 'PoT DIO库存']);
  opts.push(['roic', 'PoT ROIC']);
  if (!allowNone) opts.push(['none', '无']);
  return opts.map(([v, label]) => `<option value="${v}" ${selected === v ? 'selected' : ''}>${label}</option>`).join('');
}

function updateLogHint(payload) {
  const slot = hostEl?.querySelector('#ck-log-hint');
  const chk = hostEl?.querySelector('#ck-log-chk');
  const p = payload?.pane_price || {};
  const bars = Array.isArray(p.bars) ? p.bars : [];
  const hasNonPos = bars.some((b) => {
    if (p.series_kind === 'ohlcv') return !(Number(b.low) > 0 && Number(b.high) > 0 && Number(b.close) > 0);
    return !(Number(b.value) > 0);
  });
  if (chk) {
    chk.disabled = hasNonPos;
    if (hasNonPos && state.logScale) {
      state.logScale = false;
      chk.checked = false;
    }
  }
  if (!slot) return;
  if (hasNonPos) {
    slot.textContent = '含≤0值已禁对数';
    slot.style.display = 'inline-block';
    return;
  }
  if (p.series_kind !== 'ohlcv' || bars.length < 2 || state.logScale) {
    slot.textContent = '';
    slot.style.display = 'none';
    return;
  }
  let minP = Infinity;
  let maxP = 0;
  for (const b of bars) {
    if (Number.isFinite(Number(b.low)) && Number(b.low) > 0) minP = Math.min(minP, Number(b.low));
    if (Number.isFinite(Number(b.high))) maxP = Math.max(maxP, Number(b.high));
  }
  if (minP < Infinity && maxP / minP >= 10) {
    slot.textContent = '跨度>10x 建议开对数';
    slot.style.display = 'inline-block';
  } else {
    slot.style.display = 'none';
  }
}

async function loadSeries() {
  if (!hostEl) return;
  const seq = ++loadSeq;
  const metaSlot = hostEl.querySelector('#ck-meta-line');
  if (metaSlot) metaSlot.textContent = '正在加载多窗格 PoT 投影...';
  const metrics = getFundamentalMetricsList();
  const qs = new URLSearchParams({
    mode: state.mode,
    instrument_type: state.instrument_type,
    symbol: state.symbol,
    granularity: state.granularity,
    fundamental_metrics: metrics.join(','),
    include_overlays: 'true',
  });
  if (state.as_of) qs.set('as_of', state.as_of);

  let payload;
  try {
    payload = await apiFetch(`/api/ui/cockpit/series?${qs.toString()}`);
  } catch (err) {
    if (seq !== loadSeq || !hostEl?.isConnected) return;
    if (metaSlot) metaSlot.textContent = `加载失败：${err.message}`;
    showToast(`复盘舱加载失败：${err.message}`, 'err');
    return;
  }
  if (seq !== loadSeq || !hostEl?.isConnected) return;
  if (panes) {
    panes.logScale = state.logScale;
    panes.showVolume = state.showVolume;
    panes.showOverlays = state.showOverlays;
    panes.maConfig = parseMaConfig();
    panes.setData(payload);
  }
  const m = payload.meta || {};
  const rng = Array.isArray(m.date_range) && m.date_range.length === 2 ? `${m.date_range[0]} → ${m.date_range[1]}` : '无数据';
  if (metaSlot) {
    metaSlot.textContent = `${m.label || state.symbol} · 域: ${m.epistemic_domain} · 复权: ${m.adjustment_policy} · ${rng} · ${payload.pane_price?.bars?.length || 0} 根`;
  }
  const ov = payload.pane_overlays || {};
  const ovCount = (ov.price_levels?.length || 0) + (ov.price_zones?.length || 0) + (ov.custom_series?.length || 0);
  const ovLabel = hostEl.querySelector('#ck-ov-count');
  if (ovLabel) ovLabel.textContent = `(${ovCount})`;
  const cavSlot = hostEl.querySelector('#ck-caveats');
  if (cavSlot) {
    cavSlot.textContent = (m.data_caveats || []).length ? `数据注释：${m.data_caveats.join('；')}` : '';
  }
  const rpTitle = hostEl.querySelector('#ck-regime-label');
  if (rpTitle) {
    rpTitle.textContent = state.mode === 'lab'
      ? '中舱 · 物理瓶颈主导色带 (Lab · world_only)'
      : '中舱 · 实盘滚动风向月带 (Live · intel_hub)';
  }
  const tlTitle = hostEl.querySelector('#ck-tl-label');
  if (tlTitle) {
    tlTitle.textContent = state.mode === 'lab'
      ? '底舱 · PoT 逻辑业务版图 + 检查点脉冲 (Lab)'
      : '底舱 · 逻辑预期甘特 + 提交节点 (Live)';
  }
  updateLogHint(payload);
  renderDrawer(null);
}

async function renderShell() {
  if (!hostEl) return;
  const seq = ++loadSeq;
  let cat;
  try {
    cat = await fetchCatalog(state.mode);
  } catch (err) {
    if (seq !== loadSeq || !hostEl?.isConnected) return;
    hostEl.innerHTML = `<div class="pipe-pill err">无法加载目录：${escapeHtml(err.message)}</div>`;
    return;
  }
  if (seq !== loadSeq || !hostEl?.isConnected) return;
  // Ensure selected symbol exists in the switched mode's catalog
  const avail = state.instrument_type === 'equity' ? (cat.equities || []) : (cat.macro_series || []);
  if (avail.length && !avail.some((x) => x.symbol === state.symbol)) {
    state.symbol = avail[0].symbol;
  }
  const isEq = state.instrument_type === 'equity';

  hostEl.innerHTML = `
    <div class="ck-toolbar">
      <div class="ck-toolbar-row">
        <div class="ck-group">
          <button class="btn btn-sm ${state.mode === 'lab' ? 'btn-primary' : ''}" type="button" data-ck-mode="lab">2017–2026 试验场 (Lab)</button>
          <button class="btn btn-sm ${state.mode === 'live' ? 'btn-primary' : ''}" type="button" data-ck-mode="live">2026 生产实盘 (Live)</button>
          <select id="ck-symbol-sel">${buildSymbolOptions(cat)}</select>
        </div>
        <div class="ck-group">
          <button class="btn btn-sm ${state.granularity === 'daily' ? 'btn-primary' : ''}" type="button" data-ck-gran="daily">日线</button>
          <button class="btn btn-sm ${state.granularity === 'weekly' ? 'btn-primary' : ''}" type="button" data-ck-gran="weekly">周线</button>
          <button class="btn btn-sm ${state.granularity === 'monthly' ? 'btn-primary' : ''}" type="button" data-ck-gran="monthly">月线</button>
          <label class="ck-chk"><input type="checkbox" id="ck-log-chk" ${state.logScale ? 'checked' : ''} />对数</label>
          <span class="ck-hint-pill" id="ck-log-hint" style="display:none"></span>
          <button class="btn btn-sm" type="button" id="ck-fit-btn" title="适配全图（10年日线受像素密度限制自动聚焦近期）">适配全图</button>
          <label>截点</label>
          <input type="date" id="ck-asof-inp" value="${escapeHtml(state.as_of)}" />
          <button class="btn btn-sm" type="button" id="ck-reset-btn">重置</button>
        </div>
      </div>
      <div class="ck-toolbar-row ck-toolbar-sub">
        <div class="ck-group">
          <label>主图均线</label>
          <select id="ck-ma-sel">
            <option value="none" ${state.maPreset === 'none' ? 'selected' : ''}>无</option>
            <option value="ma_std" ${state.maPreset === 'ma_std' ? 'selected' : ''}>MA(20,60,120)</option>
            <option value="ema_std" ${state.maPreset === 'ema_std' ? 'selected' : ''}>EMA(12,26)</option>
            <option value="custom" ${state.maPreset === 'custom' ? 'selected' : ''}>自定义</option>
          </select>
          <input type="text" id="ck-ma-custom" class="ck-ma-inp" value="${escapeHtml(state.maCustom)}" placeholder="10,30,120" style="display:${state.maPreset === 'custom' ? 'inline-block' : 'none'}" />
          <label class="ck-chk"><input type="checkbox" id="ck-vol-chk" ${state.showVolume ? 'checked' : ''} ${isEq ? '' : 'disabled'} />VOL 成交量</label>
          <label class="ck-chk"><input type="checkbox" id="ck-ov-chk" ${state.showOverlays ? 'checked' : ''} />外部参考位 <span id="ck-ov-count">(0)</span></label>
        </div>
        <div class="ck-group">
          <label>副图 1</label>
          <select id="ck-sub1-sel" ${isEq ? '' : 'disabled'}>${buildFundOptions(state.sub1, false)}</select>
          <label>副图 2</label>
          <select id="ck-sub2-sel" ${isEq ? '' : 'disabled'}>${buildFundOptions(state.sub2, true)}</select>
        </div>
      </div>
    </div>
    <div class="ck-workspace" id="ck-workspace">
      <div class="ck-panes-card">
        <div class="ck-pane-hdr">
          <span id="ck-meta-line">初始化中...</span>
          <span>主图: K线/均线/外部参考位 · 独立副图: VOL / PoT 基本面 (离线 KLineCharts)</span>
        </div>
        <div class="ck-price-chart" id="ck-price-host"></div>
        <div class="ck-pane-hdr"><span id="ck-regime-label">中舱 · 主导因子色带</span><span>与顶舱实时同轴联动 (0px 对齐)</span></div>
        <svg class="ck-svg-pane" id="ck-regime-svg"></svg>
        <div class="ck-pane-hdr"><span id="ck-tl-label">底舱 · 业务版图 / 预期甘特</span><span>点击条目展开证据</span></div>
        <svg class="ck-svg-pane" id="ck-timeline-svg"></svg>
        <div class="ck-caveats" id="ck-caveats"></div>
      </div>
      <aside class="ck-drawer" id="ck-drawer"></aside>
    </div>
  `;

  if (panes) panes.destroy();
  panes = new CockpitPanes({
    priceHost: hostEl.querySelector('#ck-price-host'),
    regimeSvg: hostEl.querySelector('#ck-regime-svg'),
    timelineSvg: hostEl.querySelector('#ck-timeline-svg'),
    onSelectItem: (item) => renderDrawer(item),
  });

  hostEl.querySelectorAll('[data-ck-mode]').forEach((btn) => {
    btn.addEventListener('click', () => {
      state.mode = btn.dataset.ckMode;
      renderShell().catch(() => {});
    });
  });
  hostEl.querySelectorAll('[data-ck-gran]').forEach((btn) => {
    btn.addEventListener('click', () => {
      state.granularity = btn.dataset.ckGran;
      hostEl.querySelectorAll('[data-ck-gran]').forEach((b) => b.classList.toggle('btn-primary', b.dataset.ckGran === state.granularity));
      loadSeries().catch(() => {});
    });
  });
  hostEl.querySelector('#ck-symbol-sel')?.addEventListener('change', (e) => {
    const val = String(e.target.value || '');
    const sep = val.indexOf(':');
    if (sep > 0) {
      state.instrument_type = val.slice(0, sep);
      state.symbol = val.slice(sep + 1);
      const eqNow = state.instrument_type === 'equity';
      ['#ck-sub1-sel', '#ck-sub2-sel', '#ck-vol-chk'].forEach((sel) => {
        const el = hostEl.querySelector(sel);
        if (el) el.disabled = !eqNow;
      });
      loadSeries().catch(() => {});
    }
  });
  hostEl.querySelector('#ck-log-chk')?.addEventListener('change', (e) => {
    const applied = panes ? panes.setLogScale(Boolean(e.target.checked)) : Boolean(e.target.checked);
    state.logScale = applied;
    e.target.checked = applied;
    updateLogHint(panes?.payload);
  });
  hostEl.querySelector('#ck-fit-btn')?.addEventListener('click', () => panes?.fitAll());
  hostEl.querySelector('#ck-ma-sel')?.addEventListener('change', (e) => {
    state.maPreset = e.target.value;
    const inp = hostEl.querySelector('#ck-ma-custom');
    if (inp) inp.style.display = state.maPreset === 'custom' ? 'inline-block' : 'none';
    panes?.setMaConfig(parseMaConfig());
  });
  hostEl.querySelector('#ck-ma-custom')?.addEventListener('change', (e) => {
    state.maCustom = e.target.value || '';
    panes?.setMaConfig(parseMaConfig());
  });
  hostEl.querySelector('#ck-vol-chk')?.addEventListener('change', (e) => {
    state.showVolume = Boolean(e.target.checked);
    panes?.setShowVolume(state.showVolume);
  });
  hostEl.querySelector('#ck-ov-chk')?.addEventListener('change', (e) => {
    state.showOverlays = Boolean(e.target.checked);
    panes?.setShowOverlays(state.showOverlays);
  });
  hostEl.querySelector('#ck-sub1-sel')?.addEventListener('change', (e) => {
    state.sub1 = e.target.value;
    loadSeries().catch(() => {});
  });
  hostEl.querySelector('#ck-sub2-sel')?.addEventListener('change', (e) => {
    state.sub2 = e.target.value;
    loadSeries().catch(() => {});
  });
  hostEl.querySelector('#ck-asof-inp')?.addEventListener('change', (e) => {
    state.as_of = e.target.value || '';
    loadSeries().catch(() => {});
  });
  hostEl.querySelector('#ck-reset-btn')?.addEventListener('click', () => {
    state.as_of = '';
    const inp = hostEl.querySelector('#ck-asof-inp');
    if (inp) inp.value = '';
    loadSeries().catch(() => {});
  });

  await loadSeries();
}

export const cockpitView = {
  mount(root, params = {}) {
    hostEl = root;
    const q = params.query || {};
    const validMetrics = ['none', 'revenue_yoy', 'gross_margin', 'dio', 'roic'];
    const fmParam = String(q.fundamental_metrics || q.fundamental_metric || 'revenue_yoy').split(',').map((s) => s.trim()).filter(Boolean);
    state = {
      mode: q.mode === 'live' ? 'live' : 'lab',
      instrument_type: q.instrument_type === 'macro_series' ? 'macro_series' : 'equity',
      symbol: q.symbol || (q.instrument_type === 'macro_series' ? 'index.ndx' : 'NVDA'),
      granularity: ['daily', 'weekly', 'monthly'].includes(q.granularity) ? q.granularity : 'weekly',
      sub1: validMetrics.includes(fmParam[0]) ? fmParam[0] : 'revenue_yoy',
      sub2: validMetrics.includes(fmParam[1]) && fmParam[1] !== fmParam[0] ? fmParam[1] : 'none',
      maPreset: 'none',
      maCustom: '10,30,120',
      showVolume: false,
      showOverlays: true,
      as_of: q.as_of || '',
      logScale: q.log === '1',
    };
    catalogCache = {};
    renderShell().catch(() => {});
  },
  unmount() {
    loadSeq += 1;
    if (panes) {
      panes.destroy();
      panes = null;
    }
    hostEl = null;
  },
};
