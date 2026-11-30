"use strict";
(() => {
  const buttons = Array.from(document.querySelectorAll("[data-example]"));
  buttons.forEach(button => {
    button.addEventListener("click", () => {
      const selection = button.dataset.example;
      buttons.forEach(item => {
        const active = item === button;
        item.classList.toggle("active", active);
        item.setAttribute("aria-pressed", String(active));
      });
      document.querySelectorAll("[data-example-panel]").forEach(panel => {
        panel.hidden = panel.dataset.examplePanel !== selection;
      });
    });
  });
  fetch("/api/session", {credentials: "same-origin", cache: "no-store"})
    .then(response => response.ok ? response.json() : null)
    .then(session => {
      if (!session || !session.user) return;
      document.querySelectorAll(".account-link").forEach(link => {
        link.href = session.user.role === "operator" ? "/operator" : "/orders";
        link.textContent = session.user.role === "operator" ? "进入运营工作台 ↗" : "查看我的订单 ↗";
      });
    }).catch(() => { /* Public pages remain usable if the service is offline. */ });
})();
