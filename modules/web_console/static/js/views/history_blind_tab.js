// Read-only Blind Eval & 8-Checkpoint Cycle Dual-Track Reasoning Viewer.
import { apiFetch, escapeHtml } from '../api_client.js';

function pct(v) {
  if (v === null || v === undefined || !Number.isFinite(Number(v))) return '—';
  return `${(Number(v) * 100).toFixed(2)}%`;
}

function cycleModeMeta(run) {
  const mode = run?.eval_mode || (run?.with_ai ? 'llm_refinement' : 'plumbing_check_0llm');
  if (mode === 'llm_independent_blind') {
    return {
      badge: 'LLM 独立盲测（无锚定）',
      note: '说明：档位一致率衡量原名 vs 盲测 LLM 真实判断一致性；Spearman 基于确定性 composite_score，仅作管道校验。',
    };
  }
  if (mode === 'llm_refinement') {
    return {
      badge: 'LLM 基线精炼（含锚定）',
      note: '注意：输入含确定性基线档位/分数，可能存在锚定效应；档位一致率衡量原名 vs 盲测一致性。',
    };
  }
  return {
    badge: '0-LLM 管道校验（非判断力）',
    note: '说明：0-LLM 模式原名与盲测共享物理节点分与同一规则函数，Spearman=1.0 仅证明管道无泄露，不证明预测判断力。',
  };
}

function renderCycleSectionHtml(runs, detail) {
  if (!runs.length) {
    return '<div class="hist-panel hist-muted">当前暂无 8 检查点周期推演盲测报告（cycle_eval_*）。</div>';
  }
  const s = detail?.summary || {};
  const cps = s.checkpoints || [];
  const activeMeta = cycleModeMeta(s);
  return `
    <div class="hist-panel">
      <div class="hist-panel-head"><h3>V3.3 8 检查点周期因果推演评估（共 ${runs.length} 次）</h3></div>
      <div class="hist-blind-grid" style="margin-bottom:12px">
        ${runs.map((r) => {
          const m = cycleModeMeta(r);
          return `<div class="hist-blind-card${detail?.run_id === r.run_id ? ' active' : ''}" data-ce-id="${escapeHtml(r.run_id)}">
          <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:4px">
            <strong class="hist-mono">${escapeHtml(r.run_id)}</strong>
            <span class="hist-pill static ${r.leak_count === 0 ? 'ok' : 'err'}">${escapeHtml(m.badge)} · 泄露 ${escapeHtml(String(r.leak_count))}</span>
          </div>
          <div class="hist-muted">克制门控：${escapeHtml(`${r.restraint_passed ?? '—'}/${r.restraint_total ?? '—'}`)} · 档位一致率：${escapeHtml(pct(r.avg_tier_agreement))} · Top5：${escapeHtml(String(r.avg_top5_overlap ?? '—'))}/5</div>
          <div class="hist-dim" style="margin-top:4px">管道分 Spearman：${escapeHtml(String(r.avg_spearman ?? '—'))} · 生产未污染：${r.prod_data_untouched ? '是' : '否'}</div>
        </div>`;
        }).join('')}
      </div>
      ${detail ? `
        ${activeMeta.note ? `<div class="hist-muted" style="margin-bottom:8px">${escapeHtml(activeMeta.note)}</div>` : ''}
        <div class="hist-table-wrap" style="margin-bottom:10px">
          <table class="hist-table">
            <thead><tr><th>检查点</th><th>极性</th><th class="hist-num">事实</th><th class="hist-num">Top-3</th><th class="hist-num">Top-5</th><th class="hist-num">Spearman</th><th>高置信 (原名 / 盲测)</th><th>克制门控</th></tr></thead>
            <tbody>${cps.map((cp) => {
              const rBadge = cp.restraint_pass === true
                ? '<span class="hist-pill static ok">PASS</span>'
                : (cp.restraint_pass === false ? '<span class="hist-pill static err">FAIL</span>' : '—');
              return `<tr>
                <td class="hist-mono"><strong>${escapeHtml(cp.checkpoint_id)}</strong> <span class="hist-dim">${escapeHtml(cp.as_of)}</span></td>
                <td><span class="hist-pill static">${escapeHtml(cp.polarity)}</span></td>
                <td class="hist-num">${escapeHtml(String(cp.facts_considered ?? 0))}</td>
                <td class="hist-num">${escapeHtml(`${cp.top3_overlap}/3`)}</td>
                <td class="hist-num">${escapeHtml(`${cp.top5_overlap}/5`)}</td>
                <td class="hist-num">${escapeHtml(String(cp.spearman_rank_corr ?? '—'))}</td>
                <td class="hist-mono">${escapeHtml((cp.named_high_conviction || []).join(', ') || '—')} / ${escapeHtml((cp.blind_high_conviction || []).join(', ') || '—')}</td>
                <td>${rBadge}</td>
              </tr>`;
            }).join('')}</tbody>
          </table>
        </div>
        ${detail.markdown ? `<pre class="hist-md">${escapeHtml(detail.markdown)}</pre>` : ''}
      ` : ''}
    </div>
  `;
}

