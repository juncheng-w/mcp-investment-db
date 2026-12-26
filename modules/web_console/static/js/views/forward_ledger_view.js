// Lightweight read-only Forward Prediction Ledger panel (RFC-014, #horizon/ledger).
import { apiFetch, escapeHtml } from '../api_client.js';
import { navigateToEntity } from '../app.js';

let rootEl = null;
let mountEpoch = 0;

function fmtRate(v) {
  if (v === null || v === undefined || !Number.isFinite(Number(v))) return '—';
  return `${(Number(v) * 100).toFixed(1)}%`;
}

function fmtProb(v) {
  if (v === null || v === undefined || !Number.isFinite(Number(v))) return '—';
  return `${(Number(v) * 100).toFixed(0)}%`;
}

function statusPill(st) {
  const map = {
    open: ['进行中', ''],
    under_review: ['复核中', 'warn'],
    confirmed: ['已证实', 'ok'],
    partially_confirmed: ['部分证实', 'warn'],
    falsified: ['已证伪', 'err'],
    expired_unresolved: ['逾期未决', 'warn'],
    superseded: ['已替代', ''],
  };
  const [label, cls] = map[st] || [st || '—', ''];
  return `<span class="hist-pill static ${cls}">${escapeHtml(label)}</span>`;
}

function renderBreakdowns(breakdowns) {
  const sections = [
    ['按层级 (Scope)', breakdowns?.by_scope || []],
    ['按命题类型', breakdowns?.by_claim_type || []],
    ['按主观概率分桶', breakdowns?.by_prob_bucket || []],
  ];
  return sections.map(([title, rows]) => {
    if (!rows.length) return '';
    return `
      <div class="hist-panel">
        <div class="hist-panel-head"><h3>${escapeHtml(title)}</h3></div>
        <div class="hist-table-wrap">
          <table class="hist-table">
            <thead><tr><th>分组</th><th class="hist-num">总数</th><th class="hist-num">进行中</th><th class="hist-num">已结算</th><th class="hist-num">证实</th><th class="hist-num">证伪</th><th class="hist-num">命中率</th></tr></thead>
            <tbody>${rows.map((r) => `<tr>
              <td class="hist-mono">${escapeHtml(r.bucket)}</td>
              <td class="hist-num">${escapeHtml(String(r.total))}</td>
              <td class="hist-num">${escapeHtml(String(r.open))}</td>
              <td class="hist-num">${escapeHtml(String(r.resolved))}</td>
              <td class="hist-num">${escapeHtml(String(r.confirmed))}</td>
              <td class="hist-num">${escapeHtml(String(r.falsified))}</td>
              <td class="hist-num">${escapeHtml(fmtRate(r.hit_rate))}</td>
            </tr>`).join('')}</tbody>
          </table>
        </div>
      </div>
    `;
  }).join('');
}

