/* 知据 · 论文证据工作台 — 在线演示（合成数据，全部本地运行） */
'use strict';

const STORAGE_KEY = 'zhiju-demo-v1';
const HELP_KEY = 'zhiju-demo-help-seen';

const SOURCES = [
  {
    id: 'A',
    title: '十九世纪互助会账册与订阅制度（节选）',
    meta: '中文 · 无 DOI · 扫描 PDF 2 页（演示人工转录）',
    pages: [
      {
        page: 1, printed: '11', heading: '第一章  早期账册',
        paras: [
          '互助会在厚重的对开账册中记录收支。一笔记入账册的订阅款为 500 英镑。该条目未记载捐赠人姓名，后来的书记员在页边补注了说明。',
          '账册每年审计一次。会员应在春季会议前缴清款项，欠缴金额结转至下年，不计利息。'
        ]
      },
      {
        page: 2, printed: '12', heading: '第二章  账册的可核查性',
        paras: [
          '原文的措辞只支持记录了订阅款这一事实，不能据此推断全部会员均已付款。',
          '审计记录与账册条目彼此独立保存。这一制度使后人可以交叉核对，但也意味着单一文本不能作为全体会员履约的证明。'
        ]
      }
    ]
  },
  {
    id: 'B',
    title: 'Subscription Accounting in Mutual Societies',
    meta: '英文 · DOI 10.5555/demo.2021.001 · 第 57 页',
    pages: [
      {
        page: 3, printed: '57', heading: 'Chapter One: The Early Records',
        paras: [
          'The society kept its accounts in a large folio volume. A subscription of 500 pounds was recorded. The entry names no donor, and the clerk added a marginal note in a later hand.',
          'The ledger was audited annually. Members were expected to pay before the spring meeting, and arrears were carried forward without interest.'
        ]
      }
    ]
  }
];

const NOTICE_DATA = [
  {
    id: 'N1', doi: '10.5555/demo.2021.001', title: 'Subscription Accounting in Mutual Societies',
    kind: '更正', kindClass: 'kind-correction', date: '2026-08-14',
    summary: '更正：表 2 中的订阅款金额在原刊中被误写，现更正为 500 英镑；结论不变。',
    cites: ['c2']
  },
  {
    id: 'N2', doi: '10.5555/demo.2020.014', title: 'Arrears and Interest in Friendly Societies',
    kind: '撤稿', kindClass: 'kind-retraction', date: '2025-11-02',
    summary: '因原始数据来源无法复核，作者与期刊撤回该文。本稿未引用该文献。',
    cites: []
  },
  {
    id: 'N3', doi: '10.5555/demo.2020.014', title: '（同上）恢复声明',
    kind: '恢复', kindClass: 'kind-reinstatement', date: '2026-02-03',
    summary: '经机构调查，原文结论可保留，期刊发布恢复声明。',
    cites: []
  }
];

function pageText(src, page) {
  return page.heading + '\n\n' + page.paras.join('\n\n');
}

function findSpan(src, pageIndex, text) {
  const start = pageText(src, src.pages[pageIndex]).indexOf(text);
  return start < 0 ? { start: 0, end: 0 } : { start, end: start + text.length };
}

