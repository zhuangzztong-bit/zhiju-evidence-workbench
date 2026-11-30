"use strict";
(() => {
  const $ = id => document.getElementById(id);
  const state = {session: null, emailEnabled: false, busy: false, binding: null, password: null, bindingUntil: 0, passwordUntil: 0};
  const errorBox = $("account-error");
  function showError(error) {
    errorBox.textContent = error instanceof TypeError ? "暂时无法连接网站，请检查网络后重试。" : error.message || "操作未完成，请稍后重试。";
    errorBox.hidden = false;
  }
  function clearMessages() { errorBox.hidden = true; $("account-success").hidden = true; }
  function validPassword(input) {
    const length = Array.from(input.value).length;
    if (length >= 10 && length <= 128) return true;
    showError(new Error("密码长度需要在 10–128 个字符之间。")); input.focus(); return false;
  }
  function validCode(input) {
    if (/^\d{6}$/.test(input.value.trim())) return true;
    showError(new Error("请输入邮件中的 6 位数字验证码。")); input.focus(); return false;
  }
  async function api(path, options = {}) {
    const headers = new Headers(options.headers || {});
    if (options.method === "POST") {
      if (!state.session?.csrf_token) throw new Error("登录状态无效，请重新登录。");
      headers.set("X-CSRF-Token", state.session.csrf_token);
      headers.set("Content-Type", "application/json");
    }
    const response = await fetch(path, {...options, headers, credentials: "same-origin", cache: "no-store"});
    const data = await response.json().catch(() => ({}));
    if (response.status === 401) { window.location.assign("/login"); throw new Error("登录已过期，请重新登录。"); }
    if (!response.ok) {
      const error = new Error(typeof data.error === "string" ? data.error : data.error?.message || data.message || "操作未完成，请稍后重试。");
      if (response.status === 429) error.retryAfter = Math.max(60, Number(response.headers.get("Retry-After")) || 60);
      throw error;
    }
    return data;
  }
  const post = (path, body) => api(path, {method: "POST", body: JSON.stringify(body)});
  function refreshButtons() {
    ["binding", "password"].forEach(kind => {
      const seconds = Math.max(0, Math.ceil((state[`${kind}Until`] - Date.now()) / 1000));
      $(`${kind}-send`).disabled = state.busy || !state.session || !state.emailEnabled || seconds > 0;
      $(`${kind}-send`).textContent = seconds > 0 ? `${seconds} 秒后重发` : "发送验证码";
      $(`${kind}-submit`).disabled = state.busy || !state.session || !state.emailEnabled || !state[kind];
    });
    $("account-signout").disabled = state.busy || !state.session;
  }
  function setBusy(value) {
    state.busy = value;
    ["binding-form", "password-form"].forEach(id => { $(id).setAttribute("aria-busy", String(value)); $(id).querySelectorAll("input").forEach(input => input.readOnly = value); });
    refreshButtons();
  }
  function renderAccount() {
    const user = state.session.user;
    const verified = user.email_verified === true && Boolean(user.email);
    $("account-username").textContent = user.username;
    $("account-email").textContent = verified ? user.email : "尚未绑定";
    $("email-status").textContent = verified ? "已验证" : "待验证";
    $("email-status").className = verified ? "verified-text" : "amber-text";
    $("operator-link").hidden = user.role !== "operator";
    $("binding-card").hidden = verified;
    $("password-card").hidden = !verified;
    $("bind-first-note").hidden = verified;
    refreshButtons();
  }
  async function sendCode(kind) {
    if (state.busy || !state.emailEnabled || state[`${kind}Until`] > Date.now()) return;
    clearMessages();
    const password = kind === "binding" ? $("binding-password") : $("current-password");
    if (!validPassword(password)) return;
    const body = {current_password: password.value};
    if (kind === "binding") {
      $("binding-email").value = $("binding-email").value.trim();
      if (!$("binding-email").value || !$("binding-email").checkValidity()) { showError(new Error("请填写有效的邮箱地址。")); $("binding-email").focus(); return; }
      body.email = $("binding-email").value;
    }
    state[kind] = null;
    setBusy(true);
    $(`${kind}-status`).textContent = "正在发送验证码…";
    try {
      const data = await post(kind === "binding" ? "/api/account/email/request" : "/api/account/password/request", body);
      if (!data.challenge_id) throw new Error("验证码请求未完成，请稍后重试。");
      state[kind] = {id: data.challenge_id, email: body.email};
      $(`${kind}-code`).value = "";
      state[`${kind}Until`] = Date.now() + Math.max(60, Number(data.retry_after) || 60) * 1000;
      $(`${kind}-status`).textContent = data.message || "验证码已发送，请检查收件箱及垃圾邮件。";
    } catch (error) {
      if (error.retryAfter) state[`${kind}Until`] = Date.now() + error.retryAfter * 1000;
      showError(error); $(`${kind}-status`).textContent = "";
    } finally { setBusy(false); }
  }
  $("binding-send").addEventListener("click", () => sendCode("binding"));
  $("password-send").addEventListener("click", () => sendCode("password"));
  function invalidate(kind) { state[kind] = null; $(`${kind}-code`).value = ""; $(`${kind}-status`).textContent = ""; refreshButtons(); }
  $("binding-email").addEventListener("input", () => invalidate("binding"));
  $("binding-password").addEventListener("input", () => invalidate("binding"));
  $("current-password").addEventListener("input", () => invalidate("password"));
  $("binding-form").addEventListener("submit", async event => {
    event.preventDefault();
    if (state.busy || !state.emailEnabled) return;
    clearMessages();
    if (!state.binding || state.binding.email !== $("binding-email").value.trim()) { showError(new Error("请先为这个邮箱发送验证码。")); return; }
    if (!validPassword($("binding-password")) || !validCode($("binding-code"))) return;
    setBusy(true);
    try {
      const data = await post("/api/account/email/confirm", {email: $("binding-email").value.trim(), current_password: $("binding-password").value, code: $("binding-code").value.trim(), challenge_id: state.binding.id});
      if (!data.user?.email_verified || !data.user.email) throw new Error("未能确认邮箱绑定状态，请刷新页面核对。");
      state.session.user = data.user;
      $("binding-form").reset(); state.binding = null; $("welcome-message").hidden = true;
      renderAccount();
      $("account-success").textContent = "邮箱已验证并绑定。现在可以修改密码，也可以通过邮箱找回账户。";
      $("account-success").hidden = false;
    } catch (error) { showError(error); }
    finally { setBusy(false); }
  });
  $("password-form").addEventListener("submit", async event => {
    event.preventDefault();
    if (state.busy || !state.emailEnabled) return;
    clearMessages();
    if (!state.password) { showError(new Error("请先发送邮箱验证码。")); return; }
    if (!validPassword($("current-password")) || !validPassword($("new-password")) || !validCode($("password-code"))) return;
    if ($("new-password").value !== $("confirm-password").value) { showError(new Error("两次输入的新密码不一致。")); $("confirm-password").focus(); return; }
    setBusy(true);
    try {
      await post("/api/account/password/confirm", {current_password: $("current-password").value, new_password: $("new-password").value, code: $("password-code").value.trim(), challenge_id: state.password.id});
      $("password-form").reset(); state.password = null; state.session = null;
      $("account-success").textContent = "密码已修改，正在返回登录页…"; $("account-success").hidden = false;
      window.location.assign("/login?password=changed");
    } catch (error) { showError(error); }
    finally { setBusy(false); }
  });
  $("account-signout").addEventListener("click", async () => {
    if (state.busy || !state.session) return;
    clearMessages(); setBusy(true);
    try { await post("/api/auth/logout", {}); state.session = null; window.location.assign("/login"); }
    catch (error) { showError(error); }
    finally { setBusy(false); }
  });
  setInterval(refreshButtons, 1000);
  $("welcome-message").hidden = new URLSearchParams(window.location.search).get("welcome") !== "1";
  Promise.all([api("/api/session"), api("/api/auth/capabilities")]).then(([session, capabilities]) => {
    if (!session.user || !session.csrf_token) throw new Error("登录状态无效，请重新登录。");
    state.session = session;
    state.emailEnabled = capabilities.email_enabled === true;
    $("email-unavailable").hidden = state.emailEnabled;
    $("email-unavailable").textContent = "邮箱验证暂未开通，暂时无法绑定邮箱或通过邮箱修改密码。你可以继续使用论文和订单功能。";
    renderAccount();
  }).catch(error => { $("email-unavailable").textContent = "暂时无法读取账户安全设置，请刷新页面重试。"; showError(error); });
})();
