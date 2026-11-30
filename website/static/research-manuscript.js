"use strict";
(() => {
  const roles = {support:'支持',qualification:'限定条件',counter:'反证',background:'背景'};
  let sequence = 0, selectedLocation = null, activeJob = null;
  const route = suffix => jobURL('/research' + suffix);
  const choice = (value, label, selected) => `<option value="${esc(value)}" ${selected ? 'selected' : ''}>${esc(label)}</option>`;
  const coverageText = value => value.scope_confirmed ? `已逐项核查 ${value.checked}/${value.total}` : `已登记 ${value.registered} 项，范围待确认`;

  async function mount(panel, research, actions) {
    const jid = state.job.id, ticket = ++sequence;
    if (activeJob !== jid) { activeJob = jid; selectedLocation = null; }
    const root = document.createElement('section');
    root.className = 'research-manuscript';
    root.innerHTML = '<h2>稿内引用与研究报告</h2><p role="status">正在读取稿件锚点和已保存快照…</p>';
    panel.append(root);
    try {
      const [manuscript, reports] = await Promise.all([api(route('/locations')), api(route('/reports'))]);
      if (ticket !== sequence || state.job?.id !== jid || !root.isConnected || state.dirty || window.zhijuResearch.isSaving() || state.tab !== 'research') return;
      draw(root, research, manuscript, reports, actions);
    } catch (error) {
      if (ticket !== sequence || !root.isConnected || state.job?.id !== jid) return;
      root.innerHTML = `<h2>稿内引用与研究报告</h2><p role="alert">${esc(error.message)}</p><button class="button secondary small">重试读取</button>`;
      $('button', root).onclick = actions.reload;
    }
  }

  function draw(root, research, manuscript, reports, actions) {
    if (!manuscript.locations.some(item => item.id === selectedLocation)) selectedLocation = manuscript.locations[0]?.id;
    const location = manuscript.locations.find(item => item.id === selectedLocation);
    const locationUses = manuscript.uses.filter(item => item.location_id === location?.id);
    const uses = locationUses.filter(item => !item.removed);
    const withdrawn = locationUses.filter(item => item.removed);
    const requestId = crypto.randomUUID();
    root.innerHTML = `<h2>稿内引用与研究报告</h2><p>自动识别 ${manuscript.counts.automatic} 处 · 手工登记 ${manuscript.counts.manual} 处。解析锚点不启动整稿查找，不替代正式人工复核。</p>
      ${manuscript.warnings.map(warning => `<p class="research-warning">${esc(warning)}</p>`).join('')}
      ${manuscript.manuscript ? `<p class="research-hash">本稿 ${esc(manuscript.manuscript.name)} · SHA-256 ${esc(manuscript.manuscript.sha256)}</p><details><summary class="disclosure">登记手打引用位置</summary><form id="research-manual-form" class="research-form"><div class="field-row"><label class="field">标记<input name="label" maxlength="100" required placeholder="如 [1]"></label><label class="field">出处/脚注<input name="note_text" maxlength="8000" required></label></div><label class="field">论文原句<textarea name="sentence" maxlength="8000" rows="2" required></textarea></label><button class="button secondary small">确认手工登记</button></form></details>` : '<p>未上传 Word，仍可收藏证据、建立论点和导出；上传论文后再确认稿内引用。</p>'}
      <div class="research-location-list" aria-label="稿内引用位置">${manuscript.locations.map(item => `<button class="research-claim ${item.id === location?.id ? 'active' : ''}" data-location="${item.id}" aria-pressed="${item.id === location?.id}"><strong>${esc(item.citation_id || item.label)}</strong> · ${esc(item.sentence.slice(0,100))}<small>${coverageText(item.coverage)}</small></button>`).join('')}</div>
      ${location ? `<section class="research-location-detail"><h3>当前引用处 · ${esc(location.citation_id || location.label)}</h3><blockquote>${esc(location.sentence)}</blockquote><p>脚注或登记原文：${esc(location.note_text)}</p><p>此处的来源范围须由作者确认；候选匹配不计为已核查。可选择候选、改选其他文献，或暂不登记。</p>${(location.suggestions || []).map(item=>`<p>${esc(item.title)} · ${esc(item.reason)} <button type="button" class="text-button" data-use-candidate="${item.work_id}">选择此候选</button></p>`).join('')}<form id="research-scope-form" class="research-form"><label class="field">本引用处实际包含的文献总数（未知留空）<input name="total" type="number" min="1" max="500" value="${location.total ?? ''}"></label><button class="button secondary small">保存范围确认</button></form><div class="research-use-list">${uses.map(use => `<article><h4>${esc(research.works.find(work => work.id === use.work_id)?.title)}</h4><p>${use.needs_recheck ? '内容或材料变化，待重查' : use.checked ? '作者已逐项核查' : '已登记，尚未逐项核查'} · ${esc(use.reason)}</p><p>${use.claim_links.map(link => `${esc(research.claims.find(claim => claim.id === link.claim_id)?.text)} · ${esc(roles[link.role])}`).join('；') || '已确认引用该来源，暂未关联论点或原页。'}</p><button class="text-button" data-edit-use="${use.id}">编辑本来源判断</button><button class="text-button" data-remove-use="${use.id}">撤回本分项</button></article>`).join('')}</div>${withdrawn.length ? `<p class="muted">已撤回 ${withdrawn.length} 项来源分项，判断历史保留，不计入覆盖范围；重新登记同一来源即恢复。</p>` : ''}<form id="research-use-form" class="research-form"><h3>登记或核查一项文献</h3><label class="field">本引用处使用的题录<select name="work_id" required><option value="">请选择文献</option>${research.works.map(work => choice(work.id, work.title, false)).join('')}</select></label><div id="research-use-fields"></div></form></section>` : '<p class="muted">尚无可登记的稿内引用。</p>'}
      <section id="research-reports"><h2>研究证据报告</h2><p>每次生成固定新版本，HTML 与 JSON 使用同一快照；不附完整 PDF。已下载的旧版本不会随编辑而变化。</p><form id="research-report-form" class="research-form"><label class="check-field"><input type="checkbox" name="all" checked>导出当前整稿研究记录（含未关联题录、脚注与待核项）</label><details><summary class="disclosure">或取消上项，限定选入的论点与摘录</summary><fieldset><legend>论点</legend>${research.claims.map(item => `<label class="check-field"><input type="checkbox" name="claim_ids" value="${item.id}" checked>${esc(item.text)}</label>`).join('')}</fieldset><fieldset><legend>证据摘录</legend>${research.evidence.map(item => `<label class="check-field"><input type="checkbox" name="evidence_ids" value="${item.id}" checked>${esc(item.source_title)} · ${esc(item.excerpt.slice(0,120))}</label>`).join('')}</fieldset></details><button class="button primary small">生成研究证据报告</button></form><div class="research-report-list">${reports.reports.map(report => `<article><strong>第 ${report.version} 版</strong> · ${esc(report.created_at)}<div class="research-actions"><a href="${route(`/reports/${report.id}/html`)}" download>离线 HTML</a><a href="${route(`/reports/${report.id}/json`)}" download>结构化 JSON</a></div><small class="research-hash">快照 ${report.id}<br>HTML SHA-256 ${report.html_sha256}<br>JSON SHA-256 ${report.json_sha256}</small></article>`).join('') || '<p>尚未生成快照。没有 Word 或 DOI 也能导出本地研究记录。</p>'}</div></section>`;
    root.oninput = event => { const form = event.target.closest('form'); if (form) window.zhijuResearch.markDraft(form); };
    $$('[data-location]', root).forEach(button => { button.onclick = () => { if (state.dirty) { notify('请先保存当前表单，再选择引用处。', true); return; } selectedLocation = button.dataset.location; draw(root, research, manuscript, reports, actions); }; });
    const manual = $('#research-manual-form', root);
    if (manual) manual.onsubmit = event => { event.preventDefault(); actions.save($('button', manual), '/locations', {...Object.fromEntries(new FormData(manual)), request_id:requestId}, actions.reload); };
    const scope = $('#research-scope-form', root);
    if (scope) scope.onsubmit = event => { event.preventDefault(); const value = new FormData(scope).get('total'); actions.save($('button', scope), `/locations/${location.id}/scope`, {version:location.version, total:value ? Number(value) : null}, actions.reload); };
    const useForm = $('#research-use-form', root);
    let editing = null;
    if (useForm) {
      const fields = workId => {
        editing = uses.find(item => item.work_id === workId) || null;
        const available = research.evidence.filter(item => item.work_id === workId);
        $('#research-use-fields', root).innerHTML = workId ? `<label class="check-field"><input type="checkbox" name="checked" ${editing?.checked ? 'checked' : ''}>我已逐项核查本来源的用途（作者判断，非正式复核）</label><label class="field">判断理由<textarea name="reason" rows="2" maxlength="8000">${esc(editing?.reason || '')}</textarea></label><p>分别选择使用这篇文献的论点；同一脚注里的其他文献不会自动关联到这些论点。</p>${research.claims.map(claim => { const link = editing?.claim_links.find(item => item.claim_id === claim.id); return `<fieldset data-use-claim="${claim.id}"><legend><label><input type="checkbox" class="use-include" ${link ? 'checked' : ''}>${esc(claim.text)}</label></legend><div class="field-row"><label class="field">用途<select class="use-role">${Object.entries(roles).map(([value, label]) => choice(value, label, link?.role === value)).join('')}</select></label><label class="field">用途理由<input class="use-reason" maxlength="8000" value="${esc(link?.reason || '')}"></label></div><p>可选具体证据（没有原页时可稍后补全）：</p>${available.map(evidence => `<label class="check-field"><input type="checkbox" class="use-evidence" value="${evidence.id}" ${link?.evidence_ids.includes(evidence.id) ? 'checked' : ''}>${esc(evidence.excerpt.slice(0,100))} · PDF ${evidence.segments.map(segment => segment.pdf_page).join('/')}</label>`).join('') || '<p class="muted">该文献尚无摘录。</p>'}</fieldset>`; }).join('')}<button class="button secondary small">保存本来源判断</button>` : '';
      };
      let currentWorkId = '';
      useForm.onreset = () => { editing = null; currentWorkId = ''; $('#research-use-fields', root).replaceChildren(); };
      useForm.elements.work_id.onchange = () => {
        const next = useForm.elements.work_id.value;
        if (currentWorkId && !window.confirm('切换文献将清空这一分项尚未保存的填写，继续吗？')) { useForm.elements.work_id.value = currentWorkId; return; }
        currentWorkId = next; fields(next);
      };
      $$('[data-use-candidate]', root).forEach(button => { button.onclick = () => { if (state.dirty) { notify('请先保存当前表单。', true); return; } currentWorkId = button.dataset.useCandidate; useForm.elements.work_id.value = currentWorkId; fields(currentWorkId); window.zhijuResearch.markDraft(useForm); useForm.scrollIntoView({block:'start'}); }; });
      $$('[data-edit-use]', root).forEach(button => { button.onclick = () => { if (state.dirty) { notify('请先保存当前表单。', true); return; } const use = uses.find(item => item.id === button.dataset.editUse); currentWorkId = use.work_id; useForm.elements.work_id.value = use.work_id; fields(use.work_id); window.zhijuResearch.markDraft(useForm); useForm.scrollIntoView({block:'start'}); useForm.elements.work_id.focus(); }; });
      $$('[data-remove-use]', root).forEach(button => { button.onclick = () => { if (state.dirty) { notify('请先保存当前表单。', true); return; } const use = uses.find(item => item.id === button.dataset.removeUse); if (!window.confirm('撤回这一来源分项？引用处保留，判断历史保留，该分项不再计入覆盖范围。')) return; actions.save(button, `/uses/${use.id}/remove`, {version: use.version}, actions.reload); }; });
      useForm.onsubmit = event => {
        event.preventDefault();
        const work = research.works.find(item => item.id === useForm.elements.work_id.value);
        const links = $$('[data-use-claim]', useForm).filter(field => $('.use-include', field).checked).map(field => {
          const claim = research.claims.find(item => item.id === field.dataset.useClaim);
          const evidenceIds = $$('.use-evidence:checked', field).map(input => input.value);
          return {claim_id:claim.id, claim_version:claim.version, role:$('.use-role', field).value, reason:$('.use-reason', field).value, evidence_ids:evidenceIds, evidence_versions:Object.fromEntries(evidenceIds.map(id => [id, research.evidence.find(item => item.id === id).version]))};
        });
        actions.save($('button', useForm), editing ? `/uses/${editing.id}` : '/uses', {location_id:location.id, work_id:work.id, work_version:work.version, checked:useForm.elements.checked.checked, reason:useForm.elements.reason.value, claim_links:links, version:editing?.version}, actions.reload);
      };
    }
    const report = $('#research-report-form', root);
    report.onsubmit = event => { event.preventDefault(); const form = new FormData(report); const scope = form.has('all') ? {} : {claim_ids:form.getAll('claim_ids'), evidence_ids:form.getAll('evidence_ids')}; actions.save($('button', report), '/reports', {...scope, request_id:requestId}, actions.reload); };
  }
  window.zhijuManuscript = {mount};
})();