function defaultState() {
  const A = SOURCES[0], B = SOURCES[1];
  const span1 = findSpan(A, 0, '一笔记入账册的订阅款为 500 英镑。');
  const span2 = findSpan(A, 1, '原文的措辞只支持记录了订阅款这一事实，不能据此推断全部会员均已付款。');
  const span3 = findSpan(B, 0, 'A subscription of 500 pounds was recorded.');
  return {
    tab: 'sources',
    activeSource: 'A',
    activePage: 0,
    claims: [
      { id: 'C1', text: '该互助会仅能证明记录了一笔 500 英镑订阅款，不能据此推断全部会员已付款。', version: 2 },
      { id: 'C2', text: '账册与审计记录分存，使后人可以交叉核对单一文本。', version: 1 }
    ],
    evidence: [
      { id: 'E1', sourceId: 'A', pageIndex: 0, ...span1, text: '一笔记入账册的订阅款为 500 英镑。', addedAt: '2026-11-20 14:02' },
      { id: 'E2', sourceId: 'A', pageIndex: 1, ...span2, text: '原文的措辞只支持记录了订阅款这一事实，不能据此推断全部会员均已付款。', addedAt: '2026-11-20 14:05' },
      { id: 'E3', sourceId: 'B', pageIndex: 0, ...span3, text: 'A subscription of 500 pounds was recorded.', addedAt: '2026-11-20 14:06' }
    ],
    relations: [
      { id: 'R1', claimId: 'C1', evidenceId: 'E1', kind: '支持', reason: '只支持记录了款项，不能推断全部履约' },
      { id: 'R2', claimId: 'C1', evidenceId: 'E2', kind: '支持', reason: '原文措辞本身限制了推论范围' },
      { id: 'R3', claimId: 'C2', evidenceId: 'E2', kind: '支持', reason: '审计与账册分存，可交叉核对' }
    ],
    citations: [
      { id: 'c1', note: 1, sourceId: 'A', evidenceId: 'E1', pageIndex: 0, ...span1, status: 'ok', auto: true },
      { id: 'c3', note: 2, sourceId: 'A', evidenceId: 'E2', pageIndex: 1, ...span2, status: 'pending', auto: true },
      { id: 'c2', note: 3, sourceId: 'B', evidenceId: 'E3', pageIndex: 0, ...span3, status: 'ok', auto: true },
      { id: 'm1', note: 4, sourceId: 'A', pageIndex: 1, status: 'manual', auto: false,
        noteText: '人工转录：账册第二页页边补注（无自动偏移，单独登记）' }
    ],
    noticeActions: {},
    reports: [
      { version: 1, hash: '9c2f4a8d…e1b7', time: '2026-11-20 14:12', claims: 2, evidence: 3, withCitations: false }
    ],
    manuscriptVersion: 2,
    selection: null,
    nextClaim: 3,
    nextEvidence: 4
  };
}

let state = load();

function load() {
  try {
    const raw = localStorage.getItem(STORAGE_KEY);
    if (raw) {
      const saved = JSON.parse(raw);
      if (saved && saved.claims && saved.evidence) return saved;
    }
  } catch (e) { /* 忽略损坏的本地状态 */ }
  return defaultState();
}

function save() {
  try { localStorage.setItem(STORAGE_KEY, JSON.stringify(state)); } catch (e) { /* 隐私模式 */ }
}

/* ---------- 小工具 ---------- */
const $ = (sel) => document.querySelector(sel);

function el(tag, props, ...children) {
  const node = document.createElement(tag);
  if (props) {
    for (const [k, v] of Object.entries(props)) {
      if (k === 'class') node.className = v;
      else if (k === 'text') node.textContent = v;
      else if (k.startsWith('on')) node.addEventListener(k.slice(2), v);
      else if (v !== null && v !== undefined && v !== false) node.setAttribute(k, v);
    }
  }
  for (const child of children) {
    if (child === null || child === undefined) continue;
    node.append(child.nodeType ? child : document.createTextNode(String(child)));
  }
  return node;
}

function esc(text) {
  return String(text).replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
}

let toastTimer = null;
function toast(message) {
  const box = $('#toast');
  box.textContent = message;
  box.classList.add('is-on');
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => box.classList.remove('is-on'), 2600);
}

function source(id) { return SOURCES.find((s) => s.id === id); }
function evidence(id) { return state.evidence.find((e) => e.id === id); }

function printedOf(sourceId, pageIndex) {
  const src = source(sourceId);
  return src && src.pages[pageIndex] ? src.pages[pageIndex].printed : '?';
}

/* ---------- 标签页 ---------- */
function setTab(name) {
  state.tab = name;
  if (location.hash !== '#' + name) history.replaceState(null, '', '#' + name);
  document.querySelectorAll('.tab').forEach((tab) => {
    const active = tab.dataset.tab === name;
    tab.classList.toggle('is-active', active);
    tab.setAttribute('aria-selected', String(active));
  });
  document.querySelectorAll('.panel').forEach((panel) => {
    const active = panel.id === 'panel-' + name;
    panel.classList.toggle('is-active', active);
    panel.hidden = !active;
  });
  save();
}

document.querySelectorAll('.tab').forEach((tab) => {
  tab.addEventListener('click', () => setTab(tab.dataset.tab));
});

/* ---------- 来源与原文 ---------- */
function renderSourceList() {
  const box = $('#source-list');
  box.replaceChildren(...SOURCES.map((src) => el('button', {
    class: 'source-item' + (src.id === state.activeSource ? ' is-active' : ''),
    type: 'button',
    onclick: () => { state.activeSource = src.id; state.activePage = 0; renderSources(); save(); }
  },
    el('strong', null, src.title),
    el('span', null, src.meta)
  )));
}

