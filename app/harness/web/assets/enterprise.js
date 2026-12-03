"use strict";
const $ = (id) => document.getElementById(id);
const prefix = "/api/enterprise";
const terminal = new Set(["completed", "failed", "cancelled", "unknown"]);
const labels = {queued: "排队中", running: "运行中", paused: "已暂停", completed: "已完成",
  failed: "失败", cancelling: "正在取消", cancelled: "已取消", unknown: "结果未知"};
const uuid = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;
const sessionKey = "enterprise-token";
let principal = null, active = null, history = [], watcher = null, pendingSend = null;
let approvalSummary = null, approvalRequest = null;

function node(tag, text, css) {
  const element = document.createElement(tag);
  element.textContent = text;
  if (css) element.className = css;
  return element;
}

function notice(text = "") {
  $("notice").textContent = text;
  $("notice").hidden = !text;
}

function requireLogin() {
  watcher?.abort();
  sessionStorage.removeItem(sessionKey);
  principal = active = pendingSend = approvalSummary = approvalRequest = null;
  history = [];
  $("customer-view").hidden = $("admin-view").hidden = $("history-panel").hidden = true;
  $("sign-out").hidden = true;
  $("new-run").disabled = true;
  $("account-name").textContent = "未登录";
  $("account-role").textContent = "";
  $("message").value = $("review-code").value = "";
  $("review-result").replaceChildren();
  $("skills").textContent = "登录后查看";
  $("instance").textContent = "";
  render();
  if (!$("login-dialog").open) $("login-dialog").showModal();
}

async function api(path, options = {}) {
  const headers = new Headers(options.headers);
  const token = sessionStorage.getItem(sessionKey);
  if (token && path !== "/api/auth/login") headers.set("Authorization", "Bearer " + token);
  const response = await fetch(path, {...options, headers, cache: "no-store"});
  if (response.status === 401 && path !== "/api/auth/login") requireLogin();
  if (response.ok) return response;
  let detail;
  try { detail = (await response.json()).detail; } catch (_) { /* response may be unavailable */ }
  const error = new Error(typeof detail === "string" ? detail : "请求未成功，请检查登录与输入");
  error.status = response.status;
  throw error;
}

const jsonPost = (body, signal) => ({
  method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify(body), signal,
});
const runPath = (run) => prefix + "/runs/" + run.id;
const historyKey = () => "enterprise-runs:" + principal.user_id;

function writeHistory(run) {
  if (!principal || !run?.id) return;
  const known = history.find((entry) => entry.id === run.id);
  if (known) Object.assign(known, {seq: Math.max(run.seq, known.seq), cid: run.cid ?? known.cid});
  else history.unshift({id: run.id, seq: run.seq, cid: run.cid});
  history = history.slice(0, 40);
  sessionStorage.setItem(historyKey(), JSON.stringify({history, current: active?.id ?? null}));
}

function drawHistory() {
  $("history").replaceChildren(...history.map((entry) => {
    const button = node("button", entry.cid ? "会话 #" + entry.cid : "运行 " + entry.id.slice(0, 8), "history-button");
    button.type = "button";
    button.setAttribute("aria-current", String(active?.id === entry.id));
    button.addEventListener("click", () => openRun(entry.id));
    return button;
  }));
}

function drawPause(run) {
  const pause = run?.pause;
  const host = $("pause");
  host.replaceChildren();
  if (run?.status !== "paused" || !pause) return;
  if (pause.kind === "tool_approval") {
    const card = node("div", "", "card");
    card.append(node("strong", "等待管理员批准委派给 mewhelp"));
    const input = node("input", "");
    input.id = "handoff-code";
    input.value = run.id + ":" + pause.interrupt_id;
    input.readOnly = true;
    input.setAttribute("aria-label", "审批交接码");
    const copy = node("button", "复制交接码", "link-button");
    copy.addEventListener("click", async () => {
      input.select();
      try { await navigator.clipboard.writeText(input.value); notice("已复制审批交接码"); }
      catch (_) { notice("请选择并复制交接码"); }
    });
    card.append(node("p", "将此交接码交给独立登录的管理员。审批完成后会自动更新。"), input, copy);
    host.append(card);
  } else if (pause.kind === "select_order") {
    host.append(node("p", "请选择您自己的订单，继续当前执行。"));
    for (const order of pause.orders || []) {
      const button = node("button", "", "order-card");
      button.type = "button";
      button.disabled = run.submitting;
      button.append(node("strong", "订单 " + order.order_id),
        node("small", [order.product, order.status].filter(Boolean).join(" · ")));
      button.addEventListener("click", () => resumeOrder(run, order.order_id));
      host.append(button);
    }
  }
}