function renderIntelBlindSectionHtml(runs, detail) {
  if (!runs.length) {
    return '<div class="hist-panel hist-muted">当前暂无月度情报脱敏盲测报告（blind_eval_*）。</div>';
  }
  const c = detail?.comparison || {};
  const baseTop = c.base_top5 || [];
  const blindTop = c.blind_top5 || [];
  const maxLen = Math.max(baseTop.length, blindTop.length);
  return `
    <div class="hist-panel">
      <div class="hist-panel-head"><h3>月度情报双向脱敏盲测（共 ${runs.length} 次）</h3></div>
      <div class="hist-blind-grid" style="margin-bottom:12px">
        ${runs.map((r) => `<div class="hist-blind-card${detail?.run_id === r.run_id ? ' active' : ''}" data-be-id="${escapeHtml(r.run_id)}">
          <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:4px">
            <strong class="hist-mono">${escapeHtml(r.run_id)}</strong>
            <span class="hist-pill static ok">Top5 ${escapeHtml(String(r.top5_overlap ?? '—'))}/5</span>
          </div>
          <div class="hist-muted">窗口：${escapeHtml(r.window || '—')} · 来源库：${escapeHtml(r.source_db_name || '—')}</div>
          <div class="hist-dim" style="margin-top:4px">Spearman: ${escapeHtml(String(r.spearman_net_index ?? '—'))} · 残留专名: ${escapeHtml(pct(r.residual_proper_noun_rate))}</div>
        </div>`).join('')}
      </div>
      ${detail ? `
        <div class="hist-kpis">
          <div class="hist-kpi"><div class="hist-kpi-label">脱敏条目 / 掩码实体</div><div class="hist-kpi-val">${escapeHtml(`${c.items_anonymized ?? '—'} / ${c.entities_masked ?? '—'}`)}</div></div>
          <div class="hist-kpi"><div class="hist-kpi-label">专名残留率</div><div class="hist-kpi-val">${escapeHtml(pct(c.residual_proper_noun_rate))}</div></div>
          <div class="hist-kpi"><div class="hist-kpi-label">Spearman ρ</div><div class="hist-kpi-val">${escapeHtml(String(c.spearman_net_index ?? '—'))}</div></div>
          <div class="hist-kpi"><div class="hist-kpi-label">方向 / 范围 / 赛道</div><div class="hist-kpi-val" style="font-size:13px;padding-top:4px">${escapeHtml(`${pct(c.direction_agreement)} / ${pct(c.impact_scope_agreement)} / ${pct(c.wind_slug_agreement)}`)}</div></div>
        </div>
        <div class="hist-table-wrap" style="margin-bottom:10px">
          <table class="hist-table">
            <thead><tr><th>排名</th><th>未盲测 Top-5</th><th>双向脱敏盲测 Top-5</th></tr></thead>
            <tbody>${Array.from({ length: maxLen }).map((_, i) => `<tr>
              <td class="hist-mono">#${i + 1}</td>
              <td class="hist-mono">${escapeHtml(baseTop[i] || '—')}</td>
              <td class="hist-mono">${escapeHtml(blindTop[i] || '—')}</td>
            </tr>`).join('')}</tbody>
          </table>
        </div>
        ${detail.markdown ? `<pre class="hist-md">${escapeHtml(detail.markdown)}</pre>` : ''}
      ` : ''}
    </div>
  `;
}

export async function renderBlindEvalTab(host, { isStale = () => false } = {}) {
  let reqSeq = 0;
  const [cePayload, bePayload] = await Promise.all([
    apiFetch('/api/ui/history/cycle-eval/runs'),
    apiFetch('/api/ui/history/intel/blind-evals'),
  ]);
  if (isStale()) return;
  const ceRuns = cePayload.runs || [];
  const beRuns = bePayload.runs || [];
  let activeCeId = ceRuns[0]?.run_id || '';
  let activeBeId = beRuns[0]?.run_id || '';

  async function renderAll() {
    const mySeq = ++reqSeq;
    const [ceDetail, beDetail] = await Promise.all([
      activeCeId ? apiFetch(`/api/ui/history/cycle-eval/detail?id=${encodeURIComponent(activeCeId)}`) : Promise.resolve(null),
      activeBeId ? apiFetch(`/api/ui/history/intel/blind-eval?id=${encodeURIComponent(activeBeId)}`) : Promise.resolve(null),
    ]);
    if (isStale() || mySeq !== reqSeq) return;
    host.innerHTML = renderCycleSectionHtml(ceRuns, ceDetail) + renderIntelBlindSectionHtml(beRuns, beDetail);
    host.querySelectorAll('[data-ce-id]').forEach((card) => card.addEventListener('click', () => {
      activeCeId = card.dataset.ceId;
      renderAll().catch(() => {});
    }));
    host.querySelectorAll('[data-be-id]').forEach((card) => card.addEventListener('click', () => {
      activeBeId = card.dataset.beId;
      renderAll().catch(() => {});
    }));
  }

  await renderAll();
}
