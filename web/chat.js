const $ = (selector) => document.querySelector(selector);
const roles = {user:"你", assistant:"创作助手", system:"会话提示", action:"你的确认"};
const states = {starting:"正在连接", sending:"正在发送创作资料", responding:"正在回复", stopping:"正在停止", idle:"可以继续对话", offline:"可继续对话", elsewhere:"任务正在另一个工作台窗口运行，请在该窗口继续对话"};
const toolStates = {pending:"等待", in_progress:"进行中", completed:"完成", failed:"失败"};
const choices = {proceed_once:"允许一次", cancel:"拒绝", proceed_always:"总是允许"};

export function createChat(api, esc, report, onRemoved, updateHeader) {
  const input = $("#chat-input"), stream = $("#chat-stream"), permissions = $("#chat-permissions");
  let job = null, state = null, timer = null, polling = false, posting = false;
  let permissionKey = "", messageKey = "", epoch = 0, changes = 0;
  const drafts = new Map();

  function controls() {
    const busy = ["starting","sending","responding","stopping","elsewhere"].includes(state?.phase);
    $("#chat-state").textContent = job?.status === "closed" ? "已关闭" :
      state?.permissions.length ? "等待你的确认" : states[state?.phase] || "正在连接";
    $("#chat-form").hidden = job?.status === "closed";
    $("#chat-send").disabled = posting || !state || busy || !input.value.trim();
    $("#chat-stop").hidden = !["sending","responding","stopping"].includes(state?.phase);
    $("#chat-stop").disabled = posting || state?.phase === "stopping";
  }

  function question(q, i) {
    const options = (q.options || []).map(o => {
      const label = typeof o === "string" ? o : o.label;
      return `<label><input type="${q.multiSelect ? "checkbox" : "radio"}" name="q${i}" value="${esc(label)}"> ${esc(label)}</label>`;
    }).join("");
    return `<fieldset data-question="${i}"><legend>${esc(q.question || q.header)}</legend><div class="chat-options">${options}</div><input class="chat-answer" aria-label="填写回答" placeholder="填写回答"></fieldset>`;
  }

  function historyMessages(messages, title="开始创作任务", expanded=new Set()) {
    return messages.map(m => {
      if (m.role === "tool") {
        const status = toolStates[m.status] || "";
        return `<details class="chat-tool" data-call="${esc(m.call)}" ${expanded.has(m.call) ? "open" : ""}><summary>${esc(m.title)} <small>${esc(status)}</small></summary><pre>${esc(m.text)}</pre></details>`;
      }
      const text = m.role === "user" && m.text === "/studio-task" ? title : m.text;
      return `<article class="chat-message chat-${esc(m.role)}"><small>${esc(roles[m.role])}</small><div>${esc(text)}</div></article>`;
    }).join("");
  }

  function render(data) {
    state = data;
    const key = JSON.stringify(data.messages);
    if (messageKey !== key) {
      const nearEnd = stream.scrollHeight - stream.clientHeight - stream.scrollTop < 80;
      const expanded = new Set([...stream.querySelectorAll("details[open]")].map(d => d.dataset.call));
      stream.innerHTML = historyMessages(data.messages,$("#chat-title").textContent,expanded);
      if (nearEnd || !messageKey) stream.scrollTop = stream.scrollHeight;
      messageKey = key;
    }
    const requests = JSON.stringify(data.permissions);
    if (permissionKey !== requests) {
      permissions.innerHTML = data.permissions.map((p, index) => `<section class="chat-request" data-permission="${index}">
        <strong>${esc(p.title)}</strong>${p.text ? `<pre>${esc(p.text)}</pre>` : ""}
        ${p.questions.map(question).join("")}<div class="form-actions">${p.options.map((o, n) =>
          `<button type="button" class="button ${o.kind === "allow_once" ? "accent" : "light"}" data-option="${n}">${esc(p.questions.length && o.kind === "allow_once" ? "提交回答" : choices[o.optionId] || o.name)}</button>`).join("")}</div></section>`).join("");
      permissionKey = requests;
    }
    controls();
  }

  function leave() {
    if (job) drafts.set(job.id, input.value);
    clearInterval(timer);
    epoch++;
    job = state = null;
    polling = posting = false;
  }

  async function readChat(id, current, includeAsset=false) {
    try {
      return await api("/api/jobs/" + id + "/chat" + (includeAsset ? "?asset=1" : ""));
    } catch (error) {
      if (current !== epoch) return;
      if (error.status !== 404) throw error;
      leave();
      drafts.delete(id);
      onRemoved(id);
    }
  }

  async function refresh() {
    if (!job || polling || posting) return;
    const current = epoch, before = changes;
    polling = true;
    try {
      const data = await readChat(job.id, current);
      if (current === epoch && before === changes && !posting) render(data);
    } finally {
      if (current === epoch) polling = false;
    }
  }

  async function open(target, title) {
    leave();
    job = target;
    const current = epoch;
    $("#chat-title").textContent = title;
    updateHeader();
    input.value = drafts.get(job.id) || "";
    messageKey = permissionKey = "";
    stream.replaceChildren();
    permissions.replaceChildren();
    controls();
    const path = "/api/jobs/" + target.id + "/chat";
    const data = await readChat(target.id, current, target.kind === "image");
    if (current !== epoch) return;
    if (data.assetName && data.assetName !== job.assetName) {
      job = {...job, assetName:data.assetName};
      updateHeader();
    }
    render(data);
    timer = setInterval(() => refresh().catch(report), 800);
    if (target.status === "running" && data.phase === "offline" && !data.messages.length) {
      const connected = await api(path + "/connect", "POST", {});
      if (current === epoch) render(connected);
    }
  }

  async function post(action, body) {
    if (posting || !job) return;
    const current = epoch;
    changes++;
    posting = true;
    controls();
    try {
      const data = await api("/api/jobs/" + job.id + "/chat/" + action, "POST", body);
      if (current !== epoch) return;
      if (action === "messages" && input.value.trim() === body.text) input.value = "";
      render(data);
    } catch (error) {
      if (current === epoch) report(error);
    } finally {
      if (current === epoch) { posting = false; controls(); }
    }
  }

  $("#chat-form").addEventListener("submit", event => {
    event.preventDefault();
    if (!$("#chat-send").disabled) post("messages", {text:input.value.trim()});
  });
  input.addEventListener("input", controls);
  input.addEventListener("keydown", event => {
    if (event.key === "Enter" && !event.isComposing && !event.shiftKey && event.keyCode !== 229) {
      event.preventDefault();
      $("#chat-form").requestSubmit();
    }
  });
  $("#chat-stop").addEventListener("click", () => post("cancel", {}));
  permissions.addEventListener("click", event => {
    const button = event.target.closest("[data-option]");
    if (!button || posting) return;
    const row = button.closest("[data-permission]");
    const item = state?.permissions[Number(row.dataset.permission)];
    if (!item) return;
    const option = item.options[Number(button.dataset.option)];
    const answers = {};
    if (option.kind.startsWith("allow")) {
      for (const field of row.querySelectorAll("[data-question]")) {
        const values = [...field.querySelectorAll("input:checked")].map(el => el.value);
        const extra = field.querySelector(".chat-answer").value.trim();
        if (extra) values.push(extra);
        if (!values.length) { report(Error("请先回答问题。")); return; }
        answers[field.dataset.question] = values.join(", ");
      }
    }
    post("decision", {id:item.id, option:option.optionId, answers});
  });
  return {open, leave, historyMessages, get id() { return job?.id; }, get target() { return job; }};
}