function fillReaderControls() {
  const srcSelect = $('#reader-source');
  srcSelect.replaceChildren(...SOURCES.map((src) => {
    const opt = el('option', { value: src.id }, src.title);
    if (src.id === state.activeSource) opt.selected = true;
    return opt;
  }));
  const pageSelect = $('#reader-page');
  const src = source(state.activeSource);
  pageSelect.replaceChildren(...src.pages.map((page, index) => {
    const opt = el('option', { value: String(index) }, '第 ' + page.page + ' 页');
    if (index === state.activePage) opt.selected = true;
    return opt;
  }));
}

function renderPage(highlightStart = -1, highlightEnd = -1) {
  const src = source(state.activeSource);
  const page = src.pages[state.activePage];
  $('#reader-printed').textContent = '印刷页码：' + page.printed + '（待确认）';
  const body = $('#page-body');
  body.replaceChildren(el('h4', null, page.heading));
  let cursor = page.heading.length + 2;
  page.paras.forEach((para) => {
    const p = el('p');
    const start = cursor;
    const end = cursor + para.length;
    if (highlightStart >= 0 && highlightEnd > start && highlightStart < end) {
      const from = Math.max(highlightStart, start) - start;
      const to = Math.min(highlightEnd, end) - start;
      p.append(document.createTextNode(para.slice(0, from)), el('mark', null, para.slice(from, to)), document.createTextNode(para.slice(to)));
    } else {
      p.textContent = para;
    }
    body.append(p);
    cursor = end + 2;
  });
  body.append(el('p', { class: 'page-foot' }, '— ' + page.printed + ' —'));
}

function renderSources() {
  renderSourceList();
  fillReaderControls();
  renderPage();
}

$('#reader-source').addEventListener('change', (event) => {
  state.activeSource = event.target.value;
  state.activePage = 0;
  renderSources();
  save();
});

$('#reader-page').addEventListener('change', (event) => {
  state.activePage = Number(event.target.value);
  renderSources();
  save();
});

$('#page-body').addEventListener('mouseup', captureSelection);
$('#page-body').addEventListener('keyup', (event) => {
  if (event.key.startsWith('Arrow') || event.key === 'Shift') captureSelection();
});

function captureSelection() {
  const selection = window.getSelection();
  const bar = $('#selection-bar');
  if (!selection || selection.isCollapsed || selection.rangeCount === 0) {
    bar.hidden = true;
    state.selection = null;
    return;
  }
  const range = selection.getRangeAt(0);
  if (!document.getElementById('page-body').contains(range.commonAncestorContainer)) return;
  const text = selection.toString().trim();
  if (!text) { bar.hidden = true; return; }
  if (range.startContainer !== range.endContainer) {
    bar.hidden = true;
    state.selection = null;
    toast('请在同一个段落内划选，以便记录精确的字符区间。');
    return;
  }
  const src = source(state.activeSource);
  const page = src.pages[state.activePage];
  const full = pageText(src, page);
  const paraIndex = Array.from(document.querySelectorAll('#page-body p')).indexOf(range.startContainer.parentElement);
  if (paraIndex < 0) return;
  let paraStart = page.heading.length + 2;
  for (let i = 0; i < paraIndex; i++) paraStart += page.paras[i].length + 2;
  const start = paraStart + range.startOffset;
  const end = paraStart + range.endOffset;
  if (full.slice(start, end).trim() !== text) {
    bar.hidden = true; state.selection = null; return;
  }
  state.selection = { sourceId: src.id, pageIndex: state.activePage, start, end, text };
  $('#selection-text').textContent = '已选：' + (text.length > 46 ? text.slice(0, 46) + '…' : text);
  bar.hidden = false;
}

$('#btn-collect').addEventListener('click', () => {
  const sel = state.selection;
  if (!sel) return;
  const duplicate = state.evidence.some((e) => e.sourceId === sel.sourceId && e.pageIndex === sel.pageIndex && e.start === sel.start && e.end === sel.end);
  if (duplicate) { toast('这段原文已在证据收藏中。'); return; }
  const item = {
    id: 'E' + state.nextEvidence++,
    sourceId: sel.sourceId, pageIndex: sel.pageIndex, start: sel.start, end: sel.end, text: sel.text,
    addedAt: new Date().toLocaleString('zh-CN', { hour12: false })
  };
  state.evidence.push(item);
  state.selection = null;
  $('#selection-bar').hidden = true;
  window.getSelection().removeAllRanges();
  renderClaims();
  renderCites();
  renderReportPreview();
  save();
  toast('已收藏为证据 ' + item.id + '，记录来源、页码与字符区间。');
});

