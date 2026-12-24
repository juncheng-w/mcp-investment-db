// Report review & 0-LLM apply modal for Pipelines Center.
import { apiFetch, escapeHtml, showToast } from '../api_client.js';

let activeBackdrop = null;

export function closeReportModal() {
  if (activeBackdrop) {
    activeBackdrop.remove();
    activeBackdrop = null;
  }
}

function lightLabel(light) {
  const map = { green: '绿', yellow: '黄', red: '红', gray: '灰' };
  const safe = map[light] ? light : 'gray';
  return `<span class="pipe-light ${safe}"></span>${escapeHtml(map[safe] || '—')}`;
}

export async function openReportModal({ reportId, onApplied } = {}) {
  closeReportModal();
  const backdrop = document.createElement('div');
  backdrop.className = 'pipe-modal-backdrop';
  backdrop.innerHTML = `
    <div class="pipe-modal" role="dialog" aria-modal="true">
      <div class="pipe-modal-head">
        <h3>报告详情 · ${escapeHtml(reportId)}</h3>
        <button class="btn" type="button" data-close>关闭</button>
      </div>
      <div class="pipe-modal-body"><div class="pipe-muted">加载报告中...</div></div>
    </div>
  `;
  backdrop.addEventListener('click', (e) => {
    if (e.target === backdrop || e.target.closest('[data-close]')) closeReportModal();
  });
  document.body.appendChild(backdrop);
  activeBackdrop = backdrop;

  let data;
  try {
    data = await apiFetch(`/api/ui/pipelines/report?id=${encodeURIComponent(reportId)}`);
  } catch (err) {
    if (activeBackdrop !== backdrop) return;
    const body = backdrop.querySelector('.pipe-modal-body');
    if (body) body.innerHTML = `<div class="pipe-pill err">加载失败：${escapeHtml(err.message)}</div>`;
    return;
  }
  if (activeBackdrop !== backdrop) return;

  const remainingN = Number(data.remaining_count ?? data.applicable_count ?? 0);
  const canApply = Boolean(data.supports_apply && !data.applied && remainingN > 0);
  const items = Array.isArray(data.items) ? data.items : [];
  const rowsHtml = items.length
    ? items.map((it) => {
      const idVal = String(it.item_id || '');
      const isApplied = Boolean(it.already_applied);
      const selectable = Boolean(it.gate_ok && !isApplied);
      const checkCol = canApply
        ? `<td><input type="checkbox" class="pipe-row-chk" value="${escapeHtml(idVal)}" ${selectable ? 'checked' : 'disabled'} /></td>`
        : '';
      const gateText = isApplied
        ? '<span class="pipe-pill ok">已应用</span>'
        : (it.gate_ok
          ? '<span class="pipe-pill ok">通过</span>'
          : `<span class="pipe-pill warn">${escapeHtml(it.gate_reason || '未通过')}</span>`);
      return `
        <tr>
          ${checkCol}
          <td><strong>${escapeHtml(it.target || '—')}</strong></td>
          <td>${escapeHtml(it.rule_label || '—')}</td>
          <td>${escapeHtml(it.value_display || '—')}</td>
          <td>${lightLabel(it.light)}</td>
          <td>${gateText}</td>
          <td class="pipe-quote">${escapeHtml(it.quote_or_summary || '—')}</td>
        </tr>
      `;
    }).join('')
    : `<tr><td colspan="${canApply ? 7 : 6}" class="pipe-muted">无明细条目</td></tr>`;

  const appliedBadge = data.applied
    ? `<span class="pipe-pill ok">已于 ${escapeHtml(String(data.applied_at || '').slice(0, 19).replace('T', ' '))} 全部应用</span>`
    : (data.partially_applied
      ? '<span class="pipe-pill warn">部分已应用</span>'
      : (data.supports_apply ? '<span class="pipe-pill warn">尚未应用</span>' : ''));

  const modal = backdrop.querySelector('.pipe-modal');
  modal.innerHTML = `
    <div class="pipe-modal-head">
      <div>
        <h3>${escapeHtml(data.pipeline_name || data.pipeline_id)} · ${escapeHtml(data.report_id)}</h3>
        <div class="pipe-muted" style="margin-top:4px">
          ${escapeHtml(data.summary_line || '')} · 生成时间 ${escapeHtml(String(data.generated_at || '').slice(0, 19).replace('T', ' '))} ${appliedBadge}
        </div>
      </div>
      <button class="btn" type="button" data-close>关闭</button>
    </div>
    <div class="pipe-modal-body">
      <div class="pipe-table-wrap">
        <table class="pipe-table">
          <thead>
            <tr>
              ${canApply ? '<th>选</th>' : ''}
              <th>标的/对象</th>
              <th>规则/步骤</th>
              <th>结果</th>
              <th>灯色</th>
              <th>门禁</th>
              <th>依据/摘要</th>
            </tr>
          </thead>
          <tbody>${rowsHtml}</tbody>
        </table>
      </div>
    </div>
    <div class="pipe-modal-foot">
      <div class="pipe-muted">
        ${canApply ? `待应用 ${escapeHtml(String(remainingN))} 条通过门禁，应用为纯确定性写入（0 LLM 成本）。` : '仅读报告预览。'}
      </div>
      <div style="display:flex;gap:8px">
        ${canApply ? '<button class="btn primary" type="button" id="pipe-confirm-apply">确认应用 (0 LLM 成本)</button>' : ''}
        <button class="btn" type="button" data-close>关闭</button>
      </div>
    </div>
  `;

  const applyBtn = modal.querySelector('#pipe-confirm-apply');
  if (applyBtn) {
    applyBtn.addEventListener('click', async () => {
      const checked = Array.from(modal.querySelectorAll('.pipe-row-chk:checked')).map((el) => el.value);
      if (!checked.length) {
        showToast('请至少勾选一条通过门禁的条目', 'err');
        return;
      }
      applyBtn.disabled = true;
      applyBtn.textContent = '应用中...';
      try {
        await apiFetch('/api/ui/pipelines/apply', {
          method: 'POST',
          body: {
            pipeline_id: data.pipeline_id,
            report_id: data.report_id,
            selected_ids: checked,
          },
        });
        showToast(`已成功应用 ${checked.length} 条结果`, 'ok');
        closeReportModal();
        if (typeof onApplied === 'function') onApplied();
      } catch (err) {
        showToast(`应用失败：${err.message}`, 'err');
        applyBtn.disabled = false;
        applyBtn.textContent = '确认应用 (0 LLM 成本)';
      }
    });
  }
}
