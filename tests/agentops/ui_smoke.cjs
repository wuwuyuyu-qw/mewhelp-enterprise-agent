// Optional browser check. NODE_PATH points at an external Playwright installation.
// Only serves static source and synthetic API replies; never connects to MewHelp.
const { chromium } = require('playwright');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const http = require('node:http');
const path = require('node:path');
const root = path.resolve(__dirname, '../..', 'app/static');
const output = process.env.AGENTOPS_UI_OUTPUT;
const errors = [], submittedKeys = [], stoppedIds = [];
const names = ['kb-preview', 'kb-build', 'kb-repatch', 'kb-vectorize'];
const titles = ['材料清单与切块预览', '离线建库', '补丁式重嵌', '向量化'];
const id = n => n.toString(16).padStart(32, '0');
const makeRun = n => ({name: names[0], title: titles[0], run_id: id(n), status: 'ok', requested_by: 'operator', created_at: '2026-11-17T08:00:00Z', returncode: 0, log: 'synthetic log'});
let rows = Array.from({length:25}, (_,i) => makeRun(25-i)), failedFirst = false;
const server = http.createServer((req, res) => {
  const basename = req.url === '/jobs' ? 'jobs.html' : req.url.startsWith('/static/') ? req.url.slice(8) : '';
  if (!['jobs.html','jobs.js','auth.js','admin.js','acceptance.css'].includes(basename)) {res.writeHead(404);res.end();return;}
  res.setHeader('Content-Type', basename.endsWith('.js') ? 'text/javascript' : basename.endsWith('.css') ? 'text/css' : 'text/html; charset=utf-8');
  res.end(fs.readFileSync(path.join(root, basename)));
});
(async () => {
  await new Promise(resolve => server.listen(0, '127.0.0.1', resolve));
  const origin = `http://127.0.0.1:${server.address().port}`;
  const browser = await chromium.launch({headless:true, ...(process.env.AGENTOPS_BROWSER_PATH ? {executablePath:process.env.AGENTOPS_BROWSER_PATH} : {})});
  try {
    const page = await browser.newPage({viewport:{width:1280,height:1000}});
    page.on('pageerror', error => errors.push(error.message));
    await page.addInitScript(() => {
      sessionStorage.setItem('mewhelp_access_token','synthetic-token');
      sessionStorage.setItem('mewhelp_authenticated_user',JSON.stringify({user_id:'operator',role:'admin'}));
    });
    await page.route('**/*', async route => {
      const request = route.request(), url = new URL(request.url());
      if (url.origin !== origin) return route.abort();
      if (!url.pathname.startsWith('/api/')) return route.continue();
      assert.equal(request.headers().authorization, 'Bearer synthetic-token');
      let body, status = 200;
      const p = url.pathname, method = request.method();
      if (p === '/api/auth/me') body = {user_id:'operator',role:'admin'};
      else if (p === '/api/admin/agentops') body = {runtime:{initialized:true,active_conversation_count:0},jobs:{database:'ready',controller_ready:true},broker:'ready'};
      else if (p === '/api/jobs') body = {jobs:names.map((name,i) => ({name,title:titles[i],status:rows.find(r=>r.name===name)?.status || 'idle',enabled:i<3,disabled_reason:i===3?'首批暂未迁移':null}))};
      else if (p === '/api/jobs/kb-preview' && method === 'POST') {
        submittedKeys.push(request.headers()['idempotency-key']);
        if (!failedFirst) {failedFirst=true;status=503;body={detail:'synthetic ambiguous response'};}
        else {const run={...makeRun(100),status:'running',returncode:null};rows.unshift(run);body=run;status=202;}
      } else if (p === '/api/job-runs') {
        const filtered=rows.filter(r=>(!url.searchParams.get('name')||r.name===url.searchParams.get('name'))&&(!url.searchParams.get('status')||r.status===url.searchParams.get('status')));
        const offset=Number(url.searchParams.get('offset')||0),limit=Number(url.searchParams.get('limit')||20);
        body={runs:filtered.slice(offset,offset+limit),has_more:filtered.length>offset+limit};
      } else {
        const parts=p.split('/'), run=rows.find(r=>r.run_id===parts[3]);
        assert.ok(run, `unknown synthetic route ${p}`);
        if (parts[4]==='stop') {stoppedIds.push(run.run_id);run.status='stopped';status=202;}
        if (parts[4]==='resolve') {const data=request.postDataJSON();assert.equal(data.confirmed_executor_stopped,true);assert.ok(data.note.length>=10);run.status='failed';}
        body=run;
      }
      await route.fulfill({status,contentType:'application/json',body:JSON.stringify(body)});
    });
    await page.goto(origin+'/jobs');
    await page.waitForFunction(() => document.querySelectorAll('#runs tr').length===20);
    assert.equal(await page.locator('#catalog button:disabled').count(),1);
    await page.locator('#next').click();
    await page.waitForFunction(() => document.querySelectorAll('#runs tr').length===5);
    await page.locator('#previous').click();
    await page.waitForFunction(() => document.querySelectorAll('#runs tr').length===20);
    await page.locator('#catalog button').first().click();
    await page.waitForFunction(() => document.querySelector('#error').textContent.includes('synthetic'));
    await page.locator('#catalog button').first().click();
    await page.waitForFunction(() => document.querySelector('#detail').textContent.includes('运行中'));
    assert.equal(submittedKeys.length,2);assert.ok(submittedKeys[0]);assert.equal(submittedKeys[0],submittedKeys[1]);
    await page.locator('#stop').click();
    await page.waitForFunction(() => document.querySelector('#detail').textContent.includes('已停止'));
    assert.deepEqual(stoppedIds,[id(100)]);
    rows[0].status='unknown'; rows[0].log='<img src=x onerror="window.injected=true">';
    await page.locator('#refresh').click();
    await page.locator('#resolution').waitFor({state:'visible'});
    assert.equal(await page.locator('#stop').isVisible(),false);
    assert.equal(await page.locator('#log img').count(),0);
    assert.equal(await page.evaluate(()=>window.injected),undefined);
    if (output) {fs.mkdirSync(output,{recursive:true});await page.screenshot({path:path.join(output,'jobs-desktop.png'),fullPage:true});}
    await page.setViewportSize({width:390,height:844});
    assert.ok(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth+1));
    assert.ok(await page.locator('th').first().evaluate(el=>el.getBoundingClientRect().height<70));
    if(output) await page.screenshot({path:path.join(output,'jobs-mobile.png'),fullPage:true});
    await page.locator('#confirmed').check();
    await page.locator('#note').fill('Old worker stopped and partial writes verified.');
    await page.locator('#resolution button').click();
    await page.locator('#resolution').waitFor({state:'hidden'});
    await page.selectOption('#state','failed');
    await page.waitForFunction(()=>document.querySelectorAll('#runs tr').length===1);
    assert.deepEqual(errors,[]);
    console.log('UI smoke passed: auth headers, pagination, idempotency retry, exact stop, unknown resolve, text-only logs, mobile layout. Synthetic API only.');
  } finally {await browser.close();server.close();}
})().catch(error=>{console.error(error);server.close();process.exitCode=1;});
