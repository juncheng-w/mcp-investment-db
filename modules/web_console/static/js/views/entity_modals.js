// Native modal dialogs for human direct-write actions in Entity Detail Workbench (ADR-030).
import { apiFetch, escapeHtml, showToast } from '../api_client.js';

function openModal(title, bodyHtml, { wide = false, onMount } = {}) {
  const backdrop = document.createElement('div');
  backdrop.className = 'ent-modal-backdrop';
  backdrop.innerHTML = `
    <div class="ent-modal${wide ? ' wide' : ''}" role="dialog" aria-modal="true">
      <div class="ent-modal-head">
        <h3>${escapeHtml(title)}</h3>
        <button class="btn btn-sm" type="button" data-modal-close>关闭</button>
      </div>
      <form data-modal-form>${bodyHtml}</form>
    </div>
  `;
  const close = () => {
    document.removeEventListener('keydown', onKey);
    backdrop.remove();
  };
  const onKey = (ev) => { if (ev.key === 'Escape') close(); };
  document.addEventListener('keydown', onKey);
  backdrop.addEventListener('click', (ev) => { if (ev.target === backdrop) close(); });
  backdrop.querySelector('[data-modal-close]').addEventListener('click', close);
  document.body.appendChild(backdrop);
  const form = backdrop.querySelector('[data-modal-form]');
  if (onMount) onMount(form, close);
  return { form, close };
}

function opts(list, selected = '') {
  return (list || []).map((v) =>
    `<option value="${escapeHtml(v)}"${v === selected ? ' selected' : ''}>${escapeHtml(v)}</option>`
  ).join('');
}

function todayIso() {
  return new Date().toISOString().slice(0, 10);
}

export function openObservationModal(rule, onSaved) {
  const body = `
    <div class="ent-form-row"><label>规则名称</label><div><strong>${escapeHtml(rule.label)}</strong></div></div>
    <div class="ent-form-grid2">
      <div class="ent-form-row"><label>最新观测数值</label><input type="number" step="any" name="observed_value" required value="${escapeHtml(rule.current_value ?? '')}" /></div>
      <div class="ent-form-row"><label>对应财期（如 FY2026Q4）</label><input type="text" name="observed_period" placeholder="FY2026Q4" value="${escapeHtml(rule.period_label ?? '')}" /></div>
    </div>
    <div class="ent-form-row"><label>数据来源（如 FY2026 10-K 附注）</label><input type="text" name="observed_source" placeholder="FY2026 10-K" value="${escapeHtml(rule.last_observed_source ?? '')}" /></div>
    <div class="ent-modal-foot"><button class="btn" type="button" data-modal-cancel>取消</button><button class="btn btn-primary" type="submit">保存观测值</button></div>
  `;
  openModal('更新附注/指引观测值', body, {
    onMount(form, close) {
      form.querySelector('[data-modal-cancel]').addEventListener('click', close);
      form.addEventListener('submit', async (ev) => {
        ev.preventDefault();
        const fd = new FormData(form);
        try {
          await apiFetch('/api/ui/entity/rule', {
            method: 'POST',
            body: JSON.stringify({
              action: 'record_observation',
              rule_id: rule.rule_id,
              observed_value: Number(fd.get('observed_value')),
              observed_period: String(fd.get('observed_period') || '').trim() || null,
              observed_source: String(fd.get('observed_source') || '').trim() || null,
            }),
          });
          showToast('观测值已更新并重新亮灯');
          close();
          if (onSaved) onSaved();
        } catch (e) { showToast(`保存失败: ${e.message}`, 'err'); }
      });
    },
  });
}

