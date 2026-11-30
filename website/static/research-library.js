"use strict";
(() => {
  const mounts = new WeakMap(), revisions = new WeakMap();
  const list = value => Array.isArray(value) ? value : [];
  const text = value => value == null ? "" : typeof value === "object" ? JSON.stringify(value) : String(value);
  const h = value => esc(text(value));
  const names = {title:"题名", authors:"作者", year:"年份", doi:"DOI", doi_original:"原始 DOI", edition:"版次", urls:"来源链接"};
  const statuses = {added:"新增", merged:"合并", skipped:"跳过", failed:"失败"};
  const saving = () => state.busy || window.zhijuResearch?.isSaving();
  const option = (value, label, selected) => `<option value="${h(value)}" ${selected === value ? "selected" : ""}>${h(label)}</option>`;
  let receipt = null;
  function safeURL(value) {
    if (typeof value !== "string" || !/^https?:\/\//i.test(value) || /[\s\u0000-\u001f\u007f-\u009f\\]/.test(value)) return null;
    try {
      const url = new URL(value), decoded = decodeURIComponent(value);
      if (!["http:", "https:"].includes(url.protocol) || !url.hostname || url.username || url.password || value.match(/^https?:\/\/([^/?#]*)/i)[1].includes("@") || /[\u0000-\u001f\u007f-\u009f\\]/.test(decoded)) return null;
      return url.href;
    } catch { return null; }
  }
  function links(values) {
    return list(values).map(value => { const url = safeURL(value); return url ? `<a href="${h(url)}" target="_blank" rel="noopener noreferrer">打开来源页面（新窗口） · ${h(value)}</a>` : `<span>链接未通过安全校验：${h(value)}</span>`; }).join("") || '<span class="muted">未提供可用来源链接；仍可保存题录。</span>';
  }
  function metadata(value = {}) {
    return `<p>${h(list(value.authors).join("；") || "作者未提供")} · ${h(value.year || "年份未提供")} · 版次：${h(value.edition || "未提供")}<br>DOI：${h(value.doi || "无 DOI")}<br>原始 DOI：${h(value.doi_original || "未提供")}</p><div class="library-links">${links(value.urls)}</div>`;
  }
  function fields(value = {}) {
    return `<label class="field">题名<input name="title" maxlength="2000" required value="${h(value.title)}"></label><label class="field">作者（分号或换行分隔）<textarea name="authors" rows="2">${h(list(value.authors).join("；"))}</textarea></label><div class="field-row"><label class="field">年份<input name="year" maxlength="40" value="${h(value.year)}"></label><label class="field">版次<input name="edition" maxlength="200" value="${h(value.edition)}"></label></div><label class="field">DOI（可留空；保留原始写法，服务端规范化）<input name="doi" maxlength="500" value="${h(value.doi_original || value.doi)}"></label><label class="field">来源链接（每行一条 http / https 页面）<textarea name="urls" rows="2">${h(list(value.urls).join("\n"))}</textarea></label>`;
  }
  function values(form) {
    const get = key => form.elements[key].value;
    return {title:get("title"), authors:get("authors").split(/[;；\n]/).map(x => x.trim()).filter(Boolean), year:get("year"), doi:get("doi"), doi_original:get("doi"), edition:get("edition"), urls:get("urls").split(/\r?\n/).map(x => x.trim()).filter(Boolean)};
  }
  const signature = form => JSON.stringify(Array.from(form.elements).filter(x => x.name).map(x => [x.name, x.value, x.checked, x.files ? Array.from(x.files).map(f => [f.name, f.size, f.lastModified]) : null]));
  const alive = c => mounts.get(c.box) === c && c.box.isConnected && state.job?.id === c.jid && state.tab === "sources";
  function message(c, value, error = false) {
    c.message.textContent = value; c.message.className = error ? "research-warning" : "muted"; c.message.setAttribute("role", error ? "alert" : "status");
  }
  function clearDraft(form, baseline = false) {
    if (baseline) Array.from(form.elements).forEach(x => {
      if (x.matches('input:not([type="file"]), textarea')) { x.defaultValue = x.value; x.defaultChecked = x.checked; }
      if (x.matches("select")) Array.from(x.options).forEach(o => { o.defaultSelected = o.selected; });
    });
    delete form.dataset.unsaved; $('[data-discard-form]', form)?.remove();
    state.dirty = !!$('form[data-unsaved="true"]');
  }
  function hold(c) {
    c.context.markDraft(c.candidates);
    const button = $('[data-discard-form]', c.candidates);
    button.textContent = "取消本预览（不入库）"; button.onclick = () => cancel(c);
  }
  function cancel(c) {
    if (!alive(c) || saving()) return;
    if (c.selectionDirty && !confirm("取消本预览及其候选选择？尚未入库，其他表单输入会保留。")) return;
    c.seq++; c.pending = false; c.preview = null; c.choices.clear(); c.selectionDirty = false;
    clearDraft(c.candidates); c.candidates.setAttribute("aria-busy", "false"); drawPreview(c);
    message(c, "已取消本预览，未入库。其他表单输入和已有题录均保留。");
    $('[data-library-input] summary', c.box)?.focus();
  }
  function conflicts(items) {
    return list(items).map(item => `<p class="research-warning">${h(names[item.field] || item.field)}冲突：已存「${h(item.saved)}」；传入「${h(item.incoming)}」。归并不会覆盖已有人工字段。</p>`).join("");
  }
  function searchStatus(q) {
    const labels = {success:"检索成功", rate_limited:"检索受限流", timeout:"检索超时", unavailable:"检索服务不可用", busy:"检索繁忙", invalid_response:"返回格式无效", not_configured:"检索未配置"};
    return `<section aria-label="检索状态"><p class="${q.status === "success" ? "muted" : "research-warning"}">${h(labels[q.status] || q.status)}${q.error ? `：${h(q.error)}` : ""}${q.status !== "success" ? "。下方如有候选，为最近成功缓存，不代表本次检索成功。" : ""}</p><p>关键词：${h(q.query)} · 年份：${h(q.year ?? "不限")} · ${q.open_access ? "仅开放获取" : "不限开放获取"}<br>最后成功：${h(q.last_success_at || "尚无成功记录")}<br>最后尝试：${h(q.last_attempt_at || "尚无尝试记录")} · 数据查询时间：${h(q.queried_at || "未提供")}<br>缓存：${q.cached ? "使用缓存" : "未使用缓存"} · ${q.cache_stale ? "缓存已过期" : "未标记过期"}<br>重试时间：${h(q.retry_at || "未指定")}（强制检索也不绕过限流）</p></section>`;
  }
  function candidate(c, row) {
    const meta = row.metadata || {}, choice = c.choices.get(row.candidate_id), invalid = list(row.errors).length > 0 || !row.metadata;
    const targets = row.duplicate ? [row.duplicate] : list(row.similar).filter(w => {
      const saved = list(c.data.works).find(x => x.id === w.id);
      return !saved?.doi || !meta.doi || saved.doi === meta.doi;
    });
    const batch = list(row.batch_duplicates);
    const decisions = `${option("", "请选择处理方式", choice.target)}${!row.duplicate ? batch.length ? option("identity", "按同一身份保存（同批选中项归并）", choice.target) : option("new", "分开保留为新题录（非归并）", choice.target) : ""}${targets.map(w => option(w.id, `归并到：${w.title} · v${w.version}`, choice.target)).join("")}`;
    return `<article class="library-candidate ${invalid ? "library-invalid" : ""}"><label class="check-field"><input type="checkbox" data-library-check="${h(row.candidate_id)}" ${choice.checked ? "checked" : ""} ${invalid ? "disabled" : ""}><strong>${h(row.index)}. ${h(meta.title || "题录无效，无法选择")}</strong></label>${row.line_start != null ? `<p>RIS 行 ${h(row.line_start)}–${h(row.line_end ?? row.line_start)}</p>` : ""}${metadata(meta)}<p>来源：${h(row.provenance?.source_name || row.provenance?.source || c.preview.source)} · 来源 ID：${h(row.provenance?.source_id || "未提供")}</p><details><summary class="disclosure">完整来源与检索出处</summary><p class="library-prewrap">${h(row.provenance || c.preview.context)}</p></details>${list(row.errors).map(x => `<p class="research-warning">错误：${h(x)}</p>`).join("")}${list(row.warnings).map(x => `<p class="library-warning">提示：${h(x)}</p>`).join("")}${row.duplicate ? `<p class="library-warning">相同 DOI / 来源身份：${h(row.duplicate.title)} · v${h(row.duplicate.version)}。只能明确归并或不勾选；如非同一文献，请取消并订正身份后重新预览，不能另建重复记录。</p>` : ""}${batch.length ? `<p class="library-warning">同批相同身份：${batch.map(item => `第 ${h(item.index)} 项「${h(item.title)}」`).join("；")}。只勾选一项则保存该项；同时勾选须明确同意归并。若不是同一文献，请取消并订正 DOI / 来源身份。</p>` : ""}${conflicts(row.conflicts)}${list(row.similar).length ? `<details><summary class="disclosure">近似题录 · ${row.similar.length}（不自动归并）</summary>${row.similar.map(w => { const saved = list(c.data.works).find(x => x.id === w.id); return `<p>${h(w.title)} · v${h(w.version)} · 相似分 ${h(w.score)}</p>${saved ? metadata(saved) : ""}`; }).join("")}</details>` : ""}${!invalid ? `<label class="field">本候选处理方式（勾选后才提交）<select data-library-target="${h(row.candidate_id)}">${decisions}</select></label>` : ""}</article>`;
  }
  function drawPreview(c) {
    const p = c.preview, rows = list(p?.rows), pages = Math.max(1, Math.ceil(rows.length / 10));
    c.page = Math.min(Math.max(1, c.page), pages);
    const start = (c.page - 1) * 10, q = p?.search;
    c.content.innerHTML = !p ? '<p class="research-empty">尚无候选。展开手工、RIS 或检索入口，先预览再勾选；不会自动入库。</p>' : `<h3 tabindex="-1" data-library-preview-title>共用候选预览 · ${rows.length} 项</h3><p>来源：${h(p.source)} · 预览有效至 ${h(p.expires_at)}<br>默认均未勾选；归并仅补充允许的空字段，人工订正及刻意清空优先。外部全文请自行取得授权后通过原上传入口添加，不自动下载。</p>${q ? searchStatus(q) : `<p>导入上下文：${h(p.context)}</p>`}<div class="library-candidates">${rows.slice(start, start + 10).map(row => candidate(c, row)).join("") || '<p role="status">没有可选结果。可修改输入重新预览，或取消本预览。</p>'}</div><nav class="research-actions" aria-label="候选本地分页"><button type="button" class="button secondary small" data-library-page="-1" ${c.page <= 1 ? "disabled" : ""}>前 10 项</button><span>第 ${c.page} / ${pages} 页 · 每页最多 10 项，跨页保留勾选</span><button type="button" class="button secondary small" data-library-page="1" ${c.page >= pages ? "disabled" : ""}>后 10 项</button></nav>${q ? `<nav class="research-actions" aria-label="OpenAlex 显式检索分页"><button type="button" class="button secondary small" data-library-search-page="-1" ${q.page <= 1 ? "disabled" : ""}>检索上一页</button><span>检索第 ${h(q.page)} 页 · 总数 ${h(q.total ?? "未知")} · 每页 ${h(q.per_page ?? "未提供")}</span><button type="button" class="button secondary small" data-library-search-page="1" ${!q.has_more ? "disabled" : ""}>检索下一页</button></nav>` : ""}<div class="form-actions"><span data-library-selected role="status"></span><button type="submit" class="button primary small" ${c.pending ? "disabled" : ""}>确认勾选项入库</button></div>`;
    updateCount(c);
  }
  function updateCount(c) {
    const count = Array.from(c.choices.values()).filter(x => x.checked).length;
    const out = $('[data-library-selected]', c.content); if (out) out.textContent = `已勾选 ${count} 项（含其他候选页）`;
    const button = $('button[type="submit"]', c.candidates); if (button) button.disabled = !count || c.pending;
  }
  function resultHTML(record) {
    if (!record) return "";
    const result = record.result;
    return `<section class="library-result" aria-label="最近一次入库结果" role="status"><h3 tabindex="-1" data-library-result-title>最近一次入库结果</h3>${result ? `<p>${Object.entries(statuses).map(([key, label]) => `${label} ${h(result.counts?.[key] ?? 0)}`).join(" · ")}</p><details><summary class="disclosure">逐项结果与原因 · ${list(result.results).length}</summary>${list(result.results).map(row => `<div><p>候选 ${h(row.candidate_id)} · ${h(record.titles?.[row.candidate_id])} · ${h(statuses[row.status] || row.status)}<br>${h(list(row.reasons).join("；") || ({added:"已新增题录。", merged:"已归并来源，保留已有人工字段。", skipped:"本项未勾选。", failed:"未入库，请核对预览中的行级错误。"})[row.status])}${row.work_id ? `<br>题录 ID：${h(row.work_id)}` : ""}</p>${conflicts(row.conflicts)}</div>`).join("")}</details>` : ""}${record.note ? `<p>${h(record.note)}</p>` : ""}</section>`;
  }
  function workHTML(work, sources) {
    return `<article><h3>${h(work.title)}</h3>${metadata(work)}<p>题录版本 ${h(work.version)} · ${list(work.files).length ? `已关联 ${work.files.length} 个文件版本` : "待上传来源"}</p>${list(work.files).map(file => `<p>${h(sources.find(s => s.id === file.source_id)?.title || file.source_id)}<small class="research-hash">PDF SHA-256 ${h(file.file_sha256)}</small></p>`).join("")}<details><summary class="disclosure">编辑完整题录</summary><form data-library-edit="${h(work.id)}">${fields(work)}<p class="muted">保存全部字段，留空即明确清空；保留旧版本和人工订正优先级。</p><button class="button secondary small" type="submit">保存题录新版本</button></form></details><details><summary class="disclosure">题录历史 · ${list(work.history).length}</summary>${list(work.history).map(old => `<div class="library-history"><strong>v${h(old.version)} · ${h(old.updated_at || old.created_at)}</strong><p>${h(old.title)}</p>${metadata(old)}<p class="library-prewrap">来源：${h(old.provenance)}</p></div>`).join("") || '<p>尚无历史版本。</p>'}</details><details><summary class="disclosure">题录来源记录</summary><p class="library-prewrap">${h(work.provenance || [])}</p></details><form data-library-link="${h(work.id)}"><label class="field">关联本任务已上传 PDF<select name="source_id" required>${option("", "请选择已有文件", "")}${sources.map(s => option(s.id, s.title || s.filename || s.id)).join("")}</select></label><div class="research-actions"><button class="button secondary small" type="submit" ${sources.length ? "" : "disabled"}>确认关联</button><button type="button" class="text-button" data-library-collect="${h(work.id)}">收藏此文献选段</button></div></form></article>`;
  }
  async function preview(c, form, page = 1, force = false) {
    if (!alive(c) || saving() || c.pending || !form.reportValidity()) return;
    if (c.selectionDirty) { message(c, "当前候选选择尚未处理。请先确认入库或取消本预览，再重做预览或切换检索页。", true); return; }
    const kind = form.dataset.libraryForm;
    if (kind === "search" && Date.parse(c.retryAt || "") > Date.now()) { message(c, `服务限流中，请在 ${c.retryAt} 后显式重试；强制检索也不能绕过。`, true); return; }
    const ticket = ++c.seq, initial = signature(form), revision = revisions.get(form) || 0, choicesRevision = revisions.get(c.candidates) || 0;
    const valid = () => alive(c) && c.candidates.dataset.unsaved === "true" && ticket === c.seq && initial === signature(form) && revision === (revisions.get(form) || 0) && choicesRevision === (revisions.get(c.candidates) || 0) && !saving();
    let suffix, payload;
    if (kind === "manual") { suffix = "/imports/manual/preview"; payload = {items:[values(form)]}; }
    else if (kind === "ris") { suffix = `/imports/ris/preview?encoding=${encodeURIComponent(form.elements.encoding.value)}`; payload = form.elements.ris.files[0]; if (!payload) return; }
    else { suffix = "/search"; payload = {query:form.elements.query.value.trim(), year:form.elements.year.value === "" ? null : Number(form.elements.year.value), open_access:form.elements.open_access.checked, page, force}; }
    c.pending = true; hold(c); updateCount(c); c.candidates.setAttribute("aria-busy", "true");
    message(c, kind === "search" ? "正在按本次条件显式检索，不预加载其他页…" : "正在生成候选预览，尚未写入题录…");
    try {
      const response = kind === "ris" ? await api(c.base + suffix, {method:"POST", body:payload, headers:{"Content-Type":"application/octet-stream"}}) : await post(c.base + suffix, payload);
      if (!valid()) return;
      if (!response?.preview_id || !Array.isArray(response.rows) || (kind === "search" && !response.search)) throw new Error("预览响应不完整，请重新预览。");
      c.preview = response; c.page = 1; c.selectionDirty = false;
      c.choices = new Map(response.rows.map(row => [row.candidate_id, {checked:false, target:row.duplicate || list(row.batch_duplicates).length || list(row.similar).length ? "" : "new"}]));
      if (kind === "search") c.retryAt = response.search.retry_at || c.retryAt;
      clearDraft(form, true); hold(c); drawPreview(c);
      message(c, response.search && response.search.status !== "success" ? "本次检索未成功，请查看失败原因与缓存时间；可自行勾选缓存候选。" : "预览已就绪，尚未入库。请逐项核对、勾选并确认。", response.search && response.search.status !== "success");
      $('[data-library-preview-title]', c.content)?.focus();
    } catch (error) { if (valid()) message(c, `预览失败：${text(error.message)}。输入及此前候选保留，可重试或取消。`, true); }
    finally {
      if (alive(c) && ticket === c.seq) {
        c.pending = false; c.candidates.setAttribute("aria-busy", "false"); updateCount(c);
        if (initial !== signature(form) || revision !== (revisions.get(form) || 0) || choicesRevision !== (revisions.get(c.candidates) || 0)) message(c, "等待期间输入或候选选择已变化，旧响应未应用，也未清理新草稿。请先处理候选选择，再按当前输入重新预览。");
      }
    }
  }
  async function mutate(c, form, suffix, payload, commit = false) {
    if (!alive(c) || saving() || c.pending) return;
    if ($$('form[data-unsaved="true"]').some(f => f !== form)) { message(c, "其他表单仍有独立草稿，请先保存或放弃。若保留了候选预览，须先提交或取消该预览。", true); return; }
    const ticket = ++c.seq, initial = signature(form), revision = revisions.get(form) || 0;
    await c.context.save($('button[type="submit"]', form), suffix, payload, async result => {
      if (!alive(c) || c.seq !== ticket || signature(form) !== initial || (revisions.get(form) || 0) !== revision) return;
      clearDraft(form);
      if (commit) receipt = {jid:c.jid, result, titles:Object.fromEntries(c.preview.rows.map(row => [row.candidate_id, row.metadata?.title || "无效行"])), focus:true};
      else receipt = {...(receipt?.jid === c.jid ? receipt : {}), jid:c.jid, note:list(result.warnings).join("；") || "题录 / PDF 关联已保存，旧版本保留。", focus:true};
      c.context.reload();
    });
  }
  function commit(c) {
    if (!c.preview || c.pending || saving()) return;
    if (Date.parse(c.preview.expires_at) <= Date.now()) { message(c, "预览已过期。请取消本预览后重新预览；尚未入库的选择不会自动提交。", true); return; }
    const selected = [];
    for (const [index, row] of c.preview.rows.entries()) {
      const choice = c.choices.get(row.candidate_id);
      if (!choice.checked || list(row.errors).length || !row.metadata) continue;
      if (!choice.target) { c.page = Math.floor(index / 10) + 1; drawPreview(c); message(c, `请明确候选 ${row.index} 的处理方式：新建、同批身份归并或归并到已有题录。`, true); const select = $$('[data-library-target]', c.content).find(x => x.dataset.libraryTarget === row.candidate_id); select?.focus(); return; }
      const target = [row.duplicate, ...list(row.similar)].find(w => w?.id === choice.target);
      const identity = choice.target === "identity" && list(row.batch_duplicates).length && !row.duplicate;
      if (!target && !identity && (choice.target !== "new" || row.duplicate || list(row.batch_duplicates).length)) { message(c, "归并目标不匹配，请取消并重新预览。", true); return; }
      selected.push({candidate_id:row.candidate_id, decision:target ? "merge" : choice.target, ...(target ? {target_work_id:target.id, target_version:target.version} : {})});
    }
    if (!selected.length) { message(c, "请先勾选至少一项有效候选。", true); return; }
    void mutate(c, c.candidates, "/imports/commit", {preview_id:c.preview.preview_id, selected}, true);
  }
  function bind(c) {
    function changed(event) {
      const form = event.target.closest("form");
      if (!form || !form.matches('[data-library-form], [data-library-edit], [data-library-link], [data-library-candidates]')) return;
      revisions.set(form, (revisions.get(form) || 0) + 1);
      c.context.markDraft(form);
      if (form === c.candidates) {
        const id = event.target.dataset.libraryCheck ?? event.target.dataset.libraryTarget, choice = c.choices.get(id);
        if (choice) { if (event.target.matches('[data-library-check]')) choice.checked = event.target.checked; else choice.target = event.target.value; c.selectionDirty = true; }
        hold(c); updateCount(c);
      }
    }
    c.box.addEventListener("input", changed); c.box.addEventListener("change", changed);
    c.box.addEventListener("reset", event => {
      if (!event.target.matches('[data-library-form], [data-library-edit], [data-library-link]')) return;
      revisions.set(event.target, (revisions.get(event.target) || 0) + 1);
    });
    c.box.addEventListener("submit", event => {
      const form = event.target;
      if (form.matches('[data-library-candidates]')) { event.preventDefault(); commit(c); }
      else if (form.matches('[data-library-form]')) { event.preventDefault(); void preview(c, form, 1, event.submitter?.dataset.libraryForce === "true"); }
      else if (form.matches('[data-library-edit], [data-library-link]')) {
        event.preventDefault(); const id = form.dataset.libraryEdit || form.dataset.libraryLink, work = list(c.data.works).find(w => w.id === id);
        if (work) void mutate(c, form, `/works/${encodeURIComponent(id)}${form.dataset.libraryLink ? "/files" : ""}`, {...(form.dataset.libraryLink ? {source_id:form.elements.source_id.value} : values(form)), version:work.version});
      }
    });
    c.box.addEventListener("click", event => {
      const button = event.target.closest("button"); if (!button || button.disabled || !alive(c) || saving()) return;
      if (button.matches('[data-library-page]')) { c.page += Number(button.dataset.libraryPage); drawPreview(c); $('[data-library-preview-title]', c.content)?.focus(); }
      else if (button.matches('[data-library-search-page]')) {
        const form = $('[data-library-form="search"]', c.box);
        if (form.dataset.unsaved) { message(c, "检索条件已修改，请点击“检索并预览”从第 1 页开始，或放弃本表单修改。", true); return; }
        void preview(c, form, Number(c.preview.search.page) + Number(button.dataset.librarySearchPage));
      } else if (button.matches('[data-library-collect]')) {
        const work = c.data.works.find(w => w.id === button.dataset.libraryCollect);
        c.context.openCapture({workId:work.id, sourceId:list(work.files)[0]?.source_id});
      } else if (button.matches('[data-library-upload]')) {
        if (state.dirty) message(c, "请先保存或放弃各表单草稿，再通过原入口上传 PDF。", true); else $('#add-files')?.click();
      }
    });
  }
  function mount(box, data, context) {
    if (!box?.isConnected || !state.job || (data.job_id != null && data.job_id !== state.job.id)) return;
    const old = mounts.get(box); if (old && (state.dirty || saving() || old.pending)) return;
    if (document.documentElement.dataset.research !== "true" || document.documentElement.dataset.reviewOrder) { box.innerHTML = '<p>当前入口不支持编辑研究题录，请在本人论文工作台操作。</p>'; return; }
    if (receipt?.jid !== state.job.id) receipt = null;
    const c = {box, data, context, jid:state.job.id, base:jobURL("/research"), seq:0, page:1, pending:false, preview:null, choices:new Map(), selectionDirty:false, retryAt:null};
    mounts.set(box, c);
    box.innerHTML = `<div class="section-title"><h3>研究题录 · ${list(data.works).length}</h3><span>可先存题录，稍后上传 PDF</span></div>${resultHTML(receipt)}<p class="muted">手工、RIS、OpenAlex 共用候选预览。只有明确勾选并确认才入库；每个表单独立保留草稿。</p><div class="library-inputs"><details data-library-input><summary class="disclosure">手工录入题录</summary><form data-library-form="manual">${fields()}<button class="button secondary small" type="submit">预览手工题录</button></form></details><details data-library-input><summary class="disclosure">导入 RIS 题录</summary><form data-library-form="ris"><label class="field">RIS 文件（原始字节交由服务端解析）<input name="ris" type="file" accept=".ris" required></label><label class="field">文件编码<select name="encoding">${["auto", "utf-8", "gb18030", "utf-16"].map(x => option(x, x === "auto" ? "自动识别（歧义时请明确选择）" : x)).join("")}</select></label><button class="button secondary small" type="submit">预览 RIS</button></form></details><details data-library-input><summary class="disclosure">OpenAlex 文献检索</summary><form data-library-form="search"><label class="field">关键词<input name="query" type="search" maxlength="500" required></label><label class="field">年份（留空不限）<input name="year" type="number" min="1000" max="9999" step="1"></label><label class="check-field"><input name="open_access" type="checkbox">仅开放获取</label><div class="research-actions"><button class="button secondary small" type="submit">检索并预览</button><button class="text-button" type="submit" data-library-force="true">强制重新检索</button></div><p class="muted">仅发送主动输入的公开关键词与筛选条件。不预加载下一页；强制检索仍遵守服务限流。</p></form></details></div><form class="library-preview" data-library-candidates aria-label="候选选择与入库"><p data-library-message role="status" aria-live="polite"></p><div data-library-content></div></form><div class="research-actions"><button type="button" class="button secondary small" data-library-upload>通过原入口上传 PDF</button><span class="muted">上传成功后，可在下方关联既有文件；中断后可重试关联。</span></div><div class="research-work-list">${list(data.works).map(w => workHTML(w, list(state.job.sources))).join("") || '<p class="research-empty">尚无逻辑题录。请展开上方任一入口，预览并勾选入库；也可先上传 PDF。</p>'}</div>`;
    c.candidates = $('[data-library-candidates]', box); c.content = $('[data-library-content]', box); c.message = $('[data-library-message]', box);
    bind(c); drawPreview(c);
    if (receipt?.focus) { receipt.focus = false; $('[data-library-result-title]', box)?.focus(); }
    window.zhijuPublications?.mount(box, data, {save:context.save, reload:context.reload});
  }
  window.zhijuLibrary = {mount};
})();
