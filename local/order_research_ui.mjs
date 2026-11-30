import {spawn} from 'node:child_process';
import fs from 'node:fs';
import path from 'node:path';
import assert from 'node:assert/strict';
import {setTimeout as pause} from 'node:timers/promises';

// Browser acceptance for order-attached research excerpts, against the running preview.
const ROOT = path.resolve(import.meta.dirname, '..');
const stamp = Date.now();
const TEMP = `D:/CodexWork/tmp/zhiju-v06-test/order-research-ui-${stamp}`;
const OUT = path.join(ROOT, 'artifacts', `order-research-ui-${stamp}`);
fs.mkdirSync(TEMP, {recursive: true});
fs.mkdirSync(OUT, {recursive: true});
const PYTHON = path.join(ROOT, '.venv/Scripts/python.exe');
const instance = JSON.parse(fs.readFileSync('D:/CodexWork/tmp/zhiju-v06-test/preview/instance.json', 'utf8'));
const base = instance.url;
const dataDir = instance.data;
const checks = [], errors = [];
const q = JSON.stringify;

function write(name, value) { fs.writeFileSync(path.join(OUT, name), JSON.stringify(value, null, 2)); }
function child(command, args) {
  return new Promise((resolve, reject) => {
    const p = spawn(command, args, {cwd: ROOT, env: process.env});
    let text = '';
    p.stdout?.on('data', x => text += x);
    p.stderr?.on('data', x => text += x);
    p.once('error', reject);
    p.once('exit', code => code === 0 ? resolve(text) : reject(new Error(`${command} exited ${code}: ${text}`)));
  });
}
async function launchChrome(profile) {
  fs.mkdirSync(profile, {recursive: true});
  const proc = spawn('C:/Program Files/Google/Chrome/Application/chrome.exe',
    ['--headless=new', '--remote-debugging-port=0', `--user-data-dir=${profile}`, '--no-first-run',
     '--no-default-browser-check', '--disable-features=TranslateUI', '--force-color-profile=srgb', 'about:blank'],
    {stdio: ['ignore', 'ignore', 'pipe']});
  const endpoint = await new Promise((resolve, reject) => {
    let out = '';
    const timer = setTimeout(() => reject(new Error('Chrome startup timeout')), 20000);
    proc.once('error', reject);
    proc.stderr.on('data', chunk => { out += chunk; const m = out.match(/DevTools listening on (ws:\/\/[^\s]+)/); if (m) { clearTimeout(timer); resolve(m[1]); } });
  });
  return {proc, endpoint};
}
function makeClient(endpoint, label) {
  let serial = 0;
  const waiting = new Map();
  const socket = new WebSocket(endpoint);
  const ready = new Promise((resolve, reject) => { socket.onopen = resolve; socket.onerror = reject; });
  socket.onmessage = event => {
    const message = JSON.parse(event.data);
    if (message.id) {
      const item = waiting.get(message.id);
      if (!item) return;
      waiting.delete(message.id);
      clearTimeout(item.timer);
      message.error ? item.reject(new Error(JSON.stringify(message.error))) : item.resolve(message.result);
      return;
    }
    if (message.method === 'Runtime.exceptionThrown') errors.push({browser: label, kind: 'exception', details: message.params.exceptionDetails});
    if (message.method === 'Log.entryAdded' && ['error', 'warning'].includes(message.params.entry.level)) errors.push({browser: label, kind: 'console', ...message.params.entry});
  };
  const cdp = (method, params = {}, sid = null) => new Promise((resolve, reject) => {
    const id = ++serial;
    const timer = setTimeout(() => { waiting.delete(id); reject(new Error('CDP timeout: ' + method)); }, 15000);
    waiting.set(id, {resolve, reject, timer});
    socket.send(JSON.stringify({id, method, params, ...(sid ? {sessionId: sid} : {})}));
  });
  const read = async (expression, sid) => {
    const r = await cdp('Runtime.evaluate', {expression, returnByValue: true, awaitPromise: true}, sid);
    if (r.exceptionDetails) throw new Error(JSON.stringify(r.exceptionDetails));
    return r.result.value;
  };
  const waitFor = async (fn, description, timeout = 12000) => {
    const deadline = Date.now() + timeout;
    while (Date.now() < deadline) { if (await fn()) return; await pause(80); }
    throw new Error('Wait failed: ' + description);
  };
  const until = (expression, sid, timeout) => waitFor(() => read(expression, sid).catch(() => false), expression, timeout);
  const click = async (css, sid) => {
    await until(`document.readyState==='complete' && !!document.querySelector(${q(css)})`, sid, 10000);
    const {result} = await cdp('Runtime.evaluate', {expression: `document.querySelector(${q(css)})`}, sid);
    await cdp('DOM.scrollIntoViewIfNeeded', {objectId: result.objectId}, sid);
    await cdp('Runtime.releaseObject', {objectId: result.objectId}, sid);
    const rect = await read(`(()=>{const r=document.querySelector(${q(css)}).getBoundingClientRect();return {x:r.x+r.width/2,y:r.y+r.height/2};})()`, sid);
    await cdp('Input.dispatchMouseEvent', {type: 'mousePressed', ...rect, button: 'left', clickCount: 1}, sid);
    await cdp('Input.dispatchMouseEvent', {type: 'mouseReleased', ...rect, button: 'left', clickCount: 1}, sid);
  };
  const fill = async (css, value, sid) => {
    await click(css, sid);
    await cdp('Input.dispatchKeyEvent', {type: 'keyDown', key: 'a', code: 'KeyA', modifiers: 2, windowsVirtualKeyCode: 65, commands: ['selectAll']}, sid);
    await cdp('Input.dispatchKeyEvent', {type: 'keyUp', key: 'a', code: 'KeyA', modifiers: 2, windowsVirtualKeyCode: 65}, sid);
    await cdp('Input.insertText', {text: value}, sid);
    assert.equal(await read(`document.querySelector(${q(css)}).value`, sid), value);
  };
  const select = async (css, value, sid) => {
    const index = await read(`Array.from(document.querySelector(${q(css)}).options).findIndex(x=>x.value===${q(value)})`, sid);
    assert.ok(index >= 0, `Option ${value} in ${css}`);
    await click(css, sid);
    await cdp('Input.dispatchKeyEvent', {type: 'keyDown', key: 'Home', code: 'Home'}, sid);
    await cdp('Input.dispatchKeyEvent', {type: 'keyUp', key: 'Home', code: 'Home'}, sid);
    for (let i = 0; i < index; i++) await cdp('Input.dispatchKeyEvent', {type: 'keyDown', key: 'ArrowDown', code: 'ArrowDown'}, sid);
    await cdp('Input.dispatchKeyEvent', {type: 'keyDown', key: 'Enter', code: 'Enter'}, sid);
    await cdp('Input.dispatchKeyEvent', {type: 'keyUp', key: 'Enter', code: 'Enter'}, sid);
    assert.equal(await read(`document.querySelector(${q(css)}).value`, sid), value);
  };
  const shot = async (name, sid) => {
    const {data} = await cdp('Page.captureScreenshot', {format: 'png'}, sid);
    fs.writeFileSync(path.join(OUT, name + '.png'), Buffer.from(data, 'base64'));
  };
  const openTab = async url => {
    const {targetId} = await cdp('Target.createTarget', {url: 'about:blank'}, null);
    const {sessionId: sid} = await cdp('Target.attachToTarget', {targetId, flatten: true}, null);
    for (const domain of ['Page', 'Runtime', 'Log', 'Network', 'DOM']) await cdp(domain + '.enable', {}, sid);
    await cdp('Page.navigate', {url}, sid);
    return sid;
  };
  const login = async (sid, username, password) => {
    await until(`!!document.querySelector('#username')`, sid, 10000);
    await fill('#username', username, sid);
    await fill('#password', password, sid);
    await click('#auth-submit', sid);
    await until("location.pathname!=='/login'", sid, 10000);
  };
  return {ready, socket, cdp, read, until, click, fill, select, shot, openTab, login};
}
let cookie = '';
async function api(csrf, route, body, binary = false) {
  const response = await fetch(base + route, {
    method: body === undefined ? 'GET' : 'POST',
    headers: {Origin: base, ...(cookie ? {Cookie: cookie} : {}), ...(csrf ? {'X-CSRF-Token': csrf} : {}),
      ...(body !== undefined ? {'Content-Type': binary ? 'application/octet-stream' : 'application/json'} : {})},
    body: body === undefined ? undefined : binary ? body : JSON.stringify(body)
  });
  const setCookie = response.headers.getSetCookie();
  if (setCookie.length) cookie = setCookie.map(x => x.split(';')[0]).join('; ');
  const text = await response.text();
  let data = {};
  try { data = JSON.parse(text); } catch { data = {raw: text}; }
  return {status: response.status, ok: response.ok, data};
}
async function test(name, fn) {
  try { await fn(); checks.push({name, status: 'passed'}); console.log('PASS ' + name); }
  catch (error) { checks.push({name, status: 'failed', error: error.message}); console.error('FAIL ' + name + ': ' + error.message); }
  write('result.partial.json', {base, checks, errors});
}
let customerClient = null, operatorClient = null;
try {
  await child(PYTHON, ['-c', `import sys; from pathlib import Path; sys.path.insert(0, ${JSON.stringify(path.join(ROOT, 'local'))}); import make_materials as m; m.make_source_a(); m.build_docx(Path(${JSON.stringify(path.join(TEMP, 'thesis.docx'))}), m.CITATIONS);`]);
  const customer = 'order_ui_' + stamp;
  const password = 'Synthetic-Only-12345';
  const registered = await api('', '/api/auth/register', {username: customer, password, display_name: '订单随附合成客户'});
  assert.ok(registered.ok, JSON.stringify(registered));
  const csrf = registered.data.csrf_token;
  const jid = (await api(csrf, '/api/jobs', {title: '随单摘选合成稿'})).data.job.id;
  const docx = fs.readFileSync(path.join(TEMP, 'thesis.docx'));
  assert.ok((await api(csrf, `/api/jobs/${jid}/files?kind=docx&name=thesis.docx`, docx, true)).ok);
  const pdf = fs.readFileSync('D:/CodexWork/tmp/zhiju-v06-test/materials/source-a.pdf');
  const uploaded = await api(csrf, `/api/jobs/${jid}/files?kind=pdf&name=source-a.pdf`, pdf, true);
  assert.ok(uploaded.ok, JSON.stringify(uploaded));
  const sourceId = uploaded.data.job.sources[0].id;
  const work = (await api(csrf, `/api/jobs/${jid}/research/works`, {title: '合成来源 A', doi: '10.1234/ORDER-UI'})).data.work;
  assert.ok((await api(csrf, `/api/jobs/${jid}/research/works/${work.id}/files`, {source_id: sourceId, version: work.version})).ok);
  const candidates = (await api(csrf, `/api/jobs/${jid}/research/evidence/preview`, {source_id: sourceId, pdf_page: 2, excerpt: 'A subscription of 500 pounds was recorded.'})).data.candidates;
  assert.ok(candidates.length, 'evidence candidates');
  const evidence = (await api(csrf, `/api/jobs/${jid}/research/evidence`, {work_id: work.id, source_id: sourceId, segments: [candidates[0]], note: '随单摘选合成备注'})).data.evidence;
  const claim = (await api(csrf, `/api/jobs/${jid}/research/claims`, {text: '订阅制度存在五百英镑的记载'})).data.claim;
  assert.ok((await api(csrf, `/api/jobs/${jid}/research/relations`, {claim_id: claim.id, evidence_id: evidence.id, claim_version: 1, evidence_version: 1, role: 'support', reason: '逐字材料支持'})).ok);
  write('fixture.json', {jid, work: work.id, evidence: evidence.id, customer});

  const customerChrome = await launchChrome(path.join(TEMP, 'chrome-customer'));
  customerClient = makeClient(customerChrome.endpoint, 'customer');
  await customerClient.ready;
  const customerTab = await customerClient.openTab(base + '/login');
  await customerClient.login(customerTab, customer, password);

  let orderId = null;
  await test('customer-attaches-selected-excerpt', async () => {
    await customerClient.cdp('Page.navigate', {url: base + '/orders'}, customerTab);
    await customerClient.until("!!document.querySelector('#job-select') && document.querySelector('#job-select').options.length>1", customerTab, 10000);
    assert.ok(await customerClient.read("document.querySelector('#submit-panel').open", customerTab), 'submit panel opens for a new customer');
    assert.equal(await customerClient.read("document.querySelector('#research-attach').checked", customerTab), false, 'attachment defaults to off');
    await customerClient.select('#job-select', jid, customerTab);
    await customerClient.until("document.querySelectorAll('[data-research-evidence]').length===1", customerTab, 10000);
    assert.ok((await customerClient.read("document.querySelector('#research-list').textContent", customerTab)).includes('合成来源 A'));
    await customerClient.click('#research-attach', customerTab);
    assert.equal(await customerClient.read("document.querySelector('#research-attach').checked", customerTab), true);
    await customerClient.click(`[data-research-evidence="${evidence.id}"]`, customerTab);
    assert.equal(await customerClient.read(`document.querySelector('[data-research-evidence="${evidence.id}"]').checked`, customerTab), true);
    await customerClient.click('#research-preview', customerTab);
    await customerClient.until("document.querySelector('#research-note').textContent.includes('已预览')", customerTab, 10000);
    const preview = await customerClient.read("document.querySelector('#research-preview-body').textContent", customerTab);
    assert.ok(preview.includes('A subscription of 500 pounds was recorded.'), preview);
    assert.equal(await customerClient.read("document.querySelector('#research-preview').textContent", customerTab), '预览所选范围', 'preview button keeps its label');
    const buttonBox = await customerClient.read("(()=>{const r=document.querySelector('#research-preview').getBoundingClientRect();return {w:Math.round(r.width),h:Math.round(r.height)};})()", customerTab);
    assert.ok(buttonBox.w < 200 && buttonBox.h < 60, JSON.stringify(buttonBox));
    await customerClient.shot('customer-preview', customerTab);
    await customerClient.fill('#order-brief', '重点核对第五百英镑这笔订阅记载与原文页码。', customerTab);
    await customerClient.click('#scope-consent', customerTab);
    await customerClient.click('#submit-order', customerTab);
    await customerClient.until("document.querySelector('#order-detail').textContent.includes('随单研究摘选')", customerTab, 15000);
    const detail = await customerClient.read("document.querySelector('#order-detail').textContent", customerTab);
    assert.ok(detail.includes('A subscription of 500 pounds was recorded.'), detail.slice(0, 400));
    assert.ok(detail.includes('逐字材料支持'), 'customer opinion travels with the order');
    assert.ok(await customerClient.read("!!document.querySelector('#order-detail a[href*=\"/research\"]')", customerTab), 'download link present');
    assert.ok((await customerClient.read("document.querySelector('#notification').textContent", customerTab)).includes('冻结'));
    orderId = await customerClient.read("document.querySelector('[data-order]').dataset.order", customerTab);
    await customerClient.shot('customer-order-detail', customerTab);
  });

  await test('customer-downloads-frozen-attachment', async () => {
    assert.ok(orderId, 'order created');
    const response = await api(csrf, `/api/orders/${orderId}/research`);
    assert.equal(response.status, 200, JSON.stringify(response).slice(0, 200));
    assert.equal(response.data.count, 1);
    assert.equal(response.data.items[0].excerpt, 'A subscription of 500 pounds was recorded.');
    assert.equal(response.data.items[0].opinions[0].reason, '逐字材料支持');
  });

  const operatorUser = 'order_op_' + stamp;
  const operatorPassword = 'Synthetic-Only-12345';
  const operatorRegistered = await api('', '/api/auth/register', {username: operatorUser, password: operatorPassword, display_name: '订单合成运营者'});
  assert.ok(operatorRegistered.ok, JSON.stringify(operatorRegistered));
  await child(PYTHON, ['-m', 'website.manage', '--data-dir', dataDir, 'operator', operatorUser]);
  const operatorChrome = await launchChrome(path.join(TEMP, 'chrome-operator'));
  operatorClient = makeClient(operatorChrome.endpoint, 'operator');
  await operatorClient.ready;
  const operatorTab = await operatorClient.openTab(base + '/login');
  await operatorClient.login(operatorTab, operatorUser, operatorPassword);

  await test('operator-sees-attachment-fact-only-before-taking', async () => {
    await operatorClient.cdp('Page.navigate', {url: base + '/operator'}, operatorTab);
    await operatorClient.until("!!document.querySelector('[data-order]')", operatorTab, 10000);
    await operatorClient.click(`[data-order="${orderId}"]`, operatorTab);
    await operatorClient.until("document.querySelector('#order-detail').textContent.includes('随单研究摘选')", operatorTab, 10000);
    const detail = await operatorClient.read("document.querySelector('#order-detail').textContent", operatorTab);
    assert.ok(detail.includes('接单前，运营者只能看到附带有摘选这一事实'), detail.slice(0, 400));
    assert.ok(!detail.includes('A subscription of 500 pounds was recorded.'), 'excerpt body must stay hidden');
    assert.equal(await operatorClient.read("!!document.querySelector('#order-detail a[href*=\"/research\"]')", operatorTab), false);
    await operatorClient.shot('operator-before-take', operatorTab);
    const status = await operatorClient.read(`fetch('/api/orders/${orderId}/research',{credentials:'same-origin'}).then(r=>r.status)`, operatorTab);
    assert.equal(status, 403, 'unassigned operator must not download the attachment');
  });

  await test('operator-reads-excerpts-after-taking', async () => {
    await operatorClient.click('#order-detail form[data-action="take"] button[type="submit"]', operatorTab);
    await operatorClient.until("document.querySelector('#order-detail').textContent.includes('A subscription of 500 pounds was recorded.')", operatorTab, 15000);
    const detail = await operatorClient.read("document.querySelector('#order-detail').textContent", operatorTab);
    assert.ok(detail.includes('逐字材料支持'));
    assert.ok(await operatorClient.read("!!document.querySelector('#order-detail a[href*=\"/research\"]')", operatorTab), 'download link appears after taking');
    const status = await operatorClient.read(`fetch('/api/orders/${orderId}/research',{credentials:'same-origin'}).then(r=>r.status)`, operatorTab);
    assert.equal(status, 200, 'assigned operator may download the attachment');
    await operatorClient.shot('operator-after-take', operatorTab);
  });

  write('result.json', {base, checks, errors});
  const failed = checks.filter(check => check.status !== 'passed');
  console.log(JSON.stringify({checks, errors, failed: failed.length}, null, 2));
  process.exitCode = failed.length ? 1 : 0;
} catch (error) {
  console.error('SETUP FAILURE: ' + error.message);
  write('result.json', {base, checks, errors, setup_failure: error.message});
  process.exitCode = 1;
} finally {
  try { customerClient?.socket.close(); } catch {}
  try { operatorClient?.socket.close(); } catch {}
  await pause(500);
}