/* ---------- 论点与证据 ---------- */
function renderClaims() {
  const list = $('#claim-list');
  list.replaceChildren(...state.claims.map((claim) => el('div', { class: 'claim-card' },
    el('div', { class: 'meta' }, el('span', null, claim.id), el('span', null, '版本 ' + claim.version)),
    el('p', null, claim.text)
  )));

  const claimSelect = $('#rel-claim');
  claimSelect.replaceChildren(...state.claims.map((c) => el('option', { value: c.id }, c.id + ' · ' + (c.text.length > 26 ? c.text.slice(0, 26) + '…' : c.text))));

  const evSelect = $('#rel-evidence');
  evSelect.replaceChildren(...state.evidence.map((e) => el('option', { value: e.id }, e.id + ' · ' + (e.text.length > 26 ? e.text.slice(0, 26) + '…' : e.text))));
  if (!state.evidence.length) evSelect.replaceChildren(el('option', { value: '' }, '先在「来源与原文」收藏证据'));

  const evList = $('#evidence-list');
  evList.replaceChildren(...state.evidence.map((item) => el('div', { class: 'evidence-card' },
    el('div', { class: 'meta' },
      el('strong', null, item.id),
      el('span', { class: 'src' }, '来源 ' + item.sourceId + ' · PDF 第 ' + source(item.sourceId).pages[item.pageIndex].page + ' 页 · 印刷页 ' + printedOf(item.sourceId, item.pageIndex)),
      el('button', { class: 'hint', type: 'button', onclick: () => jumpTo(item.sourceId, item.pageIndex, item.start, item.end) }, '打开原页')),
    el('blockquote', null, item.text),
    el('div', { class: 'meta' }, el('span', null, '字符区间 ' + item.start + '–' + item.end), el('span', null, '逐字原文'))
  )));
  $('#evidence-count').textContent = String(state.evidence.length);

  const relations = $('#relation-list');
  relations.replaceChildren(...state.relations.map((rel) => {
    const ev = evidence(rel.evidenceId);
    const claim = state.claims.find((c) => c.id === rel.claimId);
    return el('div', { class: 'relation-card' },
      el('div', { class: 'meta' },
        el('span', { class: 'kind' }, rel.kind),
        el('span', null, (claim ? claim.id : rel.claimId) + ' ← ' + rel.evidenceId)),
      ev ? el('blockquote', null, ev.text) : null,
      el('p', { class: 'reason' }, '理由：' + (rel.reason || '（未填写）'))
    );
  }));
}

$('#claim-form').addEventListener('submit', (event) => {
  event.preventDefault();
  const input = $('#claim-input');
  const text = input.value.trim();
  if (!text) return;
  state.claims.push({ id: 'C' + state.nextClaim++, text, version: 1 });
  input.value = '';
  renderClaims();
  renderCites();
  renderReportPreview();
  save();
  toast('已添加论点；修改旧论点会生成新版本并标记旧判断待重查。');
});

$('#relation-form').addEventListener('submit', (event) => {
  event.preventDefault();
  const claimId = $('#rel-claim').value;
  const evidenceId = $('#rel-evidence').value;
  if (!claimId || !evidenceId) { toast('请先添加论点和证据。'); return; }
  const kind = $('#rel-kind').value;
  const reason = $('#rel-reason').value.trim();
  const duplicate = state.relations.some((r) => r.claimId === claimId && r.evidenceId === evidenceId);
  if (duplicate) { toast('这条关联已存在；重复保存不会重复建项。'); return; }
  state.relations.push({ id: 'R' + (state.relations.length + 1), claimId, evidenceId, kind, reason });
  $('#rel-reason').value = '';
  renderClaims();
  renderReportPreview();
  save();
  toast('已保存关联：' + kind + '（理由会写入报告）。');
});

