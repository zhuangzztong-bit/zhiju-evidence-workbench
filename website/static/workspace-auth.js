"use strict";
(() => {
  const originalFetch = window.fetch.bind(window);
  let redirecting = false;
  function redirectToLogin() {
    if (redirecting) return;
    redirecting = true;
    window.location.replace("/login");
  }
  const sessionPromise = originalFetch("/api/session", {credentials: "same-origin", cache: "no-store"})
    .then(async response => {
      if (response.status === 401) { redirectToLogin(); throw new Error("请先登录。"); }
      if (!response.ok) throw new Error("无法读取登录状态，请刷新页面重试。");
      const session = await response.json();
      if (!session.user || !session.csrf_token) throw new Error("登录状态无效，请重新登录。");
      return session;
    });
  // Install before workbench.js; all protected mutations wait for the session token.
  window.fetch = async function (input, options) {
    const rawURL = input instanceof Request ? input.url : String(input);
    const url = new URL(rawURL, window.location.href);
    if (url.origin !== window.location.origin || !url.pathname.startsWith("/api/")) {
      return originalFetch(input, options);
    }
    const session = await sessionPromise;
    const nextOptions = {...options};
    const method = String(nextOptions.method || (input instanceof Request ? input.method : "GET")).toUpperCase();
    const headers = new Headers(nextOptions.headers || (input instanceof Request ? input.headers : undefined));
    if (!["GET", "HEAD", "OPTIONS"].includes(method)) headers.set("X-CSRF-Token", session.csrf_token);
    nextOptions.headers = headers;
    nextOptions.credentials = "same-origin";
    const response = await originalFetch(input, nextOptions);
    if (response.status === 401) redirectToLogin();
    return response;
  };
  const style = document.createElement("style");
  style.textContent = "#zotero-import{display:none!important}.site-account-actions{display:flex;align-items:center;gap:12px}.site-signout{font:inherit;font-size:11px;border:1px solid #cdd5c7;background:transparent;color:inherit;padding:6px 10px;cursor:pointer}.site-signout:focus-visible{outline:2px solid #285c4b;outline-offset:3px}.site-home-link{font-size:11px;color:inherit;text-decoration:none}.site-home-link:hover{text-decoration:underline}@media(max-width:600px){.site-account-actions{gap:7px;flex-wrap:wrap;justify-content:flex-end}.site-account-actions .local-badge{font-size:9px;max-width:180px;overflow-wrap:anywhere}.site-home-link{display:none}.site-signout{font-size:10px;padding:4px 7px}}";
  document.head.append(style);
  function decorate(session) {
    async function betaPost(path, payload) {
      const result = await originalFetch(path, {method:"POST", credentials:"same-origin",headers:{"Content-Type":"application/json","X-CSRF-Token":session.csrf_token},body:JSON.stringify(payload)});
      const data = await result.json();
      if (!result.ok) throw new Error(data.error || "反馈未能保存，请重试。");
      return data;
    }
    window.zhijuSendFeedback = payload => betaPost("/api/beta/feedback",payload);
    document.addEventListener("zhiju:quote-copied", event => {
      if (!document.documentElement.dataset.reviewOrder) betaPost("/api/beta/events",{event:"quote_copied",...event.detail}).catch(() => {});
    });

    const reviewOrder = document.documentElement.dataset.reviewOrder;
    const badge = document.querySelector(".local-badge");
    if (badge) badge.textContent = `${reviewOrder ? "订单人工核验" : "论文工作台"} · ${session.user.display_name || session.user.username}`;
    const label = document.querySelector(".workspace-label");
    if (label) label.textContent = reviewOrder ? "订单核验工作台" : "我的论文工作空间";
    if (reviewOrder) {
      ["new-job", "welcome-create", "add-files", "create-form", "upload-form"].forEach(id => {
        const element = document.getElementById(id);
        if (element) element.hidden = true;
      });
      const orderStatus = document.documentElement.dataset.orderStatus;
      if (orderStatus !== "in_progress") {
        const statusLabels = {submitted: "等待接单", awaiting_materials: "等待补充材料", delivered: "报告已交付", completed: "已确认完成", cancelled: "已取消"};
        const banner = document.createElement("div");
        banner.id = "site-order-status";
        banner.className = "notification";
        banner.setAttribute("role", "status");
        banner.textContent = `订单当前为“${statusLabels[orderStatus] || "待确认状态"}”，运行与保存暂不可用。可查看现有记录；请返回订单页面处理状态。`;
        const notice = document.getElementById("notification");
        if (notice) notice.before(banner);
        const saveSelector = '#run-job, #evidence-form button[type="submit"], #review-form button[type="submit"], .mapping-form button[type="submit"]';
        function restrictSaving() {
          document.querySelectorAll(saveSelector).forEach(button => {
            if (!button.disabled) button.disabled = true;
            if (button.title !== "当前订单状态暂不可保存") button.title = "当前订单状态暂不可保存";
          });
        }
        restrictSaving();
        if (typeof MutationObserver !== "undefined") {
          const savingObserver = new MutationObserver(restrictSaving);
          const workspace = document.getElementById("job-workspace");
          if (workspace) savingObserver.observe(workspace, {childList: true, subtree: true, attributes: true, attributeFilter: ["disabled"]});
        }
        document.addEventListener("submit", event => {
          if (event.target.matches("#evidence-form, #review-form, .mapping-form")) {
            event.preventDefault();
            event.stopImmediatePropagation();
          }
        }, true);
      }
    }
    const importButton = document.getElementById("zotero-import");
    if (importButton) importButton.hidden = true;
    const welcomeImport = document.querySelector(".welcome-steps article:first-child p");
    if (welcomeImport) welcomeImport.textContent = "上传 Word 论文与来源 PDF，读取脚注并保留原始文件。资料存入当前账户。";
    const storageNote = document.querySelector(".sidebar-footer small");
    if (storageNote) storageNote.textContent = reviewOrder ? "本轮订单材料副本 · 交付报告另存快照" : "当前账户的文件与核验记录单独保存";
    ["create-form", "upload-form"].forEach(formId => {
      const form = document.getElementById(formId);
      if (!form) return;
      const limits = document.createElement("p");
      limits.className = "muted";
      limits.style.fontSize = "12px";
      limits.id = `site-${formId}-limits`;
      limits.textContent = "上传及额度限制请查看订阅页；账户资料总量不超过 1 GB。";
      originalFetch("/api/subscription/plans",{credentials:"same-origin"}).then(r=>r.json()).then(catalog=>{
        const cap=catalog.service_limits;
        if(cap) limits.textContent=`PDF不超过 ${cap.max_pdf_mb || cap.max_file_mb} MB，Word不超过 ${cap.max_file_mb} MB；账户资料合计 ${cap.account_storage_mb / 1024} GB。PDF与引文查找额度见订阅页，相同引文重复查看不扣次。`;
      }).catch(()=>{});
      const footer = form.querySelector(".dialog-footer");
      form.insertBefore(limits, footer);
      const input = form.querySelector('input[type="file"]');
      if (input) input.setAttribute("aria-describedby", limits.id);
    });
    function refreshWebsiteCopy() {
      const emptyFiles = document.querySelector("#sources-panel .files-summary");
      if (emptyFiles && emptyFiles.textContent.includes("读取本机 Zotero")) {
        emptyFiles.textContent = "尚未导入文件。请上传 Word 论文与来源 PDF，文件将保存至当前账户。";
      }
      const notification = document.getElementById("notification");
      if (notification) Array.from(notification.childNodes).forEach(node => {
        if (node.nodeType !== 3) return;
        const updated = node.nodeValue.replace("无法读取本地工作台", "无法读取工作台").replace("请检查本地服务是否正常运行", "请确认网站服务正在运行");
        if (updated !== node.nodeValue) node.nodeValue = updated;
      });
    }
    refreshWebsiteCopy();
    if (typeof MutationObserver !== "undefined") {
      const copyObserver = new MutationObserver(refreshWebsiteCopy);
      ["sources-panel", "notification"].forEach(id => {
        const panel = document.getElementById(id);
        if (panel) copyObserver.observe(panel, {childList: true, subtree: true, characterData: true});
      });
    }
    const brand = document.querySelector(".sidebar .brand");
    if (brand) { brand.href = "/"; brand.setAttribute("aria-label", "返回知据网站首页"); }
    const topbar = document.querySelector(".topbar");
    if (!topbar) return;
    const actions = document.createElement("div");
    actions.className = "site-account-actions";
    const home = document.createElement("a");
    home.href = "/"; home.className = "site-home-link"; home.textContent = "网站首页";
    actions.append(home);
    const orders = document.createElement("a");
    orders.className = "site-signout";
    orders.href = reviewOrder ? `/operator?order=${encodeURIComponent(reviewOrder)}` : "/orders";
    orders.textContent = reviewOrder ? "返回订单 / 交付报告" : "我的订单";
    actions.append(orders);
    const security = document.createElement("a");
    security.className = "site-signout";
    security.href = "/account";
    security.textContent = "账户安全";
    actions.append(security);
    const subscription = document.createElement("a");
    subscription.className = "site-signout";
    subscription.href = "/subscription";
    subscription.textContent = "订阅与额度";
    subscription.addEventListener("click",()=>{ betaPost("/api/beta/events",{event:"subscription_clicked"}).catch(()=>{}); });
    actions.append(subscription);
    if (session.user.role === "operator" && !reviewOrder) {
      const operator = document.createElement("a");
      operator.className = "site-home-link";
      operator.href = "/operator";
      operator.textContent = "运营工作台";
      actions.append(operator);
      const metrics = document.createElement("a");metrics.className="site-home-link";metrics.href="/operator/beta";metrics.textContent="Beta 数据";actions.append(metrics);
    }
    if (!reviewOrder) {
      const submit = document.createElement("a");
      submit.className = "site-signout";
      submit.id = "site-submit-order";
      submit.href = "/orders";
      submit.textContent = "提交人工核验 →";
      actions.append(submit);
    }
    if (badge) actions.append(badge);
    const logout = document.createElement("button");
    logout.type = "button"; logout.className = "site-signout"; logout.textContent = "退出登录";
    logout.addEventListener("click", async () => {
      logout.disabled = true;
      logout.textContent = "正在退出…";
      try {
        const response = await originalFetch("/api/auth/logout", {
          method: "POST", credentials: "same-origin",
          headers: {"X-CSRF-Token": session.csrf_token}
        });
        if (!response.ok && response.status !== 401) throw new Error("退出失败，请重试。");
        redirectToLogin();
      } catch (error) {
        logout.disabled = false; logout.textContent = "重试退出";
        const notification = document.getElementById("notification");
        if (notification) { notification.textContent = error.message || "网络异常，请重试。"; notification.hidden = false; }
      }
    });
    actions.append(logout); topbar.append(actions);
  }
  const ready = new Promise(resolve => {
    if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", resolve, {once: true});
    else resolve();
  });
  Promise.all([sessionPromise, ready]).then(([session]) => decorate(session)).catch(error => {
    ready.then(() => {
      const notification = document.getElementById("notification");
      if (notification) { notification.textContent = error.message; notification.hidden = false; }
    });
  });
})();
