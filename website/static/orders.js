"use strict";
(() => {
  const $ = id => document.getElementById(id);
  const operatorMode = window.location.pathname.replace(/\/$/, "") === "/operator";
  const endpoint = operatorMode ? "/api/operator/orders" : "/api/orders";
  const labels = {submitted:"等待接单", in_progress:"核验中", awaiting_materials:"等待补充材料", delivered:"报告已交付", completed:"已确认完成", cancelled:"已取消"};
  const eventLabels = {submit:"提交订单", submitted:"提交订单", take:"运营者接单", taken:"运营者接单", request_materials:"请求补充材料", materials_requested:"请求补充材料", respond:"已回复材料请求", materials_received:"收到补充材料", upload:"补充文件", upload_material:"补充来源 PDF", file_uploaded:"补充文件", deliver:"交付报告", delivered:"交付报告", accept:"客户确认完成", completed:"客户确认完成", request_revision:"请求补充复核", revision_requested:"请求补充复核", cancel:"取消订单", cancelled:"取消订单"};
  const state = {session:null, orders:[], selected:null, order:null, busy:false, loading:false, dirty:false, research:{job:null, items:[]}};
  const esc = value => String(value ?? "").replace(/[&<>"']/g, c => ({"&":"&amp;", "<":"&lt;", ">":"&gt;", '"':"&quot;", "'":"&#39;"}[c]));
  const segment = value => encodeURIComponent(String(value));
  const date = value => { const parsed = new Date(value); return Number.isNaN(parsed.getTime()) ? "时间未记录" : parsed.toLocaleString("zh-CN", {month:"2-digit", day:"2-digit", hour:"2-digit", minute:"2-digit"}); };
  const status = value => `<span class="order-status" data-status="${esc(Object.hasOwn(labels,value)?value:"unknown")}">${esc(labels[value] || "状态待确认")}</span>`;
  function notify(message, error=false) { $("notification").textContent=message; $("notification").classList.toggle("error",error); $("notification").hidden=false; }
  async function api(path, options={}) {
    const headers = new Headers(options.headers || {});
    if (options.method && !["GET","HEAD"].includes(options.method.toUpperCase())) headers.set("X-CSRF-Token",state.session.csrf_token);
    const response = await fetch(path,{...options,headers,credentials:"same-origin",cache:"no-store"});
    const data = await response.json().catch(()=>({}));
    if(response.status===401) {window.location.assign("/login"); throw new Error("登录已过期，请重新登录。");}
    if(!response.ok) throw new Error(typeof data.error === "string" ? data.error : data.error?.message || data.detail || (response.status===403?"当前账户没有此操作的权限。":"操作未完成，请稍后重试。"));
    return data;
  }
  const post = (path, value) => api(path,{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify(value)});
  async function run(operation) {
    if(state.busy) return;
    state.busy=true;
    document.querySelectorAll("form button[type='submit']").forEach(button=>button.disabled=true);
    try {await operation();} catch(error){notify(error.message || "暂时无法连接网站，请重试。",true);}
    finally {state.busy=false; document.querySelectorAll("form button[type='submit']").forEach(button=>button.disabled=false);}
  }
  function renderList() {
    const filter = $("status-filter").value;
    const orders = state.orders.filter(order=>filter==="all" || order.status===filter);
    $("order-count").textContent=String(state.orders.length);
    $("order-list").innerHTML=orders.length ? orders.map(order=>`<button type="button" class="order-item${order.id===state.selected?" active":""}" data-order="${esc(order.id)}" aria-pressed="${order.id===state.selected}"><div class="order-item-top"><small>#${esc(String(order.id).slice(-8))}</small>${status(order.status)}</div><strong>${esc(order.title || "未命名论文核验")}</strong><div class="order-item-bottom"><time>${esc(date(order.created_at))}</time><span>${operatorMode?(order.assignee_id?"已分配":"待接单"):"查看记录 →"}</span></div></button>`).join("") : `<p class="empty-small">${state.orders.length?"这个状态下暂时没有订单。":operatorMode?"目前没有提交的订单。客户提交后会出现在这里。":"还没有核验订单。准备好论文与 PDF 后，在上方提交第一份。"}</p>`;
  }
  function actionForm(action,title,placeholder,buttonText,options={}) {
    return `<details class="compact-form"${options.open?" open":""}><summary>${esc(title)}</summary><form data-action="${esc(action)}"><label class="order-field">${esc(options.label || "说明")}<textarea name="note" rows="3" maxlength="6000" ${options.optional?"":"required"} placeholder="${esc(placeholder)}"></textarea></label><button class="button ${options.primary?"button-dark":""}" type="submit">${esc(buttonText)}</button></form></details>`;
  }
  function renderActions(order) {
    if(operatorMode) {
      const mine = order.assignee_id===state.session.user.id;
      if(order.status==="submitted") return `<section class="detail-summary"><p>请先接单，再进入核验工作台处理。接单会登记当前账户为负责运营者。</p><form data-action="take" class="action-row"><button class="button button-dark" type="submit">接单并开始处理 →</button></form></section>`;
      if(!mine) return `<div class="detail-warning">${order.assignee_id?"该订单已由其他运营者负责。你可以查看记录，但不能代替其修改或交付。":"当前订单没有可执行的接单操作。"}</div>`;
      if(order.status==="in_progress") return `<section class="detail-summary"><p>对照原文和页图，逐条记录核验结果。可以交付含待核项的报告，交付说明必须写清已检查的范围与未解决的问题。</p><div class="action-row"><a class="button button-dark" href="/review/${segment(order.id)}">进入订单核验工作台 ↗</a></div></section>${actionForm("request_materials","向客户请求补充材料","具体缺少哪份文献、哪个版本或哪些原页？","发送补充材料请求")}
      <details class="compact-form"><summary>完成本轮处理，交付报告</summary><form id="deliver-form"><label class="order-field">交付说明 <span class="required">*</span><textarea name="summary" rows="4" maxlength="4000" required placeholder="说明本轮检查了什么、发现的主要问题，以及客户下一步该怎么做。"></textarea></label><label class="order-field">未解决的问题与核验范围 <span class="required">*</span><textarea name="limitations" rows="3" maxlength="4000" required placeholder="写明缺失原文、OCR 或版本问题、未复核条目；若无已知未解决项，也请明确写出本轮范围。"></textarea></label><label class="consent"><input name="scope_confirmed" type="checkbox" required><span>我已查看本轮核验记录，确认交付说明与实际检查范围一致；待核项保留在报告中。</span></label><button type="submit" class="button button-dark">保存本轮报告并交付 →</button></form></details>`;
      if(order.status==="awaiting_materials") return `<div class="detail-warning">正在等待客户补充材料或说明。客户回复后，订单返回核验队列。</div>`;
      if(order.status==="delivered") return `<section class="detail-summary"><p>本轮报告已经交付，等待客户确认或提出补充复核要求。下方交付文件是当时记录的快照。</p></section>`;
      return "";
    }
    if(order.status==="submitted") return `<section class="detail-summary"><p>材料已提交，正在等待运营者接单。处理动态会记录在本页。</p></section>${actionForm("cancel","取消本次核验订单","请简要说明取消原因。","确认取消订单")}`;
    if(order.status==="in_progress") return `<section class="detail-summary"><p>运营者正在核验本轮材料。原论文任务中的后续修改不会自动同步到订单。</p></section>`;
    if(order.status==="awaiting_materials") return `<section class="detail-summary"><p>请根据下方处理记录补充缺少的 PDF，或说明已有材料的情况。文件上传后，请点击“提交回复”通知运营者继续处理。</p></section><form id="materials-form" class="compact-form"><label class="order-field">补充来源 PDF<input type="file" name="files" accept=".pdf,application/pdf" multiple required></label><p class="field-help">每份文件最多 100 MB。此处只接收来源 PDF；更换论文版本请另建任务。</p><div class="action-row"><button type="submit" class="button">上传补充 PDF</button></div></form>${actionForm("respond","回复运营者，继续核验","说明补充了哪些材料，或当前无法取得哪些材料。","提交回复 →",{open:true,primary:true})}`;
    if(order.status==="delivered") return `<section class="detail-summary"><p>先下载报告并查看待核项。如果本轮范围已经满足，可以确认完成；需要针对本轮交付补充检查，也可以留下具体问题。</p><form class="action-row" data-action="accept"><button type="submit" class="button button-dark">确认收到，完成本轮核验 ✓</button></form></section>${actionForm("request_revision","请求补充复核","指出报告中的条目或遗漏，以及希望补充检查的具体问题。","提交补充复核请求")}`;
    if(order.status==="completed") return `<section class="detail-summary"><p>你已确认本轮核验完成。交付报告和处理记录仍可在下方查看。</p></section>`;
    return `<div class="detail-warning">本次订单已取消，原论文任务仍保留在你的工作台。</div>`;
  }
  function renderDeliveries(order) {
    if(!order.deliveries?.length) return "";
    const formats={html:"核验报告 HTML",csv:"问题清单 CSV",json:"核验记录 JSON",notes:"阅读草稿 Markdown"};
    const canDownload = !operatorMode || order.assignee_id === state.session.user.id || order.owner_id === state.session.user.id;
    return `<section class="detail-section"><h3>交付报告 <span class="optional">${order.deliveries.length} 个版本</span></h3>${[...order.deliveries].reverse().map(delivery=>{
      const coverage=delivery.coverage || {};
      const limitations = coverage.limitations || delivery.limitations;
      const coverageKeys={total:"总条目",reviewed:"人工已复核",risk:"有问题",pending:"待核"};
      const coverageText=Object.entries(coverageKeys).filter(([key])=>Number.isFinite(coverage[key])).map(([key,label])=>`<span>${esc(label)} ${esc(coverage[key])}</span>`).join("");
      return `<article class="delivery-card"><div class="delivery-head"><strong>第 ${esc(delivery.version)} 版 · 已保存的交付快照</strong><small>${esc(date(delivery.created_at))}</small></div><p class="prose">${esc(delivery.summary || "")}</p>${limitations?`<h4>范围与未解决事项</h4><p class="prose">${esc(limitations)}</p>`:""}<div class="delivery-coverage">${coverageText}</div>${canDownload?`<div class="download-links">${(delivery.files || []).filter(file=>Object.hasOwn(formats,file.format)).map(file=>`<a href="/api/orders/${segment(order.id)}/deliveries/${segment(delivery.version)}/${segment(file.format)}" download>${formats[file.format]} ↓</a>`).join("")}</div>`:"<p class='field-help'>报告文件仅供订单客户及负责运营者下载。</p>"}</article>`;
    }).join("")}</section>`;
  }
  function renderDetail(order) {
    state.order=order;
    const events=[...(order.events || [])].reverse();
    $("order-detail").innerHTML=`<header class="detail-header"><div class="detail-id"><span>订单 ${esc(order.id)}</span>${status(order.status)}</div><h2>${esc(order.title || "论文引文核验")}</h2><p>提交于 ${esc(date(order.created_at))} · ${order.assignee_id?"已安排运营者处理":"等待运营者接单"}</p></header><section class="detail-section"><h3>本次核验要求</h3><p class="prose">${esc(order.brief || "未填写说明")}</p></section>${renderActions(order)}${renderResearch(order)}${renderDeliveries(order)}<section class="detail-section"><h3>处理记录</h3><ol class="timeline">${events.length?events.map(event=>`<li><div class="timeline-head"><strong>${esc(eventLabels[event.action] || "订单记录")}</strong><time>${esc(date(event.at || event.created_at))}</time></div>${event.note?`<p class="prose">${esc(event.note)}</p>`:""}</li>`).join(""):"<li><p class='prose'>订单记录尚未更新。</p></li>"}</ol></section>`;
  }
  async function loadSelected() {
    if(!state.selected) return;
    const selected=state.selected;
    const data=await api(`${endpoint}/${segment(selected)}`);
    if(state.selected!==selected) return;
    renderDetail(data.order);
  }
  async function refresh(force=false) {
    if(state.loading || (!force&&(state.busy||state.dirty))) return;
    state.loading=true;
    try {
      const data=await api(endpoint);
      state.orders=data.orders || [];
      if(!state.selected && state.orders.length) state.selected=state.orders[0].id;
      renderList();
      if(state.selected && (force||!state.dirty)) await loadSelected();
      if(!operatorMode && !state.orders.length) $("submit-panel").open=true;
    } finally {state.loading=false;}
  }
  async function loadJobs() {
    const data=await api("/api/jobs");
    const jobs=data.jobs || [];
    $("job-select").innerHTML=`<option value="">${jobs.length?"请选择本次提交的论文任务":"还没有论文任务，请先上传材料"}</option>`+jobs.map(job=>`<option value="${esc(job.id)}">${esc(job.title)}${job.status==="running"?"（正在处理，请稍后提交）":""}</option>`).join("");
    const initial=new URLSearchParams(window.location.search).get("job_id");
    if(initial && jobs.some(job=>job.id===initial)) {$("job-select").value=initial;$("submit-panel").open=true;}
    $("job-select").addEventListener("change",()=>{loadResearch($("job-select").value).catch(error=>notify(error.message,true));});
    if($("job-select").value) await loadResearch($("job-select").value);
  }
  const researchPages=item=>(item.segments||[]).map(segment=>segment.pdf_page).join("、");
  async function loadResearch(jobId) {
    state.research={job:jobId,items:[]};
    $("research-list").innerHTML="";$("research-preview-body").innerHTML="";$("research-note").textContent="";
    if(!jobId) {$("research-picker").hidden=true;$("research-attach").disabled=true;return;}
    $("research-picker").hidden=false;$("research-attach").disabled=false;
    $("research-help").textContent="正在读取本项目的研究摘选…";
    const data=await api(`/api/jobs/${segment(jobId)}/research/overview`);
    const works=new Map((data.works||[]).map(work=>[work.id,work]));
    const items=(data.evidence||[]).map(item=>({...item,work:works.get(item.work_id)}));
    state.research.items=items;
    if(!items.length) {$("research-list").innerHTML='<p class="field-help">本项目暂无研究摘选。如需附带，请先到论文工作台完成选段与判断。</p>';$("research-help").textContent="";return;}
    $("research-help").textContent="默认不勾选任何摘选；只附带你明确选择的内容。";
    $("research-list").innerHTML=items.map(item=>`<label class="check-field"><input type="checkbox" data-research-evidence="${esc(item.id)}"><span><strong>${esc(item.work?.title||"题录已删除")}</strong> · 第 ${esc(researchPages(item))} 页${item.recheck_reasons?.length?" · 需重新核对":""}</span></label><p class="field-help">${esc(String(item.excerpt||"").slice(0,160))}${String(item.excerpt||"").length>160?"…":""}</p>`).join("");
  }
  const selectedEvidence=()=>Array.from(document.querySelectorAll("[data-research-evidence]")).filter(box=>box.checked).map(box=>box.dataset.researchEvidence);
  async function previewResearch() {
    const jobId=$("job-select").value;
    const ids=selectedEvidence();
    if(!jobId) throw new Error("请先选择本次提交的论文任务。");
    if(!ids.length) throw new Error("请先勾选要附带的研究摘选，或取消“附带本项目研究摘选”。");
    const data=await post("/api/orders/research/preview",{job_id:jobId,evidence_ids:ids});
    const preview=data.preview||{};
    state.research.digest=preview.digest;
    $("research-note").textContent=`已预览 ${preview.count} 条摘选，提交时按此内容冻结。`;
    $("research-preview-body").innerHTML=`<h3 class="section-title">将随订单冻结的范围</h3>`+(preview.items||[]).map(item=>`<article class="research-preview-item"><p><strong>${esc(item.work?.title||"")}</strong> · ${esc(item.source?.title||"来源")} · 第 ${esc((item.segments||[]).map(segment=>segment.pdf_page).join("、"))} 页</p><p class="prose">${esc(item.excerpt||"")}</p>${(item.opinions||[]).map(opinion=>`<p class="field-help">我的判断（${esc(opinion.role)}）：${esc(opinion.reason||"")}</p>`).join("")}</article>`).join("");
    return preview;
  }
  function renderResearch(order) {
    const research=order.research;
    if(!research||research.attached!==true) return "";
    const entitled=(research.items||[]).length>0;
    return `<section class="detail-section"><h3>随单研究摘选 <span class="optional">${esc(research.count)} 条</span></h3><p class="prose">提交时冻结于 ${esc(date(research.frozen_at))}。${entitled?"此后我修改研究项目也不会改变本订单内容。":"接单前，运营者只能看到附带有摘选这一事实，不能阅读摘选正文。"}</p>${entitled?`<div class="research-list">${research.items.map(item=>`<article class="research-preview-item"><p><strong>${esc(item.work?.title||"")}</strong> · ${esc(item.source?.title||"来源")} · 第 ${esc((item.segments||[]).map(segment=>segment.pdf_page).join("、"))} 页</p><p class="prose">${esc(item.excerpt||"")}</p>${(item.opinions||[]).map(opinion=>`<p class="field-help">作者意见（${esc(opinion.role)}）：${esc(opinion.reason||"")}</p>`).join("")}</article>`).join("")}</div><div class="download-links"><a href="/api/orders/${segment(order.id)}/research" download>随单研究摘选 JSON ↓</a></div>`:""}</section>`;
  }
  $("submit-order-form").addEventListener("submit",event=>{
    event.preventDefault();
    const form=event.currentTarget;
    if(!form.reportValidity()) return;
    run(async()=>{
      const jobId=$("job-select").value;
      const data=await api(`/api/jobs/${segment(jobId)}`);
      const files=data.job?.files || [];
      if(data.job?.status==="running") throw new Error("所选任务仍在处理中，请等处理结束后提交。");
      if(!files.some(file=>file.kind==="docx") || !files.some(file=>file.kind==="pdf")) throw new Error("请先在所选任务中上传一份 Word 论文和至少一份来源 PDF。");
      let research;
      if($("research-attach").checked){const preview=await previewResearch();research={attached:true,evidence_ids:selectedEvidence(),digest:preview.digest};}
      const result=await post(endpoint,{job_id:jobId,brief:$("order-brief").value.trim(),scope_confirmed:$("scope-consent").checked,...(research?{research}:{})});
      state.selected=result.order.id;state.dirty=false;form.reset();$("submit-panel").open=false;$("research-preview-body").innerHTML="";$("research-note").textContent="";
      await refresh(true);notify(research?"订单已提交，并已冻结所选研究摘选。":"订单已提交，未附带研究摘选。你可以在这里查看接单、材料补充与报告交付记录。");
    });
  });
  $("order-list").addEventListener("click",event=>{
    const button=event.target.closest("[data-order]");
    if(!button || state.busy || button.dataset.order===state.selected) return;
    if(state.dirty) {notify("当前有尚未提交的填写内容。请先提交，或刷新页面放弃填写后再切换订单。",true);return;}
    state.selected=button.dataset.order;renderList();
    const next=new URL(window.location.href);next.searchParams.set("order",state.selected);window.history.replaceState(null,"",next.pathname+next.search);
    loadSelected().catch(error=>notify(error.message,true));
  });
  $("order-detail").addEventListener("input",()=>state.dirty=true);
  $("order-detail").addEventListener("change",()=>state.dirty=true);
  $("order-detail").addEventListener("submit",event=>{
    event.preventDefault();const form=event.target;
    if(!form.reportValidity() || !state.selected) return;
    run(async()=>{
      const path=`${endpoint}/${segment(state.selected)}`;
      if(form.id==="materials-form") {
        const files=Array.from(form.elements.files.files);
        if(!files.length) throw new Error("请选择要补充的 PDF。");
        if(files.some(file=>!file.name.toLowerCase().endsWith(".pdf")||file.size>100*1024*1024)) throw new Error("请上传 PDF 文件，每份不超过 100 MB。");
        for(let index=0;index<files.length;index++) {
          const file=files[index];
          notify(`正在上传补充材料 ${index+1}/${files.length}：${file.name}`);
          await api(`/api/orders/${segment(state.selected)}/files?kind=pdf&name=${segment(file.name)}`,{method:"POST",headers:{"Content-Type":"application/pdf"},body:file});
        }
        form.reset();notify("补充 PDF 已保存。请填写回复并点击“提交回复”，通知运营者继续核验。");
        // Keep any already typed response; a refresh would discard it.
        return;
      }
      if(form.id==="deliver-form") {
        await post(`${path}/deliver`,{summary:form.elements.summary.value.trim(),limitations:form.elements.limitations.value.trim(),scope_confirmed:form.elements.scope_confirmed.checked});
        notify("本轮报告已保存并交付，客户现在可以下载。后续复核会形成新的交付版本。");
      } else {
        await post(`${path}/action`,{action:form.dataset.action,note:form.elements.note?.value.trim() || ""});
        notify(({take:"已接单。请进入订单核验工作台处理。",request_materials:"补充材料请求已记录，等待客户回复。",respond:"回复已提交，订单已交回运营者继续核验。",accept:"已确认本轮核验完成。",request_revision:"补充复核请求已提交。",cancel:"本次订单已取消。"})[form.dataset.action] || "订单已更新。");
      }
      state.dirty=false;await refresh(true);
    });
  });
  $("refresh-orders").addEventListener("click",()=>{
    if(state.dirty) {notify("你有尚未提交的内容。请先提交，避免刷新覆盖填写内容。",true);return;}
    refresh(true).catch(error=>notify(error.message,true));
  });
  $("status-filter").addEventListener("change",renderList);
  $("research-preview").addEventListener("click",()=>run(async()=>{await previewResearch();notify("已生成随单摘选预览；提交时将按此内容冻结。");}));
  $("signout").addEventListener("click",()=>run(async()=>{await post("/api/auth/logout",{});window.location.assign("/login");}));
  window.addEventListener("beforeunload",event=>{if(state.dirty){event.preventDefault();event.returnValue="";}});
  async function start() {
    state.session=await api("/api/session");
    $("account-name").textContent=state.session.user.display_name || state.session.user.username;
    $("operator-link").hidden=state.session.user.role!=="operator";
    if(operatorMode) {
      if(state.session.user.role!=="operator") {window.location.replace("/orders");return;}
      document.title="运营工作台 — 知据";
      $("page-heading").textContent="让每一份交付，有据可查。";
      $("page-description").textContent="接单、复核原文、请求补充材料，将检查范围与报告一起交给客户。";
      $("page-eyebrow").textContent="OPERATOR / REVIEW & DELIVERY";
      $("queue-heading").firstChild.nodeValue="核验队列 ";
      $("submit-panel").hidden=true;$("upload-link").hidden=true;
      $("customer-link").removeAttribute("aria-current");$("operator-link").setAttribute("aria-current","page");
      $("service-boundary").classList.add("operator-boundary");
      $("service-boundary").innerHTML="<span aria-hidden='true'>✳</span><p>交付前，核对实际检查范围与记录。<strong>有待核项也应明确交付</strong>，不能把已生成报告等同于全部引文通过核验。当前不包含收款流程。</p>";
    } else await loadJobs();
    state.selected=new URLSearchParams(window.location.search).get("order");
    await refresh(true);
    setInterval(()=>{if(!document.hidden) refresh().catch(()=>{});},10000);
  }
  start().catch(error=>{notify(error.message || "暂时无法载入订单。请刷新页面重试。",true);$("order-list").innerHTML="<p class='empty-small'>订单暂未载入，请稍后刷新。</p>";});
})();