export function openResolveModal({ scope, targetId, claim, onSaved }) {
  const isGuard = claim.lifecycle_mode === 'guardrail';
  const statusChoices = isGuard
    ? [['falsified', '已触线 / 证伪 (falsified)'], ['confirmed', '安全解除 (confirmed)'], ['expired_unresolved', '退役 / 不再追踪 (expired_unresolved)']]
    : [['confirmed', '已证实 (confirmed)'], ['partially_confirmed', '部分证实 (partially_confirmed)'], ['falsified', '已证伪 (falsified)'], ['expired_unresolved', '超时未决 (expired_unresolved)']];
  const body = `
    <div class="ent-form-row"><label>目标判断</label><div><strong>${escapeHtml(claim.short_label)}</strong></div></div>
    <div class="ent-form-row"><label>结案状态</label><select name="status">${statusChoices.map(([v, l]) => `<option value="${v}">${l}</option>`).join('')}</select></div>
    <div class="ent-form-row"><label>结案说明（必填）</label><textarea name="resolution_note" rows="3" required placeholder="记录触发事实、验证来源或退役原因..."></textarea></div>
    <div class="ent-modal-foot"><button class="btn" type="button" data-modal-cancel>取消</button><button class="btn btn-primary" type="submit">确认结案</button></div>
  `;
  openModal(isGuard ? '哨兵红线结案 / 触发' : '判断结案', body, {
    onMount(form, close) {
      form.querySelector('[data-modal-cancel]').addEventListener('click', close);
      form.addEventListener('submit', async (ev) => {
        ev.preventDefault();
        const fd = new FormData(form);
        try {
          await apiFetch('/api/ui/entity/claim', {
            method: 'POST',
            body: JSON.stringify({
              scope,
              target_id: targetId,
              claim_op: {
                op: 'resolve',
                claim_id: claim.claim_id,
                status: String(fd.get('status')),
                resolution_note: String(fd.get('resolution_note') || '').trim(),
              },
            }),
          });
          showToast('判断已结案并写入版本链');
          close();
          if (onSaved) onSaved();
        } catch (e) { showToast(`结案失败: ${e.message}`, 'err'); }
      });
    },
  });
}

export function openImpactModal({ claim, vocab, onSaved }) {
  const refDefault = `manual_${todayIso().replaceAll('-', '')}_${Math.random().toString(16).slice(2, 6)}`;
  const body = `
    <div class="ent-form-row"><label>关联判断</label><div><strong>${escapeHtml(claim.short_label)}</strong></div></div>
    <div class="ent-form-grid2">
      <div class="ent-form-row"><label>冲击方向</label><select name="impact_direction">${opts(vocab.impact_directions || ['reinforces', 'challenges', 'invalidates', 'inconclusive'], 'challenges')}</select></div>
      <div class="ent-form-row"><label>权重</label><select name="impact_weight">${opts(vocab.impact_weights || ['low', 'medium', 'high'], 'medium')}</select></div>
    </div>
    <div class="ent-form-grid2">
      <div class="ent-form-row"><label>事件发生日</label><input type="date" name="event_published_at" required value="${todayIso()}" /></div>
      <div class="ent-form-row"><label>事件引用 ID</label><input type="text" name="event_ref" required value="${escapeHtml(refDefault)}" /></div>
    </div>
    <div class="ent-form-row"><label>事件摘要</label><textarea name="summary" rows="3" required placeholder="简述新闻/公告/电话会对该判断的影响..."></textarea></div>
    <div class="ent-modal-foot"><button class="btn" type="button" data-modal-cancel>取消</button><button class="btn btn-primary" type="submit">记录事件冲击</button></div>
  `;
  openModal('记录事件冲击', body, {
    onMount(form, close) {
      form.querySelector('[data-modal-cancel]').addEventListener('click', close);
      form.addEventListener('submit', async (ev) => {
        ev.preventDefault();
        const fd = new FormData(form);
        try {
          await apiFetch('/api/ui/entity/impact', {
            method: 'POST',
            body: JSON.stringify({
              claim_id: claim.claim_id,
              event_source: 'manual',
              event_ref: String(fd.get('event_ref') || '').trim(),
              event_published_at: `${String(fd.get('event_published_at'))}T00:00:00Z`,
              impact_direction: String(fd.get('impact_direction')),
              impact_weight: String(fd.get('impact_weight')),
              summary: String(fd.get('summary') || '').trim(),
            }),
          });
          showToast('已记录事件冲击并刷新哨兵状态');
          close();
          if (onSaved) onSaved();
        } catch (e) { showToast(`记录失败: ${e.message}`, 'err'); }
      });
    },
  });
}

