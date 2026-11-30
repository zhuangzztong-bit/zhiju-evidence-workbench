/* Local citation review UI. User material is always rendered as text. */
"use strict";
const $ = (selector, root = document) => root.querySelector(selector);
const $$ = (selector, root = document) => Array.from(root.querySelectorAll(selector));
const esc = value => String(value ?? "").replace(/[&<>"']/g, ch => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[ch]));
const pathPart = value => encodeURIComponent(String(value ?? ""));
const NOTES_ENABLED = document.documentElement.dataset.readingNotes === "true";
const state = { jobs: [], job: null, citationId: null, noteId: null, noteSearch: "", notesSettings: null, styles: null, filter: "all", search: "", tab: "citations", dirty: false, poll: null, busy: false, readerSequence: 0, selectedText: "" };
const labels = { risk: "发现风险", pending: "待人工核对", reviewed: "人工已复核", draft: "待导入 / 运行", running: "处理中", ready: "可复核", error: "处理异常", exact: "精确匹配", approximate: "近似匹配", fuzzy: "近似匹配", multiple: "多处匹配", not_found: "当前文字中未找到", needs_ocr: "需要 OCR", unmapped: "书页未确认", match: "页码一致", mismatch: "页码不符", edition_uncertain: "页码不同，版本待核", not_cited: "脚注页码缺失", hash_mismatch: "来源文件已改变", no_text: "无文字层", none: "无文字层", native: "原生文字层", ocr: "OCR 文字", unknown: "待确认" };
labels.not_run = "未执行本次查找";
labels.source_unavailable = "来源文件不可用，尚未执行查找";
labels.quota_exhausted = "引文查找额度已用完，尚未执行";
const label = value => labels[value] || value || "待确认";
Object.assign(labels, {edition_uncertain: "页码不同，版本待核", not_cited: "脚注页码未确认", hash_mismatch: "来源文件已改变", none: "无文字层", not_found: "当前可提取文字中未找到"});
const jobsURL = `${document.documentElement.dataset.apiBase || "/api"}/jobs`;
const jobURL = (suffix = "") => `${jobsURL}/${pathPart(state.job.id)}${suffix}`;
const citation = () => (state.job?.citations || []).find(item => item.id === state.citationId);
const source = id => (state.job?.sources || []).find(item => item.id === id);
const badge = (value, text) => `<span class="badge ${esc(["risk","reviewed","exact","neutral"].includes(value) ? value : "pending")}">${esc(text || label(value))}</span>`;
function notify(message, error = false) {
  const box = $("#notification");
  box.classList.toggle("error", error);
  box.replaceChildren(document.createTextNode(message));
  const close = document.createElement("button");
  close.type = "button"; close.textContent = "×"; close.setAttribute("aria-label", "关闭提示");
  close.onclick = () => { box.hidden = true; };
  box.append(close); box.hidden = false;
}
async function api(url, options = {}) {
  const headers = { ...(options.body && typeof options.body === "string" ? {"Content-Type":"application/json"} : {}), ...(options.headers || {}) };
  const response = await fetch(url, { credentials: "same-origin", ...options, headers });
  let body;
  try { body = await response.json(); } catch { body = {}; }
  if (!response.ok) throw new Error(body.error?.message || body.error || body.message || `请求失败（${response.status}）。请检查本地服务是否正常运行。`);
  return body;
}
async function post(url, data = {}) { return api(url, { method: "POST", body: JSON.stringify(data) }); }
async function withButton(button, work) {
  if (state.busy) return;
  state.busy = true; if (button) button.disabled = true;
  try { await work(); } catch (error) { notify(String(error.message || error), true); }
  finally { state.busy = false; if (button?.isConnected) button.disabled = false; syncButtons(); }
}
function canLeave() { if (!state.dirty) return true; if (!window.confirm("当前页面有尚未保存的修改。确定放弃这些修改并切换吗？")) return false; $$('form[data-unsaved]').forEach(form => { delete form.dataset.unsaved; }); return true; }
document.addEventListener('input', () => { state.editSequence = (state.editSequence || 0) + 1; }, true);
function notesInProgress(job = state.job) { return NOTES_ENABLED && Object.values(job?.source_notes || {}).some(note => ["queued", "running"].includes(note.status)); }
function notesReadOnly() { return !!document.documentElement.dataset.reviewOrder && document.documentElement.dataset.orderStatus !== "in_progress"; }
function dateText(value) { const date = new Date(value); return Number.isNaN(date.getTime()) ? "" : date.toLocaleDateString("zh-CN", { month: "2-digit", day: "2-digit" }); }
function jobProgressText(job) {
  const citations = Number(job.citation_count ?? job.stats?.total ?? 0);
  const sources = Number(job.source_count ?? job.sources?.length ?? 0);
  if (!citations && sources > 0) {
    const pending = Number(job.source_note_pending || 0);
    return `文献阅读 · ${sources} 篇文献${pending ? ` · ${pending} 篇整理中` : ""}`;
  }
  return `${label(job.status)} · ${citations} 条引文`;
}
function syncTabContext() {
  document.documentElement.dataset.activeTab = state.tab;
  const breadcrumb = $(".breadcrumb");
  if (breadcrumb) breadcrumb.innerHTML = `科研工作流 <span>/</span> ${({notes:"阅读笔记",research:"论点与证据",sources:"来源文献"})[state.tab] || "引文核验"}`;
}
function renderJobs() {
  $("#job-list").innerHTML = state.jobs.length ? state.jobs.map(job => `<button class="job-item ${state.job?.id === job.id ? "active" : ""}" data-job="${esc(job.id)}" ${state.job?.id === job.id ? 'aria-current="page"' : ""}><span class="job-item-title">${esc(job.title || "未命名任务")}</span><span class="job-item-meta"><span>${esc(jobProgressText(job))}</span><span>${esc(dateText(job.created_at))}</span></span></button>`).join("") : '<p class="sidebar-empty">还没有核验任务。<br>从你的第一篇论文开始。</p>';
  $$("[data-job]").forEach(button => button.onclick = () => { if (button.dataset.job !== state.job?.id && canLeave()) selectJob(button.dataset.job).catch(error => notify(error.message, true)); });
}
async function refreshJobs() {
  const result = await api(jobsURL); state.jobs = result.jobs || []; renderJobs();
  if (!state.job && state.jobs.length) await selectJob(state.jobs[0].id);
  else if (!state.job) { $("#welcome").hidden = false; $("#job-workspace").hidden = true; }
}
async function selectJob(id) {
  clearTimeout(state.poll); state.poll = null;
  const sequence = state.jobSequence = (state.jobSequence || 0) + 1, editSequence = state.editSequence;
  const result = await api(`${jobsURL}/${pathPart(id)}`);
  if (sequence !== state.jobSequence) return;
  if (state.editSequence !== editSequence && !canLeave()) { updateJob(state.job); notify('已取消切换，保留等待期间的修改。'); return; }
  window.zhijuResearch?.reset();
  state.citationId = null; state.noteId = null; state.noteSearch = ""; state.dirty = false; state.readerSequence++;
  state.filter = "all"; state.search = ""; $("#citation-search").value = "";
  $$(".filter").forEach(button => button.classList.toggle("active", button.dataset.filter === "all"));
  updateJob(result.job, true); renderJobs();
  if (NOTES_ENABLED && !(result.job.citations || []).length && (result.job.sources || []).length) setTab("notes");
}
function renderExportLinks() {
  const notes = NOTES_ENABLED ? `<a href="${jobURL("/reading-notes/export")}" target="_blank" rel="noopener">文献阅读笔记 · Markdown</a>` : "";
  const base = [["html","核验报告 · HTML"],["csv","问题清单 · CSV"],["json","完整记录 · JSON"],["notes","引文复核草稿 · Markdown"]]
    .map(([format,text]) => `<a href="${jobURL(`/export?format=${format}`)}" target="_blank" rel="noopener">${text}</a>`).join("");
  const list = state.styles || [{ id: "gbt7714", name: "GB/T 7714" }, { id: "bibtex", name: "BibTeX" }];
  const refs = list.map(style => `<a href="${jobURL(`/references?style=${pathPart(style.id)}&amp;download=1`)}" target="_blank" rel="noopener">参考文献 · ${esc(style.name)}</a>`).join("");
  $("#export-links").innerHTML = notes + base + refs;
  if (window.zhijuResearch) {
    const button = document.createElement('button'); button.type = 'button'; button.className = 'text-button'; button.id = 'research-export-entry'; button.textContent = '研究证据报告 · HTML / JSON';
    button.onclick = () => { if (!canLeave()) return; state.dirty = false; setTab('research'); document.getElementById('research-reports')?.scrollIntoView({block:'start'}); };
    $("#export-links").append(button);
  }
}
async function loadStyles() {
  try {
    const data = await api("/api/citation-styles");
    state.styles = data.styles || [];
    if (data.errors && data.errors.length) notify(`有 ${data.errors.length} 份引用规范文件无法加载，已跳过。`, true);
  } catch {
    state.styles = [{ id: "gbt7714", name: "GB/T 7714" }, { id: "bibtex", name: "BibTeX" }];
  }
  if (state.job) renderExportLinks();
  if (state.tab === "sources" && state.job && !state.dirty) renderSources();
}
function updateJob(job, forceDetail = false) {
  if (!job) return;
  const oldRevision = state.job?.revision;
  state.job = job;
  syncTabContext();
  const submitOrder = document.getElementById("site-submit-order");
  if (submitOrder) submitOrder.href = `/orders?job_id=${pathPart(job.id)}`;
  if (!(job.citations || []).some(item => item.id === state.citationId)) state.citationId = job.citations?.[0]?.id || null;
  $("#welcome").hidden = true; $("#job-workspace").hidden = false;
  $("#job-title").textContent = job.title || "未命名任务";
  $("#job-description").textContent = job.topic || "逐条对照原文，确认页码、来源与引用范围。";
  $("#job-id").textContent = `任务 ${job.id}`;
  const stats = job.stats || {};
  ["total","risk","pending","reviewed"].forEach(key => $("#stat-" + key).textContent = stats[key] ?? (key === "total" ? (job.citations || []).length : 0));
  $("#citation-count").textContent = (job.citations || []).length;
  $("#source-count").textContent = (job.sources || []).length;
  $("#note-count").textContent = Object.values(job.source_notes || {}).filter(note => note.status === "ready").length;
  const failed = job.status === "error";
  $("#progress").hidden = job.status !== "running" && !failed;
  $("#progress").classList.toggle("error", failed);
  $("#progress").setAttribute("role", failed ? "alert" : "status");
  $("#progress .spinner").hidden = failed;
  $("#progress-text").textContent = failed ? `处理未完成：${job.progress || "任务出现异常，请检查资料后重试。"}` : job.progress || "正在处理，请稍候…";
  $("#job-warnings").innerHTML = (job.warnings || []).map(warning => `<div>${esc(typeof warning === "string" ? warning : warning.message || JSON.stringify(warning))}</div>`).join("");
  renderExportLinks();
  renderCitationList();
  if (forceDetail || (!state.dirty && (oldRevision !== job.revision || !$("#citation-detail").children.length))) renderDetail();
  if (state.tab === "sources" && !state.dirty) renderSources();
  if (state.tab === "notes" && !state.dirty) renderNotes();
  if (state.tab === "research" && !state.dirty) window.zhijuResearch?.load();
  syncButtons();
  clearTimeout(state.poll);
  if (job.status === "running" || notesInProgress(job)) {
    const id = job.id;
    state.poll = setTimeout(async () => {
      try { const data = await api(`${jobsURL}/${pathPart(id)}`); if (state.job?.id === id) { updateJob(data.job); if (data.job.status !== "running" && !notesInProgress(data.job)) await refreshJobs(); } }
      catch (error) { notify(`更新进度失败：${error.message}。可点击左侧刷新重试。`, true); }
    }, 1500);
  }
}
function syncButtons() {
  const disabled = !state.job || state.job.status === "running" || state.busy;
  ["#run-job","#zotero-import","#add-files"].forEach(selector => $(selector).disabled = disabled);
  $("#run-job").textContent = state.job?.status === "error" ? "重试核验 →" : state.job?.citations?.length ? "重新核验 →" : "开始核验 →";
  $$("[data-note-generate], #note-personal-form button[type=submit]").forEach(button => button.disabled = state.busy || notesReadOnly() || button.dataset.noteDisabled === "true" || !(state.job?.sources || []).length);
}
function renderCitationList() {
  const items = (state.job.citations || []).filter(item => (state.filter === "all" || item.status === state.filter) && (!state.search || [item.note_text,item.sentence,item.excerpt,item.number,...(item.issues || [])].join(" ").toLowerCase().includes(state.search)));
  $("#citation-list").innerHTML = items.length ? items.map(item => `<button class="citation-item ${item.id === state.citationId ? "active" : ""}" data-citation="${esc(item.id)}" aria-pressed="${item.id === state.citationId}"><div class="citation-item-top"><span class="citation-number">${item.kind === "endnote" ? "尾注" : "脚注"} · 标识 ${esc(item.id)}</span>${badge(item.status || "pending")}</div><p class="citation-preview">${esc(item.sentence || item.note_text || "等待提取引文内容")}</p><div class="citation-source">${esc(source(item.source_id)?.title || item.note_text || "尚未匹配来源")}</div></button>`).join("") : `<div class="empty-list">${state.job.citations?.length ? "没有符合筛选条件的引文。" : "导入 Word 论文后，点击“开始核验”读取脚注。"}</div>`;
  $$("[data-citation]").forEach(button => button.onclick = () => { if (button.dataset.citation !== state.citationId && canLeave()) { state.citationId = button.dataset.citation; state.dirty = false; state.readerSequence++; renderCitationList(); renderDetail(); } });
}
function markDirty() { state.dirty = true; const hint = $("#unsaved-hint"); if (hint) { hint.textContent = "有未保存修改"; hint.classList.add("unsaved"); } }
function optionsForSources(selected, includeBlank = true) {
  const items = state.job.sources || [];
  return `${includeBlank ? '<option value="">请选择来源 PDF</option>' : ""}${items.map(item => {
    const duplicateTitle = items.filter(other => other.title === item.title).length > 1;
    const display = (item.title || item.filename || item.id) + (duplicateTitle && item.filename ? " — " + item.filename : "");
    return `<option value="${esc(item.id)}" ${item.id === selected ? "selected" : ""}>${esc(display)}${item.error ? "（解析异常）" : ""}</option>`;
  }).join("")}`;
}
function matchMarkup(match, sourceId, index) {
  const pages = match.pdf_pages || [];
  const printed = (match.printed_pages || []).filter(value => value !== null && value !== undefined && value !== "");
  return `<div class="${index ? "match-section" : ""}">${index ? `<div class="card-label">其他匹配 ${index + 1}</div>` : ""}<p class="quote-text">${esc(match.raw_excerpt || match.excerpt || "已定位；请查看原文页核对文字。")}</p>${match.context_before ? `<div class="context">前文：${esc(match.context_before)}</div>` : ""}${match.context_after ? `<div class="context">后文：${esc(match.context_after)}</div>` : ""}<div class="page-links">${pages.map(page => `<a href="${jobURL(`/sources/${pathPart(sourceId)}/pdf`)}#page=${pathPart(page)}" target="_blank" rel="noopener">PDF 第 ${esc(page)} 页 ↗</a>`).join("")}</div><div class="quote-footnote">${printed.length ? `已映射书页：${esc(printed.join("、"))}` : "印刷书页未确认"}${match.requires_page_image_check ? " · 需对照原页图" : ""}</div></div>`;
}
function renderDetail() {
  state.readerSequence++;
  const item = citation(), panel = $("#citation-detail");
  if (!item) { panel.innerHTML = `<div class="empty-state"><div class="empty-icon">§</div><h3>${state.job.citations?.length ? "选择一条引文开始复核" : "你的引文核验工作区"}</h3><p>${state.job.citations?.length ? "左侧选择脚注，查看论文陈述与原文证据。" : "请先导入 Word 论文和引用的 PDF。开始核验后，每条脚注都会出现在左侧。"}</p><p>${NOTES_ENABLED ? "只读文献时，导入 PDF 后切到“阅读笔记”，无需先开始脚注核验。" : "本版自动定位，语义由人工复核；引文阅读草稿可在复核详情中编辑。"}</p></div>`; return; }
  const matches = item.location?.matches || [], review = item.review || {};
  const reviewOptions = [["pending","尚未判断"],["agree","相符"],["partial","部分相符"],["disagree","不符"],["uncertain","无法判断"]];
  panel.innerHTML = `<div class="detail-header"><div><div class="eyebrow">原文证据核验</div><h2>引文 ${esc(item.id)}</h2><p>标识保留自文档内部记录；显示注号请与 Word 核对。</p></div>${badge(item.status || "pending")}</div>
    <div class="comparison"><article class="quote-card"><div class="card-label"><span>论文陈述</span><span>被核验内容</span></div><p class="quote-text">${esc(item.sentence || item.paragraph || "未提取到所支撑的句子，请在下方补充。")}</p><div class="quote-footnote">脚注：${esc(item.note_text || "无脚注正文")}</div></article><article class="quote-card source-quote"><div class="card-label"><span>原文证据</span>${badge(item.location?.locate_status === "exact" ? "exact" : "pending", label(item.location?.locate_status || "pending"))}</div>${matches.length ? matchMarkup(matches[0], item.source_id, 0) : '<p class="quote-text muted">尚未定位到逐字原文。</p><div class="quote-footnote">转述需要先从来源页选取逐字关键句，再点击“保存并重新定位”。缺少匹配不代表引文一定错误。</div>'}</article></div>
    ${item.location?.locate_status === "quota_exhausted" ? '<p class="note-help">本条尚未执行查找，不能据此判断原文不存在。已有结果仍可查看；<a href="/subscription">查看订阅与剩余额度 →</a></p>' : ""}
    ${matches.length ? '<div class="form-actions"><button type="button" id="copy-located-quote" class="button secondary small">复制原文与位置</button><button type="button" id="feedback-page" class="text-button">反馈页码问题</button><button type="button" id="feedback-quote" class="text-button">反馈原文不一致</button></div>' : ""}
    ${matches.length > 1 ? `<details><summary class="disclosure">查看另外 ${matches.length - 1} 处匹配</summary>${matches.slice(1).map((match,index) => matchMarkup(match,item.source_id,index+1)).join("")}</details>` : ""}
    ${(item.issues || []).length ? `<div class="issue-box"><strong>需要处理的问题</strong><ul>${item.issues.map(issue => `<li>${esc(typeof issue === "string" ? issue : issue.message || JSON.stringify(issue))}</li>`).join("")}</ul></div>` : '<div class="issue-box"><strong>复核提示</strong>自动找到原文后，还需确认版本、观点归属和引用范围，才可保存为人工已复核。</div>'}
    <form id="evidence-form" class="evidence-form"><div class="section-title"><h3>01 · 确认来源与定位</h3><span id="unsaved-hint">编辑后需保存</span></div><label class="field">来源 PDF<select name="source_id">${optionsForSources(item.source_id)}</select></label>${(item.candidates || []).length ? `<div class="note-help">候选来源：${item.candidates.slice(0,3).map(candidate => esc(candidate.title || source(candidate.source_id)?.title || candidate.source_id)).join("；")}。候选匹配需人工确认。</div>` : ""}<label class="check-field"><input name="source_confirmed" type="checkbox" ${item.source_confirmed ? "checked" : ""}>确认所选来源与脚注版本相符</label><div class="field-row"><label class="field">脚注所标书页<input name="cited_page" value="${esc(item.cited_page || "")}" placeholder="如：18 或 18–20"></label><label class="field">当前定位状态<input readonly value="${esc(label(item.location?.page_status || "pending"))}" tabindex="-1"></label></div><label class="field">论文中被支撑的句子<textarea name="sentence" rows="3">${esc(item.sentence || "")}</textarea></label><label class="field">原文逐字引文 / 转述的逐字关键句<textarea id="excerpt-input" name="excerpt" rows="3" placeholder="粘贴来源中的原语言原文。中文转述英文时，请在这里填写英文原文。">${esc(item.excerpt || "")}</textarea></label><div class="form-actions"><small>修改来源、句子或引文后，旧复核记录会失效。</small><button class="button secondary small" type="submit">保存并重新定位 ↗</button></div></form>
    <div id="citation-reader" class="source-reader"></div>
    <form id="review-form" class="review-form"><div class="section-title"><h3>02 · 保存人工复核</h3><span>由你确认原意与归属</span></div>${review.at ? `<div class="review-saved">最近保存：${esc(review.reviewer || "未署名")} · ${esc(new Date(review.at).toLocaleString("zh-CN"))}</div>` : ""}<div class="field-row"><label class="field">语义判断<select name="verdict">${reviewOptions.map(([value,text]) => `<option value="${value}" ${value === (review.verdict || "pending") ? "selected" : ""}>${text}</option>`).join("")}</select></label><label class="field">复核人<input name="reviewer" value="${esc(review.reviewer || "")}" placeholder="填写姓名或复核标识" maxlength="100"></label></div><label class="field">判断理由<textarea name="reason" rows="2" placeholder="说明原文是否支持论文句子，是否遗漏限定、扩大范围或弄错观点归属。">${esc(review.reason || "")}</textarea></label><label class="check-field"><input name="page_image_checked" type="checkbox" ${review.page_image_checked ? "checked" : ""}>已对照原页图逐字核对并核实观点归属</label><label class="check-field"><input name="scope_confirmed" type="checkbox" ${review.scope_confirmed ? "checked" : ""}>已核对该脚注全部来源和引用范围</label><details><summary class="disclosure">阅读笔记 · 跳读 / 问读草稿</summary><p class="note-help">保留原文证据与待核事项。这里记录你的阅读草稿，不自动推断整部文献结论。</p><label class="field">笔记内容<textarea name="reading_note" rows="7" placeholder="写作目的与问题：&#10;作者结论及证据：&#10;我的问题与回答：&#10;AI 分析 / 个人理解：&#10;仍待核对：">${esc(item.reading_note || "")}</textarea></label></details><div class="form-actions"><small>保存判断不会跳过页码、原文和来源门槛。</small><button class="button primary small" type="submit">保存复核与笔记 ✓</button></div></form>`;
  $$("input,textarea,select", panel).forEach(input => input.addEventListener("input", markDirty));
  const copyQuote = $("#copy-located-quote");
  if (copyQuote) copyQuote.onclick = () => withButton(copyQuote, async () => {
    const found = matches[0];
    const text = [found.raw_excerpt || found.excerpt || item.excerpt, `来源：${source(item.source_id)?.title || "待确认"}`, `PDF物理页：${(found.pdf_pages || []).join("、")}`, `核验状态：${label(item.status)}；印刷书页请对照原页确认。`].join("\n");
    await navigator.clipboard.writeText(text);
    document.dispatchEvent(new CustomEvent("zhiju:quote-copied",{detail:{job_id:state.job.id,citation_id:item.id}}));
    notify("已复制原文与PDF位置；这不是自动生成的规范脚注，仍须核对版本、书页和语义。");
  });
  [["#feedback-page","page_incorrect"],["#feedback-quote","quote_mismatch"]].forEach(([selector,category]) => {
    const button = $(selector);
    if (!button) return;
    if (!window.zhijuSendFeedback || document.documentElement.dataset.reviewOrder) { button.hidden = true; return; }
    button.onclick = () => withButton(button, async () => {
      await window.zhijuSendFeedback({category,job_id:state.job.id,citation_id:item.id});
      notify("问题反馈已记录，尚未据此修改核验结论。");
    });
  });
  $("#evidence-form select[name=source_id]").addEventListener("change", () => { $("#evidence-form input[name=source_confirmed]").checked = false; markDirty(); });
  $("#evidence-form").onsubmit = event => {
    event.preventDefault(); const form = event.currentTarget, data = new FormData(form);
    withButton($("button[type=submit]",form), async () => {
      const pendingReview = new FormData($("#review-form"));
      const reviewChanged = pendingReview.get("verdict") !== (review.verdict || "pending") || pendingReview.get("reviewer") !== (review.reviewer || "") || pendingReview.get("reason") !== (review.reason || "") || pendingReview.has("page_image_checked") !== !!review.page_image_checked || pendingReview.has("scope_confirmed") !== !!review.scope_confirmed || pendingReview.get("reading_note") !== (item.reading_note || "");
      if (reviewChanged && !window.confirm("重新定位会清除旧复核。尚未保存的人工判断与笔记修改不会一并保存。继续重新定位吗？")) return;
      const result = await post(jobURL(`/citations/${pathPart(item.id)}`), { source_id: data.get("source_id"), source_confirmed: data.has("source_confirmed"), cited_page: data.get("cited_page"), sentence: data.get("sentence"), excerpt: data.get("excerpt") });
      state.dirty = false; updateJob(result.job, true); await refreshJobs(); notify("证据设置已保存，定位结果将更新。请根据新的原文重新复核。");
    });
  };
  $("#review-form").onsubmit = event => {
    event.preventDefault(); const form = event.currentTarget, data = new FormData(form);
    withButton($("button[type=submit]",form), async () => {
      const evidence = new FormData($("#evidence-form"));
      if (String(evidence.get("source_id") || "") !== String(item.source_id || "") || evidence.has("source_confirmed") !== !!item.source_confirmed || String(evidence.get("excerpt") || "") !== String(item.excerpt || "") || String(evidence.get("sentence") || "") !== String(item.sentence || "") || String(evidence.get("cited_page") || "") !== String(item.cited_page || "")) throw new Error("来源或证据有未保存修改。请先点击“保存并重新定位”，再填写人工复核。");
      const result = await post(jobURL(`/citations/${pathPart(item.id)}/review`), { verdict: data.get("verdict"), reviewer: data.get("reviewer"), reason: data.get("reason"), page_image_checked: data.has("page_image_checked"), scope_confirmed: data.has("scope_confirmed"), reading_note: data.get("reading_note") || "" });
      state.dirty = false; updateJob(result.job, true); await refreshJobs(); notify("人工复核记录和阅读草稿已保存。条目状态由各项核验条件共同决定。");
    });
  };
  if (window.zhijuResearch) $$(".page-links", panel).forEach((links, index) => {
    const match = matches[index], button = document.createElement("button");
    button.type = "button"; button.className = "text-button"; button.textContent = "收藏此匹配选段";
    button.onclick = () => window.zhijuResearch.openCapture({sourceId: item.source_id, page: match.pdf_pages?.[0], excerpt: match.raw_excerpt || match.excerpt, rawOffsets: match.raw_offsets});
    links.append(button);
  });
  renderReader($("#citation-reader"), item.source_id, matches[0]?.pdf_pages?.[0] || 1, true);
}
function renderReader(container, selectedSource, initialPage = 1, collapsed = false) {
  container.innerHTML = `${collapsed ? '<details><summary class="disclosure">查看来源原页 · 选取逐字证据 / 确认书页</summary>' : '<div class="section-title"><h3>查看来源原页</h3><span>PDF 页从 1 开始</span></div>'}<div class="reader-toolbar"><label class="field">来源 PDF<select class="reader-source">${optionsForSources(selectedSource)}</select></label><label class="field page-number">PDF 页<input class="reader-page" type="number" min="1" step="1" value="${esc(initialPage)}"></label><button type="button" class="button secondary small reader-load">查看原页</button></div><div class="reader-output"></div>${collapsed ? "</details>" : ""}`;
  const run = async button => {
    const sourceId = $(".reader-source",container).value, page = Number($(".reader-page",container).value);
    if (!sourceId) throw new Error("请先选择来源 PDF。");
    if (!Number.isInteger(page) || page < 1) throw new Error("请输入从 1 开始的整数 PDF 页码。");
    const sequence = ++state.readerSequence, activeJob = state.job.id;
    const result = await api(jobURL(`/sources/${pathPart(sourceId)}/page/${page}/text`));
    if (!container.isConnected || state.job.id !== activeJob || sequence !== state.readerSequence) return;
    const output = $(".reader-output",container);
    output.innerHTML = `<p class="reader-hint">PDF 第 ${page} 页。文字层可能有识别错误，准确引文仍需对照下方原页图。${collapsed ? "可选中文字后，点击“填入证据框”。" : ""}</p><div class="reader-text" tabindex="0">${esc(result.text || "本页没有可读取的文字层。请查看原页图；需要时另行 OCR。")}</div>${collapsed ? '<button type="button" class="text-button use-selection">将选中文字填入证据框 ↓</button>' : ""}<details><summary class="disclosure">展开原页图（PDF 第 ${page} 页）</summary><a href="${jobURL(`/sources/${pathPart(sourceId)}/pdf`)}#page=${page}" target="_blank" rel="noopener"><img class="reader-image" loading="lazy" src="${jobURL(`/sources/${pathPart(sourceId)}/page/${page}.png`)}" alt="PDF 第 ${page} 页原页图，点击打开 PDF"></a></details><form class="mapping-form"><h3>确认这一页的印刷书页</h3><div class="field-row"><label class="field">PDF 页<input readonly value="${page}"></label><label class="field">原页图上的书页编号<input name="printed_page" required placeholder="如：18、xii"></label></div><label class="check-field"><input name="edition_confirmed" type="checkbox" required>已核实文献版本，并查看这一页的印刷页码</label><div class="form-actions"><small>仅确认这一页，不自动推算整本书；相关旧复核将失效。</small><button type="submit" class="button secondary small">保存单页映射</button></div></form>`;
    window.zhijuResearch?.reader(output, sourceId, page);
    const textBlock = $(".reader-text",output);
    state.selectedText = "";
    const saveSelection = () => { const selection = window.getSelection(); if (selection && textBlock.contains(selection.anchorNode) && textBlock.contains(selection.focusNode)) state.selectedText = selection.toString(); };
    textBlock.addEventListener("mouseup",saveSelection); textBlock.addEventListener("keyup",saveSelection);
    const use = $(".use-selection",output);
    if (use) use.onclick = () => { if (!state.selectedText.trim()) { notify("请先在本页文字中选取逐字原文。",true); return; } $("#excerpt-input").value = state.selectedText.trim(); markDirty(); notify("已填入逐字证据。请核对来源选择后，点击“保存并重新定位”。"); };
    $(".mapping-form",output).onsubmit = event => { event.preventDefault(); const form = event.currentTarget, data = new FormData(form); withButton($("button[type=submit]",form),async () => { if (state.dirty && !window.confirm("保存页码映射会更新定位并清除相关旧复核，当前未保存的表单内容将丢失。继续吗？")) return; const updated = await post(jobURL(`/sources/${pathPart(sourceId)}/pages`),{pdf_page:page,printed_page:data.get("printed_page"),edition_confirmed:data.has("edition_confirmed")}); state.dirty=false; updateJob(updated.job,true); notify(`已保存 PDF 第 ${page} 页的印刷书页映射。`); }); };
  };
  $(".reader-load",container).onclick = event => withButton(event.currentTarget, () => run(event.currentTarget));
}
function missingFields(item) {
  const names = { title: "题名", authors: "著者", year: "年份", publisher: "出版者", place: "出版地", journal: "刊名", volume: "卷" };
  const has = key => key === "authors" ? (item.authors || []).length > 0 : !!String(item[key] || "").trim();
  const needs = ["title", "authors", "year"].concat(String(item.journal || "").trim() ? ["journal", "volume"] : ["publisher", "place"]);
  return needs.filter(key => !has(key)).map(key => names[key]);
}
function sourceMetaForm(item) {
  const input = (name, text, value) => `<label class="field">${text}<input name="${name}" value="${esc(value || "")}" maxlength="300" autocomplete="off"></label>`;
  return `<details class="cite-meta"><summary>著录信息 · 用于生成参考文献</summary><form class="cite-form" data-source="${esc(item.id)}">
  ${input("title", "题名", item.title)}
  ${input("authors", "著者（多人用分号分隔；西文写“姓, 名”）", (item.authors || []).join("; "))}
  <div class="field-row">${input("year", "年份", item.year)}${input("edition", "版本", item.edition)}</div>
  <div class="field-row">${input("place", "出版地", item.place)}${input("publisher", "出版者", item.publisher)}</div>
  <div class="field-row">${input("journal", "刊名（期刊文章填）", item.journal)}${input("volume", "卷", item.volume)}</div>
  <div class="field-row">${input("issue", "期号", item.issue)}${input("institution", "学位授予单位", item.institution)}</div>
  <div class="form-actions"><small>只影响参考文献格式，不改动已完成的核验。</small><button class="button primary small" type="submit">保存著录</button></div>
</form></details>`;
}
function styleOptions() {
  const list = (state.styles || [{ id: "gbt7714", name: "GB/T 7714" }]).filter(style => style.id !== "bibtex");
  return list.map(style => `<option value="${esc(style.id)}">${esc(style.name)}</option>`).join("");
}
function renderSources() {
  const panel = $("#sources-panel"), sources = state.job.sources || [], files = state.job.files || [];
  const incomplete = sources.filter(item => missingFields(item)).length;
  const linked = (state.job.citations || []).filter(item => item.source_id).length;
  panel.innerHTML = `<div class="section-title"><h3>来源文献与导入文件</h3><span>${sources.length} 份 PDF 来源${incomplete ? ` · ${incomplete} 份著录不全` : ""}</span></div><p class="files-summary">${files.length ? `已导入：${files.map(file => esc(file.name)).join(" · ")}` : "尚未导入文件。可选择本地 Word / PDF，或读取本机 Zotero 文献库。"}${linked ? "" : " 目前没有引文关联到来源，导出的参考文献列表会是空的。"}</p><div class="source-grid">${sources.map(item => {
    const gaps = missingFields(item);
    return `<article class="source-tile">${badge(item.error ? "risk" : "neutral",item.error ? "解析异常" : label(item.text_origin || "unknown"))}<h3>${esc(item.title || item.filename || item.id)}</h3><p>${esc(item.filename || "")}</p>${item.error ? `<p>${esc(item.error)}</p>` : ""}${gaps.length ? `<p class="cite-gap">参考文献缺：${esc(gaps.join("、"))}</p>` : ""}<div class="source-tile-footer"><span>${esc(item.page_count ?? "—")} 页</span><a href="${jobURL(`/sources/${pathPart(item.id)}/pdf`)}" target="_blank" rel="noopener">打开 PDF ↗</a><button class="text-button inspect-source" data-source="${esc(item.id)}">查看原页</button></div>${sourceMetaForm(item)}</article>`;
  }).join("")}</div><div class="ref-check"><label class="field">引用规范<select id="ref-style">${styleOptions()}</select></label><button class="text-button" id="check-refs" type="button">检查著录格式</button><div id="ref-findings" class="ref-findings"></div></div><div id="source-inspector" class="source-inspector" ${sources.length ? "" : "hidden"}></div>`;
  window.zhijuResearch?.library(panel);
  if (NOTES_ENABLED) $$(".source-tile", panel).forEach((tile, index) => {
    const item = sources[index], button = document.createElement("button");
    button.type = "button"; button.className = "text-button"; button.textContent = "阅读笔记 →";
    button.onclick = () => { if (!canLeave()) return; state.dirty = false; state.noteId = item.id; setTab("notes"); };
    $(".source-tile-footer", tile).append(button);
  });
  $$(".cite-form", panel).forEach(form => {
    form.onsubmit = event => {
      event.preventDefault();
      const values = {};
      new FormData(form).forEach((value, key) => {
        const text = String(value).trim();
        values[key] = key === "authors"
          ? (text ? text.split(/[;；、\n]/).map(part => part.trim()).filter(Boolean) : [])
          : text;
      });
      withButton(form.querySelector("button[type=submit]"), async () => {
        const result = await post(jobURL(`/sources/${pathPart(form.dataset.source)}`), values);
        updateJob(result.job, false);
        notify("著录信息已保存。可在“导出结果”下载参考文献。");
      });
    };
  });
  const checkRefs = $("#check-refs", panel);
  if (checkRefs) checkRefs.onclick = () => withButton(checkRefs, async () => {
    const style = $("#ref-style", panel).value;
    const data = await api(`${jobURL("/references")}?style=${pathPart(style)}&validate=1`);
    const result = data.validation || {};
    const box = $("#ref-findings", panel);
    if (!result.checked) { box.innerHTML = `<p class="ref-hint">${esc(result.note || "该规范不支持机械检查。")}</p>`; return; }
    if (!result.entries) { box.innerHTML = `<p class="ref-hint">还没有已引用的来源，无法生成参考文献。</p>`; return; }
    if (!result.findings.length) { box.innerHTML = `<p class="ref-ok">${result.entries} 条著录全部通过 ${esc(style)} 的基本格式检查；这只说明格式合规，不代表引文内容正确。</p>`; return; }
    box.innerHTML = `<p class="ref-warn">${result.failed} / ${result.entries} 条存在格式问题：</p>` + result.findings.map(item =>
      `<div class="ref-finding"><strong>${esc(item.title || item.source_id)}</strong><ul>${item.issues.map(issue =>
        `<li><code>${esc(issue.code)}</code> ${esc(issue.message)}</li>`).join("")}</ul></div>`).join("");
  });
  if (sources.length) renderReader($("#source-inspector"),sources[0].id);
  $$(".inspect-source",panel).forEach(button => button.onclick = () => { renderReader($("#source-inspector"),button.dataset.source); $("#source-inspector").scrollIntoView({behavior:"smooth",block:"start"}); });
}
const noteStatusText = { queued: "等待生成", running: "正在整理", ready: "可阅读", needs_ocr: "需补充 OCR", failed: "生成未完成", missing: "尚未生成" };
function noteModeText(note) { return note?.mode === "ai" ? "AI 阅读笔记（草稿）" : "原文摘读"; }
function noteText(value) {
  if (typeof value === "string") return value;
  if (Array.isArray(value)) return value.map(noteText).filter(Boolean).join("\n");
  if (value && typeof value === "object") return String(value.text || value.description || value.message || "");
  return value == null ? "" : String(value);
}
function notePageScope(pages) {
  if (!Array.isArray(pages)) return pages ? String(pages) : "尚未记录";
  const values = [...new Set(pages.filter(page => Number.isInteger(page) && page > 0))].sort((a, b) => a - b);
  const groups = [];
  for (let i = 0; i < values.length; i++) {
    let last = i;
    while (last + 1 < values.length && values[last + 1] === values[last] + 1) last++;
    groups.push(last === i ? String(values[i]) : `${values[i]}–${values[last]}`);
    i = last;
  }
  return groups.join("、") || "尚未记录";
}
function noteEvidenceLinks(note, ids) {
  const evidence = new Map((note.evidence || []).map(item => [String(item.id), item]));
  return (Array.isArray(ids) ? ids : []).filter(id => evidence.has(String(id))).map(id => `<a class="note-ref" href="#note-evidence-${pathPart(id)}" aria-label="查看证据 ${esc(id)}">[${esc(id)}]</a>`).join(" ");
}
async function generateNotes(button, sourceId, force = false) {
  if (!NOTES_ENABLED || notesReadOnly() || !canLeave()) return;
  const modelNotice = state.notesSettings?.ai_enabled ? "这会再次将取材文字、题名和研究主题交给配置的模型服务，并可能产生调用费用。" : !state.notesSettings || state.notesSettings.unavailable ? "如当前启用 AI，这会再次将取材文字、题名和研究主题交给配置的模型服务。" : "";
  if (force && !window.confirm(`重新生成本篇系统笔记？你在个人区保存的内容会保留。${modelNotice}`)) return;
  await withButton(button, async () => {
    const payload = { force };
    if (sourceId) payload.source_id = sourceId;
    const result = await post(jobURL("/reading-notes"), payload);
    state.dirty = false;
    if (sourceId) state.noteId = sourceId;
    updateJob(result.job, true);
    if (state.tab !== "notes") setTab("notes");
    notify("阅读笔记已提交整理。页面会自动显示进度，个人区内容会保留。");
  });
}
function renderNotes() {
  const panel = $("#notes-panel"), sources = state.job.sources || [], notes = state.job.source_notes || {};
  const focusedSearch = document.activeElement?.id === "note-search";
  if (!sources.some(item => item.id === state.noteId)) state.noteId = sources[0]?.id || null;
  const current = sources.find(item => item.id === state.noteId), note = notes[state.noteId];
  const readyCount = Object.values(notes).filter(item => item.status === "ready").length;
  const runningCount = Object.values(notes).filter(item => ["queued", "running"].includes(item.status)).length;
  const missingCount = sources.filter(item => !notes[item.id] || notes[item.id].status === "failed").length;
  const visible = sources.filter(item => [item.title, item.filename].join(" ").toLowerCase().includes(state.noteSearch));
  panel.innerHTML = `<div class="notes-heading"><div><div class="eyebrow">READ WITH EVIDENCE</div><h2>阅读笔记</h2><p>导入 PDF 后自动整理，按文献保存。${readyCount} / ${sources.length} 篇可阅读${runningCount ? ` · ${runningCount} 篇正在整理` : ""}</p></div><div class="notes-actions"><a class="button secondary small" href="${jobURL("/reading-notes/export")}" target="_blank" rel="noopener">导出全部笔记 ↓</a><button class="button secondary small" type="button" data-note-generate="all" data-note-disabled="${missingCount === 0}" ${notesReadOnly() || !missingCount ? "disabled" : ""}>补生成阅读笔记（${missingCount}）</button></div></div>
    <div class="notes-method"><span class="notes-method-mark" aria-hidden="true">✎</span><div><strong>跳读 · 问读</strong><p>先看开头、结尾与章节线索，再围绕问题摘出有依据的内容。每条证据可打开对应原页。${state.notesSettings?.ai_enabled ? `已启用 AI 整理：选取的 PDF 文字、题名和研究主题会发送至配置的模型服务${state.notesSettings.model ? `（${esc(state.notesSettings.model)}）` : ""}；生成的解释与摘要需复核。` : !state.notesSettings ? "正在读取笔记服务设置，处理方式以每篇笔记标签为准。" : state.notesSettings.unavailable ? "暂时无法读取笔记服务设置；已有笔记仍可查看，处理方式以每篇笔记标签为准。" : "当前提供原文摘读：在本站自动整理原文片段与阅读问题，不把摘录当作作者结论，不调用外部模型。"}</p></div></div>
    ${sources.length ? `<div class="notes-layout"><nav class="notes-list-column" aria-label="文献阅读笔记"><label class="search-wrap"><span aria-hidden="true">⌕</span><input id="note-search" type="search" value="${esc(state.noteSearch)}" placeholder="查找文献笔记" aria-label="查找文献笔记"></label><div class="notes-list">${visible.length ? visible.map(item => { const entry = notes[item.id]; return `<button type="button" class="note-list-item ${item.id === state.noteId ? "active" : ""}" data-note-source="${esc(item.id)}" aria-pressed="${item.id === state.noteId}"><span class="note-list-title">${esc(item.title || item.filename || item.id)}</span><span class="note-list-meta"><span>${esc(noteStatusText[entry?.status || "missing"] || "待核对")}</span><span>${entry?.status === "ready" ? esc(noteModeText(entry)) : `${esc(item.page_count ?? "—")} 页`}</span></span></button>`; }).join("") : '<p class="empty-list">没有匹配的文献。</p>'}</div></nav><article id="note-detail" class="note-detail" aria-label="文献阅读笔记内容">${renderNoteDetail(current, note)}</article></div>` : '<div class="empty-state"><div class="empty-icon">✎</div><h3>从第一份 PDF 开始</h3><p>点击上方“导入文件”添加文献，即可自动整理阅读笔记。只读文献时，无需上传 Word 论文。</p></div>'}`;
  if (window.zhijuResearch) $$(".note-evidence", panel).forEach((card, index) => {
    const entry = note.evidence[index], button = document.createElement("button");
    button.type = "button"; button.className = "text-button"; button.textContent = "收藏到论点与证据";
    button.onclick = () => window.zhijuResearch.openCapture({sourceId: current.id, page: entry.pdf_page, excerpt: entry.excerpt});
    card.append(button);
  });
  $$("[data-note-source]", panel).forEach(button => button.onclick = () => {
    if (button.dataset.noteSource === state.noteId || !canLeave()) return;
    state.dirty = false; state.noteId = button.dataset.noteSource; renderNotes();
  });
  $$("[data-note-generate]", panel).forEach(button => button.onclick = () => generateNotes(button, button.dataset.noteGenerate === "all" ? null : button.dataset.noteGenerate, button.dataset.noteForce === "true"));
  const search = $("#note-search", panel);
  if (search) {
    search.oninput = event => { state.noteSearch = event.target.value.toLowerCase(); if (!state.dirty) renderNotes(); };
    if (focusedSearch) { search.focus(); search.setSelectionRange(search.value.length, search.value.length); }
  }
  const personal = $("#note-personal-form", panel);
  if (personal) {
    $("textarea", personal).addEventListener("input", () => { state.dirty = true; $("#note-unsaved", personal).textContent = "有未保存修改"; });
    personal.onsubmit = event => {
      event.preventDefault();
      if (notesReadOnly()) return;
      const sourceId = state.noteId, text = $("textarea", personal).value;
      withButton($("button[type=submit]", personal), async () => {
        const result = await post(jobURL(`/reading-notes/${pathPart(sourceId)}/personal`), { text });
        state.dirty = false; updateJob(result.job, true); notify("个人阅读笔记已保存。重新生成系统笔记不会覆盖这部分内容。");
      });
    };
  }
  syncButtons();
}
function renderNoteDetail(item, note) {
  if (!item) return "";
  const status = note?.status || "missing", waiting = ["queued", "running"].includes(status), ready = status === "ready";
  const sourceLink = jobURL(`/sources/${pathPart(item.id)}/pdf`), scope = note?.scope || {};
  const evidence = note?.evidence || [], aiMode = note?.mode === "ai";
  const header = `<header class="note-detail-header"><div><span class="badge ${status === "failed" ? "risk" : "neutral"}">${esc(noteStatusText[status] || "待核对")}</span>${ready ? `<span class="badge neutral">${esc(noteModeText(note))}</span>` : ""}<h2>${esc(note?.title || item.title || item.filename || item.id)}</h2><p>${esc(item.filename || "")}</p></div><a class="text-button" href="${sourceLink}" target="_blank" rel="noopener">打开 PDF ↗</a></header>`;
  if (waiting) return header + `<div class="notes-waiting" role="status"><span class="spinner" aria-hidden="true"></span><div><h3>${status === "queued" ? "阅读笔记正在排队" : "正在整理这份文献"}</h3><p>完成后会自动显示在这里。你可以继续导入其他 PDF。</p></div></div>`;
  if (!ready) return header + `<div class="notes-attention"><h3>${status === "needs_ocr" ? "这份 PDF 需要可读取的文字层" : status === "failed" ? "本次阅读笔记没有完成" : "这份文献尚未生成阅读笔记"}</h3><p>${esc(note?.error || (status === "needs_ocr" ? "目前无法从文件中读出足够文字。请先补充 OCR 版本，再导入整理。" : "点击下方按钮，整理这份文献的阅读线索与原文证据。"))}</p>${(note?.limitations || []).map(value => `<p>${esc(noteText(value))}</p>`).join("")}<button class="button secondary small" type="button" data-note-generate="${esc(item.id)}" data-note-force="${status === "needs_ocr"}" ${notesReadOnly() ? "disabled" : ""}>${status === "needs_ocr" ? "重新读取本篇" : status === "failed" ? "重试生成" : "生成本篇阅读笔记"}</button></div>`;
  const section = (title, content) => content ? `<section class="note-section"><h3>${title}</h3>${content}</section>` : "";
  const skimming = (note.skimming || []).map(entry => `<div class="note-answer"><h4>${esc(entry.label || "阅读线索")}</h4><p>${esc(noteText(entry.text))} ${noteEvidenceLinks(note, entry.evidence_ids)}</p></div>`).join("");
  const questions = (note.questions || []).map((entry, index) => `<div class="note-question"><h4><span>Q${index + 1}</span>${esc(entry.question || "待核对问题")}</h4>${entry.heading ? `<div class="note-heading-origin">章节 / 阅读线索：${esc(entry.heading)}</div>` : ""}<p>${esc(noteText(entry.answer))} ${noteEvidenceLinks(note, entry.evidence_ids)}</p></div>`).join("");
  const summary = (note.summary || []).map(entry => `<p>${esc(noteText(entry))} ${noteEvidenceLinks(note, entry.evidence_ids)}</p>`).join("");
  const evidenceMarkup = evidence.map(entry => { const page = Number(entry.pdf_page), hasPage = Number.isInteger(page) && page > 0 && (!item.page_count || page <= item.page_count); return `<article class="note-evidence" id="note-evidence-${pathPart(entry.id)}"><div class="note-evidence-heading"><strong>${esc(entry.id)}</strong>${hasPage ? `<a href="${sourceLink}#page=${page}" target="_blank" rel="noopener">PDF 第 ${page} 页 ↗</a>` : '<span>PDF 位置待核</span>'}</div><blockquote>${esc(entry.excerpt || "")}</blockquote><p class="note-evidence-footer">${entry.printed_page != null && entry.printed_page !== "" ? `印刷书页：${esc(entry.printed_page)}` : "印刷书页未确认"} · 原文片段需结合前后文阅读</p></article>`; }).join("");
  const personalText = typeof note.personal_note === "object" ? note.personal_note?.text || "" : note.personal_note || "";
  return header + `<div class="note-scope"><strong>本次实际阅读范围</strong><p>${esc(scope.description || "按可读文字与章节线索选取部分内容整理，未确认通读全文。")}</p><div><span>PDF 共 ${esc(scope.total_pages || item.page_count || "—")} 页</span><span>取材页：${esc(notePageScope(scope.pages))}</span><span>${scope.evidence_level === "full_text" ? "全文文字材料" : scope.evidence_level === "abstract_only" ? "仅摘要材料" : scope.evidence_level === "metadata_only" ? "仅元数据" : "部分文字材料"}</span></div><small>生成笔记不代表完成精读；证据定位也不代表语义已经人工核验。</small></div>
    ${section("01 · 跳读", skimming)}
    ${section("02 · 问读", questions)}
    ${section(aiMode ? "03 · 整理摘要（AI 草稿）" : "03 · 原文摘录整理", summary)}
    ${note.analysis ? section(aiMode ? "分析区 · AI 分析，待复核" : "阅读提示", `<p class="note-analysis">${esc(noteText(note.analysis))}</p>`) : ""}
    ${note.limitations?.length ? `<div class="note-limitations"><h3>仍需核对</h3><ul>${note.limitations.map(value => `<li>${esc(noteText(value))}</li>`).join("")}</ul></div>` : ""}
    ${section(`原文证据 · ${evidence.length} 条`, evidenceMarkup)}
    <form id="note-personal-form" class="note-personal"><div class="section-title"><h3>个人区 · 我的理解与问题</h3><span id="note-unsaved">重新生成时保留</span></div><label class="field">个人阅读笔记<textarea name="personal_note" rows="5" maxlength="20000" placeholder="写下你的理解、疑问，或准备继续阅读的位置。" ${notesReadOnly() ? "readonly" : ""}>${esc(personalText)}</textarea></label><div class="form-actions"><small>这部分由你填写，系统生成不会覆盖。</small><button type="submit" class="button primary small" ${notesReadOnly() ? "disabled" : ""}>保存个人笔记</button></div></form>
    <div class="note-detail-footer"><span>${note.generated_at ? `生成于 ${esc(new Date(note.generated_at).toLocaleString("zh-CN"))}` : "系统笔记与个人笔记分别保存"}</span><button class="text-button" type="button" data-note-generate="${esc(item.id)}" data-note-force="true" ${notesReadOnly() ? "disabled" : ""}>重新生成本篇</button></div>`;
}
async function uploadFiles(files) {
  for (const file of files) {
    const extension = file.name.split(".").pop().toLowerCase();
    if (!["docx","pdf"].includes(extension)) throw new Error(`不支持 ${file.name}。请提供 .docx 或 .pdf 文件。`);
    notify(`正在导入 ${file.name}…`);
    const result = await api(jobURL(`/files?name=${pathPart(file.name)}&kind=${extension}`),{method:"POST",headers:{"Content-Type":"application/octet-stream"},body:file});
    updateJob(result.job,true);
  }
  await refreshJobs();
  if (NOTES_ENABLED && files.some(file => file.name.toLowerCase().endsWith(".pdf"))) { state.dirty = false; setTab("notes"); }
}
function openCreate() { if (!canLeave()) return; $("#create-dialog").showModal(); $("#create-form input[name=title]").focus(); }
$("#new-job").onclick = openCreate;
$("#welcome-create").onclick = openCreate;
$("#refresh-jobs").onclick = event => withButton(event.currentTarget,async () => { if (state.job) { const result = await api(jobURL()); updateJob(result.job); } await refreshJobs(); });
$$(".close-dialog").forEach(button => button.onclick = () => { if (!state.busy) button.closest("dialog").close(); });
$$('dialog').forEach(dialog => dialog.addEventListener("cancel",event => { if (state.busy) event.preventDefault(); }));
[["create-files","create-file-count"],["upload-files","upload-file-count"]].forEach(([input,output]) => $("#"+input).onchange = event => { const files = Array.from(event.target.files); $("#"+output).textContent = files.length ? `${files.length} 个文件 · ${files.map(file => file.name).join("、")}` : "尚未选择文件"; });
$("#create-form").onsubmit = event => { event.preventDefault(); const form = event.currentTarget, data = new FormData(form), files = Array.from($("#create-files").files); withButton($("#create-submit"),async () => { const title = String(data.get("title") || "").trim(); if (!title) throw new Error("请填写任务名称。"); const result = await post(jobsURL,{title,topic:data.get("topic"),requirements:data.get("requirements")}); state.dirty=false;state.citationId=null;state.noteId=null;updateJob(result.job,true);$("#create-dialog").close();form.reset();$("#create-file-count").textContent="尚未选择文件";await refreshJobs();if(files.length)await uploadFiles(files);notify(NOTES_ENABLED && files.some(file => file.name.toLowerCase().endsWith(".pdf")) ? "PDF 已导入，阅读笔记会自动整理并显示在这里。需要核验论文脚注时，再点击“开始核验”。" : files.length ? "论文已导入。可添加来源 PDF，或点击“开始核验”读取脚注。" : NOTES_ENABLED ? "任务已创建。导入 PDF 即可整理阅读笔记；需要查脚注时，再加入 Word 论文。" : "任务已创建。请导入 Word 论文与来源 PDF，点击开始核验。"); }); };
$("#add-files").onclick = () => { if (canLeave()) $("#upload-dialog").showModal(); };
$("#upload-form").onsubmit = event => { event.preventDefault(); const files = Array.from($("#upload-files").files); withButton($("#upload-submit"),async () => { if (!files.length) throw new Error("请先选择文件。"); await uploadFiles(files);state.dirty=false;$("#upload-dialog").close();$("#upload-form").reset();$("#upload-file-count").textContent="尚未选择文件";notify(NOTES_ENABLED && files.some(file => file.name.toLowerCase().endsWith(".pdf")) ? "PDF 已导入，阅读笔记会自动整理。页面会显示每篇文献的处理进度。" : "论文已导入。点击“开始核验”更新脚注和定位结果。"); }); };
$("#run-job").onclick = event => withButton(event.currentTarget,async () => { if (!canLeave()) return; if(state.job.citations?.length && !window.confirm("重新核验会重新读取论文与来源，并可能使已有人工复核失效。继续吗？"))return;state.dirty=false;const result=await post(jobURL("/run"));updateJob(result.job,true);await refreshJobs();notify("核验已开始。页面会自动更新处理进度。"); });
$("#zotero-import").onclick = event => withButton(event.currentTarget,async () => { if (!canLeave()) return;state.dirty=false;const result=await post(jobURL("/zotero"));updateJob(result.job,true);await refreshJobs();notify("已开始读取本机 Zotero 文献。请保持 Zotero 运行。"); });
$("#citation-search").oninput = event => { state.search = event.target.value.trim().toLowerCase(); renderCitationList(); };
$$(".filter").forEach(button => button.onclick = () => { state.filter = button.dataset.filter; $$(".filter").forEach(item => item.classList.toggle("active",item === button)); renderCitationList(); });
function setTab(tab) { if (tab === "notes" && !NOTES_ENABLED) return; if (tab === "research" && !window.zhijuResearch) return; if (state.tab === tab) return; if (!canLeave()) return; state.dirty=false;state.tab=tab;syncTabContext();["citations","notes","sources","research"].forEach(value=>{$("#tab-"+value).classList.toggle("active",value===tab);$("#tab-"+value).setAttribute("aria-selected",String(value===tab));$("#"+value+"-panel").hidden=value!==tab;});if(tab === "sources")renderSources();else if(tab === "notes")renderNotes();else if(tab === "research")window.zhijuResearch.load();else renderDetail(); }
$("#tab-citations").onclick = () => setTab("citations");
$("#tab-notes").onclick = () => setTab("notes");
$("#tab-sources").onclick = () => setTab("sources");
window.addEventListener("beforeunload", event => { if(state.dirty){event.preventDefault();event.returnValue="";} });
function displayNotesSettings() {
  ["#create-form", "#upload-form"].forEach(selector => {
    const form = $(selector);
    let notice = $(".notes-upload-notice", form);
    if (!notice) { notice = document.createElement("p"); notice.className = "note-help notes-upload-notice"; form.insertBefore(notice, $(".dialog-footer", form)); }
    notice.textContent = state.notesSettings?.ai_enabled
      ? `上传后会自动生成 AI 阅读笔记：选取的 PDF 文字、题名及研究主题会发送至配置的模型服务${state.notesSettings.model ? `（${state.notesSettings.model}）` : ""}。请确认材料适合此处理方式。`
      : state.notesSettings?.unavailable
        ? "暂时无法读取阅读笔记服务设置，无法确认当前是否启用外部 AI。请刷新后查看处理方式。"
        : "PDF 上传后将自动在本站生成原文摘读笔记，不调用外部模型。";
  });
}
$("#tab-notes").hidden = !NOTES_ENABLED;
if (NOTES_ENABLED) {
  api("/api/reading-notes/settings").then(settings => { state.notesSettings = settings; displayNotesSettings(); if(state.tab === "notes" && !state.dirty) renderNotes(); }).catch(() => {
    state.notesSettings = {unavailable: true};
    displayNotesSettings();
    if (state.tab === "notes" && !state.dirty) renderNotes();
  });
} else {
  $(".welcome-description").textContent = "导入 Word 论文和原始 PDF，定位引文、核对页码，把需要你判断的地方集中放在一处。";
  $(".principle").textContent = "本版自动定位原文；语义由人工复核。引文阅读草稿可在复核详情中编辑。";
  $("#create-form > .muted").textContent = "先给任务起个名字，再导入论文和来源文献。";
  $("#upload-form > .muted").textContent = "每个任务对应一份 Word 论文，可追加来源 PDF。论文修改版请新建任务，保留本轮记录。";
}
loadStyles();
refreshJobs().catch(error => { notify(`无法读取本地工作台：${error.message}`,true);$("#welcome").hidden=false; });
