/* Only admin APIs; saved drafts never feed the execution runtime. */
(function () {
  'use strict';
  if (window.mountAdminNav) window.mountAdminNav('/agents');
  const $ = id => document.getElementById(id), api = '/api/admin/agents';
  const fields = [
    ['max_agent_steps','Agent 最大步数',1,50,1], ['turn_timeout_seconds','单轮超时（秒；发布要求大于 0）',0,600,'any'],
    ['max_task_tool_calls','单任务工具调用上限',1,50,1], ['max_identical_tool_calls','相同工具调用上限',1,5,1],
    ['task_context_tokens','任务上下文预算',200,4000,1], ['recall_top_k','召回数量',1,200,1],
    ['rerank_top_k','精排数量',1,200,1], ['rerank_min_score','精排最低分',0,1,'any'],
    ['subquery_split','子查询拆分'], ['evidence_confidence_threshold','证据置信度阈值',0,1,'any'],
  ];
  let observed = null, registered = false, base = null, rows = [], pending = null, busy = false;
  for (const [key,label,min,max,step] of fields) {
    const wrapper=document.createElement('label'), input=document.createElement('input');
    wrapper.textContent=label; input.id='config-'+key; input.name=key;
    input.type=key==='subquery_split'?'checkbox':'number';
    if (input.type==='number') {input.min=min;input.max=max;input.step=step;input.required=true;}
    wrapper.append(input);$('fields').append(wrapper);
  }
  async function request(path, options) {
    const response=await fetch(api+path, options);
    if (!response.ok) throw new Error(response.status===403?'仅管理员可以管理 Agent 配置。':response.status===422?'配置无效，请检查字段范围与精排数量。':response.status===409?'请求冲突，请刷新并检查草稿。':`请求失败（${response.status}），请检查注册存储。`);
    return response.json();
  }
  function fill(config, parent=null) {
    for (const [key] of fields) {const input=$('config-'+key);if(input.type==='checkbox')input.checked=config[key];else input.value=config[key];}
    base=parent;pending=null;$('base').textContent=parent?'来源：已保存草稿 '+parent:'来源：当前进程配置观测';
  }
  function controls() {
    $('register').disabled=busy||registered;$('editor').disabled=busy||!registered||!observed;
    $('from-runtime').disabled=busy||!observed;$('compare').disabled=busy||rows.length<2;
  }
  async function action(fn) {
    if(busy)return;busy=true;controls();$('error').textContent='';
    try {await fn();} catch(error) {$('error').textContent=error.message;} finally {busy=false;controls();}
  }
  function historyTable() {
    $('history').replaceChildren();$('left').replaceChildren();$('right').replaceChildren();
    for(const row of rows) {
      const tr=document.createElement('tr');
      for(const text of [`v${row.version} · 草稿`,row.created_by,new Date(row.created_at*1000).toLocaleString()]) {const td=document.createElement('td');td.textContent=text;tr.append(td);}
      const td=document.createElement('td'), button=document.createElement('button');button.textContent='查看 / 以此新建';
      button.onclick=()=>{if(busy)return;$('detail').textContent=JSON.stringify(row,null,2);fill(row.config,row.id);};td.append(button);tr.append(td);$('history').append(tr);
      for(const id of ['left','right']) {const option=document.createElement('option');option.value=row.id;option.textContent=`v${row.version} · 草稿`;$(id).append(option);}
    }
    if(rows.length>1)$('left').value=rows[1].id;
    if(!rows.length)$('detail').textContent='暂无已保存版本。';
  }
  async function loadHistory(append=false) {
    const before=append&&rows.length?'&before='+rows[rows.length-1].version:'';
    const result=await request('/mewhelp/revisions?limit=20'+before);
    rows=append?rows.concat(result.revisions):result.revisions;historyTable();$('more').disabled=!result.has_more;
  }
  async function refresh() {
    // A storage outage must not hide the separate runtime observation.
    try {observed=await request('/mewhelp/runtime');$('runtime').textContent=JSON.stringify(observed,null,2);if(!$('config-max_agent_steps').value)fill(observed.config);}
    catch(error) {observed=null;$('runtime').textContent=error.message;}
    registered=false;
    $('identity').textContent='注册状态未知，正在查询存储…';
    const listing=await request('');registered=listing.agents.some(row=>row.id==='mewhelp');
    $('identity').textContent=registered?'MewHelp · LangGraph · 已注册 · 单 API 进程':'MewHelp · LangGraph · 尚未注册';
    if(registered)await loadHistory();
  }
  $('register').onclick=()=>action(async()=>{await request('/mewhelp/register',{method:'POST'});await refresh();});
  $('refresh').onclick=()=>action(refresh);
  $('from-runtime').onclick=()=>{if(observed&&!busy)fill(observed.config);};
  $('more').onclick=()=>action(()=>loadHistory(true));
  $('compare').onclick=()=>action(async()=>{$('diff').textContent=JSON.stringify(await request('/mewhelp/diff?left='+$('left').value+'&right='+$('right').value),null,2);});
  $('draft').onsubmit=event=>{
    event.preventDefault();action(async()=>{
      const config={};for(const [key] of fields){const input=$('config-'+key);config[key]=input.type==='checkbox'?input.checked:Number(input.value);}
      const payload=JSON.stringify({config,base_revision_id:base});
      if(!pending||pending.payload!==payload)pending={payload,request_id:crypto.randomUUID()};
      // Reuse request_id after an ambiguous transport failure; never create a duplicate on retry.
      const saved=await request('/mewhelp/revisions',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({...JSON.parse(payload),request_id:pending.request_id})});
      pending=null;base=saved.id;$('base').textContent='来源：已保存草稿 '+saved.id;
      $('notice').textContent=`已保存 v${saved.version} 草稿；当前 Runtime 配置未改变。`;
      $('detail').textContent=JSON.stringify(saved,null,2);await loadHistory();
    });
  };
  action(refresh);
})();