function drawResult(run) {
  const fallback = {running: "正在处理…", cancelled: "本次执行已取消。", failed: "本次执行失败，请查看执行结果。",
    unknown: "本次执行结果未知，请查看执行结果。"};
  $("answer").textContent = run?.answer || fallback[run?.status] || "";
  $("citations").replaceChildren(...(run?.citations ?? []).map((citation) => {
    const card = node("details", "", "card");
    const title = [citation.n ? "[" + citation.n + "]" : "引用", citation.section_path || citation.question]
      .filter(Boolean).join(" ");
    card.append(node("summary", title), node("p", citation.answer || citation.question || ""));
    return card;
  }));
  const decision = run?.logistics;
  $("logistics").replaceChildren();
  if (decision) {
    const card = node("div", "", "card");
    card.append(node("strong", decision.order_id ? "物流判断 · 订单 " + decision.order_id : "物流判断"),
      node("p", decision.reason || decision.summary || decision.decision || ""));
    $("logistics").append(card);
  }
}

function render() {
  const run = active;
  const status = run?.status;
  $("welcome").hidden = Boolean(run);
  $("thread").hidden = !run;
  $("question").textContent = run?.prompt || "";
  $("question").hidden = !run?.prompt;
  $("send").disabled = !principal || Boolean(run && !terminal.has(status));
  $("run-id").textContent = run?.id || "—";
  const pauseLabel = run?.pause?.kind === "select_order" ? "等待选单" : "等待审批";
  $("run-status").textContent = status === "paused" && run?.pause ? pauseLabel : labels[status] || (run ? "正在连接" : "等待输入");
  $("run-status").dataset.status = status || "";
  $("outcome").textContent = run?.error?.message || (run?.reason ? "终止原因 · " + run.reason : "—");
  $("reconnect").hidden = !run?.id || !run.reconnect;
  $("tools").replaceChildren(...(run?.tools || []).map((tool) => {
    const item = node("li", tool.name + (tool.status === "succeeded" ? " · 成功" : " · 失败"), "tool-badge");
    item.dataset.status = tool.status;
    return item;
  }));
  $("no-tools").hidden = Boolean(run?.tools.length);
  drawHistory();
  drawResult(run);
  const stamp = [run?.id, run?.status, run?.pause?.interrupt_id, run?.submitting].join(":");
  if ($("pause").dataset.stamp !== stamp) {
    $("pause").dataset.stamp = stamp;
    drawPause(run);
  }
}

function applyFrame(run, frame) {
  if (frame.startsWith(":")) return;
  const fields = {};
  const data = [];
  for (const line of frame.split(/\r?\n/)) {
    const colon = line.indexOf(":");
    if (colon < 0) continue;
    const name = line.slice(0, colon);
    const value = line.slice(colon + 1).replace(/^ /, "");
    if (name === "data") data.push(value);
    else fields[name] = value;
  }
  if (!data.length) return;
  if (data.join("\n") === "[DONE]") return;
  const {v, run_id, seq, payload} = JSON.parse(data.join("\n"));
  if (v !== 1 || run_id !== run.id || !Number.isSafeInteger(seq) || fields.id !== run.id + ":" + seq) {
    throw new Error("事件与当前执行不匹配");
  }
  if (seq <= run.seq) return;
  if (seq !== run.seq + 1) throw new Error("事件缺失，重新订阅");
  run.seq = seq;
  switch (fields.event) {
    case "status":
      run.status = payload.status;
      if (run.status !== "paused") run.pause = null;
      break;
    case "approval":
    case "interrupt":
      run.pause = payload;
      run.cid = payload.conversation_id;
      run.status = "paused";
      break;
    case "delta": run.answer += payload.text; break;
    case "citations": run.citations = payload.items; break;
    case "tool": run.tools.push(payload); break;
    case "logistics_decision": run.logistics = payload; break;
    case "error": run.error = payload; break;
    case "done":
      run.cid = payload.conversation_id;
      run.reason = payload.termination_reason;
      run.status = "completed";
      break;
  }
  writeHistory(run);
  if (active === run) render();
}

async function consume(run, response, signal) {
  if (!response.headers.get("content-type")?.startsWith("text/event-stream") || !response.body) {
    throw new Error("未收到事件流");
  }
  const reader = response.body.getReader();
  const decoder = new TextDecoder();
  let buffer = "";
  try {
    while (!signal.aborted) {
      const {done, value} = await reader.read();
      if (done) break;
      buffer += decoder.decode(value, {stream: true});
      const frames = buffer.split(/\r?\n\r?\n/);
      buffer = frames.pop();
      for (const frame of frames) applyFrame(run, frame);
    }
  } finally {
    await reader.cancel().catch(() => {});
    reader.releaseLock();
  }
}

