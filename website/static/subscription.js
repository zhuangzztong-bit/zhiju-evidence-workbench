"use strict";
(() => {
  const $ = id => document.getElementById(id);
  const state = {session: null, catalog: null, summary: null, orders: [], operatorOrders: [], selected: null, busy: false, ready: false, drafts: new Map()};
  const labels = {pending: "待人工核款", confirmed: "已确认开通", rejected: "未开通"};
  const esc = value => String(value ?? "").replace(/[&<>"']/g, character => ({"&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;"}[character]));
  const money = value => Number.isInteger(value) && value >= 0 ? (value / 100).toFixed(2) : "—";
  const count = value => Number.isInteger(value) && value >= 0 ? String(value) : "—";
  const resourceNames = {pdf_upload: "PDF 上传", page_lookup: "逐条引文查找"};
  const resourceFeatures = plan => Object.entries(resourceNames).filter(([key]) => Number.isInteger(plan.resources?.[key])).map(([key, label]) => `<li>${count(plan.resources[key])} 次 ${label}</li>`).join("");
  const planDescription = plan => `${count(plan.task_limit)} 个新建项目${Object.entries(resourceNames).filter(([key]) => Number.isInteger(plan.resources?.[key])).map(([key, label]) => ` · ${count(plan.resources[key])} 次 ${label}`).join("")}`;
  const date = value => {
    if (!value) return "未记录";
    const parsed = new Date(value);
    return Number.isNaN(parsed.getTime()) ? "未记录" : parsed.toLocaleString("zh-CN", {year: "numeric", month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit", hour12: false});
  };
  const badge = value => `<span class="subscription-badge" data-status="${esc(Object.hasOwn(labels, value) ? value : "unknown")}">${esc(labels[value] || "状态待确认")}</span>`;
  function notify(message, error = false) {
    $(error ? "subscription-success" : "subscription-error").hidden = true;
    const element = $(error ? "subscription-error" : "subscription-success");
    element.textContent = message;
    element.hidden = false;
  }
  async function api(path, options = {}) {
    const headers = new Headers(options.headers || {});
    if (options.method && options.method !== "GET") headers.set("X-CSRF-Token", state.session?.csrf_token || "");
    let response;
    try { response = await fetch(path, {...options, headers, credentials: "same-origin", cache: "no-store"}); }
    catch (_) { throw new Error("暂时无法连接网站，请检查网络后重试。"); }
    const data = await response.json().catch(() => ({}));
    if (response.status === 401 && options.allowGuest) return null;
    if (!response.ok) {
      if (response.status === 401) throw new Error("登录已过期，请重新登录后再操作。已提交的申请会保留。");
      throw new Error(typeof data.error === "string" ? data.error : typeof data.detail === "string" ? data.detail : "操作未完成，请稍后重试。");
    }
    return data;
  }
  const post = (path, body) => api(path, {method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify(body)});
  const hasPending = () => state.orders.some(order => order.status === "pending");
  const canRequest = () => state.ready && !!state.session && !!state.summary && state.catalog?.enabled === true && state.catalog.manual_payment?.configured === true && !hasPending();
  function updateControls() {
    document.querySelectorAll("[data-plan]").forEach(button => {
      button.disabled = state.busy || !canRequest();
      button.dataset.busy = String(state.busy);
      button.textContent = !state.catalog?.enabled ? "订阅暂未开放" : !state.catalog?.manual_payment?.configured ? "开通渠道准备中" : !state.session ? "登录后申请开通" : hasPending() ? "已有申请待核款" : "申请开通 →";
    });
    $("request-submit").disabled = state.busy || !canRequest() || !state.selected;
    $("request-cancel").disabled = state.busy;
    $("refresh-subscription").disabled = state.busy;
    $("refresh-operator").disabled = state.busy;
    $("operator-filter").disabled = state.busy;
    document.querySelectorAll("#operator-orders button[type=submit]").forEach(button => {button.disabled = state.busy; button.dataset.busy = String(state.busy);});
    document.querySelectorAll("#operator-orders input, #operator-orders textarea").forEach(input => input.disabled = state.busy);
    $("subscription-request-form").setAttribute("aria-busy", String(state.busy));
  }
  async function run(operation) {
    if (state.busy) return;
    state.busy = true; updateControls();
    try { await operation(); }
    catch (error) { notify(error.message || "操作未完成，请稍后重试。", true); }
    finally { state.busy = false; updateControls(); }
  }
  function renderQuota() {
    const summary = state.summary;
    if (!summary) return;
    const enabled = summary.enabled === true;
    const currentPlan = (state.catalog?.plans || []).find(plan => plan.id === summary.plan_id);
    $("quota-total").textContent = enabled ? count(summary.remaining_tasks) : "—";
    $("quota-detail").textContent = enabled ? `免费剩余 ${count(summary.free_remaining_tasks)} 次 · 套餐剩余 ${count(summary.paid_remaining_tasks)} 次` : "当前未启用订阅额度限制";
    $("quota-plan").textContent = summary.active ? currentPlan?.name || "已开通套餐" : "免费体验";
    $("quota-expiry").textContent = summary.active ? `有效至 ${date(summary.expires_at)}` : "免费额度每个账户仅一次，不按月重置";
    $("subscription-state").textContent = !enabled ? "订阅暂未启用" : summary.active ? "套餐有效期内" : summary.expires_at ? "套餐已到期" : "免费体验账户";
    $("quota-account").textContent = state.session.user.display_name || state.session.user.username || "当前账户";
    $("quota-panel").setAttribute("aria-busy", "false");
    if (!enabled) $("quota-footnote").textContent = "当前未启用订阅额度限制；文件大小、存储空间与任务总量限制仍然适用。";
    else $("quota-footnote").textContent = "优先使用剩余免费额度，再使用套餐额度。项目、PDF 上传与逐条引文查找分别计量；原文和来源 PDF 内容不变时重复查找不再扣次数，修正印刷页映射也不另扣。";
    const resourceRows = Object.entries(resourceNames).filter(([key]) => summary.resources?.[key]);
    $("resource-quotas").hidden = !enabled || !resourceRows.length;
    $("resource-quotas").innerHTML = resourceRows.map(([key, label]) => {
      const resource = summary.resources[key];
      const available = resource.unlimited ? "原套餐期内不限量" : `${count(resource.remaining)} 次`;
      const detail = resource.unlimited ? `沿用旧套餐约定，至 ${date(resource.unlimited_until)}；免费剩余 ${count(resource.free_remaining)} 次` : `免费剩余 ${count(resource.free_remaining)} 次 · 套餐剩余 ${count(resource.paid_remaining)} 次`;
      return `<div class="resource-quota"><span>${label}</span><strong>${available}</strong><small>${esc(detail)}</small></div>`;
    }).join("");
  }
  function renderPlans() {
    const catalog = state.catalog;
    if (!catalog) return;
    const free = catalog.free || {name: "免费体验", task_limit: 1};
    const limits = catalog.service_limits;
    if (limits && Number.isInteger(limits.max_saved_jobs) && Number.isInteger(limits.max_file_mb) && Number.isInteger(limits.account_storage_mb)) {
      const storage = limits.account_storage_mb % 1024 === 0 ? `${limits.account_storage_mb / 1024} GB` : `${limits.account_storage_mb} MB`;
      $("service-limits").textContent = `${catalog.enabled ? "" : "当前仅展示套餐，尚未启用 Beta 额度限制。"}当前资料限制：每个账户合计 ${storage}，单个 PDF 最多 ${limits.max_pdf_mb ?? limits.max_file_mb} MB，最多保留 ${limits.max_saved_jobs} 个项目。套餐增加使用额度，不增加资料空间。`;
    }
    $("plans-list").innerHTML = `<article class="plan-card"><div class="plan-kicker"><span>START WITH EVIDENCE</span><em>每个账户一次</em></div><h3>${esc(free.name)}</h3><div class="plan-price"><span class="currency">¥</span><strong>0</strong><small>/ 免费额度</small></div><p class="plan-description">先体验原文查找，额度用完再决定。</p><ul class="plan-features"><li>${count(free.task_limit)} 个新建论文项目</li>${resourceFeatures(free)}<li>支持查看与导出核验报告</li></ul><a class="button button-outline" href="${state.session ? "/app" : "/login?mode=register"}">${state.session ? "进入论文工作台 →" : "创建账户，开始体验 →"}</a><p class="plan-footnote">免费额度不设 30 天期限，也不按月重置</p></article>` + (catalog.plans || []).map(plan => `<article class="plan-card plan-card-paid"><div class="plan-kicker"><span>CHINA BETA</span><em>早期测试价 · 不自动续费</em></div><h3>${esc(plan.name)}</h3><div class="plan-price"><span class="currency">¥</span><strong>${money(plan.price_fen)}</strong><small>/ ${count(plan.duration_days)} 天</small></div><p class="plan-description">需要更多原文与页码查找时，按需开通。</p><ul class="plan-features"><li>${count(plan.task_limit)} 个新建论文项目</li>${resourceFeatures(plan)}<li>到期后原有文档与报告仍可读</li></ul>${state.session || !catalog.enabled || !catalog.manual_payment?.configured ? `<button class="button button-dark" type="button" data-plan="${esc(plan.id)}" disabled>申请开通 →</button>` : '<a class="button button-dark" href="/login">登录后申请开通 →</a>'}<p class="plan-footnote">人工审读与专项复核另行报价</p></article>`).join("");
    $("plans-list").setAttribute("aria-busy", "false");
    const payment = catalog.manual_payment;
    if (!catalog.enabled) $("payment-contact").textContent = "订阅开通暂未开放，请稍后再查看本页。";
    else if (!payment?.configured) $("payment-contact").textContent = "运营联系渠道正在准备中，暂不能提交开通申请。请待本页显示有效联系渠道后再办理。";
    else $("payment-contact").innerHTML = `<p><strong>运营联系渠道</strong></p><p class="contact-value">${esc(payment.contact)}</p>${payment.instructions ? `<p class="contact-value">${esc(payment.instructions)}</p>` : ""}<p>联系时请提供申请编号。提交申请本身不会扣款，也不会自动开通。</p>`;
    updateControls();
  }
  function record(order, operator = false) {
    const plan = order.plan || {};
    const pending = order.status === "pending";
    const explanation = pending ? "申请已登记，等待人工核款。请通过上方联系渠道提供申请编号，核对收款信息。" : order.status === "confirmed" ? "运营者已确认收到款项并开通套餐。当前有效期和剩余次数请查看页面上方。" : "这次申请未开通套餐。请查看处理说明，核对后可重新申请。";
    return `<details class="request-record" data-order-id="${esc(order.id)}"${(!operator && pending) || state.drafts.has(order.id) ? " open" : ""}><summary><div><div class="record-summary-title"><strong>${esc(plan.name || "订阅申请")} · ¥${money(plan.price_fen)}</strong><time>${esc(date(order.created_at))}</time></div><small class="record-summary-id">申请编号 ${esc(order.id)}${operator ? ` · 账户 ${esc(order.owner_name || order.owner_username || order.owner_id)}` : ""}</small></div><div class="record-summary-right">${badge(order.status)}<span class="record-toggle" aria-hidden="true">＋</span></div></summary><div class="record-content"><p>${operator ? pending ? "核款前请匹配账户、申请编号及实收金额。确认后按本申请的原有价格与额度约定开通。" : "本次申请已处理，保留记录供核对。" : explanation}</p><dl class="record-metadata"><div><dt>申请时的套餐约定</dt><dd>${esc(plan.name)} · ${count(plan.duration_days)} 天 · ${planDescription(plan)}</dd></div><div><dt>应付金额</dt><dd>¥${money(plan.price_fen)}</dd></div><div><dt>最近更新</dt><dd>${esc(date(order.updated_at || order.created_at))}</dd></div>${order.payment_reference ? `<div><dt>到账交易参考号</dt><dd>${esc(order.payment_reference)}</dd></div>` : ""}</dl>${order.note ? `<div class="record-note"><strong>处理说明</strong>${esc(order.note)}</div>` : ""}${operator && pending ? operatorForms(order) : ""}</div></details>`;
  }
  function operatorForms(order) {
    const id = esc(order.id);
    return `<form class="operator-receipt-form" data-action="confirm" data-order="${id}"><h3>核实实际收款</h3><div class="receipt-fields"><label class="subscription-field">实收金额（元）<input name="received_amount" type="text" inputmode="decimal" pattern="[0-9]+([.][0-9]{1,2})?" required maxlength="12" autocomplete="off" placeholder="请输入实际到账金额"><small>本申请应收 ¥${money(order.plan?.price_fen)}，须与实际到账金额一致。</small></label><label class="subscription-field">交易参考号<input name="payment_reference" type="text" required minlength="3" maxlength="180" autocomplete="off" placeholder="可回查的收款交易号或凭据编号"><small>请填写收款渠道可核对的真实记录。</small></label></div><label class="subscription-field receipt-note-field">核款说明（选填）<textarea name="receipt_note" maxlength="1000" rows="2" placeholder="例如：已核对申请编号和收款记录。客户可见，请勿填写敏感账户资料。"></textarea></label><label class="receipt-consent"><input name="received_confirmed" type="checkbox" required><span>我已在实际收款渠道核实此笔款项到账，金额与本申请一致，并确认交易参考号准确。</span></label><button type="submit" class="button button-dark">确认到账并开通套餐 →</button></form><details class="reject-details"><summary>无法核实或申请有误？记录原因并不予开通</summary><form class="reject-form" data-action="reject" data-order="${id}"><label class="subscription-field">未开通原因<textarea name="reject_note" required minlength="2" maxlength="1000" rows="3" placeholder="请说明未开通原因及用户下一步应如何处理。该说明对用户可见。"></textarea></label><button type="submit" class="button">记录原因，本次不予开通</button></form></details>`;
  }
  function renderOrders() {
    $("subscription-orders").innerHTML = state.orders.length ? state.orders.map(order => record(order)).join("") : '<p class="subscription-empty">还没有开通申请。需要更多任务时，在上方选择套餐即可。</p>';
    updateControls();
  }
  function renderOperatorOrders() {
    const filter = $("operator-filter").value;
    const orders = state.operatorOrders.filter(order => filter === "all" || order.status === filter);
    $("operator-pending").textContent = `${state.operatorOrders.filter(order => order.status === "pending").length} 笔待核款`;
    $("operator-orders").innerHTML = orders.length ? orders.map(order => record(order, true)).join("") : '<p class="subscription-empty">这个状态下暂时没有申请。</p>';
    $("operator-orders").querySelectorAll("form[data-order]").forEach(form => {
      const draft = state.drafts.get(form.dataset.order);
      if (!draft) return;
      Array.from(form.elements).forEach(input => {
        if (!input.name || !Object.hasOwn(draft, input.name)) return;
        if (input.type === "checkbox") input.checked = draft[input.name];
        else input.value = draft[input.name];
        if (input.name === "reject_note" && input.value) form.closest("details").open = true;
      });
    });
    updateControls();
  }
  async function loadCustomer() {
    const data = await api("/api/subscription");
    if (!data.subscription || !Array.isArray(data.orders)) throw new Error("订阅信息暂时无法读取，请刷新重试。");
    state.summary = data.subscription; state.orders = data.orders;
    renderQuota(); renderOrders();
  }
  async function loadOperator() {
    try {
      const data = await api("/api/operator/subscription/orders");
      if (!Array.isArray(data.orders)) throw new Error("核款列表暂时无法读取，请刷新重试。");
      state.operatorOrders = data.orders;
      for (const id of state.drafts.keys()) if (!data.orders.some(order => order.id === id && order.status === "pending")) state.drafts.delete(id);
      $("operator-error").hidden = true;
      renderOperatorOrders();
    } catch (error) {
      $("operator-error").textContent = error.message;
      $("operator-error").hidden = false;
      throw error;
    }
  }
  async function refreshAfterSave() {
    try {
      await loadCustomer();
      if (state.session.user.role === "operator") await loadOperator();
    } catch (_) { notify("操作已保存，但最新状态暂时未能读取。请点击刷新核对结果，无需重复提交。", true); }
  }
  $("plans-list").addEventListener("click", event => {
    const button = event.target.closest("[data-plan]");
    if (!button || state.busy || !canRequest()) return;
    const plan = state.catalog.plans.find(item => item.id === button.dataset.plan);
    if (!plan) return;
    state.selected = plan.id;
    $("request-summary").textContent = `${plan.name} · ¥${money(plan.price_fen)} · ${plan.duration_days} 天 · ${planDescription(plan)}。首次开通从到账确认后计时；有效期内续开，额度合并、期限顺延。`;
    $("request-panel").hidden = false;
    updateControls();
    $("request-title").focus({preventScroll: true});
    $("payment-title").scrollIntoView({block: "start", behavior: window.matchMedia("(prefers-reduced-motion: reduce)").matches ? "auto" : "smooth"});
  });
  $("request-cancel").addEventListener("click", () => {
    const selected = state.selected;
    state.selected = null; $("request-panel").hidden = true; updateControls();
    Array.from(document.querySelectorAll("[data-plan]")).find(button => button.dataset.plan === selected)?.focus();
  });
  $("subscription-request-form").addEventListener("submit", event => {
    event.preventDefault();
    if (!canRequest() || !state.selected) return;
    run(async () => {
      const data = await post("/api/subscription/orders", {plan_id: state.selected});
      state.selected = null; $("request-panel").hidden = true;
      if (data.order) {state.orders = [data.order, ...state.orders.filter(order => order.id !== data.order.id)]; renderOrders();}
      notify(`开通申请已提交${data.order?.id ? `，编号 ${data.order.id}` : ""}。请联系运营者核对付款信息；实际到账核实后才会开通。`);
      await refreshAfterSave();
      $("history-section").scrollIntoView({block: "start"});
    });
  });
  $("operator-orders").addEventListener("input", event => {
    const input = event.target, form = input.closest("form[data-order]");
    if (!form || !input.name) return;
    const draft = state.drafts.get(form.dataset.order) || {};
    draft[input.name] = input.type === "checkbox" ? input.checked : input.value;
    state.drafts.set(form.dataset.order, draft);
  });
  $("operator-orders").addEventListener("submit", event => {
    event.preventDefault();
    const form = event.target;
    if (!form.matches("form[data-order]") || !form.reportValidity()) return;
    run(async () => {
      const id = form.dataset.order, action = form.dataset.action;
      const order = state.operatorOrders.find(item => item.id === id);
      if (!order || order.status !== "pending") throw new Error("申请状态已变化，请刷新核款列表。");
      let body;
      if (action === "confirm") {
        const raw = form.elements.received_amount.value.trim();
        if (!/^[0-9]+(?:\.[0-9]{1,2})?$/.test(raw)) throw new Error("请输入有效的实际到账金额，最多两位小数。");
        const [yuan, decimals = ""] = raw.split(".");
        const amount = Number(yuan) * 100 + Number(decimals.padEnd(2, "0"));
        if (!Number.isSafeInteger(amount) || amount !== order.plan.price_fen) throw new Error(`实收金额须与本申请应付金额 ¥${money(order.plan.price_fen)} 一致。请核对实际到账记录。`);
        const reference = form.elements.payment_reference.value.trim();
        if (reference.length < 3) throw new Error("请填写可回查的真实交易参考号，至少 3 个字符。");
        if (!form.elements.received_confirmed.checked) throw new Error("请先核实实际到账并勾选确认。");
        body = {payment_reference: reference, received_amount_fen: amount, note: form.elements.receipt_note.value.trim(), received_confirmed: true};
      } else {
        const note = form.elements.reject_note.value.trim();
        if (note.length < 2) throw new Error("请填写具体的未开通原因。");
        body = {note};
      }
      const data = await post(`/api/operator/subscription/orders/${encodeURIComponent(id)}/${action}`, body);
      state.drafts.delete(id);
      if (data.order) state.operatorOrders = state.operatorOrders.map(item => item.id === id ? data.order : item);
      renderOperatorOrders();
      notify(action === "confirm" ? "已确认实际到账并开通套餐，核款记录已保存。" : "本次申请未开通，处理原因已保存并向用户显示。");
      await refreshAfterSave();
    });
  });
  $("operator-filter").addEventListener("change", renderOperatorOrders);
  $("refresh-subscription").addEventListener("click", () => run(loadCustomer));
  $("refresh-operator").addEventListener("click", () => run(loadOperator));
  window.addEventListener("beforeunload", event => {
    if (state.drafts.size) {event.preventDefault(); event.returnValue = "";}
  });
  async function start() {
    const results = await Promise.allSettled([api("/api/session", {allowGuest: true}), api("/api/subscription/plans")]);
    if (results[0].status === "rejected") throw results[0].reason;
    state.session = results[0].value;
    if (results[1].status === "rejected") throw results[1].reason;
    state.catalog = results[1].value;
    if (!state.session) {
      $("quota-panel").hidden = true; $("guest-panel").hidden = false;
      $("account-link").href = "/login"; $("account-link").textContent = "登录账户";
    } else {
      $("history-section").hidden = false;
      $("operator-link").hidden = state.session.user.role !== "operator";
      if (state.session.user.role === "operator") $("operator-panel").hidden = false;
    }
    state.ready = true;
    renderPlans();
    if (state.session) {
      const loads = [loadCustomer()];
      if (state.session.user.role === "operator") loads.push(loadOperator());
      const outcomes = await Promise.allSettled(loads);
      const failure = outcomes.find(result => result.status === "rejected");
      if (failure) throw failure.reason;
    }
  }
  start().catch(error => {
    $("quota-panel").setAttribute("aria-busy", "false");
    $("plans-list").setAttribute("aria-busy", "false");
    if (!state.summary) {
      $("quota-account").textContent = "暂时无法读取账户额度";
      $("quota-detail").textContent = "请刷新页面重试";
      $("quota-expiry").textContent = "以成功读取的账户信息为准";
      $("subscription-state").textContent = "读取失败";
    }
    if (!state.catalog) {
      $("plans-list").innerHTML = '<p class="subscription-empty">套餐暂时无法读取，请刷新页面重试。</p>';
      $("payment-contact").textContent = "尚未读取到有效的开通联系渠道。";
    }
    notify(error.message || "订阅信息暂时无法读取，请刷新页面重试。", true);
    updateControls();
  });
})();
