/* Local Antigravity — workspace UI.
   Vanilla JS, no build step, no third-party library. Everything shown in the
   agent panel comes from real backend events; nothing is simulated. */

const $ = (id) => document.getElementById(id);

const state = {
  cursor: 0,
  activity: [],
  activitySeq: 0,
  tree: [],
  tabs: [],
  activeTab: null,
  models: [],
  busy: false,
  streaming: null,
  streamingText: "",
  pendingCards: new Map(),
  verification: null,
  problemCount: 0,
  conversationId: null,
};

const esc = (s) =>
  String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));

async function apiGet(path) {
  const res = await fetch(path);
  return res.json();
}
async function apiPost(path, body) {
  const res = await fetch(path, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body || {}),
  });
  return res.json();
}

function toast(text, kind = "") {
  const el = document.createElement("div");
  el.className = "toast " + kind;
  el.textContent = text;
  $("toasts").appendChild(el);
  setTimeout(() => el.remove(), 4200);
}

/* ── syntax highlighting (dependency-free) ───────────────────────────── */

const FAMILY = {
  py: "python", pyw: "python", pyi: "python",
  js: "javascript", mjs: "javascript", cjs: "javascript", jsx: "jsx",
  ts: "typescript", tsx: "tsx",
  json: "json", css: "css", scss: "css",
  html: "html", htm: "html", xml: "html",
  md: "markdown", markdown: "markdown",
  sql: "sql", ps1: "powershell", sh: "shell", bash: "shell",
  yml: "yaml", yaml: "yaml", toml: "toml", ini: "ini", cfg: "ini",
};

const KEYWORDS = {
  python:
    "False|None|True|and|as|assert|async|await|break|class|continue|def|del|elif|else|except|finally|for|from|global|if|import|in|is|lambda|nonlocal|not|or|pass|raise|return|try|while|with|yield|self|cls|match|case",
  javascript:
    "await|async|break|case|catch|class|const|continue|default|delete|do|else|export|extends|finally|for|from|function|if|import|in|instanceof|let|new|of|return|static|super|switch|this|throw|try|typeof|var|void|while|yield|null|undefined|true|false|get|set",
  typescript:
    "await|async|break|case|catch|class|const|continue|declare|default|delete|do|else|enum|export|extends|finally|for|from|function|if|implements|import|in|instanceof|interface|keyof|let|namespace|new|of|private|protected|public|readonly|return|static|super|switch|this|throw|try|type|typeof|var|void|while|yield|null|undefined|true|false|as|satisfies",
  json: "true|false|null",
  css: "important|media|keyframes|import|from|to|root|supports|font-face",
  sql: "select|from|where|insert|into|values|update|set|delete|create|table|alter|drop|join|left|right|inner|outer|on|group|by|order|having|limit|as|and|or|not|null|is|distinct|union|case|when|then|else|end|begin|commit|rollback",
  powershell:
    "param|function|if|else|elseif|foreach|for|while|do|switch|try|catch|finally|return|throw|begin|process|end|in|not|and|or",
  shell: "if|then|else|elif|fi|for|while|do|done|case|esac|function|return|export|local|echo|cd|rm|cp|mv|mkdir|cat|grep|sed|awk",
  yaml: "true|false|null",
  toml: "true|false",
  ini: "true|false",
  markdown: "",
};

const CFG = {
  python: { line: "#", triple: true, kw: KEYWORDS.python, dec: true },
  javascript: { line: "//", block: true, tick: true, kw: KEYWORDS.javascript },
  jsx: { line: "//", block: true, tick: true, kw: KEYWORDS.javascript },
  typescript: { line: "//", block: true, tick: true, kw: KEYWORDS.typescript, dec: true },
  tsx: { line: "//", block: true, tick: true, kw: KEYWORDS.typescript, dec: true },
  json: { line: null, kw: KEYWORDS.json },
  css: { block: true, kw: KEYWORDS.css },
  sql: { line: "--", kw: KEYWORDS.sql },
  powershell: { line: "#", kw: KEYWORDS.powershell },
  shell: { line: "#", kw: KEYWORDS.shell },
  yaml: { line: "#", kw: KEYWORDS.yaml },
  toml: { line: "#", kw: KEYWORDS.toml },
  ini: { line: "#", kw: KEYWORDS.ini },
  markdown: { line: null },
  html: { line: null },
};

const RE_CACHE = new Map();

function buildRegex(cfg) {
  const alts = [];
  const add = (kind, pat) => alts.push({ kind, pat });
  if (cfg.block) add("com", "\\/\\*[\\s\\S]*?\\*\\/");
  if (cfg.line === "//") add("com", "\\/\\/[^\\n]*");
  if (cfg.line === "#") add("com", "#[^\\n]*");
  if (cfg.line === "--") add("com", "--[^\\n]*");
  if (cfg.triple) {
    add("str", '"""[\\s\\S]*?"""');
    add("str", "'''[\\s\\S]*?'''");
  }
  add("str", '"(?:\\\\.|[^"\\\\\\n])*"');
  add("str", "'(?:\\\\.|[^'\\\\\\n])*'");
  if (cfg.tick) add("str", "`(?:\\\\.|[^`\\\\])*`");
  add("num", "\\b(?:0[xX][0-9a-fA-F]+|\\d+\\.?\\d*)\\b");
  if (cfg.kw) add("kw", "(?<![\\w$])(?:" + cfg.kw + ")(?![\\w$])");
  add("fn", "(?<![\\w$])[A-Za-z_$][\\w$]*(?=\\s*\\()");
  if (cfg.dec) add("dec", "@[A-Za-z_][\\w.]*");
  const source = alts.map((a, i) => "(?<g" + i + ">" + a.pat + ")").join("|");
  return { re: new RegExp(source, "g"), kinds: alts.map((a) => a.kind) };
}