async function snapshot(run, signal) {
  const deadline = AbortSignal.any([signal, AbortSignal.timeout(4000)]);
  const summary = await (await api(runPath(run), {signal: deadline})).json();
  run.status = summary.status;
  run.pause = summary.pause || null;
  run.error = summary.error;
  run.cid = summary.conversation_id;
  writeHistory(run);
  if (active === run) render();
  return summary;
}

function delay() {
  return new Promise((resolve) => setTimeout(resolve, 1200));
}

async function follow(run, controller, firstResponse) {
  let retries = 0;
  const signal = controller.signal;
  while (!signal.aborted && active === run) {
    try {
      const response = firstResponse || await api(runPath(run) + "/events", {
        signal, headers: {"Last-Event-ID": run.id + ":" + run.seq},
      });
      firstResponse = null;
      $("connection").textContent = "已连接事件流";
      const previous = run.seq;
      await consume(run, response, signal);
      if (signal.aborted) return;
      const summary = await snapshot(run, signal);
      if (terminal.has(summary.status) && summary.last_event_id === run.id + ":" + run.seq) {
        $("connection").textContent = "";
        return;
      }
      if (summary.status === "paused") {
        $("connection").textContent = "已保存暂停进度";
        while (!signal.aborted && summary.last_event_id === run.id + ":" + run.seq) {
          await delay();
          if (signal.aborted) return;
          const current = await snapshot(run, signal);
          if (current.last_event_id !== summary.last_event_id || current.status !== "paused") break;
        }
      }
      if (run.seq !== previous || summary.status === "paused") retries = 0;
      else if (++retries > 3) throw new Error("事件流暂时中断");
    } catch (error) {
      if (signal.aborted) return;
      if ([401, 403, 404, 422].includes(error.status) || ++retries > 3) {
        $("connection").textContent = "";
        run.reconnect = ![401, 403, 404].includes(error.status);
        notice(error.message);
        render();
        return;
      }
      $("connection").textContent = "连接中断，正在重新订阅…";
    }
    await delay();
  }
}

function freshController() {
  watcher?.abort();
  watcher = new AbortController();
  $("connection").textContent = "";
  notice();
  return watcher;
}

function newRunState(id = null, prompt = "") {
  return {id, prompt, seq: 0, cid: null, status: null, answer: "", citations: [],
    tools: [], logistics: null, pause: null, error: null, reason: null, reconnect: false, submitting: false};
}

async function openRun(id) {
  if (!uuid.test(id)) return;
  const controller = freshController();
  const run = active = newRunState(id);
  render();
  try {
    await snapshot(run, controller.signal);
    // Render from the durable journal after a refresh. A live reattachment uses run.seq.
    await follow(run, controller);
  } catch (error) {
    if (!controller.signal.aborted) {
      run.reconnect = ![401, 403, 404].includes(error.status);
      notice(error.message);
      render();
    }
  }
}

async function send(event) {
  event.preventDefault();
  if ($("send").disabled) return;
  const message = $("message").value.trim();
  if (!message) return;
  const controller = freshController();
  const run = active = newRunState(null, message);
  if (pendingSend?.message !== message) pendingSend = {message, request_id: crypto.randomUUID()};
  render();
  try {
    const response = await api(prefix + "/chat", jsonPost(pendingSend, controller.signal));
    const id = response.headers.get("X-Run-Id");
    if (!uuid.test(id || "")) throw new Error("未收到执行 ID");
    run.id = id;
    pendingSend = null;
    $("message").value = "";
    writeHistory(run);
    render();
    await follow(run, controller, response);
  } catch (error) {
    if (controller.signal.aborted) return;
    if (!run.id) active = null;
    notice(error.message);
    render();
  }
}

async function resumeOrder(run, orderId) {
  if (run.submitting) return;
  const controller = freshController();
  run.submitting = true;
  const pause = run.pause;
  if (run.orderCommand?.interrupt_id !== pause.interrupt_id || run.orderCommand.order_id !== orderId) {
    run.orderCommand = {run_id: run.id, conversation_id: pause.conversation_id, interrupt_id: pause.interrupt_id,
      request_id: crypto.randomUUID(), kind: "select_order", order_id: orderId};
  }
  render();
  try {
    const response = await api(prefix + "/resume", jsonPost(run.orderCommand, controller.signal));
    run.submitting = false;
    await follow(run, controller, response);
  } catch (error) {
    run.submitting = false;
    if (!controller.signal.aborted) {
      notice(error.message);
      run.reconnect = true;
      render();
    }
  }
}