function ruleSubFieldsHtml(vocab, prefix = 'r_') {
  return `
    <div class="ent-form-grid2">
      <div class="ent-form-row"><label>规则类型</label><select name="${prefix}kind"><option value="metric_rule">metric_rule（硬指标）</option><option value="filing_fact">filing_fact（附注/指引）</option><option value="event_watch">event_watch（事件哨兵）</option></select></div>
      <div class="ent-form-row"><label>级别</label><select name="${prefix}sev"><option value="kill">kill（红线）</option><option value="warning">warning（预警）</option></select></div>
    </div>
    <div class="ent-form-row"><label>规则标签（≤80字）</label><input type="text" name="${prefix}label" placeholder="如：季度ROIC连续2季<18%" /></div>
    <div data-kind-panel="metric_rule">
      <div class="ent-form-grid2">
        <div class="ent-form-row"><label>数据表</label><select name="${prefix}table"><option value="financial_periods">financial_periods</option><option value="valuation_snapshots">valuation_snapshots</option></select></div>
        <div class="ent-form-row"><label>指标名</label><input type="text" name="${prefix}metric" placeholder="fcf_ex_sbc / roic / net_buyback_yield" value="operating_margin" /></div>
      </div>
      <div class="ent-form-grid2">
        <div class="ent-form-row"><label>运算符</label><select name="${prefix}op">${opts(['<', '<=', '>', '>=', '==', '!='], '<')}</select></div>
        <div class="ent-form-row"><label>阈值</label><input type="number" step="any" name="${prefix}threshold" placeholder="0.28" /></div>
      </div>
      <div class="ent-form-grid2">
        <div class="ent-form-row"><label>连续期数（可选）</label><input type="number" min="1" name="${prefix}consecutive" value="1" /></div>
        <div class="ent-form-row"><label>预警阈值（可选）</label><input type="number" step="any" name="${prefix}warn_threshold" /></div>
      </div>
    </div>
    <div data-kind-panel="filing_fact" class="hidden">
      <div class="ent-form-grid2">
        <div class="ent-form-row"><label>运算符</label><select name="${prefix}f_op">${opts(['<', '<=', '>', '>=', '==', '!='], '>')}</select></div>
        <div class="ent-form-row"><label>阈值</label><input type="number" step="any" name="${prefix}f_threshold" placeholder="180" /></div>
      </div>
      <div class="ent-form-grid2">
        <div class="ent-form-row"><label>单位（可选，如 B / 季 / %）</label><input type="text" name="${prefix}f_unit" placeholder="B" /></div>
        <div class="ent-form-row"><label>初始观测值（可选）</label><input type="number" step="any" name="${prefix}f_obs" /></div>
      </div>
    </div>
    <div data-kind-panel="event_watch" class="hidden">
      <div class="ent-form-row"><label>触发模式描述</label><input type="text" name="${prefix}e_pattern" placeholder="contract default or antitrust remedy" /></div>
      <div class="ent-form-row"><label>关注实体（逗号分隔）</label><input type="text" name="${prefix}e_entities" placeholder="Crux AI, GOOGL" /></div>
    </div>
  `;
}

function wireKindToggle(form, prefix = 'r_') {
  const sel = form.querySelector(`[name="${prefix}kind"]`);
  if (!sel) return;
  const sync = () => {
    form.querySelectorAll('[data-kind-panel]').forEach((el) => {
      el.classList.toggle('hidden', el.dataset.kindPanel !== sel.value);
    });
  };
  sel.addEventListener('change', sync);
  sync();
}

function extractRulePayload(fd, prefix = 'r_') {
  const kind = String(fd.get(`${prefix}kind`) || 'metric_rule');
  const label = String(fd.get(`${prefix}label`) || '').trim();
  const severity = String(fd.get(`${prefix}sev`) || 'kill');
  if (!label) throw new Error('请填写规则标签');
  if (kind === 'metric_rule') {
    const thRaw = String(fd.get(`${prefix}threshold`) || '').trim();
    if (!thRaw) throw new Error('请填写指标阈值');
    const spec = {
      table: String(fd.get(`${prefix}table`) || 'financial_periods'),
      metric: String(fd.get(`${prefix}metric`) || '').trim(),
      op: String(fd.get(`${prefix}op`) || '<'),
      threshold: Number(thRaw),
    };
    if (spec.table === 'financial_periods') {
      spec.period_type = 'quarterly';
      spec.consecutive_periods = Math.max(1, Number(fd.get(`${prefix}consecutive`) || 1));
    }
    const wt = String(fd.get(`${prefix}warn_threshold`) || '').trim();
    if (wt) spec.warn_threshold = Number(wt);
    return { rule_kind: kind, label, severity, rule_spec: spec };
  }
  if (kind === 'filing_fact') {
    const thRaw = String(fd.get(`${prefix}f_threshold`) || '').trim();
    if (!thRaw) throw new Error('请填写附注阈值');
    const out = {
      rule_kind: kind,
      label,
      severity,
      rule_spec: {
        op: String(fd.get(`${prefix}f_op`) || '>'),
        threshold: Number(thRaw),
        unit: String(fd.get(`${prefix}f_unit`) || '').trim() || undefined,
      },
    };
    const obsRaw = String(fd.get(`${prefix}f_obs`) || '').trim();
    if (obsRaw) out.observed_value = Number(obsRaw);
    return out;
  }
  const pat = String(fd.get(`${prefix}e_pattern`) || '').trim();
  if (!pat) throw new Error('请填写事件触发模式描述');
  const ents = String(fd.get(`${prefix}e_entities`) || '').split(',').map((s) => s.trim()).filter(Boolean);
  return { rule_kind: kind, label, severity, rule_spec: { trigger_pattern: pat, entities: ents } };
}