function tokenize(src, family) {
  if (!family || family === "markdown" || family === "html") return esc(src);
  const cfg = CFG[family];
  if (!cfg) return esc(src);
  if (!RE_CACHE.has(family)) RE_CACHE.set(family, buildRegex(cfg));
  const { re, kinds } = RE_CACHE.get(family);
  let out = "";
  let last = 0;
  let match;
  re.lastIndex = 0;
  while ((match = re.exec(src)) !== null) {
    if (match.index > last) out += esc(src.slice(last, match.index));
    let kind = "kw";
    for (let i = 0; i < kinds.length; i += 1) {
      if (match.groups["g" + i] !== undefined) { kind = kinds[i]; break; }
    }
    out += '<span class="tk-' + kind + '">' + esc(match[0]) + "</span>";
    last = match.index + match[0].length;
    if (match[0].length === 0) re.lastIndex += 1;
  }
  out += esc(src.slice(last));
  return out;
}

function highlightHtml(src) {
  const re = /<!--[\s\S]*?-->|<\/?[A-Za-z][^>]*>/g;
  let out = "";
  let last = 0;
  let m;
  while ((m = re.exec(src)) !== null) {
    out += esc(src.slice(last, m.index));
    const token = m[0];
    if (token.startsWith("<!--")) {
      out += '<span class="tk-com">' + esc(token) + "</span>";
    } else {
      out += '<span class="tk-tag">' + esc(token) + "</span>";
    }
    last = m.index + token.length;
  }
  out += esc(src.slice(last));
  return out;
}

function highlight(raw, ext) {
  const family = FAMILY[(ext || "").toLowerCase()];
  if (family === "html") return highlightHtml(String(raw));
  return tokenize(String(raw), family);
}

function highlightDiff(raw) {
  return String(raw)
    .split("\n")
    .map((line) => {
      if (line.startsWith("+++") || line.startsWith("---")) return '<span class="tk-hunk">' + esc(line) + "</span>";
      if (line.startsWith("+")) return '<span class="tk-add">' + esc(line) + "</span>";
      if (line.startsWith("-")) return '<span class="tk-del">' + esc(line) + "</span>";
      if (line.startsWith("@@")) return '<span class="tk-hunk">' + esc(line) + "</span>";
      return esc(line);
    })
    .join("\n");
}

/* ── light markdown for agent replies ─────────────────────────────────── */

function inlineMd(text) {
  return esc(text)
    .replace(/`([^`\n]+)`/g, "<code>$1</code>")
    .replace(/\*\*([^*\n]+)\*\*/g, "<strong>$1</strong>");
}

function renderMarkdown(text) {
  const parts = String(text ?? "").split("```");
  let html = "";
  parts.forEach((part, index) => {
    if (index % 2 === 1) {
      const nl = part.indexOf("\n");
      const lang = nl >= 0 ? part.slice(0, nl).trim() : "";
      const code = nl >= 0 ? part.slice(nl + 1) : part;
      html += "<pre><code>" + highlight(code, lang.slice(0, 4)) + "</code></pre>";
      return;
    }
    const blocks = part.split(/\n{2,}/);
    html += blocks
      .map((block) => {
        const lines = block.split("\n").filter((l) => l.trim().length);
        if (!lines.length) return "";
        if (lines.every((l) => /^\s*[-*]\s+/.test(l))) {
          return "<ul>" + lines.map((l) => "<li>" + inlineMd(l.replace(/^\s*[-*]\s+/, "")) + "</li>").join("") + "</ul>";
        }
        if (lines.every((l) => /^\s*\d+[.)]\s+/.test(l))) {
          return "<ul>" + lines.map((l) => "<li>" + inlineMd(l.replace(/^\s*\d+[.)]\s+/, "")) + "</li>").join("") + "</ul>";
        }
        return "<p>" + lines.map(inlineMd).join("<br>") + "</p>";
      })
      .join("");
  });
  return html;
}

/* ── file icons ───────────────────────────────────────────────────────── */

const ICON_MAP = {
  py: ["PY", "py"], pyi: ["PY", "py"],
  js: ["JS", "js"], mjs: ["JS", "js"], cjs: ["JS", "js"], jsx: ["JX", "js"],
  ts: ["TS", "ts"], tsx: ["TX", "ts"],
  html: ["<>", "html"], htm: ["<>", "html"],
  css: ["#", "css"], scss: ["#", "css"],
  json: ["{}", "json"], md: ["M", "md"], markdown: ["M", "md"],
  sql: ["DB", "sql"], ps1: ["PS", "ps1"], sh: ["$", "sh"], bash: ["$", "sh"],
  toml: ["T", "toml"], yml: ["Y", "yaml"], yaml: ["Y", "yaml"], ini: ["I", "toml"],
  png: ["IM", "img"], jpg: ["IM", "img"], jpeg: ["IM", "img"], gif: ["IM", "img"], svg: ["SV", "img"],
};

function fileIcon(name) {
  const ext = (name.split(".").pop() || "").toLowerCase();
  const [label, cls] = ICON_MAP[ext] || ["·", ""];
  return { label, cls: "fic " + cls };
}