async function loadReview(event) {
  event.preventDefault();
  const result = $("review-result");
  result.replaceChildren();
  approvalSummary = approvalRequest = null;
  const [id, interrupt, extra] = $("review-code").value.trim().split(":");
  if (!uuid.test(id || "") || !/^[A-Za-z0-9_-]{1,128}$/.test(interrupt || "") || extra !== undefined) {
    result.textContent = "请输入完整的审批交接码";
    return;
  }
  try {
    const summary = await (await api(prefix + "/approvals/" + id, {headers: {"X-Enterprise-Interrupt": interrupt}})).json();
    approvalSummary = summary;
    result.append(node("h3", "委派客服任务给 mewhelp", "card"), node("p", "Run ID · " + summary.run_id));
    const actions = node("div", "", "review-actions");
    for (const decision of summary.allowed_decisions) {
      const button = node("button", decision === "approve" ? "批准" : "拒绝", decision === "approve" ? "primary" : "link-button");
      button.type = "button";
      button.addEventListener("click", () => decide(summary, decision, actions));
      actions.append(button);
    }
    result.append(actions);
  } catch (error) { result.textContent = error.message; }
}

async function decide(summary, decision, actions) {
  if (approvalSummary !== summary) return;
  const buttons = [...actions.querySelectorAll("button")];
  buttons.forEach((button) => { button.disabled = true; });
  if (approvalRequest?.decisions[0].type !== decision) {
    approvalRequest = {kind: summary.kind, run_id: summary.run_id, conversation_id: summary.conversation_id,
      interrupt_id: summary.interrupt_id, request_id: crypto.randomUUID(), decisions: [{type: decision}]};
  }
  try {
    await api(prefix + "/resume", jsonPost(approvalRequest));
    $("review-result").textContent = decision === "approve" ? "批准已提交，客户页面将继续更新。" : "拒绝已提交。";
    $("review-code").value = "";
    approvalSummary = approvalRequest = null;
  } catch (error) {
    notice(error.message);
    buttons.forEach((button) => { button.disabled = false; });
  }
}

async function loadPrincipal() {
  principal = await (await api("/api/auth/me")).json();
  const admin = principal.role === "admin";
  $("account-name").textContent = principal.user_id;
  $("account-role").textContent = admin ? "管理员" : "客户";
  $("sign-out").hidden = false;
  $("new-run").hidden = $("history-panel").hidden = $("customer-view").hidden = admin;
  $("admin-view").hidden = !admin;
  $("view-title").textContent = admin ? "审批工作台" : "智能客服";
  $("view-caption").textContent = admin ? "按客户交接码核对并提交决策" : "查询商品知识、订单与物流";
  $("new-run").disabled = false;
  if ($("login-dialog").open) $("login-dialog").close();
  let saved = {};
  try { saved = JSON.parse(sessionStorage.getItem(historyKey()) || "{}"); } catch (_) {}
  history = Array.isArray(saved.history) ? saved.history.filter((entry) => uuid.test(entry?.id || "")) : [];
  render();
  try {
    const caps = await (await api(prefix + "/ui/capabilities")).json();
    $("skills").textContent = caps.skill_configured ? "已配置只读技能 · 事件流未发布读取记录" : "本实例未配置 Skills";
    $("instance").textContent = caps.approval_enabled ? "审批模式" : "客服模式";
  } catch (error) { notice(error.message); }
  if (!admin && saved.current && history.some((entry) => entry.id === saved.current)) openRun(saved.current);
}

$("login-dialog").addEventListener("cancel", (event) => event.preventDefault());
$("login-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  const button = $("login-form").querySelector("button[type=submit]");
  button.disabled = true;
  $("login-error").textContent = "";
  try {
    const response = await api("/api/auth/login", jsonPost({username: $("username").value, password: $("password").value}));
    sessionStorage.setItem(sessionKey, (await response.json()).access_token);
    await loadPrincipal();
  } catch (error) { $("login-error").textContent = error.message; }
  finally { $("password").value = ""; button.disabled = false; }
});
$("sign-out").addEventListener("click", async () => {
  try { await api("/api/auth/logout", {method: "POST"}); } catch (_) {}
  requireLogin();
});
$("new-run").addEventListener("click", () => {
  freshController();
  pendingSend = active = null;
  sessionStorage.setItem(historyKey(), JSON.stringify({history, current: null}));
  render();
  $("message").focus();
});
$("reconnect").addEventListener("click", () => {
  const run = active;
  if (!run?.id) return;
  run.reconnect = false;
  render();
  follow(run, freshController());
});
$("compose").addEventListener("submit", send);
$("review-form").addEventListener("submit", loadReview);
for (const [id, message] of Object.entries({
  "example-rag": "D2D 合成软垫的材料标记是什么？",
  "example-logistics": "D2D 查询订单1001的物流状态",
  "example-refund": "D2D 我要退款，请让我选择订单",
})) {
  $(id).addEventListener("click", () => { $("message").value = message; $("message").focus(); });
}
if (sessionStorage.getItem(sessionKey)) {
  loadPrincipal().catch((error) => { requireLogin(); notice(error.message); });
} else requireLogin();
