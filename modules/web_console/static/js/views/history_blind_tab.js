// Read-only Blind Eval comparison report viewer (runs/blind_eval_*/comparison.{json,md}).
import { apiFetch, escapeHtml } from '../api_client.js';

function pct(v) {
  if (v === null || v === undefined || !Number.isFinite(Number(v))) return '—';
  return `${(Number(v) * 100).toFixed(2)}%`;
}

export async function renderBlindEvalTab(host, { isStale = () => false } = {}) {
  let reqSeq = 0;
  const payload = await apiFetch('/api/ui/history/intel/blind-evals');
  if (isStale()) return;
  const runs = payload.runs || [];
  if (!runs.length) {
    host.innerHTML = '<div class="hist-panel hist-muted">当前暂无 blind_eval_* 盲测对比报告。</div>';
    return;
  }
  let activeId = runs[0].run_id;

  async function renderDetail() {
    const mySeq = ++reqSeq;
    const detail = await apiFetch(`/api/ui/history/intel/blind-eval?id=${encodeURIComponent(activeId)}`);
    if (isStale() || mySeq !== reqSeq) return;
    const c = detail.comparison || {};
    const baseTop = c.base_top5 || [];
    const blindTop = c.blind_top5 || [];
    const maxLen = Math.max(baseTop.length, blindTop.length);

    host.innerHTML = `
      <div class="hist-panel">
        <div class="hist-panel-head"><h3>盲测对比运行记录（共 ${runs.length} 次）</h3></div>
        <div class="hist-blind-grid">
          ${runs.map((r) => `<div class="hist-blind-card${r.run_id === activeId ? ' active' : ''}" data-be-id="${escapeHtml(r.run_id)}">
            <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:4px">
              <strong class="hist-mono">${escapeHtml(r.run_id)}</strong>
              <span class="hist-pill static ok">Top5 ${escapeHtml(String(r.top5_overlap ?? '—'))}/5</span>
            </div>
            <div class="hist-muted">窗口：${escapeHtml(r.window || '—')} · 来源库：${escapeHtml(r.source_db_name || '—')}</div>
            <div class="hist-dim" style="margin-top:4px">Spearman: ${escapeHtml(String(r.spearman_net_index ?? '—'))} · 残留专名: ${escapeHtml(pct(r.residual_proper_noun_rate))}</div>
          </div>`).join('')}
        </div>
      </div>
      <div class="hist-panel">
        <div class="hist-panel-head">
          <h3>${escapeHtml(detail.run_id)} 指标明细</h3>
          <span class="hist-pill static">${escapeHtml(c.window || '')}</span>
        </div>
        <div class="hist-kpis">
          <div class="hist-kpi"><div class="hist-kpi-label">脱敏条目 / 掩码实体</div><div class="hist-kpi-val">${escapeHtml(`${c.items_anonymized ?? '—'} / ${c.entities_masked ?? '—'}`)}</div></div>
          <div class="hist-kpi"><div class="hist-kpi-label">专名残留率</div><div class="hist-kpi-val">${escapeHtml(pct(c.residual_proper_noun_rate))}</div></div>
          <div class="hist-kpi"><div class="hist-kpi-label">Spearman ρ</div><div class="hist-kpi-val">${escapeHtml(String(c.spearman_net_index ?? '—'))}</div></div>
          <div class="hist-kpi"><div class="hist-kpi-label">方向一致率</div><div class="hist-kpi-val">${escapeHtml(pct(c.direction_agreement))}</div></div>
          <div class="hist-kpi"><div class="hist-kpi-label">作用域一致率</div><div class="hist-kpi-val">${escapeHtml(pct(c.impact_scope_agreement))}</div></div>
          <div class="hist-kpi"><div class="hist-kpi-label">赛道一致率</div><div class="hist-kpi-val">${escapeHtml(pct(c.wind_slug_agreement))}</div></div>
        </div>
        <div class="hist-table-wrap" style="margin-bottom:12px">
          <table class="hist-table">
            <thead><tr><th>排名</th><th>未盲测 Top-5</th><th>双向脱敏盲测 Top-5</th></tr></thead>
            <tbody>${Array.from({ length: maxLen }).map((_, i) => `<tr>
              <td class="hist-mono">#${i + 1}</td>
              <td class="hist-mono">${escapeHtml(baseTop[i] || '—')}</td>
              <td class="hist-mono">${escapeHtml(blindTop[i] || '—')}</td>
            </tr>`).join('')}</tbody>
          </table>
        </div>
        ${detail.markdown ? `<div class="hist-muted" style="margin-bottom:6px">comparison.md 原文</div><pre class="hist-md">${escapeHtml(detail.markdown)}</pre>` : ''}
      </div>
    `;
    host.querySelectorAll('[data-be-id]').forEach((card) => card.addEventListener('click', () => {
      activeId = card.dataset.beId;
      renderDetail();
    }));
  }

  await renderDetail();
}