export function openRuleFormModal({ claim, vocab, onSaved }) {
  const body = `
    <div class="ent-form-row"><label>挂载判断</label><div><strong>${escapeHtml(claim.short_label)}</strong></div></div>
    ${ruleSubFieldsHtml(vocab)}
    <div class="ent-modal-foot"><button class="btn" type="button" data-modal-cancel>取消</button><button class="btn btn-primary" type="submit">挂接规则</button></div>
  `;
  openModal('挂接结构化验证规则', body, {
    onMount(form, close) {
      wireKindToggle(form);
      form.querySelector('[data-modal-cancel]').addEventListener('click', close);
      form.addEventListener('submit', async (ev) => {
        ev.preventDefault();
        try {
          const payload = extractRulePayload(new FormData(form));
          await apiFetch('/api/ui/entity/rule', {
            method: 'POST',
            body: JSON.stringify(Object.assign({ action: 'create', claim_id: claim.claim_id }, payload)),
          });
          showToast('规则已挂接并完成计算');
          close();
          if (onSaved) onSaved();
        } catch (e) { showToast(`挂接失败: ${e.message}`, 'err'); }
      });
    },
  });
}

export function openClaimFormModal({ scope, targetId, supersedeClaim = null, vocab, onSaved }) {
  const isSup = Boolean(supersedeClaim);
  const body = `
    <div class="ent-form-grid2">
      <div class="ent-form-row"><label>判断类型（决定三态轨道）</label><select name="claim_type">${opts(vocab.claim_types || ['kill_condition', 'fundamental_metric', 'catalyst_event', 'competitive_moat', 'industry_cycle', 'macro_regime'], supersedeClaim?.claim_type || 'kill_condition')}</select></div>
      <div class="ent-form-row"><label>复核日期（无截止日时必填）</label><input type="date" name="review_date" value="${escapeHtml(supersedeClaim?.review_date || '')}" /></div>
    </div>
    <div class="ent-form-row"><label>短标题（≤40字）</label><input type="text" name="short_label" maxlength="40" required value="${escapeHtml(supersedeClaim?.short_label || '')}" /></div>
    <div class="ent-form-row"><label>完整陈述</label><textarea name="claim_text" rows="3" required>${escapeHtml(supersedeClaim?.claim_text || '')}</textarea></div>
    <div class="ent-form-grid2">
      <div class="ent-form-row"><label>窗口截止日（赌注态填；哨兵/演进留空）</label><input type="date" name="horizon_end_date" value="${escapeHtml(supersedeClaim?.horizon_end_date || '')}" /></div>
      <div class="ent-form-row"><label>观测指标（可选）</label><input type="text" name="observable_metric" value="${escapeHtml(supersedeClaim?.observable_metric || '')}" /></div>
    </div>
    <div class="ent-form-row"><label>证伪/判定口径说明（可选）</label><input type="text" name="falsification_rule" value="${escapeHtml(supersedeClaim?.falsification_rule || '')}" /></div>
    <div class="ent-form-row"><label><input type="checkbox" name="attach_rule" style="width:auto;margin-right:6px;" />顺带挂接一条结构化验证规则</label></div>
    <div id="ent-quick-rule" class="hidden" style="border:1px solid var(--border);border-radius:8px;padding:10px;margin-bottom:8px;">${ruleSubFieldsHtml(vocab)}</div>
    <div class="ent-modal-foot"><button class="btn" type="button" data-modal-cancel>取消</button><button class="btn btn-primary" type="submit">${isSup ? '演进替代' : '创建判断'}</button></div>
  `;
  openModal(isSup ? '演进替代判断 (Supersede)' : '新建判断 (Claim)', body, {
    wide: true,
    onMount(form, close) {
      wireKindToggle(form);
      const chk = form.querySelector('[name="attach_rule"]');
      const box = form.querySelector('#ent-quick-rule');
      chk.addEventListener('change', () => box.classList.toggle('hidden', !chk.checked));
      form.querySelector('[data-modal-cancel]').addEventListener('click', close);
      form.addEventListener('submit', async (ev) => {
        ev.preventDefault();
        const fd = new FormData(form);
        const hEnd = String(fd.get('horizon_end_date') || '').trim() || null;
        const claimOp = {
          op: isSup ? 'supersede' : 'create',
          claim_type: String(fd.get('claim_type')),
          short_label: String(fd.get('short_label') || '').trim(),
          claim_text: String(fd.get('claim_text') || '').trim(),
          horizon_end_date: hEnd,
          horizon_precision: hEnd ? 'quarter' : 'open_ended',
          review_date: String(fd.get('review_date') || '').trim() || null,
          observable_metric: String(fd.get('observable_metric') || '').trim() || null,
          falsification_rule: String(fd.get('falsification_rule') || '').trim() || null,
        };
        if (isSup) claimOp.supersedes_claim_id = supersedeClaim.claim_id;
        try {
          const initialRule = fd.get('attach_rule') ? extractRulePayload(fd) : null;
          await apiFetch('/api/ui/entity/claim', {
            method: 'POST',
            body: JSON.stringify({ scope, target_id: targetId, claim_op: claimOp, initial_rule: initialRule }),
          });
          showToast(isSup ? '已演进替代并保留历史版本' : '判断已创建');
          close();
          if (onSaved) onSaved();
        } catch (e) { showToast(`保存失败: ${e.message}`, 'err'); }
      });
    },
  });
}