/* ── tree ─────────────────────────────────────────────────────────────── */

const expanded = new Set();

function renderTree() {
  const box = $("file-tree");
  box.innerHTML = "";
  if (!state.tree.length) {
    $("tree-empty").classList.remove("hidden");
    return;
  }
  $("tree-empty").classList.add("hidden");

  const walk = (nodes, depth) => {
    const frag = document.createDocumentFragment();
    nodes.forEach((node) => frag.appendChild(buildNode(node, depth)));
    return frag;
  };

  const buildNode = (node, depth) => {
    const wrap = document.createElement("div");
    if (node.type === "dir") {
      const open = expanded.has(node.path) || depth === 0;
      const row = document.createElement("div");
      row.className = "node" + (open ? " open" : "");
      row.style.paddingLeft = 6 + depth * 12 + "px";
      row.setAttribute("role", "treeitem");
      row.innerHTML = '<span class="chev">▸</span><span class="label dir-name"></span><span class="count"></span>';
      row.querySelector(".dir-name").textContent = node.name;
      row.querySelector(".count").textContent = node.children.length;
      row.title = node.path;
      row.onclick = () => {
        if (expanded.has(node.path)) expanded.delete(node.path);
        else expanded.add(node.path);
        renderTree();
      };
      const kids = document.createElement("div");
      kids.className = "children" + (open ? "" : " hidden");
      kids.appendChild(walk(node.children, depth + 1));
      wrap.appendChild(row);
      wrap.appendChild(kids);
      return wrap;
    }

    const row = document.createElement("div");
    const active = state.activeTab && state.activeTab.path === node.path;
    row.className = "node" + (active ? " selected" : "");
    row.style.paddingLeft = 6 + depth * 12 + 14 + "px";
    row.setAttribute("role", "treeitem");
    row.title = node.path;
    row.innerHTML = '<span class="fic"></span><span class="label"></span>';
    const icon = fileIcon(node.name);
    const fic = row.querySelector(".fic");
    fic.textContent = icon.label;
    fic.className = icon.cls;
    row.querySelector(".label").textContent = node.name;
    row.onclick = () => openFile(node.path);
    wrap.appendChild(row);
    return wrap;
  };

  box.appendChild(walk(state.tree, 0));
}

async function refreshTree() {
  const res = await apiGet("/api/tree");
  state.tree = res.tree || [];
  $("workspace-name").textContent = shortPath(res.workspace);
  $("sb-workspace").textContent = res.workspace;
  renderTree();
}

function shortPath(path) {
  if (!path) return "workspace";
  const parts = String(path).split(/[\\/]/).filter(Boolean);
  return parts.slice(-2).join("/");
}

/* ── editor tabs ──────────────────────────────────────────────────────── */

function renderTabs() {
  const box = $("tabs");
  box.innerHTML = "";
  state.tabs.forEach((tab) => {
    const el = document.createElement("button");
    el.className = "tab" + (state.activeTab && state.activeTab.path === tab.path ? " active" : "");
    el.title = tab.path;
    const icon = fileIcon(tab.name);
    el.innerHTML = '<span class="' + icon.cls + '">' + esc(icon.label) + "</span><span>" + esc(tab.name) + "</span>";
    if (tab.diff) {
      el.innerHTML += '<span class="dirty" title="file changed during this session"></span>';
    }
    const close = document.createElement("span");
    close.className = "close";
    close.textContent = "×";
    close.title = "Close";
    close.onclick = (event) => {
      event.stopPropagation();
      closeTab(tab.path);
    };
    el.appendChild(close);
    el.onclick = () => {
      state.activeTab = tab;
      renderTabs();
      renderEditor();
      renderTree();
    };
    box.appendChild(el);
  });
}

function closeTab(path) {
  const index = state.tabs.findIndex((t) => t.path === path);
  if (index < 0) return;
  state.tabs.splice(index, 1);
  if (state.activeTab && state.activeTab.path === path) {
    state.activeTab = state.tabs[Math.max(0, index - 1)] || null;
  }
  renderTabs();
  renderEditor();
  renderTree();
}

async function openFile(path) {
  let tab = state.tabs.find((t) => t.path === path);
  if (!tab) {
    const res = await apiGet("/api/file?path=" + encodeURIComponent(path));
    if (!res.ok) {
      toast(res.error || "could not open file", "err");
      return;
    }
    tab = { ...res, view: "code" };
    if (state.tabs.length >= 8) state.tabs.shift();
    state.tabs.push(tab);
  }
  state.activeTab = tab;
  renderTabs();
  renderEditor();
  renderTree();
}

function extOf(name) {
  return (String(name).split(".").pop() || "").toLowerCase();
}

function renderEditor() {
  const tab = state.activeTab;
  if (!tab) {
    $("editor-empty").classList.remove("hidden");
    $("codeview").classList.add("hidden");
    $("editor-path").textContent = "—";
    $("editor-meta").textContent = "";
    $("diff-btn").classList.add("hidden");
    $("ask-file-btn").classList.add("hidden");
    return;
  }

  $("editor-empty").classList.add("hidden");
  $("codeview").classList.remove("hidden");

  const source = tab.view === "diff" ? tab.diff || "" : tab.content || "";
  const html = tab.view === "diff" ? highlightDiff(source) : highlight(source, extOf(tab.name));
  $("code").innerHTML = html;

  const count = source.split("\n").length;
  let numbers = "";
  for (let i = 1; i <= count; i += 1) numbers += i + "\n";
  $("gutter").textContent = numbers;

  $("editor-path").textContent = tab.path;
  const kind = tab.is_test ? "test" : "source";
  $("editor-meta").textContent =
    (tab.view === "diff" ? "diff" : tab.language || "text") +
    " · " + count + " lines · " + kind +
    (tab.truncated ? " · truncated" : "");
  $("ask-file-btn").classList.remove("hidden");

  $("diff-btn").classList.toggle("hidden", !tab.diff);
  $("diff-btn").textContent = tab.view === "diff" ? "Code" : "Diff";
}