function jumpTo(sourceId, pageIndex, start = -1, end = -1) {
  state.activeSource = sourceId;
  state.activePage = pageIndex;
  setTab('sources');
  renderSources();
  if (start >= 0) renderPage(start, end);
  $('.page-sheet').scrollIntoView({ behavior: 'smooth', block: 'center' });
}

/* ---------- 稿内引用 ---------- */
function citationStatus(status) {
  return { ok: '已确认', pending: '待确认', recheck: '待重查', manual: '手工登记' }[status] || status;
}

function coverage() {
  const aCites = state.citations.filter((c) => c.auto && c.sourceId === 'A');
  return { total: aCites.length, ok: aCites.filter((c) => c.status === 'ok').length };
}

function renderCites() {
  const sorted = [...state.citations].sort((a, b) => a.note - b.note);
  $('#cite-list').replaceChildren(...sorted.map((cite) => {
    const src = source(cite.sourceId);
    const page = src.pages[cite.pageIndex];
    const ev = cite.evidenceId ? evidence(cite.evidenceId) : null;
    const cls = { ok: 'is-ok', pending: 'is-pending', recheck: 'is-recheck', manual: '' }[cite.status] || '';
    const card = el('div', { class: 'cite-card ' + cls, 'data-cite-card': cite.id },
      el('div', { class: 'meta' },
        el('strong', null, '注 ' + cite.note),
        el('span', null, (cite.auto ? '自动锚点' : '手工登记') + ' · 来源 ' + cite.sourceId + ' · PDF 第 ' + page.page + ' 页 · 印刷页 ' + page.printed),
        el('span', null, citationStatus(cite.status))),
      el('blockquote', null, cite.auto ? (ev ? ev.text : '（原摘录已收回）') : cite.noteText)
    );
    const actions = el('div', { class: 'actions' },
      el('button', { class: 'btn small ghost', type: 'button', onclick: () => cite.auto ? jumpTo(cite.sourceId, cite.pageIndex, cite.start, cite.end) : (jumpTo(cite.sourceId, cite.pageIndex), toast('手工登记项没有自动字符区间，仅回到登记页。')) }, '查看原页')
    );
    if (cite.auto && cite.status !== 'ok') {
      actions.append(el('button', {
        class: 'btn small primary', type: 'button',
        onclick: () => { cite.status = 'ok'; renderCites(); renderReportPreview(); save(); toast('注 ' + cite.note + ' 已确认；覆盖口径已同步。'); }
      }, '确认此条'));
    }
    if (cite.auto && cite.status === 'ok') {
      actions.append(el('button', {
        class: 'btn small ghost', type: 'button',
        onclick: () => { cite.status = 'recheck'; renderCites(); renderReportPreview(); save(); toast('已标记待重查：稿件或论点变化后需重新核对。'); }
      }, '标记待重查'));
    }
    card.append(actions);
    return card;
  }));

  const cov = coverage();
  $('#coverage-chip').textContent = '覆盖 ' + cov.ok + '/' + cov.total;
  $('#coverage-big').textContent = cov.ok + ' / ' + cov.total;
  const auto = state.citations.filter((c) => c.auto);
  $('#stat-auto-ok').textContent = auto.filter((c) => c.status === 'ok').length + ' / ' + auto.length;
  $('#stat-recheck').textContent = String(auto.filter((c) => c.status === 'recheck').length);
  $('#project-meta').textContent = '第二稿 · ' + SOURCES.length + ' 篇文献 · ' + state.citations.length + ' 条引用';
  syncFootnoteClasses();
}

function syncFootnoteClasses() {
  document.querySelectorAll('.fn[data-cite]').forEach((sup) => {
    const cite = state.citations.find((c) => c.id === sup.dataset.cite);
    sup.classList.toggle('is-pending', !!cite && cite.status === 'pending');
    sup.classList.toggle('is-recheck', !!cite && cite.status === 'recheck');
  });
}

document.querySelectorAll('#manuscript .fn').forEach((sup) => {
  sup.addEventListener('click', () => {
    const cite = state.citations.find((c) => c.id === sup.dataset.cite);
    if (!cite) return;
    if (cite.auto) jumpTo(cite.sourceId, cite.pageIndex, cite.start, cite.end);
    else { jumpTo(cite.sourceId, cite.pageIndex); toast('手工登记项没有自动偏移，回到登记页核对。'); }
  });
});

