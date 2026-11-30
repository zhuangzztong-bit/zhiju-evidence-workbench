import {spawn} from 'node:child_process';
import fs from 'node:fs';
import path from 'node:path';
import net from 'node:net';
import assert from 'node:assert/strict';
import {setTimeout as pause} from 'node:timers/promises';

// Standalone acceptance: fresh synthetic data, one owned server, native CDP only.
const ROOT = path.resolve(import.meta.dirname, '..');
const stamp = Date.now();
const TEMP = `D:/CodexWork/tmp/zhiju-v06-test/import-ui-${stamp}`;
const OUT = path.join(ROOT, 'artifacts', `import-ui-${stamp}`);
fs.mkdirSync(TEMP); fs.mkdirSync(OUT); fs.mkdirSync(path.join(TEMP,'materials'));
const STOP = path.join(TEMP,'stop-owned-server');
const PYTHON = path.join(ROOT,'.venv/Scripts/python.exe');
const env = {...process.env, SITE_DATA_DIR:path.join(TEMP,'data'), SITE_STOP_FILE:STOP,
  SITE_NOTES_AI_ENABLED:'false', SITE_SUBSCRIPTIONS_ENABLED:'false', SITE_OPENALEX_API_KEY:'',
  PYTHONDONTWRITEBYTECODE:'1', PYTHONIOENCODING:'utf-8', TEMP, TMP:TEMP, ZHIJU_TEST_ROOT:TEMP};
const checks=[], errors=[], network=[], interactions=[], jobs={};
let server, chrome, ws, base, sessionId, phase='setup', dialogAccept=false, intercept=null;
let cookie='', csrf='', serial=0;
const waiting=new Map(), pendingBodies=new Set();
function write(name,value){fs.writeFileSync(path.join(OUT,name),JSON.stringify(value,null,2));}
function child(command,args,options={}) {
  return new Promise((resolve,reject)=>{const p=spawn(command,args,{cwd:ROOT,env,...options});let text='';p.stdout?.on('data',x=>text+=x);p.stderr?.on('data',x=>text+=x);p.once('error',reject);p.once('exit',code=>code===0?resolve(text):reject(new Error(`${command} exited ${code}: ${text}`)));});
}
function cdp(method,params={},sid=sessionId){return new Promise((resolve,reject)=>{const id=++serial;const timer=setTimeout(()=>{waiting.delete(id);reject(new Error('CDP timeout: '+method));},12000);waiting.set(id,{resolve,reject,timer});ws.send(JSON.stringify({id,method,params,...(sid?{sessionId:sid}:{})}));});}
const read=async expression=>{const r=await cdp('Runtime.evaluate',{expression,returnByValue:true,awaitPromise:true});if(r.exceptionDetails)throw new Error(JSON.stringify(r.exceptionDetails));return r.result.value;};
async function waitFor(fn,label,timeout=10000){const deadline=Date.now()+timeout;while(Date.now()<deadline){if(await fn())return;await pause(70);}throw new Error('Wait failed: '+label);}
const until=(expr,timeout)=>waitFor(()=>read(expr).catch(()=>false),expr,timeout);
const q=JSON.stringify;
async function click(css){
  if(css!=='#notification button'&&await read("!!document.querySelector('#notification:not([hidden]) button')"))await click('#notification button');
  await until(`document.readyState==='complete' && !!document.querySelector(${q(css)})`);
  const {result}=await cdp('Runtime.evaluate',{expression:`document.querySelector(${q(css)})`});
  await cdp('DOM.scrollIntoViewIfNeeded',{objectId:result.objectId});await cdp('Runtime.releaseObject',{objectId:result.objectId});
  await until(`new Promise(resolve=>{const el=document.querySelector(${q(css)});if(!el||el.disabled){resolve(false);return;}let previous=el.getBoundingClientRect(),stable=0;const sample=()=>{const next=el.getBoundingClientRect();if(Math.abs(previous.top-next.top)<.5&&Math.abs(previous.left-next.left)<.5)stable++;else stable=0;previous=next;if(stable<3){requestAnimationFrame(sample);return;}const hit=document.elementFromPoint(next.x+next.width/2,next.y+next.height/2);resolve(hit===el||el.contains(hit));};requestAnimationFrame(sample);})`);
  const rect=await read(`(()=>{const r=document.querySelector(${q(css)}).getBoundingClientRect();return {x:r.x+r.width/2,y:r.y+r.height/2};})()`);
  interactions.push({phase,action:'click',css});
  await cdp('Input.dispatchMouseEvent',{type:'mousePressed',...rect,button:'left',clickCount:1});await cdp('Input.dispatchMouseEvent',{type:'mouseReleased',...rect,button:'left',clickCount:1});
}
async function key(key,code=key,modifiers=0){await cdp('Input.dispatchKeyEvent',{type:'keyDown',key,code,modifiers});await cdp('Input.dispatchKeyEvent',{type:'keyUp',key,code,modifiers});}
async function fill(css,value){await click(css);await cdp('Input.dispatchKeyEvent',{type:'keyDown',key:'a',code:'KeyA',modifiers:2,windowsVirtualKeyCode:65,commands:['selectAll']});await cdp('Input.dispatchKeyEvent',{type:'keyUp',key:'a',code:'KeyA',modifiers:2,windowsVirtualKeyCode:65});await cdp('Input.insertText',{text:value});assert.equal(await read(`document.querySelector(${q(css)}).value`),value);interactions.push({phase,action:'fill',css,value:css==='#password'?'[synthetic password]':value});}
async function select(css,value){const index=await read(`Array.from(document.querySelector(${q(css)}).options).findIndex(x=>x.value===${q(value)})`);assert.ok(index>=0,`Option ${value} in ${css}`);await click(css);await key('Home');for(let i=0;i<index;i++)await key('ArrowDown');await key('Enter');assert.equal(await read(`document.querySelector(${q(css)}).value`),value);}
async function upload(css,file){const {root}=await cdp('DOM.getDocument');const {nodeId}=await cdp('DOM.querySelector',{nodeId:root.nodeId,selector:css});await cdp('DOM.setFileInputFiles',{nodeId,files:[file]});interactions.push({phase,action:'upload',css,file});}
async function viewport(width,height){await cdp('Emulation.setDeviceMetricsOverride',{width,height,deviceScaleFactor:1,mobile:false});await read('document.fonts.ready.then(()=>new Promise(r=>requestAnimationFrame(()=>requestAnimationFrame(()=>r(true)))))');}
async function shot(name){const {data}=await cdp('Page.captureScreenshot',{format:'png',captureBeyondViewport:false});fs.writeFileSync(path.join(OUT,name+'.png'),Buffer.from(data,'base64'));}
async function evidence(name){await shot(name);write(name+'.json',await read(`({url:location.href,tab:state.tab,job:state.job?.id,dirty:state.dirty,busy:state.busy,focus:document.activeElement?.outerHTML,body:document.body.innerText,forms:Array.from(document.querySelectorAll('.research-library form')).map(f=>({html:f.outerHTML,values:Array.from(f.elements).map(x=>({name:x.name,value:x.type==='file'?Array.from(x.files||[]).map(f=>f.name):x.value,checked:x.checked,disabled:x.disabled}))}))})`));}
async function request(route,body,binary=false){const response=await fetch(base+route,{method:body===undefined?'GET':'POST',headers:{Origin:base,...(cookie?{Cookie:cookie}:{}),...(csrf?{'X-CSRF-Token':csrf}:{}),...(body!==undefined?{'Content-Type':binary?'application/octet-stream':'application/json'}:{})},body:body===undefined?undefined:binary?body:JSON.stringify(body)});if(response.headers.getSetCookie().length)cookie=response.headers.getSetCookie().map(x=>x.split(';')[0]).join('; ');const data=await response.json();assert.ok(response.ok,`${route}: ${response.status} ${JSON.stringify(data)}`);return data;}
const overview=job=>request(`/api/jobs/${job.id}/research/overview`);
async function go(job=jobs.main){
  // Each independent branch gets a fresh document. Accept only this explicit
  // between-case navigation's beforeunload, never the in-case guard tests.
  dialogAccept=true;try{await cdp('Page.navigate',{url:'about:blank'});await until("location.href==='about:blank'");}finally{dialogAccept=false;}
  await cdp('Page.navigate',{url:base+'/app'});await until(`!!document.querySelector('[data-job="${job.id}"]')`);await click(`[data-job="${job.id}"]`);await until(`state.job?.id===${q(job.id)} && !state.busy`);if(await read('state.tab')!=='sources')await click('#tab-sources');await until("!!document.querySelector('[data-library-form=manual]')");}
