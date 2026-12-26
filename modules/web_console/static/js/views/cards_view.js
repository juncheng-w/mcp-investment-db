// Live Cards (#cards) cognitive lens view (RFC-015, ADR-030).
import { apiFetch, escapeHtml, showToast } from '../api_client.js';
import { navigateTo } from '../app.js';
import { WIDGET_RENDERERS, renderSafeMarkdown } from './card_widgets.js';

let _container = null;
let _data = { cards: [], pending_proposals: [], market_pulse: null };
let _activeCardId = null;
let _detail = null;
let _editing = false;

function _fmtPct(v) {
  if (v === null || v === undefined) return '—';
  const p = Number(v) * 100;
  return `${p >= 0 ? '+' : ''}${p.toFixed(1)}%`;
}

function _renderPulseBar(pulse) {
  if (!pulse) return '';
  const b = pulse.breadth || {};
  const vr = pulse.volume_regime || {};
  const chips = [
    `<span class="lc-pulse-chip">脉搏 ${escapeHtml(pulse.as_of_date || '')}</span>`,
    `<span class="lc-pulse-chip ${vr.is_thin_tape ? 'warn' : ''}">量能: ${vr.thin_volume_tickers || 0}/${vr.priced_tickers || 0} 缩量${vr.is_thin_tape ? ' (薄成交)' : ''}</span>`,
    `<span class="lc-pulse-chip">SPY-RSP 20D ${_fmtPct(b.spy_minus_rsp_20d)}</span>`,
    `<span class="lc-pulse-chip">QQQ-QQQE 20D ${_fmtPct(b.qqq_minus_qqqe_20d)}</span>`,
  ];
  const topSec = (pulse.sector_rotation || []).slice(0, 2);
  const botSec = (pulse.sector_rotation || []).slice(-1);
  for (const s of topSec) {
    chips.push(`<span class="lc-pulse-chip up">领涨 ${escapeHtml(s.canonical_id.replace('etf.', '').toUpperCase())} 5D ${_fmtPct(s.ret_5d)}</span>`);
  }
  for (const s of botSec) {
    chips.push(`<span class="lc-pulse-chip down">领跌 ${escapeHtml(s.canonical_id.replace('etf.', '').toUpperCase())} 5D ${_fmtPct(s.ret_5d)}</span>`);
  }
  return `<div class="lc-pulse-bar">${chips.join('')}</div>`;
}

function _renderProposalsBanner(proposals) {
  if (!proposals || !proposals.length) return '';
  const rows = proposals.map((p) => `
    <div class="lc-proposal-row">
      <span>外部 AI 草案：<strong>${escapeHtml((p.spec && p.spec.title) || p.card_id)}</strong> (<code>${escapeHtml(p.action)}</code>) — ${escapeHtml(p.reason_summary || '无备注')}</span>
      <span style="display:flex;gap:6px">
        <button class="btn primary" data-act="commit-prop" data-pid="${escapeHtml(p.proposal_id)}">确认挂载</button>
        <button class="btn" data-act="discard-prop" data-pid="${escapeHtml(p.proposal_id)}">丢弃</button>
      </span>
    </div>`).join('');
  return `<div class="lc-proposals-banner">${rows}</div>`;
}

function _renderGallery() {
  const items = (_data.cards || []).map((c) => `
    <div class="lc-card-item${c.card_id === _activeCardId ? ' active' : ''}" data-act="select-card" data-cid="${escapeHtml(c.card_id)}">
      <div class="lc-card-item-title">${escapeHtml(c.title)}</div>
      <div class="lc-card-item-meta">
        <span class="lc-badge ${escapeHtml(c.alert_level)}">${escapeHtml(c.alert_level)}</span>
        <span>${escapeHtml(c.card_kind)}</span>
        <span>v${Number(c.revision || 0)}</span>
        ${c.status !== 'active' ? `<span class="lc-badge">${escapeHtml(c.status)}</span>` : ''}
      </div>
    </div>`).join('');
  return `
    <aside class="lc-gallery">
      <div style="display:flex;justify-content:space-between;align-items:center;font-size:12.5px;color:var(--muted)">
        <strong>活卡片 (${(_data.cards || []).length})</strong>
        <button class="btn" data-act="refresh-all" style="font-size:11px;padding:3px 8px">全量刷新</button>
      </div>
      ${items || '<div style="font-size:12px;color:var(--muted);padding:12px 4px">暂无活卡片。可在外部 AI 对话后调用 propose_live_card 挂载。</div>'}
    </aside>`;
}