async function toggleDiff() {
  const tab = state.activeTab;
  if (!tab) return;
  if (tab.view === "diff") {
    tab.view = "code";
    renderEditor();
    return;
  }
  const res = await apiGet("/api/diff?path=" + encodeURIComponent(tab.path));
  if (!res.ok) {
    toast(res.error || "no diff available", "err");
    return;
  }
  if (!res.diff) {
    toast("No changes stored for this file.", "");
    return;
  }
  tab.diff = res.diff;
  tab.view = "diff";
  renderEditor();
}

/* ── messages & tool cards ────────────────────────────────────────────── */

function atBottom(box) {
  return box.scrollHeight - box.scrollTop - box.clientHeight < 80;
}

function scrollMessages(force = false) {
  const box = $("messages");
  if (force || atBottom(box)) box.scrollTop = box.scrollHeight;
}

function pushMessage(role, text) {
  const wrap = document.createElement("div");
  wrap.className = "msg " + role;
  const who = document.createElement("span");
  who.className = "who";
  who.textContent = role === "user" ? "you" : role === "error" ? "error" : "agent";
  const body = document.createElement("div");
  body.className = "body";
  if (role === "user") body.textContent = text;
  else body.innerHTML = renderMarkdown(text);
  wrap.appendChild(who);
  wrap.appendChild(body);
  $("messages").appendChild(wrap);
  scrollMessages(true);
  return body;
}

function toolArgs(detail, name) {
  const text = String(detail || "");
  if (text.startsWith(name)) return text.slice(name.length).trim();
  return text;
}

function pushToolCard(item) {
  const card = document.createElement("div");
  card.className = "tool-card pending";
  const head = document.createElement("div");
  head.className = "tool-head";
  head.innerHTML =
    '<span class="spinner"></span><span class="tname"></span><span class="targs"></span><span class="st wait">running</span>';
  head.querySelector(".tname").textContent = item.tool || "tool";
  head.querySelector(".targs").textContent = toolArgs(item.detail, item.tool).slice(0, 90);
  const body = document.createElement("div");
  body.className = "tool-body";
  card.appendChild(head);
  card.appendChild(body);
  head.onclick = () => card.classList.toggle("open");

  $("messages").appendChild(card);
  scrollMessages();

  const queue = state.pendingCards.get(item.tool) || [];
  queue.push(card);
  state.pendingCards.set(item.tool, queue);
}

function resolveToolCard(item) {
  const queue = state.pendingCards.get(item.tool) || [];
  const card = queue.shift();
  if (!card) return;
  const failed = item.kind === "error";
  card.classList.remove("pending");
  card.classList.add(failed ? "failed" : "ok");
  const spinner = card.querySelector(".spinner");
  if (spinner) spinner.remove();
  const status = card.querySelector(".st");
  status.className = "st " + (failed ? "err" : "ok");
  status.textContent = failed ? "failed" : "done";
  card.querySelector(".tool-body").textContent = item.detail || (failed ? "no output" : "");
  if (failed) {
    registerProblem(item.tool, item.detail);
    card.classList.add("open");
  }
  scrollMessages();
}

/* ── activity → panes, stages, problems ───────────────────────────────── */

const STAGE_TOOLS = {
  inspecting: ["view_file", "list_directory", "search_directory", "find_file"],
  editing: ["edit_file", "create_file", "delete_file", "create_folder"],
};

function renderStages() {
  const seen = { inspecting: false, planning: false, editing: false, testing: false, fixing: false, verifying: false };
  let failed = false;
  state.activity.forEach((item) => {
    if (item.kind === "tool") {
      if (STAGE_TOOLS.inspecting.includes(item.tool)) seen.inspecting = true;
      if (STAGE_TOOLS.editing.includes(item.tool)) seen.editing = true;
      if (item.tool === "run_command") seen.testing = true;
    }
    if (item.tool === "agent_started") seen.planning = true;
    if (item.kind === "error") { failed = true; seen.fixing = true; }
    if (item.tool === "verification" || item.tool === "gate_check") seen.verifying = true;
  });
  if (state.verification && state.verification.checks && state.verification.checks.length) seen.testing = true;
  if (state.verification && state.verification.status !== "no_changes") seen.verifying = true;

  const order = ["inspecting", "planning", "editing", "testing", "fixing", "verifying"];
  const firstPending = order.find((key) => !seen[key]);
  document.querySelectorAll(".stage").forEach((el) => {
    const key = el.dataset.stage;
    el.classList.remove("done", "active", "failed");
    if (key === "fixing" && failed) {
      el.classList.add("active");
      return;
    }
    if (seen[key]) el.classList.add("done");
    else if (key === firstPending && state.busy) el.classList.add("active");
  });
  if (state.verification && state.verification.status === "failed") {
    const fixing = document.querySelector('.stage[data-stage="fixing"]');
    if (fixing) fixing.classList.add("failed");
  }
}