$('#btn-version-bump').addEventListener('click', () => {
  state.citations.forEach((c) => { if (c.auto && c.status === 'ok') c.status = 'recheck'; });
  state.manuscriptVersion += 1;
  renderCites();
  renderReportPreview();
  save();
  toast('已模拟更换 Word 稿件：旧锚点保留，并全部标记「待重查」。');
});

/* ---------- 出版公告 ---------- */
function renderNotices() {
  $('#notice-list').replaceChildren(...NOTICE_DATA.map((notice) => {
    const action = state.noticeActions[notice.id];
    const card = el('div', { class: 'notice-card' + (action ? ' has-action' : '') },
      el('div', { class: 'meta' },
        el('span', { class: 'kind-badge ' + notice.kindClass }, notice.kind),
        el('span', null, notice.date),
        el('span', null, 'DOI ' + notice.doi)),
      el('h3', null, notice.title),
      el('p', { class: 'notice-body' }, notice.summary),
      el('p', { class: 'meta' }, notice.cites.length
        ? el('span', null, '本稿引用该文献 ' + notice.cites.length + ' 处')
        : el('span', null, '本稿未引用该文献；仅作公告记录'))
    );

    if (notice.cites.length) {
      const jump = el('button', { class: 'btn small ghost', type: 'button', onclick: () => {
        setTab('cites');
        const cardEl = document.querySelector('[data-cite-card="' + notice.cites[0] + '"]');
        if (cardEl) cardEl.scrollIntoView({ behavior: 'smooth', block: 'center' });
      } }, '反查本稿引用处');
      card.append(el('div', { class: 'handle' }, jump));
    }

    const statusSel = el('select', { 'aria-label': '处理方式' },
      ...['待处理', '已核无需修改', '需修改正文', '需进一步复核'].map((label) => {
        const opt = el('option', { value: label }, label);
        if (action && action.status === label) opt.selected = true;
        return opt;
      }));
    const reason = el('input', { type: 'text', maxlength: '120', placeholder: '处理理由（写入报告）', value: action ? action.reason : '' });
    const saveBtn = el('button', { class: 'btn small primary', type: 'button', onclick: () => {
      state.noticeActions[notice.id] = { status: statusSel.value, reason: reason.value.trim(), savedAt: new Date().toLocaleString('zh-CN', { hour12: false }) };
      renderNotices();
      renderReportPreview();
      save();
      toast('已保存处理理由；重复检查不会重建这一事项。');
    } }, '保存处理');
    card.append(el('div', { class: 'handle' }, statusSel, reason, saveBtn));
    if (action) {
      card.append(el('p', { class: 'handled' }, '已处理：' + action.status + (action.reason ? ' · ' + action.reason : '') + ' · ' + action.savedAt));
    }
    return card;
  }));
}

/* ---------- 固定版本报告 ---------- */
function reportModel(version, hash, time, withCitations) {
  return {
    title: '知据研究报告（演示）',
    project: '可核查性论证 · 第二稿',
    version, hash, time, withCitations,
    claims: state.claims.map((claim) => ({
      id: claim.id, text: claim.text, version: claim.version,
      evidence: state.relations.filter((r) => r.claimId === claim.id).map((r) => {
        const ev = evidence(r.evidenceId);
        return ev ? { id: ev.id, kind: r.kind, reason: r.reason, source: ev.sourceId, page: source(ev.sourceId).pages[ev.pageIndex].page, printed: printedOf(ev.sourceId, ev.pageIndex), quote: ev.text } : null;
      }).filter(Boolean)
    })),
    excerpts: state.evidence.map((ev) => ({
      id: ev.id, source: ev.sourceId, sourceTitle: source(ev.sourceId).title,
      page: source(ev.sourceId).pages[ev.pageIndex].page,
      printed: printedOf(ev.sourceId, ev.pageIndex),
      range: ev.start + '–' + ev.end, quote: ev.text
    })),
    coverage: withCitations ? coverage() : null,
    citations: withCitations ? state.citations.sort((a, b) => a.note - b.note).map((c) => ({
      note: c.note, source: c.sourceId, page: source(c.sourceId).pages[c.pageIndex].page,
      printed: printedOf(c.sourceId, c.pageIndex), status: citationStatus(c.status), auto: c.auto
    })) : [],
    notices: withCitations ? NOTICE_DATA.map((n) => ({
      kind: n.kind, date: n.date, doi: n.doi, title: n.title,
      action: state.noticeActions[n.id] ? state.noticeActions[n.id].status : '待处理',
      reason: state.noticeActions[n.id] ? state.noticeActions[n.id].reason : ''
    })) : []
  };
}

