"use strict";
(() => {
  if (document.documentElement.dataset.research !== "true") return;
  const local = {seq:0, data:null, claim:null, librarySeq:0};
  const roles = {support:"支持",qualification:"限定条件",counter:"反证",background:"背景"};
  const endpoint = suffix => jobURL(`/research${suffix}`);
  const options = (items, current, title) => items.map(x => `<option value="${esc(x.id)}" ${x.id===current?"selected":""}>${esc(title(x))}</option>`).join("");
  function markDraft(form) {
    state.dirty = true; form.dataset.unsaved = 'true';
    if ($('[data-discard-form]', form)) return;
    const button = document.createElement('button');
    button.type = 'button'; button.className = 'text-button'; button.dataset.discardForm = ''; button.textContent = '放弃本表单修改';
    button.onclick = () => { if (state.busy) return; form.reset(); delete form.dataset.unsaved; button.remove(); state.dirty = !!$('form[data-unsaved="true"]'); };
    form.append(button);
  }
  function dirty(root) { root.oninput = event => { const form = event.target.closest('#research-claim-form, #research-relation-form, #research-work-form, [data-link-work], .mapping-form'); if (form) markDraft(form); }; }
  async function save(button, suffix, values, done) {
    if ($$('form[data-unsaved="true"]').some(form => form !== button?.closest('form'))) { notify('另一个表单还有未保存修改，请先保存该表单。', true); return; }
    const jid = state.job.id, url = endpoint(suffix);
    await withButton(button, async () => {
      local.seq++; local.librarySeq++; local.saving = true;
      const surfaces = $$('#research-panel, .research-library').map(surface => [surface, surface.inert]);
      surfaces.forEach(([surface]) => { surface.inert = true; });
      const controls = $$('#research-panel input, #research-panel textarea, #research-panel select, #research-panel button, .research-library input, .research-library textarea, .research-library select, .research-library button').map(control => [control, control.disabled]);
      controls.forEach(([control]) => { control.disabled = true; });
      try {
        const result = await post(url, values);
        if (state.job?.id !== jid) return;
        state.dirty = false;
        local.saving = false;
        await done(result);
        notify("已保存研究记录；作者判断不替代正式人工复核。");
      } finally { local.saving = false; surfaces.forEach(([surface, inert]) => { surface.inert = inert; }); controls.forEach(([control, disabled]) => { if (control.isConnected) control.disabled = disabled; }); }
    });
  }
  async function load() {
    if (!state.job || state.dirty || local.saving || state.tab !== "research") return;
    const jid = state.job.id, seq = ++local.seq, panel = $("#research-panel");
    panel.setAttribute("aria-busy", "true");
    if (!local.data || local.data.job_id !== jid) panel.innerHTML = '<p class="empty-list" role="status">正在读取论点与证据…</p>';
    try {
      const data = await api(endpoint("/overview"));
      if (seq !== local.seq || state.job?.id !== jid || state.tab !== "research" || state.dirty) return;
      local.data = data;
      render();
    } catch (error) {
      if (seq !== local.seq || state.job?.id !== jid || state.dirty) return;
      panel.innerHTML = `<div class="empty-state" role="alert"><h2>研究记录暂时无法读取</h2><p>${esc(error.message)}</p><button id="research-retry" class="button secondary">重试读取</button></div>`;
      $("#research-retry").onclick = load;
    } finally { if (seq === local.seq) panel.setAttribute("aria-busy", "false"); }
  }
  function render() {
    const data = local.data, panel = $("#research-panel");
    const claim = data.claims.find(x => x.id === local.claim);
    const active = data.relations.filter(r => !r.removed && r.claim_id === claim?.id);
    panel.innerHTML = `<header class="research-heading"><div><div class="eyebrow">RESEARCH WITH EVIDENCE</div><h2>论点与证据</h2><p>把原文存下来，把判断与出处连起来。无需模型密钥。</p></div><button id="research-collect" class="button secondary">收藏原页选段</button></header>
      <div class="research-principle">原文命中、作者用途判断、正式人工复核与出版状态是四件不同的事。尚未关联稿内引用，不代表已经覆盖全文。</div>
      <div class="research-layout"><aside class="research-claims"><h3 id="research-list-title" tabindex="-1">论点列表 · ${data.claims.length}</h3><button id="research-new" class="button secondary small">新建论点</button><nav aria-label="研究论点">${data.claims.map(c=>`<button class="research-claim ${c.id===claim?.id?"active":""}" data-claim="${esc(c.id)}" aria-pressed="${c.id===claim?.id}">${esc(c.text)}<small>版本 ${c.version}</small></button>`).join("") || '<p class="muted">还没有论点。可以先写下问题，再收藏支持或限制它的原文。</p>'}</nav></aside>
      <div class="research-detail"><form id="research-claim-form"><h3>${claim?"编辑当前论点":"写下一个论点"}</h3><label class="field">论点或研究问题<textarea name="text" maxlength="8000" rows="3" required>${esc(claim?.text || "")}</textarea></label><div class="form-actions"><small>保存时记录版本与上次判断。</small><button class="button primary small" type="submit">保存论点</button></div></form>
      ${claim?`<details><summary class="disclosure">历史版本 · ${claim.history.length}</summary>${claim.history.map(h=>`<p>v${h.version} · ${esc(h.updated_at)}<br>${esc(h.text)}</p>`).join("") || '<p>尚无修改记录。</p>'}</details><form id="research-relation-form"><h3>为这个论点选择证据</h3><label class="field">已收藏证据<select name="evidence_id" required><option value="">请选择证据</option>${options(data.evidence,null,e=>`${e.source_title} · ${e.excerpt.slice(0,55)}`)}</select></label><div class="field-row"><label class="field">作者确认用途<select name="role">${Object.entries(roles).map(([k,v])=>`<option value="${k}">${v}</option>`).join("")}</select></label><label class="field">判断理由<input name="reason" maxlength="8000" required></label></div><button class="button secondary small">保存关联</button></form><div class="research-relations">${active.map(r=>`<article><strong>${esc(roles[r.role])}</strong> · ${esc(r.reason)} ${r.needs_recheck?'<span class="badge pending">内容已变化，待重查</span>':''}<p>${esc(data.evidence.find(e=>e.id===r.evidence_id)?.excerpt)}</p><button class="text-button" data-unlink="${r.id}">解除此关联</button><button class="text-button" data-rejudge="${r.id}">重新确认用途</button><details><summary class="disclosure">关联历史 · ${(r.history||[]).length}</summary>${(r.history||[]).map(h=>`<p>v${h.version} · ${esc(h.updated_at)} · ${esc(roles[h.role]||h.role)}<br>${esc(h.reason)}</p>`).join("") || '<p>尚无改判记录。</p>'}</details></article>`).join("") || '<p class="muted">尚未关联证据。可先收藏选段，再回来选择。</p>'}</div>`:""}
      <section><h3>本稿证据收藏 · ${data.evidence.length}</h3>${data.evidence.map(e=>`<article class="research-evidence"><div class="section-title"><strong>${esc(e.source_title)}</strong><span>v${e.version} · ${e.text_origin==='manual_transcription'?'人工转录':'逐字原文'}</span></div><blockquote>${esc(e.excerpt)}</blockquote><p>${e.segments.map(s=>`物理页 ${s.pdf_page} / ${s.printed_page===null?'印刷页待确认':`印刷页 ${esc(s.printed_page)}`} · ${s.precision==='exact'?'精确区间':'页级定位'}`).join('；')}</p>${e.recheck_reasons?.length?`<p class="research-warning">待重查：${esc(e.recheck_reasons.join('；'))}</p>`:''}<p>${esc(e.note)}</p>${[['paraphrase','作者转述'],['translation','翻译'],['model_summary','模型整理']].filter(([key])=>e[key]).map(([key,label])=>`<p>${label}（非逐字原文）：${esc(e[key])}</p>`).join('')}<details><summary class="disclosure">证据历史 · ${e.history.length}</summary>${e.history.map(h=>`<p>v${h.version} · ${esc(h.updated_at)} · PDF ${h.segments.map(s=>s.pdf_page).join('/')}<br>${esc(h.excerpt)}<br>用途备注：${esc(h.note)}</p>`).join('') || '<p>尚无订正记录。</p>'}</details><small class="research-hash">PDF SHA-256 ${esc(e.file_sha256)}</small><div class="research-actions"><button class="button secondary small" data-open-evidence="${e.id}">返回原页</button><button class="text-button" data-copy-evidence="${e.id}">复制引文与出处</button><button class="text-button" data-edit-evidence="${e.id}">订正证据 / 页码</button></div></article>`).join("") || '<div class="research-empty"><p>还没有保存原文。</p><button id="research-empty-source" class="button secondary small">前往来源文献</button></div>'}</section><div id="research-reader"></div><button id="research-return" class="text-button">返回论点列表</button></div></div>`;
    dirty(panel);
    $("#research-claim-form").onsubmit = event => {
      event.preventDefault();
      const form=event.currentTarget;
      form.dataset.requestId ||= crypto.randomUUID();
      save($("button",form), claim?`/claims/${claim.id}`:"/claims", {text:new FormData(form).get("text"),version:claim?.version,request_id:form.dataset.requestId}, async result=>{local.claim=result.claim.id;await load();});
    };
    $("#research-new").onclick=()=>{if(!canLeave())return;state.dirty=false;local.claim=null;render();$("#research-claim-form textarea").focus();};
    $$('[data-claim]',panel).forEach(b=>b.onclick=()=>{if(!canLeave())return;state.dirty=false;local.claim=b.dataset.claim;render();$("#research-claim-form textarea").focus();});
    const relationForm=$("#research-relation-form");
    if(relationForm) relationForm.onsubmit=e=>{e.preventDefault();const values=Object.fromEntries(new FormData(relationForm));const old=data.relations.find(r=>r.claim_id===claim.id&&r.evidence_id===values.evidence_id&&r.removed);save($("button",relationForm),old?`/relations/${old.id}`:"/relations",{...values,claim_id:claim.id,claim_version:claim.version,evidence_version:data.evidence.find(e=>e.id===values.evidence_id)?.version,version:old?.version},load);};
    $$('[data-unlink]',panel).forEach(b=>b.onclick=()=>{const r=data.relations.find(r=>r.id===b.dataset.unlink);if(confirm("只解除这一条论点—证据关联？证据与历史记录仍保留。"))save(b,`/relations/${r.id}/remove`,{version:r.version},load);});
    const createRelation = relationForm?.onsubmit;
    if (relationForm) relationForm.onreset = () => { relationForm.elements.evidence_id.disabled = false; relationForm.onsubmit = createRelation; };
    $$('[data-rejudge]',panel).forEach(b=>b.onclick=()=>{if(state.dirty){notify('请先保存当前表单，再重新确认用途。',true);return;}const r=data.relations.find(r=>r.id===b.dataset.rejudge);const f=$("#research-relation-form");f.elements.evidence_id.value=r.evidence_id;f.elements.role.value=r.role;f.elements.reason.value=r.reason;f.elements.evidence_id.disabled=true;markDraft(f);f.onsubmit=e=>{e.preventDefault();save($("button",f),`/relations/${r.id}`,{...Object.fromEntries(new FormData(f)),evidence_id:r.evidence_id,claim_id:claim.id,claim_version:claim.version,evidence_version:data.evidence.find(e=>e.id===r.evidence_id)?.version,version:r.version},load);};f.elements.reason.focus();});
    $$('[data-open-evidence]',panel).forEach(b=>b.onclick=()=>{const e=data.evidence.find(e=>e.id===b.dataset.openEvidence);renderReader($("#research-reader"),e.source_id,e.segments[0].pdf_page);$("#research-reader .reader-load").click();$("#research-reader").scrollIntoView({block:"start"});});
    $$('[data-copy-evidence]',panel).forEach(b=>b.onclick=()=>{const e=data.evidence.find(e=>e.id===b.dataset.copyEvidence);navigator.clipboard.writeText(`${e.excerpt}\n——${e.source_title}，${e.segments.map(s=>`PDF ${s.pdf_page} / 印刷页 ${s.printed_page??'待确认'}`).join('；')}；文件 SHA-256 ${e.file_sha256}`).then(()=>notify("已复制原文与出处。"),()=>notify("复制失败，请手工选择原文复制。",true));});
    $$('[data-edit-evidence]',panel).forEach(button => { button.onclick = () => openCapture({evidence:data.evidence.find(e => e.id === button.dataset.editEvidence)}); });
    $("#research-collect").onclick=()=>openCapture();
    $("#research-empty-source")?.addEventListener("click",()=>setTab("sources"));
    $("#research-return").onclick=()=>{$("#research-list-title").focus();$("#research-list-title").scrollIntoView({block:"start"});};
    window.zhijuManuscript?.mount(panel, data, {save, reload:load});
    window.zhijuPublications?.mount(panel, data, {save, reload:load});
  }
  async function library(panel) {
    const jid=state.job.id, seq=++local.librarySeq, box=document.createElement("section");
    box.className="research-library";
    box.innerHTML='<h3>研究题录</h3><p role="status">正在读取已确认题录…</p>';
    panel.prepend(box);
    try {
      const data=await api(endpoint("/overview"));
      if(seq!==local.librarySeq || state.job?.id!==jid || !box.isConnected || state.dirty)return;
      window.zhijuLibrary.mount(box,data,{save,reload:libraryReload,openCapture,markDraft});
    } catch(error) { if(box.isConnected){box.innerHTML=`<p role="alert">${esc(error.message)}</p><button class="button secondary small">重试题录</button>`;$("button",box).onclick=libraryReload;} }
  }
  function libraryReload(){if(state.tab==="sources")renderSources();}
  async function openCapture(seed={}) {
    if (state.busy) return;
    if (state.dirty) { notify('请先保存当前表单，再收藏原文；未保存内容不会被丢弃。', true); return; }
    try { await captureDialog(seed); } catch (error) { notify(error.message, true); }
  }
  async function captureDialog(seed) {
    if (!state.job.sources.length) { notify('请先导入 PDF，再收藏选段。'); $('#add-files').focus(); return; }
    const jid = state.job.id, base = endpoint(''), jobBase = jobURL(''), ticket = local.captureSeq = (local.captureSeq || 0) + 1;
    const data = await api(base + '/overview');
    let initialSegments = seed.evidence?.segments || (seed.segment ? [seed.segment] : []);
    if (seed.rawOffsets?.length) {
      if (seed.rawOffsets.length > 2) throw new Error('此命中超过相邻两页，请按页分别收藏。');
      initialSegments = await Promise.all(seed.rawOffsets.map(async position => {
        const page = await api(`${jobBase}/sources/${pathPart(seed.sourceId)}/page/${position.pdf_page}/text`);
        return {...position, text:Array.from(page.text).slice(position.start, position.end).join(''), offset_unit:'unicode_codepoint', precision:'exact'};
      }));
    }
    if (state.job?.id !== jid || ticket !== local.captureSeq || state.dirty) return;
    const previous = seed.evidence;
    let dialog = $('#research-capture');
    if (!dialog) { dialog = document.createElement('dialog'); dialog.id = 'research-capture'; dialog.className = 'dialog'; document.body.append(dialog); }
    dialog.setAttribute('aria-labelledby', 'research-capture-title');
    dialog.innerHTML = `<form><div class="dialog-header"><h2 id="research-capture-title">${previous ? '订正证据 · 保留历史' : '收藏可重查的原文'}</h2><button class="icon-button" type="button" data-close aria-label="关闭收藏">×</button></div>
      <p class="muted">保存当时文件的逐页选段，不使用笔记局部编号作为证据身份。请确认来源、物理页与上下文。</p>
      <label class="field">来源 PDF<select name="source_id">${options(state.job.sources, previous?.source_id || seed.sourceId, s => s.title)}</select></label>
      <label class="field">逻辑题录<select name="work_id"><option value="">按此 PDF 登记题录</option>${options(data.works, previous?.work_id || seed.workId, w => w.title)}</select></label>
      <div class="field-row"><label class="field">PDF 物理页<input name="pdf_page" type="number" min="1" value="${initialSegments[0]?.pdf_page || Number(seed.page) || 1}" required></label><label class="field">文字来源<select name="origin"><option value="verbatim">逐字文字层</option><option value="manual_transcription">人工转录（须对照原图）</option></select></label></div>
      <label class="field">本页逐字原文<textarea name="excerpt" rows="4" maxlength="12000" required>${esc(initialSegments[0]?.text || seed.excerpt || '')}</textarea></label>
      <button type="button" class="button secondary small" id="research-locate">预览本页命中位置</button><div id="research-candidates" role="status"></div>
      <label class="check-field"><input name="adjacent" type="checkbox" ${initialSegments.length === 2 ? 'checked' : ''}>续接下一物理页（分开保存每页原文）</label>
      <div id="research-next-page" ${initialSegments.length === 2 ? '' : 'hidden'}><label class="field">下一页逐字原文<textarea name="next_excerpt" rows="3" maxlength="12000">${esc(initialSegments[1]?.text || '')}</textarea></label><button type="button" class="button secondary small" id="research-locate-next">预览下一页命中位置</button><div id="research-next-candidates" role="status"></div></div>
      <label class="check-field"><input name="page_level" type="checkbox">断行无法精确选择：仅作页级定位，仍由服务端核对唯一原文</label>
      <label class="field">用途备注<textarea name="note" rows="2" maxlength="8000">${esc(previous?.note || '')}</textarea></label>
      <details><summary class="disclosure">转述、翻译与模型整理（不计为逐字原文）</summary>${[['paraphrase','作者转述'],['translation','翻译'],['model_summary','模型整理']].map(([name,title]) => `<label class="field">${title}<textarea name="${name}" rows="2" maxlength="8000">${esc(previous?.[name] || '')}</textarea></label>`).join('')}</details>
      <p id="research-capture-status" role="status"></p><div class="dialog-footer"><button class="button secondary" type="button" data-close>取消</button><button class="button primary" type="submit">${previous ? '保存新版本' : '确认收藏'}</button></div></form>`;
    const form = $('form', dialog), selected = initialSegments.map(s => s.precision === 'page' ? null : s);
    let pending = false;
    form.elements.origin.value = previous?.text_origin || 'verbatim';
    if (previous?.segments.some(s => s.precision === 'page')) form.elements.page_level.checked = true;
    form.oninput = () => { state.dirty = true; };
    const clear = index => { selected[index] = null; $(index ? '#research-next-candidates' : '#research-candidates').replaceChildren(); };
    ['source_id','pdf_page','origin'].forEach(k => form.elements[k].addEventListener('input', () => { clear(0); clear(1); }));
    form.elements.excerpt.addEventListener('input', () => clear(0));
    form.elements.next_excerpt.addEventListener('input', () => clear(1));
    form.elements.adjacent.onchange = () => { $('#research-next-page').hidden = !form.elements.adjacent.checked; };
    const close = () => { if (!pending && canLeave()) { state.dirty = false; local.captureSeq++; dialog.close(); } };
    $$('[data-close]', dialog).forEach(b => { b.onclick = close; });
    dialog.oncancel = event => { event.preventDefault(); close(); };
    const preview = async index => {
      const excerptField = index ? 'next_excerpt' : 'excerpt';
      const signature = () => JSON.stringify([form.elements.source_id.value, form.elements.pdf_page.value, form.elements[excerptField].value]);
      const initial = signature();
      try {
        const result = await post(base + '/evidence/preview', {source_id:form.elements.source_id.value, pdf_page:Number(form.elements.pdf_page.value) + index, excerpt:form.elements[excerptField].value});
        if (state.job?.id !== jid || ticket !== local.captureSeq || !dialog.open || initial !== signature()) return;
        const out = $(index ? '#research-next-candidates' : '#research-candidates');
        out.innerHTML = result.candidates.length ? `<p>找到 ${result.candidates.length} 处，请选择具体位置：</p>` + result.candidates.map((c,i) => `<label class="research-candidate"><input type="radio" name="candidate${index}" value="${i}">PDF ${c.pdf_page} · 字符 ${c.start}–${c.end}<br>${esc(c.context_before)}【${esc(c.text)}】${esc(c.context_after)}</label>`).join('') : '<p>未找到逐字匹配。请回原页选择；断行可明确选择页级定位，扫描件请选择人工转录。</p>';
        $$('input', out).forEach(radio => { radio.onchange = () => { selected[index] = result.candidates[Number(radio.value)]; }; });
      } catch (error) { if (ticket === local.captureSeq) $('#research-capture-status').textContent = error.message; }
    };
    $('#research-locate').onclick = () => preview(0);
    $('#research-locate-next').onclick = () => preview(1);
    form.onsubmit = async event => {
      event.preventDefault();
      if (pending) return;
      pending = true;
      const values = Object.fromEntries(new FormData(form));
      form.inert = true; state.busy = true; state.dirty = true;
      $('#research-capture-status').textContent = '正在核对文件与原页区间…';
      try {
        const count = values.adjacent ? 2 : 1;
        if (values.origin === 'verbatim' && !values.page_level && Array.from({length:count}, (_,i) => selected[i]).some(s => !s)) throw new Error('请先预览每页命中位置并选择具体区间。');
        const sid = values.source_id, source = state.job.sources.find(s => s.id === sid);
        let work = data.works.find(w => w.id === values.work_id);
        if (!work) work = (await post(base + '/works', {title:source.title, authors:source.authors || [], year:source.year || ''})).work;
        work = (await post(base + `/works/${work.id}/files`, {source_id:sid, version:work.version})).work;
        const segments = Array.from({length:count}, (_,i) => values.origin === 'manual_transcription' || values.page_level ? {pdf_page:Number(values.pdf_page) + i, text:values[i ? 'next_excerpt' : 'excerpt']} : selected[i]);
        await post(base + (previous ? `/evidence/${previous.id}` : '/evidence'), {source_id:sid, work_id:work.id, file_sha256:source.file_sha256, version:previous?.version, segments, text_origin:values.origin, note:values.note, paraphrase:values.paraphrase, translation:values.translation, model_summary:values.model_summary});
        if (state.job?.id !== jid) return;
        state.dirty = false; dialog.close();
        notify(previous ? '证据新版本已保存；相关用途判断需要重新核对。' : '已收藏独立证据；重算笔记不会覆盖这份选段。');
        if (state.tab === 'research') await load();
      } catch (error) { $('#research-capture-status').textContent = error.message; }
      finally { pending = false; form.inert = false; state.busy = false; syncButtons(); }
    };
    dialog.showModal(); form.elements.excerpt.focus();
  }
  function reader(output, sourceId, page) {
    const button=document.createElement('button');button.type='button';button.className='text-button';button.textContent='收藏选段到论点与证据';
    const block=$('.reader-text',output);let range=null;
    const remember=()=>{const s=window.getSelection();if(!s||!s.rangeCount)return;const r=s.getRangeAt(0);if(!block.contains(r.startContainer)||!block.contains(r.endContainer)||r.collapsed)return;const prefix=document.createRange();prefix.selectNodeContents(block);prefix.setEnd(r.startContainer,r.startOffset);const start=prefix.toString().length;range={pdf_page:page,start,end:start+r.toString().length,text:r.toString(),offset_unit:'utf16'};};
    block.addEventListener('mouseup',remember);block.addEventListener('keyup',remember);
    button.onclick=()=>{openCapture({sourceId,page,excerpt:range?.text||'',segment:range});};
    block.after(button);
  }
  document.addEventListener('click',event=>{if(state.busy&&event.target.closest('.view-tab,.job-item,#new-job')){event.preventDefault();event.stopImmediatePropagation();notify('正在保存，请稍候再切换。');}},true);
  window.zhijuResearch={load,library,reader,openCapture,markDraft,isSaving:()=>!!local.saving,reset(){local.seq++;local.librarySeq++;local.captureSeq=(local.captureSeq||0)+1;local.data=null;local.claim=null;}};
  $('#tab-research').hidden=false;$('#tab-research').onclick=()=>setTab('research');
})();