function registerProblem(tool, detail) {
  state.problemCount += 1;
  $("problem-count").textContent = state.problemCount;
  $("problem-count").classList.add("bad");
  const pane = $("pane-problems");
  const empty = pane.querySelector(".pane-empty");
  if (empty) empty.remove();
  const row = document.createElement("div");
  row.className = "prob";
  row.innerHTML = '<span class="tagx"></span><span class="detail"></span>';
  row.querySelector(".tagx").textContent = tool || "error";
  row.querySelector(".detail").textContent = String(detail || "").slice(0, 600);
  pane.appendChild(row);
}

function renderPanes() {
  const runs = state.activity.filter((a) => a.tool === "run_command" && a.kind === "tool");
  const results = state.activity.filter((a) => a.tool === "run_command" && (a.kind === "result" || a.kind === "error"));

  const terminal = $("pane-terminal");
  terminal.innerHTML = "";
  if (!runs.length) {
    terminal.innerHTML = '<div class="pane-empty">Nothing has run yet.</div>';
  } else {
    runs.forEach((run, index) => {
      const result = results[index];
      const wrap = document.createElement("div");
      wrap.className = "run-item";
      const raw = toolArgs(run.detail, "run_command");
      let command = raw;
      try {
        const parsed = JSON.parse(raw);
        command = parsed.CommandLine || parsed.command || raw;
      } catch (err) { /* keep raw */ }
      let exitLabel = "—";
      let exitClass = "unk";
      if (result) {
        if (result.kind === "error") { exitLabel = "failed"; exitClass = "bad"; }
        else {
          const match = String(result.detail).match(/(\d+)\s+(passed|failed)/);
          if (/failed|Error/i.test(String(result.detail).slice(0, 400)) && !/0 failed/.test(String(result.detail))) {
            exitLabel = "tests failed"; exitClass = "bad";
          } else if (match) { exitLabel = "passed"; exitClass = "ok"; }
          else { exitLabel = "ran"; exitClass = "ok"; }
        }
      }
      wrap.innerHTML =
        '<div class="run-head"><span class="prompt">$</span><span class="cmd"></span>' +
        '<span class="exit ' + exitClass + '"></span></div>' +
        '<pre class="run-out"></pre>';
      wrap.querySelector(".cmd").textContent = command;
      wrap.querySelector(".exit").textContent = exitLabel;
      wrap.querySelector(".run-out").textContent = result ? result.detail : "waiting for output…";
      terminal.appendChild(wrap);
    });
  }

  const tests = $("pane-tests");
  tests.innerHTML = "";
  const checks = (state.verification && state.verification.checks) || [];
  if (!checks.length) {
    tests.innerHTML = '<div class="pane-empty">No checks yet. Use “Run check” or ask the agent to run the tests.</div>';
  } else {
    checks.forEach((check) => {
      const wrap = document.createElement("div");
      wrap.className = "run-item";
      const label = check.ok === true ? "passed" : check.ok === false ? "failed" : "unknown";
      const cls = check.ok === true ? "ok" : check.ok === false ? "bad" : "unk";
      wrap.innerHTML =
        '<div class="run-head"><span class="prompt">✓</span><span class="cmd"></span>' +
        '<span class="exit ' + cls + '"></span></div><pre class="run-out"></pre>';
      wrap.querySelector(".cmd").textContent = check.command + "  (" + check.strength + ", " + check.source + ")";
      wrap.querySelector(".exit").textContent = label;
      wrap.querySelector(".run-out").textContent = check.output_tail || check.summary || "(no output recorded)";
      tests.appendChild(wrap);
    });
  }

  const log = $("pane-log");
  log.innerHTML = "";
  if (!state.activity.length) {
    log.innerHTML = '<div class="pane-empty">Agent activity appears here.</div>';
  } else {
    state.activity.forEach((item) => {
      const row = document.createElement("div");
      row.className = "logline" + (item.kind === "error" ? " err" : item.kind === "result" ? " res" : "");
      row.innerHTML = '<span class="t"></span><span class="tool"></span><span class="detail"></span>';
      row.querySelector(".t").textContent = item.time || "";
      row.querySelector(".tool").textContent = item.tool || item.kind;
      row.querySelector(".detail").textContent = String(item.detail || "").replace(/\s+/g, " ").slice(0, 300);
      log.appendChild(row);
    });
  }
}

async function refreshActivity() {
  const res = await apiGet("/api/activity");
  const items = res.activity || [];
  const fresh = items.filter((item) => (item.seq || 0) > state.activitySeq);
  if (fresh.length) {
    state.activitySeq = Math.max(state.activitySeq, ...fresh.map((i) => i.seq || 0));
    fresh.forEach((item) => {
      if (item.kind === "tool" && !["agent_started"].includes(item.tool)) pushToolCard(item);
      else if (item.kind === "result" || item.kind === "error") resolveToolCard(item);
      if (item.kind === "error" && ["run_command", "loop_blocked", "path_blocked", "chat", "verification"].includes(item.tool)) {
        if (item.tool !== "run_command") registerProblem(item.tool, item.detail);
      }
    });
    state.activity = items;
    renderPanes();
    renderStages();
  } else if (!state.activity.length) {
    state.activity = items;
    renderPanes();
    renderStages();
  }
}

/* ── verification status ──────────────────────────────────────────────── */

