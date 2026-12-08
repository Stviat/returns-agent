const el = id => document.getElementById(id);
let id = localStorage.getItem("multi-returns-task");
let task, snapshot, busy = false, previous = "", candidates = [];
const path = () => "/tasks/" + encodeURIComponent(id);
const orders = () => "/orders" + path();
function togglePanel(button, panel, className) {
  const open = panel.classList.toggle(className);
  button.setAttribute("aria-expanded", String(open));
  return open;
}
el("toggle-nav").onclick = e => togglePanel(e.currentTarget, el("sidebar-menu"), "show");
el("toggle-orders").onclick = e => {
  const open = togglePanel(e.currentTarget, el("order-list"), "expanded");
  e.currentTarget.textContent = open ? "收起" : "展开";
};

function fromTemplate(name) {
  return el(name).content.firstElementChild.cloneNode(true);
}

function say(label, text, mine = false) {
  const block = fromTemplate(mine ? "outgoing-template" : "incoming-template");
  block.querySelector(".chat-bubble-author").textContent = label;
  block.querySelector(".chat-bubble-body p").textContent = text;
  el("log").append(block);
  el("chat-scroll").scrollTop = el("chat-scroll").scrollHeight;
  return block;
}
async function api(url, method = "GET", data) {
  const response = await fetch(url, {method,headers:{"Content-Type":"application/json"},body:JSON.stringify(data)});
  const body = await response.json();
  if (!response.ok) {
    const error = new Error(typeof body.detail === "string" ? body.detail : "请求未完成，请重新核对。");
    error.status = response.status;
    throw error;
  }
  return body;
}
function controls() {
  const closed = !task || task.cancelled || !!task.application;
  for (const b of document.querySelectorAll("#chat button, #chat input, #rows button")) b.disabled = busy || closed;
  el("new").disabled = busy;
  el("csv").disabled = busy;
  el("confirm").disabled = busy || closed || !task.checked || !!task.confirmed;
  el("submit").disabled = busy || closed || !task.confirmed;
  el("cancel").disabled = busy || !task || task.cancelled;
}
function clearQuery() {
  previous = ""; candidates = [];
  el("refine").hidden = true; el("inherit").checked = false;
}
function renderRows() {
  const selected = snapshot["当前草稿选中"];
  const term = el("search").value.trim().toLowerCase();
  const fragment = document.createDocumentFragment();
  for (const row of snapshot["订单明细"]) {
    const key = row["明细"];
    const name = row["颜色"]+"色"+row["商品"];
    if (![name, key, row["订单"], row["地址"]].some(v => v.toLowerCase().includes(term))) continue;
    const button = fromTemplate("order-template");
    const picked = key === selected;
    button.classList.toggle("active", picked);
    button.setAttribute("aria-pressed", String(picked));
    button.querySelector(".product-name").textContent = name + (picked ? " · 已选" : "");
    const match = candidates.includes(key) ? "匹配 · " : "";
    button.querySelector(".item-meta").textContent =
      match + key + " / " + row["订单"] + " · " + row["地址"] + "\n" +
      (row["签收"] || "待核实") + " 签收 · 申请记录 " + row["申请"];
    button.disabled = busy || task.cancelled || !!task.application;
    button.onclick = () => act(async () => {
      expireCards();
      await api(path()+"/clue","PUT",{version:task.version,field:"item_id",value:key});
      clearQuery();
      await api(path()+"/eligibility","POST");
    });
    fragment.append(button);
  }
  el("rows").replaceChildren(fragment);
  el("no-matches").hidden = !!el("rows").childElementCount;
}
el("search").oninput = () => { if (snapshot) renderRows(); };

