// Modals for History & Intel Console: Manual Article Drop & Monthly Backfill Job.
import { apiFetch, escapeHtml, showToast } from '../api_client.js';

export function closeHistoryModal() {
  const existing = document.getElementById('hist-modal-root');
  if (existing) existing.remove();
}

function mountModalShell(title, bodyHtml, footerHtml) {
  closeHistoryModal();
  const wrap = document.createElement('div');
  wrap.id = 'hist-modal-root';
  wrap.className = 'pipe-modal-backdrop';
  wrap.innerHTML = `
    <div class="pipe-modal" style="width:min(680px, 100%)">
      <div class="pipe-modal-head">
        <h3>${escapeHtml(title)}</h3>
        <button type="button" class="btn hist-btn-sm" data-hist-close>关闭</button>
      </div>
      <div class="pipe-modal-body">${bodyHtml}</div>
      <div class="pipe-modal-foot">${footerHtml}</div>
    </div>
  `;
  wrap.addEventListener('click', (e) => {
    if (e.target === wrap || e.target.closest('[data-hist-close]')) closeHistoryModal();
  });
  document.body.appendChild(wrap);
  return wrap;
}

export function openManualIngestModal({ dbId, dbLabel, defaultDate, onSuccess }) {
  const bodyHtml = `
    <div class="hist-form-grid">
      <div class="hist-field full">
        <span>目标情报库</span>
        <input class="hist-input" value="${escapeHtml(dbLabel || dbId)}" disabled />
      </div>
      <div class="hist-field full">
        <span>文章标题 *</span>
        <input id="hm-title" class="hist-input" maxlength="300" placeholder="输入简明标题" />
      </div>
      <div class="hist-field">
        <span>发布日期 * (YYYY-MM-DD)</span>
        <input id="hm-date" class="hist-input" type="date" max="${escapeHtml(new Date().toISOString().slice(0, 10))}" value="${escapeHtml(defaultDate || '')}" />
      </div>
      <div class="hist-field">
        <span>来源等级</span>
        <select id="hm-grade" class="hist-select">
          <option value="A">A — 一手/官方/权威</option>
          <option value="B" selected>B — 主流行业媒体</option>
          <option value="C">C — 社区/辅助线索</option>
        </select>
      </div>
      <div class="hist-field full">
        <span>原文链接（可选，仅支持 http/https）</span>
        <input id="hm-url" class="hist-input" type="url" placeholder="填写原文网址（仅限 http 或 https）" />
      </div>
      <div class="hist-field full">
        <span>正文摘要 *（至少 15 字符）</span>
        <textarea id="hm-body" class="hist-textarea" placeholder="粘贴原文关键事实段落（不含主观买卖建议）"></textarea>
      </div>
    </div>
  `;
  const footerHtml = `
    <span class="hist-muted">将直接写入选定库 raw_intel_items（状态：pending）</span>
    <div style="display:flex;gap:8px">
      <button type="button" class="btn" data-hist-close>取消</button>
      <button type="button" class="btn hist-btn-ok" id="hm-submit">确认入库</button>
    </div>
  `;
  const modal = mountModalShell('手工入库单条情报', bodyHtml, footerHtml);
  modal.querySelector('#hm-submit').addEventListener('click', async () => {
    const btn = modal.querySelector('#hm-submit');
    const title = modal.querySelector('#hm-title').value.trim();
    const publishedAt = modal.querySelector('#hm-date').value.trim();
    const sourceGrade = modal.querySelector('#hm-grade').value;
    const url = modal.querySelector('#hm-url').value.trim();
    const bodyText = modal.querySelector('#hm-body').value.trim();
    if (!title || !publishedAt || bodyText.length < 15) {
      showToast('请填写标题、发布日期及至少 15 字符正文', 'err');
      return;
    }
    btn.disabled = true;
    try {
      const res = await apiFetch('/api/ui/history/intel/manual', {
        method: 'POST',
        body: JSON.stringify({
          db_id: dbId,
          title,
          published_at: publishedAt,
          source_grade: sourceGrade,
          url,
          body_text: bodyText,
        }),
      });
      showToast(`已入库 (${res.result?.item_id || 'ok'})`, 'ok');
      closeHistoryModal();
      if (typeof onSuccess === 'function') await onSuccess();
    } catch (err) {
      showToast(`入库失败：${err.message || err}`, 'err');
      btn.disabled = false;
    }
  });
}

