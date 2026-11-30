"use strict";
(() => {
  const $ = id => document.getElementById(id);
  const esc = value => String(value ?? "").replace(/[&<>"']/g, ch => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[ch]));
  const number = n => Number.isFinite(n) ? n.toLocaleString("zh-CN") : "—";
  const percent = n => Number.isFinite(n) ? (n * 100).toFixed(1) + "%" : "尚无成熟样本";
  const card = (title, value, note) => `<article class="beta-card"><span>${esc(title)}</span><strong>${esc(value)}</strong><p>${esc(note)}</p></article>`;
  const stages = {registered:"注册",pdf_uploaded:"上传 PDF",lookup_completed:"完成引文查找",lookup_success:"找到 PDF 位置",quote_copied:"复制原文",quota_exhausted:"遇到额度不足",subscription_clicked:"点击订阅入口",subscription_requested:"提交订阅申请",subscription_activated:"实际到账后开通"};
  async function refresh() {
    $("refresh").disabled = true; $("error").hidden = true;
    try {
      const res = await fetch("/api/operator/beta/metrics", {credentials:"same-origin",cache:"no-store"});
      if (res.status === 401) {location.href = "/login";return;}
      const data = await res.json();
      if (!res.ok) throw new Error(data.error || "无法读取数据");
      const funnel = data.funnel || {}, receipts = data.receipt_ledger || {};
      $("highlights").innerHTML = card("观察到的注册账户",number(funnel.registered?.users),"仅统计接入记录后发生的注册，不补造历史用户行为。") + card("找到原文位置的账户",number(funnel.lookup_success?.users),"找到 PDF 位置，仍需确认印刷页、版本和语义。") + card("累计人工确认到账",Number.isFinite(receipts.confirmed_receipts_fen) ? "¥" + (receipts.confirmed_receipts_fen / 100).toFixed(2) : "—","来自收款账本，未减线下退款；不是月经常性收入（MRR）或利润。") + card("自动 AI 成本", "尚未接入", "当前网页没有自动 AI 问答；服务器、人工和运营成本另计。");
      $("funnel").innerHTML = Object.entries(stages).map(([key,label]) => { const row = funnel[key] || {};return `<tr><td>${esc(label)}</td><td>${number(row.users)}</td><td>${number(row.events)}</td><td>${row.client_reported ? "浏览器上报" : "服务端业务记录"}</td></tr>`; }).join("");
      const r = data.retention || {}, pay = data.exhausted_to_paid || {}, renewal = data.paid_retention_30d || {};
      $("cohorts").innerHTML = [7,30].map(day => {const row = r["day"+day] || {};return card("D"+day+" 返回使用率",percent(row.rate),`已达到观察期 ${number(row.eligible_users)} 人，返回使用 ${number(row.retained_users)} 人。`);}).join("") + card("免费额度耗尽 → 付费",percent(pay.rate),`成熟样本 ${number(pay.eligible_users)} 人，其中付费 ${number(pay.converted_users)} 人；全期观察到免费耗尽 ${number(pay.observed_exhausted_users)} 人。耗尽前已付费的用户不入分母。`) + card("Beta 次月续开率",percent(renewal.rate),`首次购买中国区 Beta 套餐满37天 ${number(renewal.eligible_users)} 人，其中观察期内再次到账 ${number(renewal.renewed_users)} 人；允许提前续开，不是自动订阅留存率。`);
      const q = data.lookup_quality || {}, f = data.feedback || {}, uploads = data.uploads || {};
      const samplePercent = value => Number.isFinite(value) ? (value * 100).toFixed(1) + "%" : "尚无样本";
      $("quality").innerHTML = card("找到 PDF 位置", number(q.found),`共完成 ${number(q.attempts)} 次查找；其中精确匹配 ${number(q.exact)} 次、印刷页确认 ${number(q.printed_confirmed)} 次。`)
        + card("物理页定位成功率",samplePercent(q.physical_page_found_rate),"分母是完成的查找次数；含近似匹配，不代表引文意思已核实。")
        + card("提出纠错的用户比例",samplePercent(f.lookup_user_correction_rate),`有定位记录的用户中 ${number(f.lookup_users_reporting_corrections)} 人提交页码或引文问题；这是反馈比例，不是确认错误率。`)
        + card("每位上传用户的 PDF 数",Number.isFinite(uploads.average_per_uploading_user) ? uploads.average_per_uploading_user.toFixed(1) : "尚无样本",`有上传记录 ${number(uploads.uploading_users)} 人，同一账户的相同内容文件去重。`)
        + card("反馈",number(f.events),"反馈不会自动改变核验结论。请结合原页与引文逐条检查。")
        + card("分析记录故障",number(data.dropped_events_this_process),"本次启动后未能写入的事件；非零时统计可能不完整。");
      $("raw").textContent = JSON.stringify(data,null,2);
      $("updated").textContent = "已刷新 · " + new Date().toLocaleString("zh-CN");
    } catch(error) {$("error").textContent=error.message;$("error").hidden=false;}
    finally {$("refresh").disabled=false;}
  }
  $("refresh").onclick=refresh;refresh();
})();
