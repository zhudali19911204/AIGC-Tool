const $ = (selector) => document.querySelector(selector);
const roles = {user:"你", assistant:"创作助手", system:"会话提示", action:"你的确认"};
const states = {starting:"正在连接", sending:"正在发送创作资料", responding:"正在回复", stopping:"正在停止", idle:"可以继续对话", offline:"可继续对话", elsewhere:"任务正在另一个工作台窗口运行，请在该窗口继续对话"};
const toolStates = {pending:"等待", in_progress:"进行中", completed:"完成", failed:"失败"};
const choices = {proceed_once:"允许一次", cancel:"拒绝", proceed_always:"总是允许"};

export function createChat(api, esc, report, onRemoved, updateHeader, onSettings) {
  const input = $("#chat-input"), stream = $("#chat-stream"), permissions = $("#chat-permissions");
  const review = $("#chat-review"), dialog = $("#chat-review-dialog"), sizeButton = $("#chat-review-size");
  const reviewError = $("#chat-review-error");
  const approvalSwitches = Array.from(document.querySelectorAll("[data-chat-auto-approve]"));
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
    for (const control of approvalSwitches) {
      control.checked = state?.autoApproveTools === true;
      control.disabled = posting || !state || state.phase === "elsewhere" || job?.status === "closed";
    }
  }

  function resizeReview(large) {
    if (large === dialog.open) return;
    const scrollTop = permissions.scrollTop;
    if (large) {
      dialog.append(review);
      dialog.showModal();
    } else {
      dialog.close();
      stream.after(review);
    }
    sizeButton.textContent = large ? "收起" : "放大";
    sizeButton.setAttribute("aria-expanded", String(large));
    permissions.scrollTop = scrollTop;
    if (!review.hidden) sizeButton.focus({preventScroll:true});
  }
  sizeButton.addEventListener("click", () => resizeReview(!dialog.open));
  dialog.addEventListener("cancel", event => { event.preventDefault(); resizeReview(false); });

  function showReviewError(text = "") {
    reviewError.textContent = text;
    reviewError.hidden = !text;
  }

  function question(q, i, requestId) {
    const options = (q.options || []).map(o => {
      const label = typeof o === "string" ? o : o.label;
      const description = o.description ? `<small>${esc(o.description)}</small>` : "";
      return `<label><input type="${q.multiSelect ? "checkbox" : "radio"}" name="q-${esc(requestId)}-${i}" value="${esc(label)}"><span>${esc(label)}${description}</span></label>`;
    }).join("");
    return `<fieldset data-question="${i}"><legend>${esc(q.question || q.header)}</legend><div class="chat-options">${options}</div><textarea class="chat-answer" rows="2" maxlength="12000" aria-label="填写回答" placeholder="填写回答"></textarea></fieldset>`;
  }

  function renderRequests(items) {
    const wasFocused = review.contains(document.activeElement);
    showReviewError();
    review.hidden = !items.length;
    if (review.hidden) {
      resizeReview(false);
      permissions.replaceChildren();
      if (wasFocused && !input.closest("[hidden]")) input.focus({preventScroll:true});
      return;
    }
    $("#chat-review-title").textContent = items.some(p => p.questions.length) ? "交互问答" : "操作确认";
    const rows = new Map(Array.from(permissions.children, row => [row.dataset.permission, row]));
    const ids = new Set(items.map(p => String(p.id)));
    for (const [id, row] of rows) if (!ids.has(id)) row.remove();
    items.forEach((p, index) => {
      const id = String(p.id), row = rows.get(id) || document.createElement("section");
      const signature = JSON.stringify(p);
      if (row.requestSignature !== signature) {
        row.dataset.permission = id;
        row.className = "chat-request";
        const questions = p.questions.map((q, i) => question(q, i, id)).join("");
        const details = p.text ? `<pre>${esc(p.text)}</pre>` : "";
        row.innerHTML = `<div class="chat-request-body"><strong>${esc(p.title)}</strong>${questions}${questions && details ? `<details><summary>工具详情</summary>${details}</details>` : details}</div>
          <div class="form-actions chat-request-actions">${p.options.map((o, n) =>
            `<button type="button" class="button ${o.kind === "allow_once" ? "accent" : "light"}" data-option="${n}">${esc(questions && o.kind === "allow_once" ? "提交回答" : choices[o.optionId] || o.name)}</button>`).join("")}</div>`;
        row.requestSignature = signature;
      }
      const at = permissions.children[index];
      if (row !== at) permissions.insertBefore(row, at || null);
    });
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
    const key = JSON.stringify(data.messages), requests = JSON.stringify(data.permissions);
    const followEnd = (key !== messageKey || requests !== permissionKey) &&
      (!messageKey || stream.scrollHeight - stream.clientHeight - stream.scrollTop < 80);
    if (messageKey !== key) {
      const expanded = new Set([...stream.querySelectorAll("details[open]")].map(d => d.dataset.call));
      stream.innerHTML = historyMessages(data.messages,$("#chat-title").textContent,expanded);
      messageKey = key;
    }
    if (permissionKey !== requests) {
      renderRequests(data.permissions);
      permissionKey = requests;
    }
    if (followEnd) stream.scrollTop = stream.scrollHeight;
    controls();
  }

  function leave() {
    if (job) drafts.set(job.id, input.value);
    review.hidden = true;
    resizeReview(false);
    showReviewError();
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
      if (current === epoch) {
        if (action === "decision" && !review.hidden) showReviewError(error.message || String(error));
        else report(error);
      }
    } finally {
      if (current === epoch) { posting = false; controls(); }
    }
  }

  for (const control of approvalSwitches) control.addEventListener("change", async () => {
    if (posting || !job) { controls(); return; }
    const current = epoch, id = job.id, enabled = control.checked;
    changes++;
    posting = true;
    controls();
    try {
      const config = await api("/api/settings", "POST", {autoApproveTools:enabled});
      onSettings?.(config);
      if (current !== epoch) return;
      state = {...state, autoApproveTools:config.autoApproveTools};
      const data = await readChat(id, current);
      if (current === epoch) render(data);
    } catch (error) {
      if (current === epoch) {
        if (!review.hidden) showReviewError(error.message || String(error));
        else report(error);
      }
    } finally {
      if (current === epoch) { posting = false; controls(); }
    }
  });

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
    const item = state?.permissions.find(p => String(p.id) === row.dataset.permission);
    if (!item) return;
    const option = item.options[Number(button.dataset.option)];
    const answers = {};
    showReviewError();
    if (option.kind.startsWith("allow")) {
      for (const field of row.querySelectorAll("[data-question]")) {
        const values = [...field.querySelectorAll("input:checked")].map(el => el.value);
        const extra = field.querySelector(".chat-answer").value.trim();
        if (extra) values.push(extra);
        if (!values.length) {
          showReviewError("请先回答问题。");
          field.querySelector("input,textarea").focus();
          return;
        }
        answers[field.dataset.question] = values.join(", ");
      }
    }
    post("decision", {id:item.id, option:option.optionId, answers});
  });
  return {open, leave, historyMessages, get id() { return job?.id; }, get target() { return job; }};
}