export function openBackfillModal({ dbId, dbLabel, availableSources, defaultMonth, onSubmitted }) {
  const sources = Array.isArray(availableSources) ? availableSources : [];
  const bodyHtml = `
    <div class="hist-form-grid">
      <div class="hist-field full">
        <span>目标情报库（严格隔离，绝不污染其他库）</span>
        <input class="hist-input" value="${escapeHtml(dbLabel || dbId)}" disabled />
      </div>
      <div class="hist-field">
        <span>目标月份 * (YYYY-MM)</span>
        <input id="hb-month" class="hist-input" type="month" max="${escapeHtml(new Date().toISOString().slice(0, 7))}" value="${escapeHtml(defaultMonth || '')}" />
      </div>
      <div class="hist-field">
        <span>单源抓取上限 (1-50)</span>
        <input id="hb-cap" class="hist-input" type="number" min="1" max="50" value="15" />
      </div>
      <div class="hist-field full">
        <span>数据源选择（留空或全选 = 全部内置源）</span>
        <div class="hist-checks">
          ${sources.map((s) => `<label><input type="checkbox" class="hb-src" value="${escapeHtml(s)}" checked /><span>${escapeHtml(s)}</span></label>`).join('')}
        </div>
      </div>
      <div class="hist-field full">
        <div class="hist-checks">
          <label><input type="checkbox" id="hb-ai" checked /><span>运行 AI 事实抽取（public tier）</span></label>
          <label><input type="checkbox" id="hb-roll" checked /><span>完成后重算该库滚动风向序列</span></label>
        </div>
      </div>
    </div>
  `;
  const footerHtml = `
    <span class="hist-muted">单并发异步执行，可在顶部进度条查看阶段</span>
    <div style="display:flex;gap:8px">
      <button type="button" class="btn" data-hist-close>取消</button>
      <button type="button" class="btn hist-btn-ok" id="hb-submit">启动补采任务</button>
    </div>
  `;
  const modal = mountModalShell('按月历史补采与重算', bodyHtml, footerHtml);
  modal.querySelector('#hb-submit').addEventListener('click', async () => {
    const btn = modal.querySelector('#hb-submit');
    const yearMonth = modal.querySelector('#hb-month').value.trim();
    const maxPerSource = Number(modal.querySelector('#hb-cap').value) || 15;
    const picked = Array.from(modal.querySelectorAll('.hb-src:checked')).map((el) => el.value);
    if (!yearMonth) {
      showToast('请选择目标月份', 'err');
      return;
    }
    if (!picked.length) {
      showToast('请至少选择一个数据源', 'err');
      return;
    }
    btn.disabled = true;
    try {
      const res = await apiFetch('/api/ui/history/intel/backfill', {
        method: 'POST',
        body: JSON.stringify({
          db_id: dbId,
          year_month: yearMonth,
          sources: picked,
          with_ai: Boolean(modal.querySelector('#hb-ai').checked),
          recompute_rolling: Boolean(modal.querySelector('#hb-roll').checked),
          max_per_source: Math.max(1, Math.min(50, maxPerSource)),
        }),
      });
      showToast(res.job?.deduplicated ? '已有运行中的补采任务，已复用' : `已启动 ${yearMonth} 补采任务`, 'ok');
      closeHistoryModal();
      if (typeof onSubmitted === 'function') onSubmitted(res.job);
    } catch (err) {
      showToast(`提交失败：${err.message || err}`, 'err');
      btn.disabled = false;
    }
  });
}
