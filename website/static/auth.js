"use strict";
(() => {
  const form = document.getElementById("auth-form");
  const username = document.getElementById("username");
  const password = document.getElementById("password");
  const displayName = document.getElementById("display-name");
  const error = document.getElementById("auth-error");
  const status = document.getElementById("auth-status");
  const submit = document.getElementById("auth-submit");
  const loginTab = document.getElementById("login-tab");
  const registerTab = document.getElementById("register-tab");
  let mode = new URLSearchParams(window.location.search).get("mode") === "register" ? "register" : "login";
  let busy = false;
  let emailEnabled = false;
  let resetChallenge = null;
  let sendUntil = 0;
  const resetForm = document.getElementById("reset-form");
  const resetEmail = document.getElementById("reset-email");
  const resetStatus = document.getElementById("reset-status");
  const resetSend = document.getElementById("reset-send");
  const resetSubmit = document.getElementById("reset-submit");

  function refreshResetButtons() {
    const seconds = Math.max(0, Math.ceil((sendUntil - Date.now()) / 1000));
    resetSend.disabled = busy || !emailEnabled || seconds > 0;
    resetSend.textContent = seconds > 0 ? `${seconds} 秒后重发` : "发送验证码";
    resetSubmit.disabled = busy || !emailEnabled || !resetChallenge;
  }
  setInterval(refreshResetButtons, 1000);
  async function post(path, body) {
    const response = await fetch(path, {method: "POST", credentials: "same-origin", cache: "no-store", headers: {"Content-Type": "application/json"}, body: JSON.stringify(body)});
    const data = await response.json().catch(() => ({}));
    if (!response.ok) {
      if (response.status === 429) sendUntil = Date.now() + Math.max(60, Number(response.headers.get("Retry-After")) || 60) * 1000;
      throw new Error(typeof data.error === "string" ? data.error : data.error?.message || data.message || "请求未完成，请稍后重试。");
    }
    return data;
  }
  function validResetEmail() {
    resetEmail.value = resetEmail.value.trim();
    if (!resetEmail.value || !resetEmail.checkValidity()) {
      showError("请填写有效的已绑定邮箱。", resetEmail);
      return false;
    }
    return true;
  }
  function setBusy(value) {
    busy = value;
    [submit, loginTab, registerTab, document.getElementById("forgot-password"), document.getElementById("back-to-login")].forEach(button => button.disabled = value);
    resetForm.querySelectorAll("input").forEach(input => input.readOnly = value);
    resetForm.setAttribute("aria-busy", String(value));
    refreshResetButtons();
  }

  function setMode(nextMode) {
    if (busy) return;
    mode = nextMode;
    const register = mode === "register";
    const reset = mode === "reset";
    form.hidden = reset;
    resetForm.hidden = !reset;
    document.getElementById("forgot-password").hidden = reset || register;
    loginTab.classList.toggle("active", !register && !reset);
    registerTab.classList.toggle("active", register);
    loginTab.setAttribute("aria-selected", String(!register && !reset));
    registerTab.setAttribute("aria-selected", String(register));
    loginTab.tabIndex = register ? -1 : 0;
    registerTab.tabIndex = register ? 0 : -1;
    document.getElementById("auth-panel").setAttribute("role", reset ? "region" : "tabpanel");
    document.getElementById("auth-panel").setAttribute("aria-labelledby", reset ? "auth-heading" : register ? "register-tab" : "login-tab");
    document.getElementById("display-name-field").hidden = !register;
    document.getElementById("register-note").hidden = !register;
    document.getElementById("auth-heading").textContent = reset ? "找回你的账户。" : register ? "为你的论文，开一张核验桌。" : "继续你的核验。";
    document.getElementById("auth-description").textContent = reset ? "用已验证的邮箱接收验证码，再设置新密码。" : register ? "创建网站账户，准备论文资料并提交核验订单。" : "登录后，查看自己的订单与核验记录。";
    password.autocomplete = register ? "new-password" : "current-password";
    submit.textContent = register ? "创建账户并进入 ↗" : "登录工作台 ↗";
    error.hidden = true;
    status.textContent = "";
    document.title = reset ? "找回密码 — 知据" : register ? "创建账户 — 知据" : "登录工作台 — 知据";
    const nextURL = new URL(window.location.href);
    if (register || reset) nextURL.searchParams.set("mode", mode);
    else nextURL.searchParams.delete("mode");
    window.history.replaceState(null, "", nextURL.pathname + nextURL.search);
  }
  function showError(message, field) {
    error.textContent = message;
    error.hidden = false;
    if (field) field.focus();
  }
  loginTab.addEventListener("click", () => setMode("login"));
  registerTab.addEventListener("click", () => setMode("register"));
  document.getElementById("forgot-password").addEventListener("click", () => setMode("reset"));
  document.getElementById("back-to-login").addEventListener("click", () => setMode("login"));
  resetEmail.addEventListener("input", () => { resetChallenge = null; document.getElementById("reset-code").value = ""; resetStatus.textContent = ""; refreshResetButtons(); });
  resetSend.addEventListener("click", async () => {
    if (busy || !emailEnabled || sendUntil > Date.now()) return;
    error.hidden = true;
    if (!validResetEmail()) return;
    setBusy(true);
    resetChallenge = null;
    resetStatus.textContent = "正在请求验证码…";
    try {
      const data = await post("/api/auth/password/request", {email: resetEmail.value});
      if (!data.challenge_id) throw new Error("验证码请求未完成，请稍后重试。");
      resetChallenge = {id: data.challenge_id, email: resetEmail.value};
      document.getElementById("reset-code").value = "";
      sendUntil = Date.now() + Math.max(60, Number(data.retry_after) || 60) * 1000;
      resetStatus.textContent = data.message || "如果该邮箱已绑定账户，将收到验证码。请检查收件箱及垃圾邮件。";
    } catch (err) { showError(err instanceof TypeError ? "暂时无法连接网站，请检查网络后重试。" : err.message); resetStatus.textContent = ""; }
    finally { setBusy(false); }
  });
  resetForm.addEventListener("submit", async event => {
    event.preventDefault();
    if (busy || !emailEnabled) return;
    error.hidden = true;
    if (!validResetEmail()) return;
    if (!resetChallenge || resetChallenge.email !== resetEmail.value) { showError("请先为这个邮箱请求验证码。"); return; }
    const code = document.getElementById("reset-code");
    const newPassword = document.getElementById("reset-password");
    const confirmation = document.getElementById("reset-confirm");
    if (!/^\d{6}$/.test(code.value.trim())) { showError("请输入邮件中的 6 位数字验证码。", code); return; }
    if (Array.from(newPassword.value).length < 10 || Array.from(newPassword.value).length > 128) { showError("新密码长度需要在 10–128 个字符之间。", newPassword); return; }
    if (newPassword.value !== confirmation.value) { showError("两次输入的新密码不一致。", confirmation); return; }
    setBusy(true);
    resetStatus.textContent = "正在核对验证码并重设密码…";
    try {
      await post("/api/auth/password/reset", {email: resetEmail.value, code: code.value.trim(), challenge_id: resetChallenge.id, new_password: newPassword.value});
      resetForm.reset(); resetChallenge = null; password.value = "";
      setBusy(false); setMode("login");
      status.textContent = "密码已重设，请用新密码登录。其他设备上的登录也已退出。";
      username.focus();
    } catch (err) { showError(err instanceof TypeError ? "暂时无法连接网站，请检查网络后重试。" : err.message); resetStatus.textContent = ""; }
    finally { setBusy(false); }
  });
  [loginTab, registerTab].forEach(tab => tab.addEventListener("keydown", event => {
    if (event.key === "ArrowLeft" || event.key === "ArrowRight") {
      event.preventDefault();
      setMode(mode === "login" ? "register" : "login");
      (mode === "login" ? loginTab : registerTab).focus();
    }
  }));
  document.getElementById("toggle-password").addEventListener("click", event => {
    const visible = password.type === "password";
    password.type = visible ? "text" : "password";
    event.currentTarget.textContent = visible ? "隐藏" : "显示";
    event.currentTarget.setAttribute("aria-label", visible ? "隐藏密码" : "显示密码");
    event.currentTarget.setAttribute("aria-pressed", String(visible));
  });
  form.addEventListener("submit", async event => {
    event.preventDefault();
    if (busy) return;
    error.hidden = true;
    username.value = username.value.trim();
    if (!/^[A-Za-z0-9_-]{3,40}$/.test(username.value)) {
      showError("用户名需为 3–40 个英文字母、数字、下划线或短横线。", username); return;
    }
    const passwordLength = Array.from(password.value).length;
    if (passwordLength < 10 || passwordLength > 128) {
      showError("密码长度需要在 10–128 个字符之间。", password); return;
    }
    if (Array.from(displayName.value.trim()).length > 60) {
      showError("显示名称请控制在 60 个字符以内。", displayName); return;
    }
    busy = true;
    submit.disabled = true;
    loginTab.disabled = true;
    registerTab.disabled = true;
    form.setAttribute("aria-busy", "true");
    status.textContent = mode === "register" ? "正在创建账户…" : "正在登录…";
    try {
      const body = {username: username.value, password: password.value};
      if (mode === "register") body.display_name = displayName.value.trim();
      const response = await fetch(`/api/auth/${mode}`, {
        method: "POST", credentials: "same-origin", cache: "no-store",
        headers: {"Content-Type": "application/json"}, body: JSON.stringify(body)
      });
      const data = await response.json().catch(() => ({}));
      if (!response.ok) {
        const message = typeof data.error === "string" ? data.error : typeof data.error?.message === "string" ? data.error.message : typeof data.message === "string" ? data.message : response.status === 429 ? "尝试次数较多，请稍后再试。" : mode === "register" ? "账户创建失败，请检查信息后重试。" : "登录失败，请检查用户名和密码。";
        throw new Error(message);
      }
      if (!data.user) throw new Error("服务没有返回账户信息，请重试。");
      password.value = "";
      status.textContent = mode === "register" ? "账户已创建，接下来可以绑定邮箱。" : "登录成功，正在进入订单工作台…";
      window.location.assign(mode === "register" ? "/account?welcome=1" : data.user.role === "operator" ? "/operator" : "/orders");
    } catch (err) {
      showError(err instanceof TypeError ? "暂时无法连接网站，请检查网络后重试。" : err.message || "请求失败，请稍后重试。");
      status.textContent = "";
    } finally {
      busy = false;
      submit.disabled = false;
      loginTab.disabled = false;
      registerTab.disabled = false;
      form.removeAttribute("aria-busy");
    }
  });
  if (new URLSearchParams(window.location.search).get("mode") === "reset") mode = "reset";
  setMode(mode);
  if (new URLSearchParams(window.location.search).get("password") === "changed") status.textContent = "密码已修改，请用新密码重新登录。其他设备上的登录也已退出。";
  fetch("/api/auth/capabilities", {credentials: "same-origin", cache: "no-store"})
    .then(async response => { if (!response.ok) throw new Error(); return response.json(); })
    .then(data => {
      emailEnabled = data.email_enabled === true;
      document.getElementById("reset-unavailable").hidden = emailEnabled;
      document.getElementById("reset-unavailable").textContent = "邮箱验证暂未开通，暂时无法通过邮箱找回密码。";
      if (!emailEnabled) document.getElementById("register-note").textContent = "邮箱验证暂未开通。请先保存好用户名和密码，开通后可在账户安全中绑定邮箱。";
      refreshResetButtons();
    })
    .catch(() => { document.getElementById("reset-unavailable").textContent = "暂时无法检查邮箱验证服务，请刷新页面后重试。"; refreshResetButtons(); });
  fetch("/api/session", {credentials: "same-origin", cache: "no-store"})
    .then(response => response.ok ? response.json() : null)
    .then(session => { if (session && session.user && !busy) window.location.replace(session.user.role === "operator" ? "/operator" : "/orders"); })
    .catch(() => {});
})();