async function open(kind){const css=`[data-library-input]:has([data-library-form=${kind}])`;if(!await read(`document.querySelector(${q(css)}).open`))await click(css+' > summary');}
async function preview(kind){await click(`[data-library-form=${kind}] button[type=submit]`);await until("document.querySelector('[data-library-candidates]').getAttribute('aria-busy')==='false' && !document.querySelector('[data-library-message]').textContent.includes('正在')",16000);}
async function ready(){await until("!!document.querySelector('[data-library-preview-title]')",2500);}
async function choose(id,target){await click(`[data-library-check="${id}"]`);if(target)await select(`[data-library-target="${id}"]`,target);}
async function commit(){await click('[data-library-candidates] button[type=submit]');await until("!state.busy && !state.dirty && !!document.querySelector('[data-library-result-title]')");}
async function cancel(){dialogAccept=true;try{await click('[data-library-candidates] [data-discard-form]');}finally{dialogAccept=false;}await until("!document.querySelector('[data-library-preview-title]')");}
async function setupManual(title,extra={}){await open('manual');await fill('[data-library-form=manual] [name=title]',title);for(const [k,v] of Object.entries(extra))await fill(`[data-library-form=manual] [name=${k}]`,v);await preview('manual');await ready();}
async function mock(pattern,handler){intercept=handler;await cdp('Fetch.enable',{patterns:[{urlPattern:pattern,requestStage:'Request'}]});}
async function unmock(){await cdp('Fetch.disable').catch(()=>{});intercept=null;}
const fulfill=(params,body,status=200)=>cdp('Fetch.fulfillRequest',{requestId:params.requestId,responseCode:status,responseHeaders:[{name:'Content-Type',value:'application/json'}],body:Buffer.from(JSON.stringify(body)).toString('base64')});
function simulatedSearch(status='success') {return {preview_id:'synthetic-rendering-only',expires_at:'2099-01-01T00:00:00Z',source:'openalex',context:{simulation:true},rows:[{candidate_id:'1',index:1,metadata:{title:'<img src=x onerror="alert(1)">合成外来题录',authors:['<svg onload="alert(2)">王小明'],year:'2024',doi:'10.5555/synthetic',doi_original:'10.5555/synthetic',edition:'测试版',urls:['javascript:alert(1)','https://example.org/%0aunsafe','https://user:pass@example.org/','https://example.org/public']},errors:[],warnings:[],similar:[],duplicate:null,provenance:{source_name:'OpenAlex（明确故障/渲染模拟）',source_id:'synthetic'}}],search:{status,error:status==='success'?null:'明确故障模拟：上游不可用',query:'synthetic public query',year:null,open_access:false,page:1,per_page:20,total:1,has_more:false,cached:status!=='success',cache_stale:status!=='success',last_success_at:'2026-11-19T00:00:00Z',last_attempt_at:'2026-11-20T00:00:00Z',queried_at:'2026-11-19T00:00:00Z',retry_at:status==='rate_limited'?'2099-01-01T00:00:00Z':null}};}
let coreAvailable=true;
async function test(name,fn,{needsCore=false}={}){
  const filter=process.env.ZHIJU_IMPORT_CASES?.split(',');if(filter&&!filter.includes(name)){checks.push({name,status:'untested',reason:'Not selected in this run'});return;}
  if(needsCore&&!coreAvailable){checks.push({name,status:'untested',reason:'First common-preview product defect blocks this flow; no repeated timeouts'});return;}
  phase=name;try{const note=await fn();if(note){checks.push({name,status:'unverified',reason:note});console.log('UNVERIFIED '+name+': '+note);}else{checks.push({name,status:'passed'});console.log('PASS '+name);}}catch(error){checks.push({name,status:'failed',error:error.message});console.error('FAIL '+name+': '+error.message);await evidence('failure-'+name).catch(()=>{});if(name==='manual-preview-cancel-commit')coreAvailable=false;}finally{await unmock();write('result.partial.json',{base,checks,errors});}
}
try {
  await child(PYTHON,['-c',`import sys; from pathlib import Path; sys.path.insert(0, ${JSON.stringify(path.join(ROOT,'local'))}); import make_materials as m; m.make_source_a(); m.build_docx(m.OUT/'thesis-main.docx',m.CITATIONS); (m.OUT/'gb18030.ris').write_bytes('TY  - JOUR\\nTI  - 中文编码验证\\nAU  - 王小明\\nAU  - 李华\\nER  - \\n'.encode('gb18030'))`]);
  const probe=net.createServer();await new Promise(r=>probe.listen(0,'127.0.0.1',r));const port=probe.address().port;await new Promise(r=>probe.close(r));base=`http://127.0.0.1:${port}`;env.SITE_BASE_URL=base;env.ZHIJU_PREVIEW_URL=base;
  const log=fs.openSync(path.join(OUT,'server.log'),'a');server=spawn(PYTHON,['-m','website.serve','--host','127.0.0.1','--port',String(port)],{cwd:ROOT,env,stdio:['ignore',log,log]});fs.closeSync(log);
  write('instance.json',{url:base,pid:server.pid,stop_file:STOP,data:env.SITE_DATA_DIR,synthetic:true});
  await waitFor(async()=>{if(server.exitCode!==null)throw new Error('Owned server exited');try{return (await (await fetch(base+'/api/health')).json()).ok;}catch{return false;}},'owned server readiness',15000);
  const username='import_'+stamp,password='Synthetic-Only-12345';csrf=(await request('/api/auth/register',{username,password,display_name:'统一题录合成验收'})).csrf_token;
  for(const name of ['main','second','pdf'])jobs[name]=(await request('/api/jobs',{title:`合成验收 ${name}`})).job;
  await request(`/api/jobs/${jobs.pdf.id}/files?kind=pdf&name=source-a.pdf`,fs.readFileSync(path.join(TEMP,'materials/source-a.pdf')),true);
  const profile=path.join(TEMP,'chrome-isolated');fs.mkdirSync(profile);
  chrome=spawn('C:/Program Files/Google/Chrome/Application/chrome.exe',['--headless=new','--remote-debugging-port=0',`--user-data-dir=${profile}`,'--no-first-run','--no-default-browser-check','--disable-features=TranslateUI','--force-color-profile=srgb','about:blank'],{stdio:['ignore','ignore','pipe']});
  const endpoint=await new Promise((resolve,reject)=>{let out='';const timer=setTimeout(()=>reject(new Error('Chrome startup timeout')),15000);chrome.once('error',reject);chrome.stderr.on('data',chunk=>{out+=chunk;const m=out.match(/DevTools listening on (ws:\/\/[^\s]+)/);if(m){clearTimeout(timer);resolve(m[1]);}});});
  ws=new WebSocket(endpoint);await new Promise((r,j)=>{ws.onopen=r;ws.onerror=j;});
  const responses=new Map();
  ws.onmessage=event=>{const message=JSON.parse(event.data);if(message.id){const item=waiting.get(message.id);if(!item)return;waiting.delete(message.id);clearTimeout(item.timer);message.error?item.reject(new Error(JSON.stringify(message.error))):item.resolve(message.result);return;}if(message.sessionId!==sessionId)return;const p=message.params;
    if(message.method==='Runtime.exceptionThrown')errors.push({phase,kind:'exception',details:p.exceptionDetails});
    if(message.method==='Log.entryAdded'&&['error','warning'].includes(p.entry.level))errors.push({phase,kind:'console',...p.entry});
    if(message.method==='Page.javascriptDialogOpening'){interactions.push({phase,action:'dialog',message:p.message,accept:dialogAccept});cdp('Page.handleJavaScriptDialog',{accept:dialogAccept}).catch(()=>{});}
    if(message.method==='Fetch.requestPaused'){if(intercept)Promise.resolve(intercept(p)).catch(error=>errors.push({phase,kind:'intercept',error:error.message}));else cdp('Fetch.continueRequest',{requestId:p.requestId}).catch(()=>{});}
    if(message.method==='Network.requestWillBeSent'&&p.request.url.includes('/research/'))network.push({phase,event:'request',requestId:p.requestId,url:p.request.url,method:p.request.method,body:p.request.postData});
    if(message.method==='Network.responseReceived'&&p.response.url.includes('/research/')){const row={phase,event:'response',requestId:p.requestId,url:p.response.url,status:p.response.status};network.push(row);responses.set(p.requestId,row);}
    if(message.method==='Network.loadingFinished'&&responses.has(p.requestId)){const row=responses.get(p.requestId);const promise=cdp('Network.getResponseBody',{requestId:p.requestId}).then(r=>{try{row.body=JSON.parse(r.body);}catch{row.body=r.body;}}).catch(e=>row.bodyError=e.message);pendingBodies.add(promise);promise.finally(()=>pendingBodies.delete(promise));}
  };
  const {targetId}=await cdp('Target.createTarget',{url:'about:blank'});({sessionId}=await cdp('Target.attachToTarget',{targetId,flatten:true}));
  for(const domain of ['Page','Runtime','Log','Network','DOM'])await cdp(domain+'.enable');
  await viewport(1440,900);await cdp('Page.navigate',{url:base+'/login'});await until("!!document.querySelector('#username')");await fill('#username',username);await fill('#password',password);await click('#auth-submit');await until("location.pathname!=='/login'");
  await test('manual-preview-cancel-commit',async()=>{
    await go();const before=(await overview(jobs.main)).works.length;
    await setupManual('独立手工题录',{authors:'王小明；李华',year:'2024',edition:'第二版',doi:'https://doi.org/10.5555/UI-MANUAL'});
    assert.equal(await read("document.querySelector('[data-library-check]').checked"),false);assert.equal(await read("document.querySelector('[data-library-candidates] button[type=submit]').disabled"),true);assert.equal((await overview(jobs.main)).works.length,before);await evidence('manual-preview');
    await cancel();assert.equal((await overview(jobs.main)).works.length,before);assert.equal(await read("document.querySelector('[data-library-form=manual] [name=title]').value"),'独立手工题录');
    await preview('manual');await ready();await choose('1');await commit();const works=(await overview(jobs.main)).works;assert.equal(works.length,before+1);assert.deepEqual(works[0].authors,['王小明','李华']);assert.equal(works[0].doi,'10.5555/ui-manual');assert.ok((await read("document.querySelector('.library-result').textContent")).includes('新增 1'));await evidence('manual-committed');
  });
  await test('duplicate-explicit-merge',async()=>{
    await go();const before=(await overview(jobs.main)).works;await setupManual('同 DOI 外来改名',{doi:'10.5555/ui-manual',authors:'另一作者'});assert.ok((await read("document.querySelector('[data-library-content]').textContent")).includes('相同 DOI'));
    assert.equal(await read("Array.from(document.querySelector('[data-library-target]').options).some(x=>x.value==='new')"),false);await choose('1');await click('[data-library-candidates] button[type=submit]');await until("document.querySelector('[data-library-message]').textContent.includes('请明确')");assert.equal((await overview(jobs.main)).works.length,before.length);await select('[data-library-target]',before[0].id);await commit();const after=(await overview(jobs.main)).works;assert.equal(after.length,before.length);assert.equal(after[0].title,before[0].title);assert.ok((await read("document.querySelector('.library-result').textContent")).includes('合并 1'));await evidence('duplicate-merge');
  },{needsCore:true});
  await test('ris-chinese-bad-batch-conflicts',async()=>{
    await go();const ris='TY  - JOUR\nTI  - 中文甲记录\nAU  - 王小明\nAU  - 李华\nDO  - 10.5555/ris-batch\nER  - \nTY  - JOUR\nAU  - 缺少题名\nER  - \nTY  - JOUR\nTI  - 同批冲突标题\nAU  - 张三\nDO  - 10.5555/ris-batch\nER  - \n';const file=path.join(TEMP,'materials/mixed.ris');fs.writeFileSync(file,ris);fs.writeFileSync(path.join(OUT,'mixed.ris'),ris);
    await open('ris');await upload('[data-library-form=ris] [name=ris]',file);await preview('ris');await ready();assert.equal(await read("document.querySelectorAll('[data-library-check]').length"),3);assert.equal(await read("document.querySelector('[data-library-check="+'"2"'+"]').disabled"),true);assert.ok((await read("document.querySelector('[data-library-content]').textContent")).includes('同时勾选将归并'));await choose('1','identity');await choose('3','identity');await evidence('ris-mixed-preview');await commit();const result=await read("document.querySelector('.library-result').textContent");assert.ok(result.includes('新增 1')&&result.includes('合并 1')&&result.includes('失败 1'));const row=(await overview(jobs.main)).works.find(w=>w.doi==='10.5555/ris-batch');assert.equal(row.title,'中文甲记录');assert.deepEqual(row.authors,['王小明','李华']);await evidence('ris-mixed-committed');
  },{needsCore:true});
  await test('ris-encoding',async()=>{
    await go();await open('ris');await upload('[data-library-form=ris] [name=ris]',path.join(TEMP,'materials/gb18030.ris'));await select('[data-library-form=ris] [name=encoding]','gb18030');await preview('ris');await ready();assert.ok((await read("document.querySelector('[data-library-content]').textContent")).includes('王小明；李华'));await evidence('ris-gb18030');await cancel();
    const utf16=path.join(TEMP,'materials/utf16.ris');fs.writeFileSync(utf16,Buffer.concat([Buffer.from([255,254]),Buffer.from('TY  - JOUR\nTI  - UTF16 编码样本\nAU  - 中文作者\nER  - \n','utf16le')]));await upload('[data-library-form=ris] [name=ris]',utf16);await select('[data-library-form=ris] [name=encoding]','auto');await preview('ris');await ready();assert.ok((await read("document.querySelector('[data-library-content]').textContent")).includes('UTF16 编码样本'));await cancel();
    const bad=path.join(TEMP,'materials/invalid-utf8.ris');fs.writeFileSync(bad,Buffer.from([255,255,0,255]));await upload('[data-library-form=ris] [name=ris]',bad);await select('[data-library-form=ris] [name=encoding]','utf-8');await preview('ris');assert.ok((await read("document.querySelector('[data-library-message]').textContent")).includes('预览失败'));assert.equal(await read("document.querySelector('[data-library-form=ris] [name=ris]').files.length"),1);await evidence('ris-encoding-error');
  },{needsCore:true});
  await test('ten-row-pagination-cross-page-selection',async()=>{
    await go();const before=(await overview(jobs.main)).works.length;const ris=Array.from({length:12},(_,i)=>`TY  - JOUR\nTI  - Pagination synthetic unique ${i+1}\nDO  - 10.5555/page-${i+1}\nER  - \n`).join('');const file=path.join(TEMP,'materials/twelve.ris');fs.writeFileSync(file,ris);fs.writeFileSync(path.join(OUT,'twelve.ris'),ris);await open('ris');await upload('[data-library-form=ris] [name=ris]',file);await preview('ris');await ready();assert.equal(await read("document.querySelectorAll('[data-library-check]').length"),10);await choose('1');await click('[data-library-page="1"]');assert.equal(await read("document.querySelectorAll('[data-library-check]').length"),2);await choose('11');await click('[data-library-page="-1"]');assert.equal(await read("document.querySelector('[data-library-check="+'"1"'+"]').checked"),true);assert.ok((await read("document.querySelector('[data-library-selected]').textContent")).includes('2 项'));await evidence('cross-page-selected');await commit();assert.equal((await overview(jobs.main)).works.length,before+2);assert.ok((await read("document.querySelector('.library-result').textContent")).includes('跳过 10'));await evidence('pagination-commit');
  },{needsCore:true});
  await test('batch-target-semantics',async()=>{
    await go();
    const before = (await overview(jobs.main)).works.length;
    const file = path.join(TEMP,'materials/batch-target.ris');
    const ris = 'TY  - JOUR\nTI  - First batch semantic title\nAU  - First Author\nDO  - 10.5555/batch-semantic\nER  - \nTY  - JOUR\nTI  - Conflicting second title\nAU  - Second Author\nDO  - 10.5555/batch-semantic\nER  - \n';
    fs.writeFileSync(file,ris);fs.writeFileSync(path.join(OUT,'batch-target.ris'),ris);
    await open('ris');await upload('[data-library-form=ris] [name=ris]',file);await preview('ris');await ready();
    for (const id of ['1','2']) {
      assert.equal(await read(`document.querySelector('[data-library-target="${id}"]').value`),'');
      assert.equal(await read(`Array.from(document.querySelector('[data-library-target="${id}"]').options).some(x=>x.value==='new')`),false);
      await choose(id);
    }
    await click('[data-library-candidates] button[type=submit]');
    await until("document.querySelector('[data-library-message]').textContent.includes('请明确')");
    assert.equal(network.filter(x=>x.phase===phase&&x.event==='request'&&x.url.endsWith('/imports/commit')).length,0);
    assert.equal((await overview(jobs.main)).works.length,before);
    await evidence('batch-target-needs-confirmation');
    for (const id of ['1','2']) await select(`[data-library-target="${id}"]`,'identity');
    const selectedLabels = await read("Array.from(document.querySelectorAll('[data-library-target]')).map(s=>s.selectedOptions[0].textContent)");
    assert.ok(selectedLabels.every(label=>label.includes('同批选中项归并')));
    await evidence('batch-target-explicit-identity');await commit();
    await waitFor(()=>network.some(x=>x.phase===phase&&x.url.endsWith('/imports/commit')&&x.body?.counts),'batch commit evidence');
    const receipt = network.find(x=>x.phase===phase&&x.url.endsWith('/imports/commit')&&x.body?.counts).body;
    assert.deepEqual(receipt.counts,{added:1,merged:1,skipped:0,failed:0});
    const submitted = JSON.parse(network.find(x=>x.phase===phase&&x.event==='request'&&x.url.endsWith('/imports/commit')).body);
    assert.ok(submitted.selected.every(choice=>choice.decision==='identity'));
    const saved = (await overview(jobs.main)).works.find(w=>w.doi==='10.5555/batch-semantic');
    assert.equal(saved.title,'First batch semantic title');assert.deepEqual(saved.authors,['First Author']);assert.equal(saved.provenance.length,2);
    write('batch-target-verdict.json',{selectedLabels,submitted,receipt,expected:'No non-merge option for known batch identity; no request until explicit choice; only confirmed identity merging succeeds.'});
    await evidence('batch-target-confirmed-merge');
    fs.writeFileSync(file,ris.replaceAll('batch-semantic','batch-single'));
    await open('ris');await upload('[data-library-form=ris] [name=ris]',file);await preview('ris');await ready();
    await choose('2','identity');await commit();
    const single = (await overview(jobs.main)).works.find(w=>w.doi==='10.5555/batch-single');
    assert.equal(single.title,'Conflicting second title');assert.equal(single.provenance.length,1);
    assert.ok((await read("document.querySelector('.library-result').textContent")).includes('合并 0'));
    await evidence('batch-target-only-second');
  },{needsCore:true});
  await test('ris-reimport-and-identity-conflict',async()=>{
    await go();const before=(await overview(jobs.main)).works.length;const file=path.join(TEMP,'materials/identity.ris');const ris='TY  - JOUR\nTI  - Identified source alpha\nID  - source-identity-1\nDB  - Synthetic catalog\nDO  - 10.5555/identity-a\nER  - \nTY  - JOUR\nTI  - Conflicting source beta\nID  - source-identity-1\nDB  - Synthetic catalog\nDO  - 10.5555/identity-b\nER  - \n';fs.writeFileSync(file,ris);fs.writeFileSync(path.join(OUT,'identity.ris'),ris);await open('ris');await upload('[data-library-form=ris] [name=ris]',file);await preview('ris');await ready();assert.equal(await read('document.querySelector(\'[data-library-check="2"]\').disabled'),true);assert.ok((await read("document.querySelector('[data-library-content]').textContent")).includes('同批来源标识对应不同 DOI'));await choose('1');await commit();const work=(await overview(jobs.main)).works.find(w=>w.doi==='10.5555/identity-a');assert.equal((await overview(jobs.main)).works.length,before+1);const version=work.version;
    await open('ris');await upload('[data-library-form=ris] [name=ris]',file);await preview('ris');await ready();assert.equal(await read('document.querySelector(\'[data-library-target="1"]\').value'),'');await choose('1',work.id);await commit();assert.ok((await read("document.querySelector('.library-result').textContent")).includes('跳过 1'));assert.equal((await overview(jobs.main)).works.find(w=>w.id===work.id).version,version);await evidence('ris-identity-repeat');
  },{needsCore:true});
  await test('manual-untrusted-metadata-real-input',async()=>{
    await go();const title='<img src=x onerror="alert(1)">合成安全样本';await setupManual(title,{authors:'<svg onload="alert(2)">中文作者',urls:'javascript:alert(1)\nhttps://example.org/public\nhttps://example.org/%0aunsafe'});assert.equal(await read("document.querySelectorAll('.research-library img, .research-library svg, .research-library a[href^=\"javascript:\"]').length"),0);assert.ok((await read("document.querySelector('[data-library-content]').textContent")).includes('未通过安全校验'));await choose('1','new');await commit();assert.equal((await overview(jobs.main)).works.find(w=>w.title===title).title,title);assert.equal(await read("document.querySelectorAll('.research-library img, .research-library svg, .research-library a[href^=\"javascript:\"]').length"),0);await evidence('manual-safe-input-committed');
  },{needsCore:true});
  await test('pdf-link-edit-history',async()=>{
    await go(jobs.pdf);await setupManual('手工关联的独立来源',{authors:'合成作者',edition:'初版'});await choose('1');await commit();let work=(await overview(jobs.pdf)).works.find(w=>w.title==='手工关联的独立来源');const source=(await request(`/api/jobs/${jobs.pdf.id}`)).job.sources[0];await select(`[data-library-link="${work.id}"] [name=source_id]`,source.id);await click(`[data-library-link="${work.id}"] button[type=submit]`);await until('!state.busy && !state.dirty');work=(await overview(jobs.pdf)).works.find(w=>w.id===work.id);assert.equal(work.files.length,1);assert.equal(work.files[0].file_sha256.length,64);const version=work.version;
    await click(`details:has(> [data-library-edit="${work.id}"]) > summary`);await fill(`[data-library-edit="${work.id}"] [name=edition]`,'修订版');await fill(`[data-library-edit="${work.id}"] [name=authors]`,'');await click(`[data-library-edit="${work.id}"] button[type=submit]`);await until('!state.busy && !state.dirty');work=(await overview(jobs.pdf)).works.find(w=>w.id===work.id);assert.equal(work.version,version+1);assert.equal(work.edition,'修订版');assert.deepEqual(work.authors,[]);assert.ok(work.history.some(h=>h.edition==='初版'&&h.authors.includes('合成作者')));await click(`.research-work-list article:has([data-library-edit="${work.id}"]) > details:nth-of-type(2) > summary`);await evidence('pdf-link-history');
  },{needsCore:true});
  await test('independent-form-drafts',async()=>{
    await go();await open('manual');await fill('[data-library-form=manual] [name=title]','独立手工草稿');await open('search');await fill('[data-library-form=search] [name=query]','public draft keywords');await preview('manual');await ready();await choose('1','new');await click('[data-library-candidates] button[type=submit]');await until("document.querySelector('[data-library-message]').textContent.includes('其他表单')");await click('[data-library-form=search] [data-discard-form]');assert.equal(await read("document.querySelector('[data-library-form=manual] [name=title]').value"),'独立手工草稿');await cancel();assert.equal(await read('state.dirty'),false);await evidence('independent-drafts');
  },{needsCore:true});
  await test('pending-input-changes-and-cancel-switch',async()=>{
    await go();await open('manual');await fill('[data-library-form=manual] [name=title]','等待前题名');let pending;await mock('*/imports/manual/preview',p=>{pending=p;});await click('[data-library-form=manual] button[type=submit]');await waitFor(()=>!!pending,'paused manual');await fill('[data-library-form=manual] [name=title]','等待中新题名');await cdp('Fetch.continueRequest',{requestId:pending.requestId});await until("document.querySelector('[data-library-message]').textContent.includes('旧响应未应用')");assert.equal(await read("document.querySelector('[data-library-form=manual] [name=title]').value"),'等待中新题名');assert.equal(await read("!!document.querySelector('[data-library-preview-title]')"),false);await unmock();
    await click(`[data-job="${jobs.second.id}"]`);assert.equal(await read('state.job.id'),jobs.main.id);assert.equal(await read("document.querySelector('[data-library-form=manual] [name=title]').value"),'等待中新题名');await evidence('pending-input-and-cancel-switch');
  });
  await test('cancel-pending-preview',async()=>{
    await go();await open('manual');await fill('[data-library-form=manual] [name=title]','取消中的题名');let pending;await mock('*/imports/manual/preview',p=>{pending=p;});await click('[data-library-form=manual] button[type=submit]');await waitFor(()=>!!pending,'paused manual cancellation');await click('[data-library-candidates] [data-discard-form]');await cdp('Fetch.continueRequest',{requestId:pending.requestId});await waitFor(()=>network.some(x=>x.phase===phase&&x.event==='response'),'cancelled response received');assert.equal(await read("!!document.querySelector('[data-library-preview-title]')"),false);assert.equal(await read("document.querySelector('[data-library-form=manual] [name=title]').value"),'取消中的题名');await evidence('cancel-pending');
  });
  await test('openalex-live-explicit-nextpage-and-save',async()=>{
    await go();await open('search');await fill('[data-library-form=search] [name=query]','bibliometrics');await preview('search');await ready();await waitFor(()=>network.some(x=>x.phase===phase&&x.body?.search),'search evidence body');let response=network.filter(x=>x.phase===phase&&x.body?.search).at(-1).body;write('openalex-live-page1-response.json',response);await evidence('openalex-live-page1');
    assert.equal(network.filter(x=>x.phase===phase&&x.event==='request'&&x.url.endsWith('/search')).length,1,'Search must not fire an automatic extra request');
    if(response.search.status!=='success') return `真实上游检索本次未成功（${response.search.status}）：${response.search.error||''}；产品按约定返回状态与错误，本次不计为在线通过。`;
    assert.ok(response.rows.length>0);assert.ok(response.search.has_more,'Live search must provide a next page');
    await click('[data-library-search-page="1"]');await until("document.querySelector('[data-library-content]').textContent.includes('检索第 2 页') && document.querySelector('[data-library-candidates]').getAttribute('aria-busy')==='false'",16000);await waitFor(()=>network.some(x=>x.phase===phase&&x.body?.search?.page===2),'page2 response');response=network.filter(x=>x.phase===phase&&x.body?.search?.page===2).at(-1).body;write('openalex-live-page2.json',response);assert.equal(network.filter(x=>x.phase===phase&&x.event==='request'&&x.url.endsWith('/search')).length,2,'Second page must be an explicit request');
    if(response.search.status!=='success') return `真实上游第二页本次未成功（${response.search.status}）：${response.search.error||''}；第一页成功并已入库前置检查通过，本次不计为在线通过。`;
    const row=response.rows.find(x=>x.metadata&&!x.errors.length);assert.ok(row);await choose(row.candidate_id);if(await read(`document.querySelector('[data-library-target="${row.candidate_id}"]').value`)==='')await select(`[data-library-target="${row.candidate_id}"]`,row.duplicate?.id||'new');await commit();assert.ok((await overview(jobs.main)).works.some(w=>w.title===row.metadata.title));await evidence('openalex-live-saved');
  },{needsCore:true});
  await test('search-failure-retry-stale-429-simulated',async()=>{
    await go();await open('search');await fill('[data-library-form=search] [name=query]','synthetic public query');await mock('*/research/search',p=>fulfill(p,{error:'明确故障模拟 HTTP 503'},503));await preview('search');assert.ok((await read("document.querySelector('[data-library-message]').textContent")).includes('503')||(await read("document.querySelector('[data-library-message]').textContent")).includes('故障模拟'));assert.equal(await read("document.querySelector('[data-library-form=search] [name=query]').value"),'synthetic public query');await evidence('search-503-simulated');await unmock();
    await mock('*/research/search',p=>fulfill(p,{error:'明确故障模拟 HTTP 429'},429));await preview('search');assert.ok((await read("document.querySelector('[data-library-message]').textContent")).includes('429'));await evidence('search-http429-simulated');await unmock();
    await mock('*/research/search',p=>fulfill(p,simulatedSearch('unavailable')));await preview('search');await ready();let text=await read("document.querySelector('[data-library-content]').textContent");assert.ok(text.includes('缓存已过期')&&text.includes('2026-11-19T00:00:00Z')&&text.includes('不代表本次检索成功'));await evidence('search-stale-simulated');await unmock();
    await mock('*/research/search',p=>fulfill(p,simulatedSearch('rate_limited')));await preview('search');await ready();assert.ok((await read("document.querySelector('[data-library-content]').textContent")).includes('检索受限流'));const requests=network.filter(x=>x.phase===phase&&x.event==='request').length;await click('[data-library-force]');await until("document.querySelector('[data-library-message]').textContent.includes('强制检索也不能绕过')");assert.equal(network.filter(x=>x.phase===phase&&x.event==='request').length,requests);await evidence('search-rate-limited-simulated');
  });
  await test('safe-metadata-mobile-keyboard-simulated',async()=>{
    await go();await open('search');await fill('[data-library-form=search] [name=query]','synthetic public query');await mock('*/research/search',p=>fulfill(p,simulatedSearch()));await preview('search');await ready();assert.equal(await read("document.querySelectorAll('.research-library img, .research-library svg, .research-library a[href^=\"javascript:\"]').length"),0);assert.ok((await read("document.querySelector('[data-library-content]').textContent")).includes('<img src=x'));assert.equal(await read("document.querySelectorAll('[data-library-content] a').length"),1);assert.equal(await read("document.querySelector('[data-library-content] a').rel"),'noopener noreferrer');await viewport(390,844);await click('[data-library-check]');await key('Tab');assert.equal(await read('document.activeElement.tagName'),'A');await click('[data-library-target]');await key('Tab');await evidence('mobile-keyboard-safe-metadata');assert.equal(await read('document.documentElement.scrollWidth>innerWidth'),false);await viewport(1440,900);
  });
  if(!process.env.ZHIJU_IMPORT_CASES && process.env.ZHIJU_SKIP_RESEARCH!=='1'){
    phase='original-33-regression';const logFile=fs.openSync(path.join(OUT,'research-regression.log'),'a');const regression=spawn(process.execPath,[path.join(ROOT,'local/research_ui.mjs')],{cwd:ROOT,env,stdio:['ignore',logFile,logFile]});fs.closeSync(logFile);const code=await new Promise((resolve,reject)=>{regression.once('error',reject);regression.once('exit',resolve);});checks.push({name:phase,status:code===0?'passed':'failed',exitCode:code,log:path.join(OUT,'research-regression.log')});
  }
} catch(error){checks.push({name:phase,status:'failed',error:error.stack});console.error(error);await evidence('fatal-'+phase).catch(()=>{});}
finally {
  if(ws?.readyState===WebSocket.OPEN){await Promise.allSettled([...pendingBodies]);await cdp('Browser.close',{},undefined).catch(()=>{});ws.close();}
  if(server&&server.exitCode===null){fs.writeFileSync(STOP,'normal shutdown requested by owned acceptance driver');const code=await new Promise((resolve,reject)=>{const timer=setTimeout(()=>reject(new Error('Owned server normal stop timed out')),20000);server.once('exit',code=>{clearTimeout(timer);resolve(code);});}).catch(error=>{checks.push({name:'normal-shutdown',status:'failed',error:error.message});return null;});write('shutdown.json',{pid:server.pid,stop_file:STOP,exitCode:code,normal:code===0});}
  write('network.json',network);write('interactions.json',interactions);write('console.json',errors);write('result.json',{base,artifacts:OUT,synthetic_data:TEMP,checks,errors});console.log('Artifacts: '+OUT);if(checks.some(x=>x.status==='failed'))process.exitCode=1;
}
