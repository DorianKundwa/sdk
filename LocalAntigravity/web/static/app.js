/* Local Antigravity UI — vanilla JS, polling for streamed tokens. */
const $ = (id) => document.getElementById(id);
let cursor = 0;
let streamingEl = null;
let streamingText = "";

const api = {
  async get(path) {
    const res = await fetch(path);
    return res.json();
  },
  async post(path, body) {
    const res = await fetch(path, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body || {}),
    });
    return res.json();
  },
};

function addMessage(role, text) {
  const el = document.createElement("div");
  el.className = `msg ${role}`;
  const meta = document.createElement("span");
  meta.className = "meta";
  meta.textContent = role === "user" ? "you" : "agent";
  el.appendChild(meta);
  el.appendChild(document.createTextNode(text));
  $("messages").appendChild(el);
  $("messages").scrollTop = $("messages").scrollHeight;
  return el;
}

function setBadges(state) {
  const badge = $("ollama-badge");
  if (state.ollama.available) {
    badge.textContent = `ollama ${state.ollama.version}`;
    badge.className = "badge ok";
  } else {
    badge.textContent = "ollama offline";
    badge.className = "badge bad";
  }
  $("model-badge").textContent = state.model;
  $("perm-badge").textContent = state.permission;
  $("s-host").textContent = state.ollama.host;

  const select = $("model-select");
  const names = state.models.map((m) => m.name);
  if (select.dataset.names !== names.join("|")) {
    select.dataset.names = names.join("|");
    select.innerHTML = names.map((n) => `<option value="${n}">${n}</option>`).join("");
  }
  select.value = state.model;
  $("perm-select").value = state.permission;
  $("workspace-path").textContent = state.workspace;

  renderApprovals(state.approvals || []);
}

function renderApprovals(items) {
  const box = $("approvals");
  if (!items.length) {
    box.classList.add("hidden");
    box.innerHTML = "";
    return;
  }
  box.classList.remove("hidden");
  box.innerHTML = items
    .map(
      (item) => `<div>
        <strong>Approve command?</strong>
        <pre></pre>
        <div class="row">
          <button data-approve="${item.id}" class="primary">Allow</button>
          <button data-deny="${item.id}">Deny</button>
        </div>
      </div>`
    )
    .join("");
  // Fill details via textContent to avoid HTML injection.
  const pres = box.querySelectorAll("pre");
  items.forEach((item, index) => {
    if (pres[index]) pres[index].textContent = item.detail + "\n" + item.tool;
  });
  box.querySelectorAll("[data-approve]").forEach((btn) =>
    btn.addEventListener("click", () => decide(btn.dataset.approve, true))
  );
  box.querySelectorAll("[data-deny]").forEach((btn) =>
    btn.addEventListener("click", () => decide(btn.dataset.deny, false))
  );
}

async function decide(id, approved) {
  await api.post("/api/approve", { id, approved });
  poll();
}

async function poll() {
  const res = await api.get(`/api/events?cursor=${cursor}`);
  cursor = res.cursor;
  for (const event of res.events) {
    if (event.type === "token") {
      if (!streamingEl) {
        streamingEl = addMessage("assistant", "");
        streamingText = "";
      }
      streamingText += event.text;
      streamingEl.lastChild.textContent = streamingText;
      $("messages").scrollTop = $("messages").scrollHeight;
    } else if (event.type === "done") {
      if (streamingEl) {
        streamingEl.lastChild.textContent = event.text || streamingText;
      } else if (event.text) {
        addMessage("assistant", event.text);
      }
      streamingEl = null;
      streamingText = "";
      refreshConversations();
    } else if (event.type === "error") {
      if (streamingEl) {
        streamingEl.className = "msg error";
        streamingEl.lastChild.textContent = event.error;
        streamingEl = null;
      } else {
        addMessage("error", event.error);
      }
    }
  }
  $("typing").textContent = res.busy ? "agent is working…" : "";
  renderApprovals(res.approvals || []);
  await refreshActivity();
}

async function refreshActivity() {
  const res = await api.get("/api/activity");
  const pane = $("pane-activity");
  const terminal = $("pane-terminal");
  pane.innerHTML = "";
  terminal.innerHTML = "";
  for (const item of res.activity.slice().reverse()) {
    const el = document.createElement("div");
    el.className = `act ${item.kind}`;
    el.innerHTML = `<span class="tool"></span> <span class="detail"></span>`;
    el.querySelector(".tool").textContent = `${item.time} ${item.tool || item.kind}`;
    el.querySelector(".detail").textContent = item.detail;
    pane.appendChild(el);

    if (item.tool === "run_command") {
      const clone = el.cloneNode(true);
      terminal.appendChild(clone);
    }
  }
}