function applyVerification(summary) {
  if (!summary) return;
  state.verification = summary;
  const status = summary.status || "no_changes";
  const chip = $("verify-chip");
  chip.className = "vchip " + status;
  chip.textContent = status.replace("_", " ");
  $("verify-text").textContent = summary.headline || "";

  const sb = $("sb-verify");
  sb.className = "sb-item " + status;
  sb.textContent = (status === "verified" ? "✓ " : status === "failed" ? "✕ " : status === "unverified" ? "⚠ " : "· ") +
    status.replace("_", " ");

  const changes = summary.changes || [];
  const checks = summary.checks || [];
  $("task-summary").innerHTML = "";
  const head = document.createElement("div");
  head.textContent = summary.headline || "";
  $("task-summary").appendChild(head);
  if (summary.reasons && summary.reasons.length) {
    const ul = document.createElement("ul");
    ul.style.cssText = "margin:7px 0 0;padding-left:16px;font-size:11.5px";
    summary.reasons.slice(0, 4).forEach((reason) => {
      const li = document.createElement("li");
      li.textContent = reason;
      ul.appendChild(li);
    });
    $("task-summary").appendChild(ul);
  }

  const changeBox = $("task-changes");
  changeBox.innerHTML = changes.length ? "" : '<div class="hint">No files changed.</div>';
  changes.forEach((change) => {
    const row = document.createElement("div");
    row.className = "task-item";
    row.innerHTML = '<span class="k ' + change.kind + '"></span><span class="p"></span>';
    row.querySelector(".k").textContent = change.kind;
    row.querySelector(".p").textContent = change.path;
    row.title = change.path + " (" + change.language + ")";
    changeBox.appendChild(row);
  });

  const checkBox = $("task-checks");
  checkBox.innerHTML = checks.length ? "" : '<div class="hint">No checks ran.</div>';
  checks.forEach((check) => {
    const row = document.createElement("div");
    row.className = "task-item";
    const kind = check.ok === true ? "pass" : check.ok === false ? "fail" : "unknown";
    row.innerHTML = '<span class="k ' + kind + '"></span><span class="p"></span>';
    row.querySelector(".k").textContent = kind;
    row.querySelector(".p").textContent = check.command;
    row.title = check.summary || "";
    checkBox.appendChild(row);
  });

  renderStages();
}

/* ── approvals ────────────────────────────────────────────────────────── */

function renderApprovals(items) {
  const box = $("approvals");
  if (!items.length) {
    box.classList.add("hidden");
    box.innerHTML = "";
    return;
  }
  box.classList.remove("hidden");
  box.innerHTML = "";
  items.forEach((item) => {
    const wrap = document.createElement("div");
    wrap.innerHTML =
      '<div class="ap-title">approval needed</div><pre></pre>' +
      '<div class="row"><button class="btn sm primary" data-allow>Allow</button>' +
      '<button class="btn sm" data-deny>Deny</button></div>';
    wrap.querySelector("pre").textContent = item.detail + "\n" + item.tool;
    wrap.querySelector("[data-allow]").onclick = () => decide(item.id, true);
    wrap.querySelector("[data-deny]").onclick = () => decide(item.id, false);
    box.appendChild(wrap);
  });
}

async function decide(id, approved) {
  await apiPost("/api/approve", { id, approved });
  poll();
}

/* ── events ───────────────────────────────────────────────────────────── */

function setBusy(busy) {
  if (state.busy === busy) return;
  state.busy = busy;
  $("send-btn").classList.toggle("hidden", busy);
  $("stop-btn").classList.toggle("hidden", !busy);
  $("typing").textContent = busy ? "agent is working…" : "";
  $("sb-busy").textContent = busy ? "● working" : "";
  renderStages();
}

function handleEvent(event) {
  if (event.type === "token") {
    if (!state.streaming) {
      const body = pushMessage("assistant", "");
      state.streaming = body;
      state.streamingText = "";
    }
    state.streamingText += event.text || "";
    state.streaming.innerHTML = renderMarkdown(state.streamingText);
    scrollMessages();
    return;
  }
  if (event.type === "done") {
    const text = event.text || state.streamingText;
    if (state.streaming) {
      state.streaming.innerHTML = renderMarkdown(text);
      state.streaming = null;
      state.streamingText = "";
    } else if (text) {
      pushMessage("assistant", text);
    }
    if (event.verification) applyVerification(event.verification);
    if (event.cancelled) toast("Stopped.", "");
    refreshConversations();
    refreshTree();
    return;
  }
  if (event.type === "error") {
    if (state.streaming) {
      state.streaming.innerHTML = renderMarkdown(event.error || "error");
      state.streaming.parentElement.className = "msg error";
      state.streaming = null;
      state.streamingText = "";
    } else {
      pushMessage("error", event.error || "error");
    }
    registerProblem("chat", event.error);
    return;
  }
  if (event.type === "check") {
    toast((event.ok ? "Check passed: " : "Check failed: ") + event.command, event.ok ? "ok" : "err");
  }
}

async function poll() {
  try {
    const res = await apiGet("/api/events?cursor=" + state.cursor);
    state.cursor = res.cursor;
    (res.events || []).forEach(handleEvent);
    setBusy(!!res.busy);
    renderApprovals(res.approvals || []);
    applyVerification(res.verification);
  } catch (err) {
    /* server restarting: retry on next tick */
  }
  try {
    await refreshActivity();
  } catch (err) { /* ignore */ }
}

/* ── conversations ────────────────────────────────────────────────────── */