function render() {
  const items = snapshot["订单明细"];
  const selected = items.find(row => row["明细"] === snapshot["当前草稿选中"]);
  el("count").textContent = items.length;
  el("day").textContent = "业务日 " + snapshot["业务日"] + " · 签收后 7 天内可申请";
  renderRows();
  const state = task.cancelled ? "已取消" : task.application ? "已提交" : task.confirmed ? "待提交" : task.checked ? "待确认" : "待选件";
  el("stage").textContent = state;
  el("stage").className = "status " + (task.cancelled ? "status-secondary" : task.application ? "status-green" : "status-blue");
  const step = task.confirmed || task.application ? 2 : task.checked ? 1 : 0;
  el("progress").hidden = task.cancelled;
  Array.from(el("progress").children).forEach((item, i) => {
    item.classList.toggle("active", i === step);
    if (i === step) item.setAttribute("aria-current", "step");
    else item.removeAttribute("aria-current");
  });
  el("choice").textContent = task.cancelled ? "本次办理已取消。" : task.application ? "申请号 "+task.application.number :
    selected ? selected["颜色"]+"色"+selected["商品"]+" · "+selected["明细"]+" · "+selected["地址"] : "从订单明细中选择商品，或告诉助手你想退哪件。";
  el("cancel").textContent = task.application && !task.cancelled ? "撤销这份申请" : "取消任务";
}
async function refresh() {
  [task,snapshot] = await Promise.all([api(path()),api(orders())]);
  render();
}
function greet() {
  el("log").replaceChildren();
  say("售后助手","想退哪件商品？告诉我品名就可以开始，也可以提供颜色、收货地或明细号。");
}
function switchTask(taskId) {
  id = taskId;
  localStorage.setItem("multi-returns-task",id);
  clearQuery(); el("search").value = ""; el("message").value = ""; greet();
}
async function create() {
  switchTask((await api("/orders/tasks","POST")).task_id);
}
el("csv").onchange = event => {
  const file = event.target.files[0];
  if (!file) return;
  act(async () => {
    if (file.size > 150000) throw new Error("请使用小于 150 KB 的 CSV 文件。");
    const csv_text = new TextDecoder("utf-8", {fatal:true}).decode(await file.arrayBuffer());
    switchTask((await api("/orders/import","POST",{csv_text})).task_id);
    el("csv").closest("details").open = false;
  });
  event.target.value = "";
};

function expireCards() {
  for (const button of el("log").querySelectorAll("[data-card]")) {
    button.disabled = true;
    button.textContent = "已失效";
  }
}

function addCard(block, card) {
  const row = snapshot["订单明细"].find(item => item["明细"] === card.item_id);
  if (!row) return;
  const box = document.createElement("div");
  box.className = "border-top mt-2 pt-2";
  const details = document.createElement("p");
  details.textContent = row["颜色"]+"色"+row["商品"]+" · "+row["地址"]+" · "+row["签收"]+" 签收 · "+card.item_id;
  const button = document.createElement("button");
  button.type = "button";
  button.dataset.card = card.turn;
  button.className = "btn btn-sm btn-primary";
  button.textContent = "确认这件并提交申请";
  button.onclick = () => act(async () => {
    const receipt = await api(orders()+"/accept-card","POST",card);
    expireCards();
    button.textContent = "已提交";
    say("售后助手","已为 "+receipt.item_id+" 建立退货申请，申请号 "+receipt.number+"。");
  });
  box.append(details,button);
  block.querySelector(".chat-bubble-body").append(box);
  el("chat-scroll").scrollTop = el("chat-scroll").scrollHeight;
}
async function act(fn) {
  if (busy) return;
  busy = true; controls(); el("notice").textContent = "正在处理…";
  try { await fn(); await refresh(); el("notice").textContent = ""; }
  catch (error) {
    try { if (id) await refresh(); } catch {}
    el("notice").textContent = error.message;
  } finally { busy = false; controls(); }
}
el("new").onclick = () => act(create);
el("confirm").onclick = () => act(() => api(path()+"/confirmation","POST",{version:task.version,item_id:task.checked.item_id}));
el("submit").onclick = () => act(() => api(path()+"/submission","POST",{version:task.version,item_id:task.confirmed.item_id}));
el("cancel").onclick = () => {
  if (window.confirm("确定"+el("cancel").textContent+"？")) act(async () => {
    await api(path()+"/cancellation","POST",{version:task.version,application_number:task.application?.number || null});
    expireCards();
  });
};
el("example").onclick = () => {
  const first = snapshot["订单明细"][0];
  if (first) { el("message").value = "明细"+first["明细"]; el("message").focus(); }
};
el("chat").onsubmit = event => {
  event.preventDefault();
  const message = el("message").value.trim();
  if (!message) return;
  act(async () => {
    const inherited = el("inherit").checked ? previous : "";
    expireCards();
    const reply = await api(orders()+"/preview","POST",{message,previous_message:inherited || null,version:task.version,offer_card:true});
    say("我",message,true);
    const block = say("售后助手", reply.meaning + (reply.item ? " · " + reply.item : ""));
    if (reply.card) addCard(block,reply.card);
    candidates = reply.candidates || [];
    previous = inherited ? inherited+"\n用户补充："+message : message;
    el("refine").hidden = !(reply.action === "clarify" && candidates.length>1 && previous.length<=500);
    el("inherit").checked = false; el("message").value = "";
  });
};
act(async () => {
  const mode = await api("/orders/mode");
  el("mode").textContent = mode.model ? "配置模型 · "+mode.model : "离线规则 · 未调用模型";
  if (id) {
    try { await api(orders()); greet(); return; }
    catch (error) { if (error.status !== 404) throw error; }
  }
  await create();
});