function renderReport(host, data) {
  const s = data?.summary || {};
  const claims = data?.claims || [];
  const integrityCls = (s.integrity_failed || 0) > 0 ? 'err' : 'ok';
  const integrityTxt = (s.integrity_failed || 0) > 0
    ? `异常 ${s.integrity_failed}`
    : (s.integrity_ok > 0 ? `全部校验通过 (${s.integrity_ok})` : '暂无快照');

  host.innerHTML = `
    <div class="hist-panel">
      <div class="hist-panel-head">
        <h3>生产实盘前向预测台账（只读 · 截至 ${escapeHtml(data?.as_of_date || '—')}）</h3>
        <span class="hist-pill static ${integrityCls}">快照 SHA-256：${escapeHtml(integrityTxt)}</span>
      </div>
      <div class="hist-kpis">
        <div class="hist-kpi"><div class="hist-kpi-label">台账命题总数</div><div class="hist-kpi-val">${escapeHtml(String(s.total ?? 0))}</div></div>
        <div class="hist-kpi"><div class="hist-kpi-label">进行中（逾期 / ≤14天）</div><div class="hist-kpi-val">${escapeHtml(`${s.open ?? 0} (${s.overdue ?? 0}/${s.due_soon ?? 0})`)}</div></div>
        <div class="hist-kpi"><div class="hist-kpi-label">已结算（证实 / 证伪）</div><div class="hist-kpi-val">${escapeHtml(`${s.resolved_scored ?? 0} (${s.confirmed ?? 0}/${s.falsified ?? 0})`)}</div></div>
        <div class="hist-kpi"><div class="hist-kpi-label">简单命中率</div><div class="hist-kpi-val">${escapeHtml(fmtRate(s.hit_rate))}</div></div>
      </div>
      <div class="hist-muted">说明：仅统计挂载了不可变生产快照（<code>fwd:&lt;snapshot_id&gt;@&lt;sha8&gt;</code>）且经 Owner 确认入账的可证伪命题；按需经 CLI 或 MCP 两段式提案冻结。</div>
    </div>
    <div class="hist-panel">
      <div class="hist-panel-head"><h3>命题明细（共 ${escapeHtml(String(claims.length))} 条）</h3></div>
      ${claims.length ? `
        <div class="hist-table-wrap">
          <table class="hist-table">
            <thead><tr><th>标的 / 主题</th><th>命题</th><th>类型</th><th class="hist-num">概率</th><th>到期 / 复核</th><th>状态</th><th>快照</th></tr></thead>
            <tbody>${claims.map((c) => {
              const due = c.horizon_end_date || c.review_date || '—';
              const snapCls = c.integrity_status === 'ok' ? 'ok' : 'err';
              const snapLabel = c.integrity_status === 'ok' ? `OK @${c.snapshot_sha8}` : `FAIL @${c.snapshot_sha8}`;
              return `<tr>
                <td><button type="button" class="hist-pill" data-fl-scope="${escapeHtml(c.scope)}" data-fl-target="${escapeHtml(c.target_id)}">${escapeHtml(`${c.scope}:${c.target_id}`)}</button></td>
                <td><strong>${escapeHtml(c.short_label || '')}</strong><div class="hist-dim">${escapeHtml(c.observable_metric || '')}</div><div class="hist-dim">证伪：${escapeHtml(c.falsification_rule || '')}</div></td>
                <td class="hist-mono">${escapeHtml(c.claim_type || '')}</td>
                <td class="hist-num">${escapeHtml(fmtProb(c.prob_estimate))}</td>
                <td class="hist-mono">${escapeHtml(due)}${c.is_overdue ? ' <span class="hist-pill static err">逾期</span>' : (c.is_due_soon ? ' <span class="hist-pill static warn">临期</span>' : '')}</td>
                <td>${statusPill(c.status)}</td>
                <td><span class="hist-pill static ${snapCls}">${escapeHtml(snapLabel)}</span></td>
              </tr>`;
            }).join('')}</tbody>
          </table>
        </div>
      ` : '<div class="hist-muted">当前尚未确认入账任何前向预测命题。可先通过 CLI <code>python3 -m modules.forward_ledger snapshot</code> 或 MCP <code>propose_forward_claim</code> 发起两段式提案。</div>'}
    </div>
    ${renderBreakdowns(data?.breakdowns)}
  `;
  host.querySelectorAll('[data-fl-target]').forEach((btn) => {
    btn.addEventListener('click', () => navigateToEntity(btn.dataset.flScope, btn.dataset.flTarget));
  });
}

export const forwardLedgerView = {
  id: 'forward-ledger',
  label: '前向台账 (实盘)',
  async mount(root) {
    rootEl = root;
    const myEpoch = ++mountEpoch;
    root.innerHTML = '<div class="hist-panel hist-muted">加载生产前向预测台账...</div>';
    try {
      const data = await apiFetch('/api/ui/forward-ledger/report');
      if (!rootEl || myEpoch !== mountEpoch) return;
      renderReport(root, data);
    } catch (err) {
      if (!rootEl || myEpoch !== mountEpoch) return;
      root.innerHTML = `<div class="hist-panel"><span class="hist-pill static err">加载失败</span> ${escapeHtml(err?.message || String(err))}</div>`;
    }
  },
  unmount() {
    mountEpoch += 1;
    rootEl = null;
  },
};