async function refreshConversations() {
  const res = await apiGet("/api/conversations");
  const box = $("conversation-list");
  const items = (res.conversations || []).slice(0, 20);
  box.innerHTML = "";
  if (!items.length) {
    box.innerHTML = '<div class="hint">No saved conversations yet.</div>';
    return;
  }
  items.forEach((convo) => {
    const row = document.createElement("div");
    row.className = "conv";
    row.innerHTML = "<span></span><span class=\"meta\"></span>";
    row.firstChild.textContent = convo.title || convo.id;
    row.querySelector(".meta").textContent = convo.message_count + " messages · " + (convo.model || "model");
    row.onclick = () => loadConversation(convo.id);
    box.appendChild(row);
  });
}

async function loadConversation(id) {
  const res = await apiGet("/api/conversation/" + encodeURIComponent(id));
  if (!res.ok) { toast("could not load conversation", "err"); return; }
  $("messages").innerHTML = "";
  state.pendingCards.clear();
  state.streaming = null;
  state.conversationId = id;
  res.conversation.messages.forEach((message) => {
    pushMessage(message.role === "user" ? "user" : "assistant", message.content);
  });
  switchView("explorer");
}

/* ── model / permission / project ─────────────────────────────────────── */

function syncModelSelects(name) {
  ["model-select", "settings-model"].forEach((id) => {
    const el = $(id);
    if (el && el.value !== name) el.value = name;
  });
}

async function setModel(name) {
  const res = await apiPost("/api/model", { name });
  if (!res.ok) { toast(res.error || "could not switch model", "err"); return; }
  syncModelSelects(name);
  $("sb-model").textContent = name;
}

async function setPermission(level) {
  const res = await apiPost("/api/permission", { level });
  if (!res.ok) return;
  ["perm-select", "settings-perm"].forEach((id) => { $(id).value = level; });
  $("sb-perm").textContent = level;
}

async function openProject() {
  const path = $("project-input").value.trim();
  if (!path) return;
  const res = await apiPost("/api/project", { path });
  if (!res.ok) { toast(res.error || "could not open project", "err"); return; }
  state.tabs = [];
  state.activeTab = null;
  expanded.clear();
  renderTabs();
  renderEditor();
  await refreshTree();
  toast("Project opened", "ok");
}

/* ── views ────────────────────────────────────────────────────────────── */

const VIEW_TITLES = { explorer: "Explorer", search: "Search", history: "Conversations", tasks: "Task", settings: "Settings" };

function switchView(view) {
  document.querySelectorAll(".act-btn").forEach((btn) => btn.classList.toggle("active", btn.dataset.view === view));
  ["explorer", "search", "history", "tasks", "settings"].forEach((name) => {
    $("view-" + name).classList.toggle("hidden", name !== view);
  });
  $("sidebar-title").textContent = VIEW_TITLES[view] || "Explorer";
  $("refresh-tree").classList.toggle("hidden", view !== "explorer");
  document.documentElement.dataset.sidebar = "on";
  if (view === "search") $("search-input").focus();
}

let searchTimer = null;
function onSearchInput() {
  const query = $("search-input").value.trim();
  clearTimeout(searchTimer);
  if (query.length < 2) {
    $("search-results").innerHTML = "";
    $("search-meta").textContent = "";
    return;
  }
  searchTimer = setTimeout(async () => {
    const res = await apiGet("/api/search?q=" + encodeURIComponent(query));
    if (!res.ok) {
      $("search-meta").textContent = res.error || "search failed";
      return;
    }
    $("search-meta").textContent = res.hits.length + " match(es)";
    const box = $("search-results");
    box.innerHTML = "";
    res.hits.slice(0, 60).forEach((hit) => {
      const row = document.createElement("div");
      row.className = "hit-file";
      row.innerHTML = '<span class="ln"></span><span class="txt"></span>';
      row.querySelector(".ln").textContent = hit.line;
      row.querySelector(".txt").textContent = hit.file + "  " + hit.text;
      row.title = hit.file + ":" + hit.line;
      row.onclick = () => openFile(hit.file);
      box.appendChild(row);
    });
  }, 280);
}

/* ── boot ─────────────────────────────────────────────────────────────── */