export function openEditNoteModal({ scope, targetId, headCommit, rawMarkdown, vocab, onSaved }) {
  const hc = headCommit || {};
  const body = `
    <div class="ent-form-grid2">
      <div class="ent-form-row"><label>立场 (stance)</label><select name="stance"><option value="">（不指定）</option>${opts(vocab.stances || [], hc.stance || '')}</select></div>
      <div class="ent-form-row"><label>信心 (confidence)</label><select name="confidence"><option value="">（不指定）</option>${opts(vocab.confidence_levels || [], hc.confidence || '')}</select></div>
    </div>
    <div class="ent-form-grid2">
      <div class="ent-form-row"><label>持有期 (holding_horizon)</label><select name="holding_horizon"><option value="">（不指定）</option>${opts(vocab.holding_horizons || [], hc.holding_horizon || '')}</select></div>
      <div class="ent-form-row"><label>下次复核日</label><input type="date" name="next_review_date" value="${escapeHtml(hc.next_review_date || '')}" /></div>
    </div>
    <div class="ent-form-row"><label>修改说明（Commit Message）</label><input type="text" name="commit_message" required placeholder="说明本次修订核心底盘或立场的原因..." /></div>
    <div class="ent-form-row"><label>底盘正文（Markdown，自动备份旧版至 _history/）</label><textarea class="mono" name="content" rows="13" required>${escapeHtml(rawMarkdown || '')}</textarea></div>
    <div class="ent-modal-foot"><button class="btn" type="button" data-modal-cancel>取消</button><button class="btn btn-primary" type="submit">保存并提交新版本</button></div>
  `;
  openModal(`编辑底盘与立场 · ${scope}:${targetId}`, body, {
    wide: true,
    onMount(form, close) {
      form.querySelector('[data-modal-cancel]').addEventListener('click', close);
      form.addEventListener('submit', async (ev) => {
        ev.preventDefault();
        const fd = new FormData(form);
        try {
          await apiFetch('/api/ui/entity/note', {
            method: 'POST',
            body: JSON.stringify({
              scope,
              target_id: targetId,
              stance: String(fd.get('stance') || '') || null,
              confidence: String(fd.get('confidence') || '') || null,
              holding_horizon: String(fd.get('holding_horizon') || '') || null,
              next_review_date: String(fd.get('next_review_date') || '') || null,
              commit_message: String(fd.get('commit_message') || '').trim(),
              content: String(fd.get('content') || ''),
            }),
          });
          showToast('已直写保存并记录新 Commit');
          close();
          if (onSaved) onSaved();
        } catch (e) { showToast(`保存失败: ${e.message}`, 'err'); }
      });
    },
  });
}