function renderReportPreview() {
  const cov = coverage();
  const preview = $('#report-preview');
  preview.replaceChildren(
    el('h2', null, '知据研究报告（演示）'),
    el('p', { class: 'muted small' }, '项目：可核查性论证 · 第二稿 · 当前工作区快照'),
    el('h3', null, '论点与证据'),
    el('ul', null, ...state.claims.map((claim) => el('li', null,
      el('strong', null, claim.id + '：'), claim.text,
      el('div', { class: 'muted small' }, '关联证据 ' + state.relations.filter((r) => r.claimId === claim.id).length + ' 条')
    ))),
    el('h3', null, '所选摘录与出处'),
    el('ul', null, ...state.evidence.map((ev) => el('li', null,
      el('div', { class: 'quote' }, '“' + ev.text + '”'),
      el('div', { class: 'muted small' }, '来源 ' + ev.sourceId + ' · PDF 第 ' + source(ev.sourceId).pages[ev.pageIndex].page + ' 页 · 印刷页 ' + printedOf(ev.sourceId, ev.pageIndex) + ' · 区间 ' + ev.start + '–' + ev.end)
    ))),
    el('h3', null, '稿内引用覆盖口径'),
    el('p', null, '来源 A 覆盖 ' + cov.ok + '/' + cov.total + '；手工登记 1 条，单独统计，不声称覆盖全部引用。'),
    el('h3', null, '出版公告处理'),
    el('ul', null, ...NOTICE_DATA.map((n) => el('li', null, n.kind + '（' + n.date + '）：' + (state.noticeActions[n.id] ? state.noticeActions[n.id].status : '待处理')))),
    el('h3', null, '声明'),
    el('p', { class: 'muted small' }, '本报告只含所选摘录与出处，不含完整 PDF、私有路径、密钥或 Cookie。演示数据均为合成材料。')
  );
  renderVersions();
}

function renderVersions() {
  $('#report-versions').replaceChildren(...[...state.reports].reverse().map((report) => el('div', { class: 'version-card' },
    el('div', { class: 'meta' }, el('strong', null, 'v' + report.version), el('span', null, report.time), el('span', null, report.withCitations ? '含稿内引用与公告处理' : '仅含论点与摘录')),
    el('p', { class: 'hash' }, 'SHA-256 ' + report.hash),
    el('p', { class: 'muted small' }, '论点 ' + report.claims + ' · 证据 ' + report.evidence + ' · 生成后字节不变')
  )));
}

async function sha256(text) {
  if (window.crypto && crypto.subtle) {
    const digest = await crypto.subtle.digest('SHA-256', new TextEncoder().encode(text));
    return Array.from(new Uint8Array(digest)).slice(0, 8).map((b) => b.toString(16).padStart(2, '0')).join('');
  }
  let hash = 0;
  for (let i = 0; i < text.length; i++) hash = (hash * 31 + text.charCodeAt(i)) >>> 0;
  return hash.toString(16).padStart(8, '0');
}

function download(filename, text, type) {
  const blob = new Blob([text], { type: type || 'text/plain;charset=utf-8' });
  const url = URL.createObjectURL(blob);
  const link = el('a', { href: url, download: filename });
  document.body.append(link);
  link.click();
  link.remove();
  setTimeout(() => URL.revokeObjectURL(url), 4000);
}