function _renderWorkspace() {
  if (!_detail || !_detail.card) {
    return `<div class="lc-widget" style="color:var(--muted);font-size:13px">从左侧选择一张活卡片查看实时指标、信号灯、证伪日历与骨牌进度。</div>`;
  }
  const { card, state, history } = _detail;
  const firstSym = ((card.chart_projection && card.chart_projection.symbols) || (card.linked_entities && card.linked_entities.tickers) || [])[0] || '';
  const histOpts = (history || []).map((h) => `<option value="${escapeHtml(h.snapshot_name)}">v${escapeHtml(h.revision)} · ${escapeHtml((h.updated_at || '').slice(0, 16))}</option>`).join('');

  if (_editing) {
    return `
      <div class="lc-widget">
        <div class="lc-widget-title"><span>编辑活卡片：${escapeHtml(card.title)}</span><button class="btn" data-act="cancel-edit">取消</button></div>
        <label style="font-size:12px;color:var(--muted);display:block;margin-bottom:4px">正文 Markdown（核心结论 / 策略 / 备注）</label>
        <textarea id="lc-edit-md" class="lc-editor-area">${escapeHtml(card.markdown_body || '')}</textarea>
        <label style="font-size:12px;color:var(--muted);display:block;margin:10px 0 4px">完整声明式 Spec JSON（修改积木 / 指标 / 信号表达式 / 骨牌）</label>
        <textarea id="lc-edit-json" class="lc-editor-area" style="min-height:260px">${escapeHtml(JSON.stringify(card, null, 2))}</textarea>
        <div style="margin-top:10px;display:flex;gap:8px;justify-content:flex-end">
          <button class="btn primary" data-act="save-edit">保存并立即重算</button>
        </div>
      </div>`;
  }

  const widgetsHtml = ((state && state.widgets_eval) || []).map((w) => {
    const fn = WIDGET_RENDERERS[w.type];
    return fn ? fn(w, state) : '';
  }).join('');
  const attrHtml = (state && state.price_narrative_attribution)
    ? `<div class="lc-attr-box"><strong>价格-叙事归因：</strong>${escapeHtml(state.price_narrative_attribution)}</div>`
    : '';
  const mdHtml = (card.markdown_body || '').trim()
    ? `<section class="lc-widget"><div class="lc-widget-title"><span>卡片正文（可读可改）</span></div><div class="lc-md-body">${renderSafeMarkdown(card.markdown_body)}</div></section>`
    : '';

  return `
    <div class="lc-workspace">
      <div class="lc-header">
        <div>
          <h2>${escapeHtml(card.title)}</h2>
          <div style="font-size:12px;color:var(--muted)">
            <code>${escapeHtml(card.card_id)}</code> · ${escapeHtml(card.card_kind)} · v${Number(card.revision || 0)} · 更新 ${(card.updated_at || '').slice(0, 10)}
            ${card.horizon_window && card.horizon_window.label ? ` · ${escapeHtml(card.horizon_window.label)}` : ''}
          </div>
        </div>
        <div class="lc-actions">
          <button class="btn" data-act="refresh-card">立即刷新</button>
          <button class="btn" data-act="copy-brief">复制快照给 AI</button>
          ${firstSym ? `<button class="btn" data-act="open-cockpit" data-sym="${escapeHtml(firstSym)}">K线复盘</button>` : ''}
          <button class="btn primary" data-act="start-edit">编辑</button>
          ${histOpts ? `<select id="lc-rb-sel" class="btn" style="max-width:170px">${histOpts}</select><button class="btn" data-act="rollback">回滚</button>` : ''}
          ${card.status !== 'archived' ? `<button class="btn" data-act="archive">归档</button>` : ''}
        </div>
      </div>
      ${attrHtml}
      ${widgetsHtml}
      ${mdHtml}
    </div>`;
}

function _render() {
  if (!_container) return;
  _container.innerHTML = `
    ${_renderPulseBar(_data.market_pulse)}
    ${_renderProposalsBanner(_data.pending_proposals)}
    <div class="lc-layout">
      ${_renderGallery()}
      <main>${_renderWorkspace()}</main>
    </div>`;
  _bindEvents();
}

async function _loadDetail(cid) {
  if (!cid) { _detail = null; _render(); return; }
  _activeCardId = cid;
  _editing = false;
  try {
    _detail = await apiFetch(`/api/ui/cards/${encodeURIComponent(cid)}`);
  } catch (err) {
    showToast(`加载卡片失败: ${err.message}`, 'err');
    _detail = null;
  }
  _render();
}