async function init() {
  // On a narrow window the explorer becomes a drawer; the agent panel stays
  // visible (it stacks under the editor) because it is the primary surface.
  if (window.innerWidth < 980) {
    document.documentElement.dataset.sidebar = "off";
  }

  const st = await apiGet("/api/state");

  const ollama = $("sb-ollama");
  ollama.innerHTML = '<i class="dot ' + (st.ollama.available ? "ok" : "bad") + '"></i>';
  ollama.appendChild(document.createTextNode(st.ollama.available ? " ollama " + (st.ollama.version || "") : " ollama offline"));
  $("s-host").textContent = st.ollama.host;
  $("sb-model").textContent = st.model;
  $("sb-perm").textContent = st.permission;

  state.models = st.models || [];
  const options = (state.models.length ? state.models : [{ name: st.model }])
    .map((m) => '<option value="' + esc(m.name) + '">' + esc(m.name) + "</option>")
    .join("");
  $("model-select").innerHTML = options;
  $("settings-model").innerHTML = options;
  $("model-select").value = st.model;
  $("settings-model").value = st.model;

  $("perm-select").value = st.permission;
  $("settings-perm").value = st.permission;

  applyVerification(st.verification);
  if (st.last_error) registerProblem("startup", st.last_error);

  if (st.conversation && st.conversation.messages.length) {
    state.conversationId = st.conversation.id;
    st.conversation.messages.forEach((m) => pushMessage(m.role === "user" ? "user" : "assistant", m.content));
  } else {
    pushMessage(
      "assistant",
      "Ready. Point me at a project folder, then ask me to inspect it, add a feature, fix a bug or run the tests.\n\nEvery change I make is judged by a verification gate: if nothing proves the work, the task is marked **unverified**."
    );
  }

  await refreshTree();
  await refreshConversations();
  await refreshActivity();
  await poll();
  setInterval(poll, 900);

  /* wiring */
  $("chat-form").addEventListener("submit", async (event) => {
    event.preventDefault();
    const input = $("chat-input");
    const text = input.value.trim();
    if (!text) return;
    input.value = "";
    pushMessage("user", text);
    state.streaming = null;
    state.streamingText = "";
    state.problemCount = 0;
    const res = await apiPost("/api/chat", { message: text });
    if (!res.ok) pushMessage("error", res.error || "could not start the agent");
    poll();
  });

  $("chat-input").addEventListener("keydown", (event) => {
    if (event.key === "Enter" && !event.shiftKey) {
      event.preventDefault();
      $("chat-form").requestSubmit();
    }
  });

  $("stop-btn").addEventListener("click", async () => {
    const res = await apiPost("/api/stop", {});
    toast(res.ok ? "Stopping…" : "Nothing to stop.", res.ok ? "" : "err");
  });

  $("model-select").addEventListener("change", (event) => setModel(event.target.value));
  $("settings-model").addEventListener("change", (event) => setModel(event.target.value));
  $("perm-select").addEventListener("change", (event) => setPermission(event.target.value));
  $("settings-perm").addEventListener("change", (event) => setPermission(event.target.value));

  $("workspace-chip").addEventListener("click", () => switchView("settings"));
  $("project-btn").addEventListener("click", openProject);
  $("project-input").addEventListener("keydown", (event) => {
    if (event.key === "Enter") { event.preventDefault(); openProject(); }
  });

  $("refresh-tree").addEventListener("click", refreshTree);
  document.querySelectorAll(".act-btn").forEach((btn) => btn.addEventListener("click", () => switchView(btn.dataset.view)));
  $("search-input").addEventListener("input", onSearchInput);

  $("new-conv-btn").addEventListener("click", async () => {
    const res = await apiPost("/api/conversation/new", {});
    if (!res.ok) return;
    $("messages").innerHTML = "";
    state.pendingCards.clear();
    state.streaming = null;
    state.conversationId = res.conversation.id;
    pushMessage("assistant", "New conversation. What should we work on?");
    refreshConversations();
  });

  $("diff-btn").addEventListener("click", toggleDiff);
  $("ask-file-btn").addEventListener("click", () => {
    if (!state.activeTab) return;
    $("chat-input").value = "Look at " + state.activeTab.path + " and ";
    $("chat-input").focus();
    $("chat-input").setSelectionRange($("chat-input").value.length, $("chat-input").value.length);
  });

  $("bench-btn").addEventListener("click", async () => {
    $("bench-result").textContent = "benchmarking… this takes a minute";
    const res = await apiPost("/api/benchmark", { name: $("settings-model").value });
    $("bench-result").textContent = res.ok
      ? res.result.model + ": " + res.result.tok_per_s + " tok/s, load " + res.result.load_s + "s, first token " + res.result.ttft_s + "s"
      : res.error;
  });

  $("run-check").addEventListener("click", async () => {
    $("run-check").disabled = true;
    $("run-check").textContent = "running…";
    showPane("tests");
    try {
      const res = await apiPost("/api/verify", {});
      if (!res.ok) toast(res.error || "could not run a check", "err");
      else { applyVerification(res.verification); toast("Check finished: exit " + res.result.exit_code, res.result.ok ? "ok" : "err"); }
    } finally {
      $("run-check").disabled = false;
      $("run-check").textContent = "Run check";
      poll();
    }
  });

  $("bottom-toggle").addEventListener("click", () => $("bottom").classList.toggle("collapsed"));
  $("bottom").querySelectorAll(".btab").forEach((tab) => {
    tab.addEventListener("click", () => showPane(tab.dataset.pane));
  });

  $("toggle-sidebar").addEventListener("click", () => {
    document.documentElement.dataset.sidebar = document.documentElement.dataset.sidebar === "on" ? "off" : "on";
  });
  $("toggle-agent").addEventListener("click", () => {
    document.documentElement.dataset.agent = document.documentElement.dataset.agent === "on" ? "off" : "on";
  });

  document.addEventListener("keydown", (event) => {
    if (!(event.ctrlKey || event.metaKey)) return;
    if (event.key.toLowerCase() === "b") { event.preventDefault(); $("toggle-sidebar").click(); }
    if (event.key.toLowerCase() === "j") { event.preventDefault(); $("toggle-agent").click(); }
  });

  $("settings-close").addEventListener("click", () => $("settings-modal").classList.add("hidden"));
  $("about-btn").addEventListener("click", () => $("settings-modal").classList.remove("hidden"));
}

function showPane(name) {
  $("bottom").classList.remove("collapsed");
  $("bottom").querySelectorAll(".btab").forEach((tab) => tab.classList.toggle("active", tab.dataset.pane === name));
  ["terminal", "tests", "problems", "log"].forEach((pane) => {
    $("pane-" + pane).classList.toggle("hidden", pane !== name);
  });
}

document.addEventListener("DOMContentLoaded", init);