function reportHtml(model) {
  const claims = model.claims.map((claim) => '<li><strong>' + esc(claim.id) + '：</strong>' + esc(claim.text) +
    (claim.evidence.length ? '<ul>' + claim.evidence.map((ev) => '<li>' + esc(ev.kind) + ' · ' + esc(ev.source) + ' 第 ' + esc(ev.page) + ' 页（印刷页 ' + esc(ev.printed) + '）：“' + esc(ev.quote) + '”' + (ev.reason ? ' · 理由：' + esc(ev.reason) : '') + '</li>').join('') + '</ul>' : '') + '</li>').join('');
  const excerpts = model.excerpts.map((ev) => '<li>“' + esc(ev.quote) + '”<br><small>' + esc(ev.sourceTitle) + ' · PDF 第 ' + esc(ev.page) + ' 页 · 印刷页 ' + esc(ev.printed) + ' · 区间 ' + esc(ev.range) + '</small></li>').join('');
  const citations = model.coverage ? '<h2>稿内引用覆盖</h2><p>来源 A 覆盖 ' + model.coverage.ok + '/' + model.coverage.total + '，手工登记 1 条单独统计。</p><ul>' + model.citations.map((c) => '<li>注 ' + c.note + ' · ' + esc(c.source) + ' 第 ' + esc(c.page) + ' 页 · ' + esc(c.status) + (c.auto ? '（自动锚点）' : '（手工登记）') + '</li>').join('') + '</ul>' : '';
  const notices = model.notices && model.notices.length ? '<h2>出版公告处理</h2><ul>' + model.notices.map((n) => '<li>' + esc(n.kind) + '（' + esc(n.date) + '，' + esc(n.doi) + '）：' + esc(n.action) + (n.reason ? ' · ' + esc(n.reason) : '') + '</li>').join('') + '</ul>' : '';
  return '<!DOCTYPE html><html lang="zh-CN"><head><meta charset="utf-8"><title>知据研究报告 v' + model.version + '</title>' +
    '<style>body{font-family:"Songti SC",SimSun,serif;max-width:760px;margin:40px auto;padding:0 20px;line-height:1.8;color:#242c29}h1{font-size:26px}h2{font-size:17px;margin-top:28px;border-bottom:1px solid #d9ded4;padding-bottom:4px}small,footer{color:#707770}blockquote{border-left:2px solid #285c4b;margin:6px 0;padding-left:10px}</style></head><body>' +
    '<h1>知据研究报告（演示）</h1><p>项目：可核查性论证 · 第二稿<br>版本：v' + model.version + ' · 生成时间：' + esc(model.time) + '<br>快照哈希（前 8 位）：' + esc(model.hash) + '</p>' +
    '<h2>论点与证据</h2><ul>' + claims + '</ul>' +
    '<h2>所选摘录与出处</h2><ul>' + excerpts + '</ul>' + citations + notices +
    '<h2>声明</h2><p>本报告只含所选摘录与出处，不含完整 PDF、私有路径、密钥或 Cookie；演示数据均为合成材料，不替代正式人工复核。</p>' +
    '<footer>知据 · 论文证据工作台 · 由 Qoder 开发与部署的在线演示</footer></body></html>';
}

$('#btn-make-report').addEventListener('click', async () => {
  const version = state.reports.length + 1;
  const time = new Date().toLocaleString('zh-CN', { hour12: false });
  const model = reportModel(version, '待计算', time, true);
  model.hash = await sha256(JSON.stringify(model));
  state.reports.push({ version, hash: model.hash, time, claims: model.claims.length, evidence: model.excerpts.length, withCitations: true });
  renderVersions();
  download('知据-研究报告-v' + version + '.html', reportHtml(model), 'text/html;charset=utf-8');
  renderReportPreview();
  save();
  toast('已生成 v' + version + ' 并下载；此前版本保持原字节不变。');
});

$('#btn-export-json').addEventListener('click', async () => {
  const version = state.reports.length ? state.reports[state.reports.length - 1].version : 0;
  const time = new Date().toLocaleString('zh-CN', { hour12: false });
  const model = reportModel(version || 1, '', time, true);
  model.hash = await sha256(JSON.stringify({ ...model, hash: '' }));
  download('知据-研究报告-v' + model.version + '.json', JSON.stringify(model, null, 2), 'application/json;charset=utf-8');
  toast('已导出当前快照 JSON；与 HTML 使用同一份数据。');
});

/* ---------- 帮助 / 重置 ---------- */
const help = $('#help');
$('#btn-help').addEventListener('click', () => help.showModal());
$('#btn-help-close').addEventListener('click', () => help.close());
$('#btn-reset').addEventListener('click', () => {
  localStorage.removeItem(STORAGE_KEY);
  location.reload();
});

/* ---------- 启动 ---------- */
function init() {
  renderSources();
  renderClaims();
  renderCites();
  renderNotices();
  renderReportPreview();
  const fromHash = (location.hash || '').slice(1);
  const valid = ['sources', 'claims', 'cites', 'notices', 'report'];
  setTab(valid.includes(fromHash) ? fromHash : (state.tab || 'sources'));
  if (!fromHash && !localStorage.getItem(HELP_KEY)) {
    localStorage.setItem(HELP_KEY, '1');
    setTimeout(() => help.showModal(), 400);
  }
}

init();