async function _loadAll(preferredId = null) {
  try {
    _data = await apiFetch('/api/ui/cards');
    const targetId = preferredId || _activeCardId || (_data.cards && _data.cards[0] && _data.cards[0].card_id) || null;
    if (targetId && (_data.cards || []).some((c) => c.card_id === targetId)) {
      await _loadDetail(targetId);
    } else {
      _activeCardId = null;
      _detail = null;
      _render();
    }
  } catch (err) {
    showToast(`加载活卡片失败: ${err.message}`, 'err');
  }
}

function _bindEvents() {
  if (!_container) return;
  _container.querySelectorAll('[data-act]').forEach((el) => {
    el.addEventListener('click', async () => {
      const act = el.dataset.act;
      try {
        if (act === 'select-card') {
          const cid = el.dataset.cid;
          history.replaceState(null, '', `#cards/${encodeURIComponent(cid)}`);
          await _loadDetail(cid);
        } else if (act === 'refresh-all') {
          const r = await apiFetch('/api/ui/cards/refresh', { method: 'POST', body: JSON.stringify({}) });
          showToast(`已刷新 ${r.refreshed || 0} 张活卡片`, 'ok');
          await _loadAll(_activeCardId);
        } else if (act === 'refresh-card' && _activeCardId) {
          _detail = await apiFetch('/api/ui/cards/refresh', { method: 'POST', body: JSON.stringify({ card_id: _activeCardId }) });
          showToast('卡片已即时重算', 'ok');
          _render();
        } else if (act === 'copy-brief' && _detail) {
          await navigator.clipboard.writeText(_detail.brief_markdown || '');
          showToast('实时快照已复制，可直接粘贴给外部 AI', 'ok');
        } else if (act === 'open-cockpit') {
          const sym = String(el.dataset.sym || '').toUpperCase();
          const macroMap = { NDX: 'index.ndx', SPX: 'index.spx', RUT: 'index.rut', SOX: 'index.sox', VIX: 'index.vix' };
          if (macroMap[sym]) {
            navigateTo('horizon', { subview: 'cockpit', query: { mode: 'live', instrument_type: 'macro_series', symbol: macroMap[sym] } });
          } else {
            navigateTo('horizon', { subview: 'cockpit', query: { mode: 'live', instrument_type: 'equity', symbol: sym } });
          }
        } else if (act === 'start-edit') {
          _editing = true;
          _render();
        } else if (act === 'cancel-edit') {
          _editing = false;
          _render();
        } else if (act === 'save-edit' && _detail) {
          const jsonText = document.getElementById('lc-edit-json').value;
          const mdText = document.getElementById('lc-edit-md').value;
          const spec = JSON.parse(jsonText);
          spec.markdown_body = mdText;
          _detail = await apiFetch('/api/ui/cards/save', {
            method: 'POST',
            body: JSON.stringify({ spec, expected_revision: _detail.card.revision }),
          });
          _editing = false;
          showToast(`已保存 v${_detail.card.revision} 并重算`, 'ok');
          await _loadAll(_detail.card.card_id);
        } else if (act === 'rollback' && _activeCardId) {
          const sel = document.getElementById('lc-rb-sel');
          if (!sel || !sel.value) return;
          _detail = await apiFetch('/api/ui/cards/rollback', {
            method: 'POST',
            body: JSON.stringify({ card_id: _activeCardId, snapshot_name: sel.value }),
          });
          showToast('已回滚至所选快照', 'ok');
          await _loadAll(_activeCardId);
        } else if (act === 'archive' && _activeCardId) {
          await apiFetch('/api/ui/cards/archive', { method: 'POST', body: JSON.stringify({ card_id: _activeCardId }) });
          showToast('卡片已归档', 'ok');
          await _loadAll(_activeCardId);
        } else if (act === 'commit-prop') {
          const res = await apiFetch('/api/ui/cards/proposal/commit', { method: 'POST', body: JSON.stringify({ proposal_id: el.dataset.pid }) });
          showToast(`已挂载 ${res.card.card_id}`, 'ok');
          await _loadAll(res.card.card_id);
        } else if (act === 'discard-prop') {
          await apiFetch('/api/ui/cards/proposal/discard', { method: 'POST', body: JSON.stringify({ proposal_id: el.dataset.pid }) });
          showToast('草案已丢弃', 'ok');
          await _loadAll(_activeCardId);
        }
      } catch (err) {
        showToast(err.message || '操作失败', 'err');
      }
    });
  });
}

export const cardsView = {
  id: 'cards',
  label: '活卡片',
  mount(root, params = {}) {
    _container = root;
    _editing = false;
    _container.innerHTML = '<div style="color:var(--muted);padding:16px">加载活卡片与市场脉搏中...</div>';
    _loadAll(params.subview || null);
  },
  unmount() {
    _container = null;
  },
};