async function refreshConversations() {
  const res = await api.get("/api/conversations");
  const box = $("conversation-list");
  box.innerHTML = "";
  const items = (res.conversations || []).slice(0, 12);
  if (!items.length) {
    box.textContent = "no saved conversations yet";
    box.className = "convlist hint";
    return;
  }
  box.className = "convlist";
  for (const convo of items) {
    const row = document.createElement("div");
    row.className = "conv";
    row.textContent = convo.title || convo.id;
    row.title = `${convo.message_count} messages · ${convo.model || "unknown model"}`;
    row.addEventListener("click", () => loadConversation(convo.id));
    box.appendChild(row);
  }
}

async function loadConversation(id) {
  const res = await api.get(`/api/conversation/${id}`);
  if (!res.ok) return;
  $("messages").innerHTML = "";
  streamingEl = null;
  streamingText = "";
  for (const message of res.conversation.messages) {
    addMessage(message.role === "user" ? "user" : "assistant", message.content);
  }
}

async function refreshTree() {
  const res = await api.get("/api/tree");
  $("workspace-path").textContent = res.workspace;
  $("project-summary").textContent = res.summary.split("\n").slice(0, 3).join(" · ");
  $("file-list").innerHTML = "";
  for (const file of res.files.slice(0, 130)) {
    const div = document.createElement("div");
    div.textContent = file.path;
    div.title = file.path;
    $("file-list").appendChild(div);
  }
}

async function init() {
  const state = await api.get("/api/state");
  setBadges(state);

  if (state.conversation && state.conversation.messages.length) {
    for (const message of state.conversation.messages) {
      addMessage(message.role === "user" ? "user" : "assistant", message.content);
    }
  } else {
    addMessage(
      "assistant",
      "Ready. Point me at a project folder, then ask me to inspect it, add a feature, fix a bug or run the tests.\n\nModel runs locally — expect roughly 8 tokens/second on this laptop."
    );
  }

  $("chat-form").addEventListener("submit", async (event) => {
    event.preventDefault();
    const input = $("chat-input");
    const text = input.value.trim();
    if (!text) return;
    input.value = "";
    addMessage("user", text);
    streamingEl = null;
    streamingText = "";
    const res = await api.post("/api/chat", { message: text });
    if (!res.ok) addMessage("error", res.error || "could not start the agent");
    poll();
  });

  $("chat-input").addEventListener("keydown", (event) => {
    if (event.key === "Enter" && !event.shiftKey) {
      event.preventDefault();
      $("chat-form").requestSubmit();
    }
  });

  $("model-select").addEventListener("change", async (event) => {
    await api.post("/api/model", { name: event.target.value });
    const state = await api.get("/api/state");
    setBadges(state);
  });

  $("perm-select").addEventListener("change", async (event) => {
    await api.post("/api/permission", { level: event.target.value });
    const state = await api.get("/api/state");
    setBadges(state);
  });

  $("project-btn").addEventListener("click", async () => {
    const path = $("project-input").value.trim();
    if (!path) return;
    const res = await api.post("/api/project", { path });
    if (!res.ok) {
      addMessage("error", res.error);
      return;
    }
    await refreshTree();
  });

  $("bench-btn").addEventListener("click", async () => {
    $("bench-result").textContent = "benchmarking… (this takes a minute)";
    const res = await api.post("/api/benchmark", { name: $("model-select").value });
    $("bench-result").textContent = res.ok
      ? `${res.result.model}: ${res.result.tok_per_s} tok/s, load ${res.result.load_s}s, first token ${res.result.ttft_s}s`
      : res.error;
  });

  $("new-conv-btn").addEventListener("click", async () => {
    await api.post("/api/conversation/new", {});
    $("messages").innerHTML = "";
    addMessage("assistant", "New conversation. What should we work on?");
    refreshConversations();
  });

  document.querySelectorAll(".tab").forEach((tab) =>
    tab.addEventListener("click", () => {
      document.querySelectorAll(".tab").forEach((t) => t.classList.remove("active"));
      tab.classList.add("active");
      $("pane-activity").classList.toggle("hidden", tab.dataset.tab !== "activity");
      $("pane-terminal").classList.toggle("hidden", tab.dataset.tab !== "terminal");
    })
  );

  $("settings-btn").addEventListener("click", () => $("settings-modal").classList.remove("hidden"));
  $("settings-close").addEventListener("click", () => $("settings-modal").classList.add("hidden"));

  await refreshTree();
  await refreshConversations();
  poll();
  setInterval(poll, 900);
}

document.addEventListener("DOMContentLoaded", init);
