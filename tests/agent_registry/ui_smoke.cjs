// Synthetic UI responses only; no connection to the application or model providers.
const {chromium}=require('playwright');
const assert=require('node:assert/strict');
const fs=require('node:fs'), http=require('node:http'), path=require('node:path');
const root=path.resolve(__dirname,'../../app/static');
const server=http.createServer((req,res)=>{
  const name=req.url==='/agents'?'agents.html':req.url.startsWith('/static/')?req.url.slice(8):'';
  if(!['agents.html','agents.js','agent-releases.js','auth.js','admin.js','acceptance.css'].includes(name)){res.writeHead(404);res.end();return;}
  res.setHeader('Content-Type',name.endsWith('.js')?'text/javascript':name.endsWith('.css')?'text/css':'text/html; charset=utf-8');
  res.end(fs.readFileSync(path.join(root,name)));
});
const config={max_agent_steps:6,turn_timeout_seconds:120,max_task_tool_calls:12,max_identical_tool_calls:2,
  task_context_tokens:800,recall_top_k:50,rerank_top_k:10,rerank_min_score:0.3,subquery_split:true,evidence_confidence_threshold:0.3};
(async()=>{
  await new Promise(resolve=>server.listen(0,'127.0.0.1',resolve));
  const origin=`http://127.0.0.1:${server.address().port}`;
  const browser=await chromium.launch({headless:true,...(process.env.AGENTOPS_BROWSER_PATH?{executablePath:process.env.AGENTOPS_BROWSER_PATH}:{})});
  try{
    const page=await browser.newPage({viewport:{width:1200,height:1000}}), errors=[], requests=[], revisions=[];
    let registered=false, failFirst=true, outage=false;
    const releases=[];
    page.on('pageerror',error=>errors.push(error.message));
    await page.addInitScript(()=>{
      sessionStorage.setItem('mewhelp_access_token','synthetic-token');
      sessionStorage.setItem('mewhelp_authenticated_user',JSON.stringify({user_id:'operator',role:'admin'}));
    });
    await page.route('**/*',async route=>{
      const req=route.request(), url=new URL(req.url());
      if(url.origin!==origin)return route.abort();
      if(!url.pathname.startsWith('/api/'))return route.continue();
      assert.equal(req.headers().authorization,'Bearer synthetic-token');
      let body={},status=200;const p=url.pathname,base='/api/admin/agents';
      if(p==='/api/auth/me')body={user_id:'operator',role:'admin'};
      else if(p===base+'/mewhelp/runtime')body={config,applied_revision_id:null,activation_supported:false,runtime:{initialized:true}};
      else if(outage){status=503;body={detail:'unavailable'};}
      else if(p===base)body={agents:registered?[{id:'mewhelp'}]:[]};
      else if(p===base+'/mewhelp/register'){registered=true;body={id:'mewhelp'};}
      else if(p===base+'/mewhelp/revisions'&&req.method()==='POST'){
        const draft=req.postDataJSON();requests.push(draft.request_id);
        let saved=revisions.find(r=>r.request_id===draft.request_id);
        if(!saved){saved={...draft,id:`00000000-0000-4000-8000-${String(revisions.length+1).padStart(12,'0')}`,version:revisions.length+1,status:'draft',created_by:'operator',created_at:1800000000};revisions.unshift(saved);}
        body=saved;status=201;if(failFirst){failFirst=false;status=503;body={detail:'ambiguous response'};}
      }else if(p===base+'/mewhelp/revisions')body={revisions,has_more:false};
      else if(p===base+'/mewhelp/diff')body={changes:[{field:'max_agent_steps',before:6,after:9}],scope:'saved_drafts_only'};
      else if(p===base+'/mewhelp/releases'&&req.method()==='POST'){
        body={...req.postDataJSON(),id:`release-${releases.length+1}`,status:'intent',serving_applied:false};releases.unshift(body);status=202;
      }else if(p===base+'/mewhelp/releases')body={releases};
      else throw new Error('unexpected request '+p);
      await route.fulfill({status,contentType:'application/json',body:JSON.stringify(body)});
    });
    await page.goto(origin+'/agents');
    assert.equal(await page.locator('.mh-nav a.on').textContent(),'Agent 配置');
    await page.getByText('MewHelp · LangGraph · 尚未注册',{exact:true}).waitFor();
    assert.equal(await page.locator('#save').isDisabled(),true);
    await page.locator('#register').click();
    await page.getByText('MewHelp · LangGraph · 已注册 · 单 API 进程',{exact:true}).waitFor();
    await page.locator('#save').click();
    await page.locator('#error').filter({hasText:'503'}).waitFor();
    await page.locator('#save').click();
    await page.locator('#notice').filter({hasText:'已保存 v1'}).waitFor();
    assert.equal(requests[0],requests[1]);assert.equal(revisions.length,1);
    await page.locator('#config-max_agent_steps').fill('9');await page.locator('#save').click();
    await page.locator('#notice').filter({hasText:'已保存 v2'}).waitFor();
    assert.equal(revisions.length,2);assert.notEqual(requests[1],requests[2]);
    await page.locator('#compare').click();await page.locator('#diff').filter({hasText:'max_agent_steps'}).waitFor();
    assert.equal(JSON.parse(await page.locator('#runtime').textContent()).config.max_agent_steps,6);
    await page.locator('#history button').last().click();assert.equal(await page.locator('#config-max_agent_steps').inputValue(),'6');
    assert.equal(await page.getByRole('button',{name:/应用|启动/}).count(),0);
    await page.locator('#rehearse').click();await page.locator('#releases').filter({hasText:'release-1'}).waitFor();
    assert.equal(releases[0].revision_id,revisions[0].id);assert.equal(await page.locator('#rollback').isDisabled(),true);
    releases[0].status='verified';await page.locator('#release-refresh').click();await page.locator('#rollback').click();
    await page.locator('#releases').filter({hasText:'release-2'}).waitFor();assert.equal(releases[0].rollback_of,'release-1');
    if(process.env.AGENTOPS_UI_OUTPUT)await page.screenshot({path:process.env.AGENTOPS_UI_OUTPUT,fullPage:true});
    await page.setViewportSize({width:390,height:844});
    assert(await page.evaluate(()=>document.documentElement.scrollWidth<=window.innerWidth+1));
    outage=true;await page.locator('#refresh').click();await page.locator('#error').filter({hasText:'503'}).waitFor();
    assert.equal(await page.locator('#save').isDisabled(),true);
    assert.match(await page.locator('#runtime').textContent(),/initialized/);
    assert.deepEqual(errors,[]);
    console.log('PASS: registration, immutable draft editing, ambiguous-response retry, history, diff, runtime separation, outage, mobile layout; no browser errors');
  }finally{await browser.close();server.close();}
})().catch(error=>{console.error(error);server.close();process.exitCode=1;});
