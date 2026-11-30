"use strict";
(() => {
  const mounts = new WeakMap();
  const PAGE_SIZE = 10;
  const roles = {support:"支持", qualification:"限定条件", counter:"反证", background:"背景"};
  const statuses = {pending:"待复查", annotated:"已补注", replaced:"已替换依据", retained:"保留并说明"};
  const types = {
    retraction:"撤稿", correction:"更正", erratum:"勘误", corrigendum:"更正",
    "expression-of-concern":"关注声明", expression_of_concern:"关注声明",
    withdrawal:"撤回", reinstatement:"恢复", removal:"移除", addendum:"补充",
    "partial-retraction":"部分撤稿", "new-version":"新版本", clarification:"澄清"
  };
  const list = value => Array.isArray(value) ? value : [];
  const text = value => value == null ? "" : typeof value === "object" ? JSON.stringify(value) : String(value);
  const h = value => esc(text(value));
  const named = (map, value) => Object.hasOwn(map, value) ? map[value] : text(value);
  const count = value => Number.isSafeInteger(value) && value >= 0 ? value : "未提供";
  const saving = () => !!window.zhijuResearch?.isSaving?.();
  const route = suffix => jobURL("/research" + suffix);
  const option = (value, label, current) => `<option value="${h(value)}" ${value === current ? "selected" : ""}>${h(label)}</option>`;
  const recheck = value => value ? '<span class="badge pending">待重查（独立于处理状态）</span>' : "";

  // Never turn arbitrary metadata URLs into links, even when they look like DOI URLs.
  function officialURL(value) {
    if (typeof value !== "string" || !value.startsWith("https://doi.org/") || /[\s\u0000-\u001f\u007f\\]/.test(value)) return null;
    try {
      const url = new URL(value);
      if (url.protocol !== "https:" || url.hostname !== "doi.org" || url.port || url.username || url.password || url.search || url.hash) return null;
      const doi = decodeURIComponent(url.pathname.slice(1));
      if (!/^10\.\d{4,9}\/\S+$/.test(doi) || /[\u0000-\u001f\u007f\\]/.test(doi)) return null;
      return url.href;
    } catch { return null; }
  }

  function typeText(value) {
    const raw = text(value), label = named(types, raw.toLowerCase());
    return raw ? `${h(raw)}${label && label !== raw.toLowerCase() ? `（${h(label)}）` : ""}` : "类型未提供";
  }

  function queryHTML(view) {
    const q = view.query || {}, updates = list(view.updates), current = updates.filter(item => item.current !== false);
    let message, failed = false;
    if (q.status === "no_doi") message = "无 DOI：不能查询出版公告。仍可查看本地历史记录和已确认引用分项。";
    else if (q.status === "not_queried") message = "尚未查询：没有进行过公告查询，不能视为没有公告。点击联网查询才会访问外部服务。";
    else if (q.status === "success") {
      const latest = Array.isArray(q.last_success_update_ids) ? q.last_success_update_ids.length : current.length;
      message = latest === 0 ? "最近一次查询成功，未返回当前 DOI 的公告。这不证明论文没有问题，也不保证公告检索完整覆盖。" : `最近一次查询成功，返回 ${latest} 条公告；请逐条查看公告原文。`;
    } else if (q.status === "snapshot") {
      failed = true;
      const snap = q.snapshot || {}, live = q.live_error || q.error || {};
      message = `联网查询未成功（${text(live.kind || "未知")}：${text(live.message || "外部服务暂不可达")}）。下方内容来自本地保存的公开响应快照（采集于 ${text(snap.captured_at || "未记录")}，来源 ${text(snap.provider || "Crossref")} 公开接口），本次未联网验证，不能计为在线通过，也不能据此认定没有其他公告。`;
    } else {
      failed = true;
      const labels = {partial:"查询结果不完整", rate_limited:"查询受限流", timeout:"查询超时", unavailable:"公告服务暂不可用", busy:"公告服务繁忙", invalid_response:"公告响应无效"};
      message = `${named(labels, q.status) || "查询状态未知"}：不能据此认定没有公告。${updates.length ? "下方保留已有公告，不因本次查询失败而清空。" : "当前没有可展示的本地公告。"}`;
    }
    const snap = q.snapshot || {};
    const request = snap.request || {};
    return `<section aria-label="公告查询状态"><p class="${failed ? "research-warning" : "muted"}" role="${failed ? "alert" : "status"}">${h(message)}</p>
      <p>原始状态：${h(q.status || "未知")} · DOI：${h(view.doi || "无 DOI")}<br>最后成功：${h(q.last_success_at || "尚无成功记录")}<br>最后尝试：${h(q.last_attempt_at || "尚无尝试记录")}</p>
      ${q.snapshot ? `<p class="research-warning">本地公开响应快照：采集于 ${h(snap.captured_at || "未记录")} · 来源 ${h(snap.provider || "Crossref")} · 文件 ${h(snap.file || "未记录")}<br>采集请求：${h(request.url || "未记录")} ${h(request.params && request.params.filter ? request.params.filter : "")}</p>` : ""}
      ${q.error ? `<p class="research-warning" role="alert">${h(q.error.kind)}：${h(q.error.message || "查询未完成")}</p>` : ""}
      ${q.retry_at || q.error?.retry_at ? `<p>服务建议重试时间：${h(q.retry_at || q.error.retry_at)}（强制重查也不绕过限流）。</p>` : ""}
      <p>${q.cached ? "服务返回已缓存结果。" : ""}${q.cache_stale ? "缓存已过期，需作者显式联网重查。" : ""}本页读取仅访问本地缓存，不会自动联网。</p></section>`;
  }

  function noticeHTML(update, history = false) {
    if (!update) return '<p class="research-warning">对应公告不可用；不能据此重新判断。</p>';
    const url = officialURL(update.official_url);
    return `<div><p><strong>${typeText(update.raw_type)}</strong> · ${h(update.title || "公告未提供标题")}<br>日期：${h(update.date || "未提供")} · 公告版本 ${h(update.version)}</p>
      ${update.current === false ? '<p class="research-warning">历史 DOI 公告，不属于题录当前 DOI；保留记录供核对。</p>' : ""}
      <p>目标 DOI：${h(update.target_doi)}<br>公告 DOI：${h(update.notice_doi)}<br>来源：${h(list(update.sources).join("；") || "未提供")}</p>
      ${url ? `<a href="${h(url)}" target="_blank" rel="noopener noreferrer">通过 DOI 打开公告原文（新窗口）</a>` : '<p class="muted">未提供通过校验的 https://doi.org/ 公告链接。</p>'}
      ${history ? `<p>首次发现：${h(update.first_seen || "未提供")}<br>最后发现：${h(update.last_seen || "未提供")}</p><details><summary class="disclosure">公告历史 · ${list(update.history).length}</summary>${list(update.history).map(old => `<div class="research-evidence"><p>版本 ${h(old.version)} · ${h(old.updated_at || old.last_seen)}<br>${typeText(old.raw_type)} · ${h(old.title)}<br>日期：${h(old.date)}<br>目标 DOI：${h(old.target_doi)}<br>公告 DOI：${h(old.notice_doi)}<br>来源：${h(list(old.sources).join("；"))}</p></div>`).join("") || "<p>尚无历史版本。</p>"}</details>` : ""}</div>`;
  }

  function evidenceHTML(c, link) {
    const snapshots = list(link.evidence_snapshots), fileIds = new Set(list(c.work.files).map(file => file.source_id));
    return list(link.evidence_ids).map(id => {
      const belongs = item => item && (item.work_id === c.work.id || fileIds.has(item.source_id));
      const current = list(c.data.evidence).find(item => item.id === id && belongs(item) && !item.removed);
      const evidence = current || snapshots.find(item => item.id === id && belongs(item));
      if (!evidence) return `<p>证据 ${h(id)}：当前材料不可用，请回研究记录核对。</p>`;
      const targets = list(evidence.segments).filter(segment => Number.isInteger(segment.pdf_page) && segment.pdf_page > 0);
      const available = list(state.job?.sources).some(source => source.id === evidence.source_id);
      return `<details><summary class="disclosure">相关证据 · ${h(evidence.source_title || id)}${current ? "" : "（保存时快照）"}</summary><blockquote>${h(evidence.excerpt)}</blockquote><p>记录版本 ${h(evidence.version)} · ${evidence.text_origin === "manual_transcription" ? "人工转录" : "原文摘录"}</p>
        <div class="research-actions">${available ? targets.map(segment => {
          const key = JSON.stringify([evidence.source_id, segment.pdf_page]);
          c.targets.set(key, {sourceId:evidence.source_id, page:segment.pdf_page});
          return `<button type="button" class="button secondary small" data-pub-evidence="${h(key)}">返回原页 · PDF ${h(segment.pdf_page)}${segment.printed_page == null ? "" : ` / 印刷页 ${h(segment.printed_page)}`}</button>`;
        }).join("") : ""}</div>${!available || !targets.length ? '<p class="muted">来源文件或物理页不可用，暂不能打开原页。</p>' : ""}</details>`;
    }).join("") || '<p class="muted">此分项论点尚未指定原页证据。</p>';
  }

  function useHTML(c, use) {
    if (!use) return '<p class="research-warning">原引用分项已解除或不可用。只展示保存的处理记录，不代入同脚注其他文献的用途。</p>';
    const loc = use.location || {};
    return `<div><p><strong>本稿引用：${h(loc.citation_id || loc.label || use.location_id || use.id)}</strong> · 分项版本 ${h(use.version)} ${recheck(use.needs_recheck)}</p>
      <p>稿内句子：</p><blockquote>${h(loc.sentence || "未保存句子，请在稿内引用中核对。")}</blockquote>
      <p class="publication-text">脚注或登记原文：${h(loc.note_text || "未保存脚注原文。")}</p>
      <p>该文献分项用途：${h(use.reason || "尚未填写用途理由")}<br>${use.checked ? "作者已逐项核查（不等于正式人工复核）" : "已确认引用，尚未逐项核查"}</p>
      ${list(use.recheck_reasons).length ? `<p class="research-warning">${h(use.recheck_reasons.join("；"))}</p>` : ""}
      <details><summary class="disclosure">仅此文献分项的相关论点与证据 · ${list(use.claim_links).length}</summary>${list(use.claim_links).map(link => {
        const claim = list(c.data.claims).find(item => item.id === link.claim_id && !item.removed);
        const snapshot = link.claim_snapshot?.id === link.claim_id ? link.claim_snapshot : null;
        return `<article class="research-evidence"><p><strong>${h(named(roles, link.role))}</strong> · ${h(claim?.text || snapshot?.text || `论点 ${text(link.claim_id)} 暂不可用`)}${!claim && snapshot ? "（保存时快照）" : ""}</p><p>此分项关联理由：${h(link.reason || "未填写")}${claim && link.claim_version != null && link.claim_version !== claim.version ? `<br>当前论点版本 ${h(claim.version)} 与关联时版本 ${h(link.claim_version)} 不同，须重查。` : ""}</p>${evidenceHTML(c, link)}</article>`;
      }).join("") || '<p>尚未为这个文献分项关联论点；不会推断同脚注其他文献的论点。</p>'}</details></div>`;
  }

  function actionHistory(action) {
    return `<details><summary class="disclosure">处理历史 · ${list(action.history).length}</summary>${list(action.history).map(old => `<article class="research-evidence"><p>版本 ${h(old.version)} · ${h(named(statuses, old.status))}<br>处理人：${h(old.actor || "未记录")} · ${h(old.updated_at || old.created_at || "时间未记录")}<br>公告版本 ${h(old.update_version)} / 引用分项版本 ${h(old.use_version)}</p><p class="publication-text">${h(old.reason || "未记录理由")}</p></article>`).join("") || "<p>尚无旧处理版本。</p>"}</details>`;
  }

  function actionHTML(c, action, index) {
    const update = c.view.updates.find(item => item.id === action.update_id);
    const use = c.view.uses.find(item => item.id === action.use_id);
    const editable = update && use && update.current !== false && !use.removed;
    const loc = use?.location || {};
    return `<article class="research-evidence"><details data-pub-detail="action:${h(action.id)}"><summary class="disclosure">${index + 1}. ${h(named(statuses, action.status))} · ${typeText(update?.raw_type)} · ${h(loc.citation_id || loc.label || action.use_id)} ${recheck(action.needs_recheck)}</summary>
      ${noticeHTML(update)}${useHTML(c, use)}
      <p>已存处理：${h(named(statuses, action.status))} · ${action.version === 0 ? "虚拟待办，尚未保存" : `版本 ${h(action.version)}`}<br>处理人：${h(action.actor || "未记录")} · ${h(action.updated_at || "尚未保存")}<br>上次判断依据：公告 v${h(action.update_version)} / 引用分项 v${h(action.use_version)}</p>
      <p class="publication-text">已存理由：${h(action.reason || "尚未填写")}</p>
      ${list(action.recheck_reasons).length ? `<p class="research-warning">待重查原因：${h(action.recheck_reasons.join("；"))}</p>` : ""}
      ${actionHistory(action)}
      ${editable ? `<form class="research-form publication-action-form" data-pub-action="${h(action.id)}"><label class="field">本条公告在此引用分项的处理<select name="status" required>${Object.entries(statuses).map(([value, label]) => option(value, label, action.status)).join("")}</select></label><label class="field">处理理由（必填；编辑时保留旧理由，可订正）<textarea name="reason" rows="3" maxlength="8000" required>${h(action.reason || "")}</textarea></label><p>本次依据当前公告 v${h(update.version)} / 引用分项 v${h(use.version)}。保存保留历史，不自动消除材料本身的待重查标记。</p><button type="submit" class="button secondary small">保存这一项处理</button></form>` : '<p class="research-warning">公告已不适用当前 DOI，或引用分项不可用；本条仅供历史核对，不能提交新判断。</p>'}</details></article>`;
  }

  function filteredActions(c) {
    return c.view.actions.filter(action => c.filter === "all" || (c.filter === "todo" ? action.status === "pending" || action.needs_recheck : c.filter === "recheck" ? action.needs_recheck : action.status === c.filter));
  }

  const openDetails = root => new Set($$('details[data-pub-detail][open]', root).map(item => item.dataset.pubDetail));
  const restoreDetails = (root, opened) => $$('details[data-pub-detail]', root).forEach(item => { item.open = opened.has(item.dataset.pubDetail); });

  function drawQueue(c) {
    const queue = $('[data-pub-queue]', c.content), opened = openDetails(queue);
    const actions = filteredActions(c), pages = Math.max(1, Math.ceil(actions.length / PAGE_SIZE));
    c.page = Math.max(1, Math.min(c.page, pages));
    const start = (c.page - 1) * PAGE_SIZE;
    queue.innerHTML = `<h3 tabindex="-1" data-pub-queue-title>本稿处理队列（仅当前题录）</h3><p>待处理 ${c.view.actions.filter(item => item.status === "pending").length} 项 · 待重查 ${c.view.actions.filter(item => item.needs_recheck).length} 项（可重叠） · 全部 ${c.view.actions.length} 项。</p>
      <p>每项对应一条公告 × 一个已确认引用分项。保存只记录作者决定，不改写稿件、不执行全文替换，也不是论文真假判断。</p>
      <label class="field">查看处理事项<select data-pub-filter>${[["todo","待处理或待重查"],["all","全部处理记录"],["pending","待处理"],["recheck","待重查（所有处理状态）"],["annotated","已注明"],["replaced","已替换"],["retained","有理由保留"]].map(([value, label]) => option(value, label, c.filter)).join("")}</select></label>
      ${actions.slice(start, start + PAGE_SIZE).map((action, index) => actionHTML(c, action, start + index)).join("") || '<p role="status">当前筛选下没有处理事项；这不代表全文已覆盖或论文已通过复核。</p>'}
      <nav class="research-actions" aria-label="公告处理事项分页"><button type="button" class="button secondary small" data-pub-page="-1" ${c.page <= 1 ? "disabled" : ""}>上一页</button><span role="status">第 ${c.page} / ${pages} 页 · ${actions.length ? `${start + 1}–${Math.min(start + PAGE_SIZE, actions.length)}` : "0"} / ${actions.length} 项（每页最多 10 项）</span><button type="button" class="button secondary small" data-pub-page="1" ${c.page >= pages ? "disabled" : ""}>下一页</button></nav>`;
    restoreDetails(queue, opened);
  }

  function drawView(c) {
    const opened = openDetails(c.content);
    c.targets.clear();
    c.content.innerHTML = `${queryHTML(c.view)}<p>本题录已确认引用分项：${c.view.uses.length} · 未确认候选引用位置：${h(count(c.view.candidate_count))}<br>本稿尚未关联任何文献的位置：${h(count(c.view.unlinked_count))} · 仅研究提纲关联论点：${h(count(c.view.outline_only_count))}</p><p class="muted">以上范围分别计数，可能重叠；候选与仅提纲关联不算已确认稿内引用，不能称为全文覆盖。</p>
      <details data-pub-detail="notices"><summary class="disclosure">本地公告与历史 · ${c.view.updates.length}</summary>${c.view.updates.map(update => `<article class="research-evidence">${noticeHTML(update, true)}</article>`).join("") || "<p>本地没有公告记录；请结合上方查询状态判断，未查询或失败不能等同于成功无公告。</p>"}</details>
      <details data-pub-detail="uses"><summary class="disclosure">本题录的已确认引用分项 · ${c.view.uses.length}</summary>${c.view.uses.map(use => `<article class="research-evidence">${useHTML(c, use)}</article>`).join("") || "<p>尚无该题录的已确认稿内引用分项。请先在稿内引用中逐项确认，不会把候选自动登记为引用。</p>"}</details><section data-pub-queue></section>`;
    drawQueue(c);
    restoreDetails(c.content, opened);
    $$('[data-pub-refresh]', c.box).forEach(button => { button.disabled = !c.view.doi || c.view.query?.status === "no_doi"; });
  }

  function alive(c) {
    return mounts.get(c.root) === c && c.root.isConnected && c.box.isConnected && state.job?.id === c.jid;
  }
  function readable(c, ticket, edits, draft) {
    return alive(c) && ticket === c.seq && edits === (state.editSequence || 0) && draft === c.draft && !state.dirty && !saving();
  }
  function message(c, value, error = false) {
    c.message.setAttribute("role", error ? "alert" : "status");
    c.message.className = error ? "research-warning" : "muted";
    c.message.textContent = value;
  }
  function canChange(c) {
    if (!alive(c)) return false;
    if (state.dirty || saving() || c.mutating || state.busy) {
      message(c, "请先保存或放弃当前表单修改，并等待正在进行的保存完成。", true);
      return false;
    }
    return true;
  }
  function acceptView(c, value) {
    if (!value || value.work_id !== c.work.id || !value.query || !Array.isArray(value.updates) || !Array.isArray(value.uses) || !Array.isArray(value.actions)) throw new Error("公告缓存响应不完整或题录不匹配，请重新读取。");
    const belongs = item => item && (item.work_id == null || item.work_id === c.work.id);
    c.view = {...value, updates:value.updates.filter(belongs), uses:value.uses.filter(item => belongs(item) && !item.removed), actions:value.actions.filter(belongs)};
  }

  async function readView(c, focusQueue = false) {
    if (!alive(c) || state.dirty || saving()) return;
    const ticket = ++c.seq, edits = state.editSequence || 0, draft = c.draft;
    const url = route(`/works/${encodeURIComponent(c.work.id)}/updates`);
    c.content.setAttribute("aria-busy", "true");
    message(c, "正在读取本地公告缓存与精确引用分项，不会联网查询…");
    try {
      const value = await api(url);
      if (!readable(c, ticket, edits, draft)) return;
      acceptView(c, value);
      drawView(c);
      message(c, "本地缓存已读取。需要更新公告时，请显式选择联网查询。");
      if (focusQueue) $('[data-pub-queue-title]', c.content)?.focus();
    } catch (error) {
      if (readable(c, ticket, edits, draft)) message(c, `读取失败：${text(error.message || error)}。${c.view ? "下方仍为此前读取的记录。" : "尚不能判断查询状态。"}可使用“重新读取本地缓存”重试。`, true);
    } finally {
      if (alive(c) && ticket === c.seq) {
        c.content.setAttribute("aria-busy", "false");
        if (!readable(c, ticket, edits, draft)) message(c, "读取结果未应用，以保护新的输入或正在保存的记录。保存或放弃修改后，可重新读取本地缓存。");
      }
    }
  }

  async function submit(c, button, suffix, values, form = null) {
    if (!alive(c) || saving() || c.mutating || state.busy) return;
    const ticket = ++c.seq, edits = state.editSequence || 0, draft = c.draft;
    c.mutating = true;
    try {
      await c.context.save(button, suffix, values, async result => {
        if (!readable(c, ticket, edits, draft)) return;
        if (form) {
          if (!result?.action || result.action.update_id !== values.update_id || result.action.use_id !== values.use_id) {
            message(c, "保存响应未包含对应处理记录，请重新读取本地缓存后核对。", true);
            return;
          }
          delete form.dataset.unsaved;
          $('[data-discard-form]', form)?.remove();
          c.view.actions = c.view.actions.map(action => action.id === form.dataset.pubAction ? result.action : action);
          drawQueue(c);
          $('[data-pub-queue-title]', c.content)?.focus();
        } else {
          acceptView(c, result);
          drawView(c);
        }
        await readView(c, !!form);
      });
    } catch (error) {
      // The shared save normally presents errors (including 409); do not retry a POST.
      if (alive(c)) message(c, text(error.message || error), true);
    } finally {
      c.mutating = false;
      if (alive(c) && ticket === c.seq) c.content.setAttribute("aria-busy", "false");
    }
  }

  function bind(c) {
    c.box.addEventListener("input", event => {
      const form = event.target.closest("form");
      if (form && c.box.contains(form)) {
        c.draft++;
        window.zhijuResearch.markDraft(form);
      }
    });
    c.box.addEventListener("change", event => {
      const select = event.target;
      if (select.matches("[data-pub-work]")) {
        if (!canChange(c)) { select.value = c.work.id; return; }
        const work = c.works.find(item => item.id === select.value);
        if (!work || work.id === c.work.id) return;
        c.work = work; c.page = 1; c.view = null; c.seq++;
        c.reader.replaceChildren(); c.targets.clear();
        c.content.innerHTML = '<p role="status">正在读取所选题录的本地记录…</p>';
        $$('[data-pub-refresh]', c.box).forEach(button => { button.disabled = !work.doi; });
        void readView(c);
      } else if (select.matches("[data-pub-filter]")) {
        if (!canChange(c)) { select.value = c.filter; return; }
        c.filter = select.value; c.page = 1;
        drawQueue(c);
        $('[data-pub-filter]', c.content).focus();
      } else if (select.closest(".publication-action-form")) {
        // Also covers browsers / assistive technology that emit change without input.
        c.draft++;
        window.zhijuResearch.markDraft(select.closest("form"));
      }
    });
    c.box.addEventListener("click", event => {
      const button = event.target.closest("button");
      if (!button || !c.box.contains(button) || button.disabled) return;
      if (button.matches("[data-pub-read]")) { if (canChange(c)) void readView(c); }
      else if (button.matches("[data-pub-refresh]")) {
        if (!canChange(c) || !(c.view ? c.view.doi : c.work.doi)) return;
        void submit(c, button, `/works/${encodeURIComponent(c.work.id)}/updates/refresh`, {work_version:c.work.version, force:button.dataset.pubRefresh === "force"});
      } else if (button.matches("[data-pub-page]")) {
        if (!canChange(c) || !c.view) return;
        c.page += Number(button.dataset.pubPage);
        drawQueue(c);
        $('[data-pub-queue-title]', c.content).focus();
      } else if (button.matches("[data-pub-evidence]")) {
        if (!canChange(c)) return;
        const target = c.targets.get(button.dataset.pubEvidence);
        if (!target || !list(state.job?.sources).some(source => source.id === target.sourceId)) return;
        renderReader(c.reader, target.sourceId, target.page);
        message(c, "已定位到来源与物理页。请点击下方“查看原页”读取原页，未自动加载 PDF。");
        $('.reader-load', c.reader)?.focus();
        c.reader.scrollIntoView({block:"nearest"});
      }
    });
    c.box.addEventListener("submit", event => {
      const form = event.target;
      if (!form.matches(".publication-action-form")) return;
      event.preventDefault();
      const reason = form.elements.reason;
      reason.setCustomValidity(reason.value.trim() ? "" : "请填写本条公告在这个引用分项的处理理由。");
      if (!form.reportValidity()) return;
      const action = c.view?.actions.find(item => item.id === form.dataset.pubAction);
      const update = c.view?.updates.find(item => item.id === action?.update_id);
      const use = c.view?.uses.find(item => item.id === action?.use_id);
      if (!action || !update || update.current === false || !use) return;
      void submit(c, $('button[type="submit"]', form), "/publication-actions", {
        update_id:update.id, use_id:use.id, version:action.version,
        update_version:update.version, use_version:use.version,
        status:form.elements.status.value, reason:reason.value.trim()
      }, form);
    });
    c.box.addEventListener("input", event => { if (event.target.matches('.publication-action-form textarea')) event.target.setCustomValidity(""); });
    c.box.addEventListener("reset", event => {
      if (event.target.matches(".publication-action-form")) {
        c.draft++;
        event.target.elements.reason.setCustomValidity("");
      }
    });
  }

  async function mount(root, data, context) {
    if (!root?.isConnected || !state.job || !data || (data.job_id != null && data.job_id !== state.job.id)) return;
    const old = mounts.get(root);
    if (old && alive(old) && (state.dirty || saving() || old.mutating)) return;
    old?.box.remove();
    const box = document.createElement("section");
    box.className = "research-manuscript research-publications";
    box.setAttribute("aria-label", "出版公告与本稿引用处理");
    const c = {root, box, data, context, jid:state.job.id, works:list(data.works), seq:0, draft:0, page:1, filter:"todo", view:null, targets:new Map(), mutating:false};
    mounts.set(root, c);
    root.append(box);
    box.innerHTML = `<style>.research-publications{min-width:0}.research-publications input,.research-publications textarea,.research-publications select{min-width:0;max-width:100%;box-sizing:border-box}.research-publications .publication-text{white-space:pre-wrap}.research-publications .badge{white-space:normal;max-width:100%}.research-publications .reader-toolbar{min-width:0}.research-publications summary{overflow-wrap:anywhere}@media(max-width:590px){.research-publications .reader-toolbar>.field{min-width:0;flex-basis:100%;max-width:100%}}</style><h2>出版公告与本稿引用处理</h2><p>撤稿、更正、关注声明与恢复是不同出版事件；公告状态、作者用途判断、原文命中与正式人工复核不能混为一谈。</p>`;
    if (!c.works.length) {
      box.insertAdjacentHTML("beforeend", '<p class="research-empty" role="status">尚无研究题录。请先在来源文献中确认或手工登记题录；有 DOI 后才能查询出版公告。没有题录时不会发起查询，也没有待处理事项可提交。</p>');
      return;
    }
    c.work = c.works.find(work => old?.jid === c.jid && work.id === old.work?.id) || c.works[0];
    box.insertAdjacentHTML("beforeend", `<label class="field">选择研究题录（切换不会自动联网）<select data-pub-work>${c.works.map(work => option(work.id, `${text(work.title || "未命名题录")} · ${text(work.doi || "无 DOI")}`, c.work.id)).join("")}</select></label><div class="research-actions"><button type="button" class="button secondary small" data-pub-read>重新读取本地缓存</button><button type="button" class="button secondary small" data-pub-refresh="normal" ${c.work.doi ? "" : "disabled"}>联网查询公告</button></div><details><summary class="disclosure">联网查询说明与强制重查</summary><p>仅点击联网按钮才向公告服务发起查询，服务端总限时 10 秒。普通查询可能复用有效缓存；强制重查跳过有效缓存，但仍遵守服务限流。无 DOI 不可查询。</p><button type="button" class="button secondary small" data-pub-refresh="force" ${c.work.doi ? "" : "disabled"}>强制联网重查公告</button></details><p data-pub-message role="status"></p><div data-pub-content></div><div data-pub-reader></div>`);
    c.message = $('[data-pub-message]', box); c.content = $('[data-pub-content]', box); c.reader = $('[data-pub-reader]', box);
    bind(c);
    if (state.dirty || saving()) { message(c, "当前有未保存修改或保存正在进行，已暂停读取。完成后可点击重新读取本地缓存。"); return; }
    await readView(c);
  }

  window.zhijuPublications = {mount};
})();
