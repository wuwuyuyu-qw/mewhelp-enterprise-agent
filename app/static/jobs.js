"use strict";
mountAdminNav("/jobs");
const byId = id => document.getElementById(id);
const labels = {queued:"等待执行",starting:"启动中",running:"运行中",stopping:"正在停止",unknown:"结果待核实",ok:"已完成",failed:"失败",stopped:"已停止",idle:"未运行",unavailable:"状态不可用"};
const terminal = new Set(["ok","failed","stopped"]);
let offset = 0, selected = null, polling = false, initialized = false;
const pendingKeys = new Map();
const timeText = value => value ? new Date(value).toLocaleString("zh-CN") : "—";
async function request(path, options) {
  const response = await fetch(path, options);
  const body = await response.json();
  if (!response.ok) throw new Error(typeof body.detail === "string" ? body.detail : `请求失败 (${response.status})`);
  return body;
}
function node(tag, text) { const n = document.createElement(tag); n.textContent = text; return n; }
async function guarded(operation) {
  try { byId("error").textContent = ""; await operation(); }
  catch (error) { byId("error").textContent = error.message; }
}
async function catalog() {
  const result = await request("/api/jobs");
  const occupied = result.jobs.some(job => ["queued","starting","running","stopping","unknown"].includes(job.status));
  byId("catalog").replaceChildren();
  for (const job of result.jobs) {
    if (!initialized) { const option = node("option", job.title); option.value = job.name; byId("name").append(option); }
    const row = node("p", "");
    const button = node("button", job.title);
    button.disabled = !job.enabled || occupied;
    button.title = job.disabled_reason || (occupied ? "已有活动或待核实作业，请先处理该运行。" : "发起一次新运行");
    button.addEventListener("click", () => guarded(async () => {
      button.disabled = true;
      const key = pendingKeys.get(job.name) || crypto.randomUUID(); pendingKeys.set(job.name, key);
      const run = await request("/api/jobs/" + job.name, {method:"POST",headers:{"Idempotency-Key":key}});
      pendingKeys.delete(job.name); selected = run.run_id;
      await refresh();
    }).finally(() => { if (pendingKeys.has(job.name)) button.disabled = false; }));
    row.append(button, node("span", " · " + (job.disabled_reason || labels[job.status] || job.status)));
    byId("catalog").append(row);
  }
  initialized = true;
}
async function history() {
  const params = new URLSearchParams({offset:String(offset),limit:"20"});
  if (byId("name").value) params.set("name", byId("name").value);
  if (byId("state").value) params.set("status", byId("state").value);
  const result = await request("/api/job-runs?" + params);
  byId("runs").replaceChildren();
  for (const run of result.runs) {
    const row = document.createElement("tr");
    for (const text of [run.title,labels[run.status] || run.status,run.requested_by,timeText(run.created_at)]) row.append(node("td",text));
    const cell = node("td", ""), button = node("button", "查看");
    button.addEventListener("click", () => guarded(async () => {selected = run.run_id; await detail();}));
    cell.append(button); row.append(cell); byId("runs").append(row);
  }
  if (!result.runs.length) { const row = node("tr", ""); const cell = node("td", "没有匹配的运行记录"); cell.colSpan = 5; row.append(cell); byId("runs").append(row); }
  byId("previous").disabled = offset === 0; byId("next").disabled = !result.has_more;
  byId("page").textContent = `第 ${offset / 20 + 1} 页`;
}
async function detail() {
  if (!selected) return;
  const requested = selected;
  const run = await request("/api/job-runs/" + requested);
  if (selected !== requested) return;
  byId("detail").textContent = `${run.title} · ${run.run_id} · ${labels[run.status]} · ${run.reason || "—"} · 退出码 ${run.returncode ?? "—"}`;
  byId("log").textContent = run.log || "暂无日志；这不代表运行已完成。";
  byId("stop").hidden = terminal.has(run.status) || run.status === "unknown";
  byId("stop").disabled = run.status === "stopping";
  byId("resolution").hidden = run.status !== "unknown";
}
async function health() {
  const result = await request("/api/admin/agentops");
  byId("health").textContent = `LangGraph：${result.runtime.initialized ? "已初始化" : "未初始化"}；活动会话：${result.runtime.active_conversation_count}；作业库：${result.jobs.database}；Controller：${result.jobs.controller_ready ? "在线" : "未就绪"}；消息队列：${result.broker}`;
}
async function refresh() { await Promise.all([catalog(),history(),detail(),health()]); }
for (const state of ["queued","starting","running","stopping","unknown","ok","failed","stopped"]) {const option=node("option",labels[state]);option.value=state;byId("state").append(option);}
for (const id of ["name","state"]) byId(id).addEventListener("change", () => guarded(async () => {offset=0;await history();}));
byId("refresh").addEventListener("click", () => guarded(refresh));
byId("previous").addEventListener("click", () => guarded(async () => {offset=Math.max(0,offset-20);await history();}));
byId("next").addEventListener("click", () => guarded(async () => {offset+=20;await history();}));
byId("stop").addEventListener("click", () => guarded(async () => {await request(`/api/job-runs/${selected}/stop`,{method:"POST"});await refresh();}));
byId("resolution").addEventListener("submit", event => {event.preventDefault();guarded(async () => {
  await request(`/api/job-runs/${selected}/resolve`,{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify({confirmed_executor_stopped:byId("confirmed").checked,note:byId("note").value})});
  byId("confirmed").checked=false;byId("note").value="";await refresh();
});});
guarded(refresh);
setInterval(async () => {if(polling || document.hidden)return;polling=true;try{await guarded(refresh);}finally{polling=false;}},5000);
