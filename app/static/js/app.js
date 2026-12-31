/* An Evolving AI Game Master — frontend application logic.
   Vanilla JS, no build step. Talks to the local FastAPI backend via js/api.js. */

import { api, streamTurn, retryTurn, runDream } from "./api.js";

/* ============================== state ============================== */

const S = {
  campaigns: [],
  slug: null,
  campState: null,
  tree: [],
  messages: [],
  openFile: null,        // {path, content, hash, mtime, frontmatter, versions, dirty, preview, history}
  busy: false,
  settings: null,
  pathIndex: new Map(),
  searchTimer: null,
  stream: null,          // {node, buffer}
};

const $ = (sel) => document.querySelector(sel);
const layout = () => $("#layout");

/* ============================== helpers ============================== */

function el(tag, attrs, ...kids) {
  const node = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs || {})) {
    if (v === null || v === undefined || v === false) continue;
    if (k === "class") node.className = v;
    else if (k === "text") node.textContent = v;
    else if (k === "html") node.innerHTML = v;
    else if (k === "value") node.value = v;
    else if (k === "dataset" && typeof v === "object") {
      for (const [dk, dv] of Object.entries(v)) node.dataset[dk] = dv;
    }
    else if (k === "disabled" && v) node.disabled = true;
    else if (k === "readonly" && v) node.readOnly = true;
    else if (k.startsWith("on") && typeof v === "function") node.addEventListener(k.slice(2), v);
    else node.setAttribute(k, v === true ? "" : v);
  }
  for (const kid of kids.flat(9)) {
    if (kid === null || kid === undefined || kid === false) continue;
    node.append(kid.nodeType ? kid : document.createTextNode(String(kid)));
  }
  return node;
}

function toast(message, kind = "info", timeout = 4500) {
  const t = el("div", { class: `toast ${kind}`, text: message });
  $("#toastHost").append(t);
  setTimeout(() => t.remove(), timeout);
}

function fmtTime(v) {
  if (!v) return "";
  try {
    if (typeof v === "number") return new Date(v < 1e12 ? v * 1000 : v).toLocaleString();
    return new Date(v).toLocaleString();
  } catch { return String(v); }
}

function shortHash(h) { return h ? String(h).slice(0, 8) : ""; }

/* ============================== modals ============================== */

function openModal({ title, body, footer, wide = false, dismissable = true, onClose = null }) {
  const host = $("#overlayHost");
  host.innerHTML = "";
  let closed = false;
  const close = () => {
    if (closed) return;
    closed = true;
    host.classList.add("hidden");
    host.innerHTML = "";
    if (onClose) onClose();
  };
  const modal = el("div", { class: `modal${wide ? " wide" : ""}` },
    el("div", { class: "modal-header" },
      el("h2", { text: title }),
      dismissable ? el("button", { class: "modal-close", text: "×", title: "Close", onclick: close }) : null),
    el("div", { class: "modal-body" }, body),
    footer ? el("div", { class: "modal-footer" }, footer) : null);
  host.append(modal);
  host.classList.remove("hidden");
  if (dismissable) {
    host.onclick = (e) => { if (e.target === host) close(); };
  }
  return { close, modal };
}

/** fields: [{key,label,value,type,multiline,rows,hint,placeholder}] → Promise<values|null> */
function promptModal({ title, fields, submitLabel = "OK", danger = false }) {
  return new Promise((resolve) => {
    let settled = false;
    const inputs = {};
    const rows = fields.map((f) => {
      const input = f.multiline
        ? el("textarea", { rows: f.rows || 4, placeholder: f.placeholder || "" })
        : el("input", { type: f.type || "text", placeholder: f.placeholder || "" });
      if (f.value !== undefined && f.value !== null) input.value = f.value;
      inputs[f.key] = input;
      return el("div", { class: "form-row" },
        el("label", { text: f.label }), input,
        f.hint ? el("div", { class: "hint", text: f.hint }) : null);
    });
    const { close } = openModal({
      title,
      body: el("div", {}, rows),
      footer: [
        el("button", { class: "ghost-btn", text: "Cancel", onclick: () => { settled = true; close(); resolve(null); } }),
        el("button", {
          class: "primary-btn",
          style: danger ? "background:var(--danger);border-color:var(--danger);color:#1a0d0d" : "",
          text: submitLabel,
          onclick: () => {
            const values = {};
            for (const [k, inp] of Object.entries(inputs)) values[k] = inp.value.trim();
            settled = true;
            close();
            resolve(values);
          },
        }),
      ],
      onClose: () => { if (!settled) resolve(null); },
    });
  });
}

/** options: [{label, value, primary?, danger?}] → Promise<value|null> */
function choiceModal({ title, message, options }) {
  return new Promise((resolve) => {
    let settled = false;
    const buttons = options.map((o) =>
      el("button", {
        class: o.primary ? "primary-btn" : "ghost-btn",
        style: o.danger ? "background:var(--danger);border-color:var(--danger);color:#1a0d0d" : "",
        text: o.label,
        onclick: () => { settled = true; close(); resolve(o.value); },
      }));
    const { close } = openModal({
      title,
      body: el("div", { style: "line-height:1.6;white-space:pre-line", text: message }),
      footer: buttons,
      onClose: () => { if (!settled) resolve(null); },
    });
  });
}

function confirmModal({ title, message, confirmLabel = "Confirm", danger = false }) {
  return choiceModal({
    title, message,
    options: [
      { label: "Cancel", value: null },
      { label: confirmLabel, value: true, primary: !danger, danger },
    ],
  }).then((v) => v === true);
}

/* ============================== bootstrap ============================== */

async function init() {
  bindGlobalEvents();
  try {
    S.settings = await api.getSettings();
  } catch (e) {
    toast(`Could not load settings: ${e.message}`, "error");
  }
  await loadCampaigns();
  if (S.campaigns.length) {
    await selectCampaign(S.campaigns[0].slug);
  } else {
    renderTranscriptEmpty("No campaigns yet — create one to begin.");
    showOnboarding();
  }
  checkConnection();
}

function bindGlobalEvents() {
  $("#campaignSelect").addEventListener("change", (e) => {
    if (e.target.value) selectCampaign(e.target.value);
  });
  $("#btnNewCampaign").addEventListener("click", () => showOnboarding());
  $("#btnImportCampaign").addEventListener("click", importCampaignFlow);
  $("#btnExportCampaign").addEventListener("click", () => {
    if (!S.slug) return toast("No campaign to export", "error");
    window.location.href = api.exportUrl(S.slug);
  });
  $("#btnDeleteCampaign").addEventListener("click", deleteCampaignFlow);
  $("#btnSettings").addEventListener("click", () => openSettings());
  $("#btnDream").addEventListener("click", runDreamPass);

  // collapsible panels
  document.querySelectorAll(".collapse-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      const which = btn.dataset.panel;
      layout().classList.toggle(`${which}-collapsed`);
      $(`#${which}Tab`).classList.toggle("hidden", !layout().classList.contains(`${which}-collapsed`));
    });
  });
  $("#leftTab").addEventListener("click", () => {
    layout().classList.remove("left-collapsed");
    $("#leftTab").classList.add("hidden");
  });
  $("#rightTab").addEventListener("click", () => {
    layout().classList.remove("right-collapsed");
    $("#rightTab").classList.add("hidden");
  });

  // composer
  const input = $("#playerInput");
  input.addEventListener("keydown", (e) => {
    if (e.key === "Enter" && !e.shiftKey) { e.preventDefault(); sendTurn(); }
  });
  $("#btnSend").addEventListener("click", sendTurn);
  $("#btnCancel").addEventListener("click", cancelTurn);

  // explorer
  $("#searchInput").addEventListener("input", (e) => {
    clearTimeout(S.searchTimer);
    const q = e.target.value;
    S.searchTimer = setTimeout(() => runSearch(q), 250);
  });
  $("#btnNewFile").addEventListener("click", newFileFlow);
  $("#btnRefreshTree").addEventListener("click", () => refreshAll());

  // file detail
  $("#btnSaveFile").addEventListener("click", () => saveOpenFile(false));
  $("#btnPreview").addEventListener("click", togglePreview);
  $("#btnHistory").addEventListener("click", toggleHistory);
  $("#btnMoveFile").addEventListener("click", moveFileFlow);
  $("#btnArchiveFile").addEventListener("click", archiveFileFlow);
  $("#btnDeleteFile").addEventListener("click", deleteFileFlow);
  $("#fileEditor").addEventListener("input", () => {
    if (S.openFile) { S.openFile.dirty = true; setSaveState("dirty", "● unsaved changes"); }
  });
  $("#fileEditor").addEventListener("keydown", (e) => {
    if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "s") { e.preventDefault(); saveOpenFile(false); }
  });

  // wiki links / file links / change paths / search results (event delegation)
  document.addEventListener("click", (e) => {
    const wl = e.target.closest(".wikilink");
    if (wl) { e.preventDefault(); resolveWiki(wl.dataset.target); return; }
    const fl = e.target.closest(".filelink");
    if (fl && fl.dataset.path) { openFile(fl.dataset.path); return; }
    const cp = e.target.closest(".ch-path");
    if (cp && cp.dataset.path) { openFile(cp.dataset.path); }
  });

  window.addEventListener("beforeunload", (e) => {
    if (S.openFile && S.openFile.dirty) { e.preventDefault(); e.returnValue = ""; }
  });
}

/* ============================== campaigns ============================== */

async function loadCampaigns() {
  S.campaigns = await api.listCampaigns();
  const sel = $("#campaignSelect");
  sel.innerHTML = "";
  for (const c of S.campaigns) {
    sel.append(el("option", { value: c.slug, text: c.name }));
  }
  if (S.slug && S.campaigns.some((c) => c.slug === S.slug)) sel.value = S.slug;
}

async function selectCampaign(slug) {
  S.slug = slug;
  S.openFile = null;
  $("#fileDetail").classList.add("hidden");
  $("#campaignSelect").value = slug;
  await refreshAll();
}

async function refreshAll() {
  if (!S.slug) return;
  try {
    const [state, msgs, tree] = await Promise.all([
      api.getState(S.slug),
      api.getMessages(S.slug),
      api.getTree(S.slug),
    ]);
    S.campState = state;
    S.messages = msgs.messages;
    S.tree = tree.tree;
    buildPathIndex();
    renderLeftPanel();
    renderTranscript();
    renderTree();
    applyLockUI(state.turn_state);
  } catch (e) {
    toast(`Failed to load campaign: ${e.message}`, "error");
  }
}

async function importCampaignFlow() {
  const picker = el("input", { type: "file", accept: ".zip", style: "display:none" });
  picker.addEventListener("change", async () => {
    const file = picker.files[0];
    if (!file) return;
    try {
      const info = await api.importCampaign(file);
      await loadCampaigns();
      await selectCampaign(info.slug);
      toast(`Imported "${info.name}"`, "ok");
    } catch (e) {
      toast(`Import failed: ${e.message}`, "error");
    }
  });
  picker.click();
}

async function deleteCampaignFlow() {
  if (!S.slug || !S.campState) return;
  const name = S.campState.name;
  const ok = await confirmModal({
    title: "Delete campaign",
    message: `Permanently delete "${name}" and all of its memory files, history and images?\n\nThis cannot be undone — export a backup first if unsure.`,
    confirmLabel: "Delete forever",
    danger: true,
  });
  if (!ok) return;
  try {
    await api.deleteCampaign(S.slug);
    S.slug = null; S.campState = null; S.messages = []; S.tree = [];
    await loadCampaigns();
    if (S.campaigns.length) await selectCampaign(S.campaigns[0].slug);
    else { renderTranscriptEmpty("No campaigns yet — create one to begin."); showOnboarding(); }
    toast("Campaign deleted", "ok");
  } catch (e) {
    toast(`Delete failed: ${e.message}`, "error");
  }
}

/* ============================== left panel ============================== */

function fileLink(path, label) {
  return el("button", { class: "filelink", dataset: { path }, text: label });
}

function renderLeftPanel() {
  const st = S.campState || {};
  renderDay(st.day);
  renderLocation(st.current_location);
  renderTodo(st.todos || [], st.quests || []);
}

function renderDay(day) {
  const box = $("#dayContent");
  box.innerHTML = "";
  box.append(el("div", { class: "day-num", text: `Day ${day || 1}` }));
}

function renderLocation(loc) {
  const box = $("#locationContent");
  box.innerHTML = "";
  if (!loc) {
    box.append(el("p", { class: "empty", text: "No location established yet. The GM will place you in the world as the story begins." }));
    return;
  }
  if (loc.image) {
    box.append(el("img", { class: "loc-image", src: api.imageUrl(S.slug, loc.image), alt: loc.name, loading: "lazy",
      onerror: (e) => e.target.remove() }));
  }
  box.append(el("div", { class: "loc-name", text: loc.name }));
  box.append(el("div", { class: "loc-filelink" }, fileLink(loc.path, "Open location file")));
}

function renderTodo(todos, quests) {
  const box = $("#todoContent");
  box.innerHTML = "";
  const active = (quests || []).filter((q) => q.status === "active");
  if (!todos.length && !active.length) {
    box.append(el("p", { class: "empty", text: "Nothing pinned right now — the GM adds things worth doing here." }));
    return;
  }
  for (const item of todos) {
    box.append(el("div", { class: "todo-item" },
      el("span", { class: "todo-box", text: "☐" }),
      el("span", { text: item })));
  }
  for (const q of active) {
    box.append(el("div", { class: "todo-item quest" },
      el("span", { class: "todo-box", text: "⚑" }),
      el("span", { text: q.name })));
  }
}

/* ============================== dream pass ============================== */

async function runDreamPass() {
  if (!S.slug) return toast("Create or select a campaign first", "error");
  if (S.busy) return toast("The GM is active — dream again once it's done", "error");
  const btn = $("#btnDream");
  btn.disabled = true;
  setBusy(true);
  showTurnStatus("🌙 Dreaming — auditing the campaign notebook for coherence…");
  let result = null;
  try {
    result = await runDream(S.slug, {
      onEvent: (event, data) => {
        if (event === "dream_status") {
          showTurnStatus(`🌙 Dreaming — coherence pass, iteration ${data.iteration}/${data.max_iterations}…`);
        }
      },
      onError: (message) => showTurnStatus(message, "error"),
    });
  } catch (err) {
    showTurnStatus(err.message, "error");
    toast(err.message, "error");
  } finally {
    btn.disabled = false;
    setBusy(false);
    showTurnStatus("");
    await refreshAll();
  }
  if (result && result.status === "complete") showDreamReport(result);
  else if (result && result.status === "cancelled") toast("Dream pass cancelled.", "info");
}

function showDreamReport(res) {
  const meta = `${res.iterations} iteration${res.iterations === 1 ? "" : "s"} · `
    + `${res.tool_calls} tool call${res.tool_calls === 1 ? "" : "s"} · `
    + `${res.tokens_in}↑ / ${res.tokens_out}↓ tokens`;
  const { close } = openModal({
    title: "🌙 Dream pass — coherence report",
    wide: true,
    body: el("div", { class: "dream-report" },
      el("div", { class: "dream-meta", text: meta }),
      el("div", { class: "dream-body", html: mdToHtml(res.report || "(the pass produced no report)") })),
    footer: [el("button", { class: "primary-btn", text: "Close", onclick: () => close() })],
  });
}

/* ============================== markdown ============================== */

function escapeHtml(s) {
  return String(s).replace(/[&<>"']/g, (c) => (
    { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
}

function inlineMd(s) {
  let out = escapeHtml(s);
  out = out.replace(/\[\[([^\]|]+)(?:\|([^\]]+))?\]\]/g, (_, target, alias) =>
    `<a class="wikilink" data-target="${escapeHtml(target.trim())}">${escapeHtml(alias || target)}</a>`);
  out = out.replace(/\*\*([^*]+)\*\*/g, "<strong>$1</strong>");
  out = out.replace(/(^|[\s(])\*([^*\s][^*]*)\*/g, "$1<em>$2</em>");
  out = out.replace(/`([^`]+)`/g, "<code>$1</code>");
  out = out.replace(/\[([^\]]+)\]\((https?:[^)\s]+)\)/g, '<a href="$2" target="_blank" rel="noopener">$1</a>');
  return out;
}

function stripFrontmatter(src) {
  return String(src).replace(/^---\r?\n[\s\S]*?\r?\n---\r?\n?/, "");
}

function mdToHtml(src) {
  src = stripFrontmatter(src);
  const lines = src.split(/\r?\n/);
  let html = "";
  let inCode = false;
  let listType = null;
  let para = [];

  const flushPara = () => {
    if (para.length) { html += `<p>${inlineMd(para.join(" "))}</p>`; para = []; }
  };
  const flushList = () => {
    if (listType) { html += listType === "ul" ? "</ul>" : "</ol>"; listType = null; }
  };

  for (const line of lines) {
    const t = line.trim();
    if (t.startsWith("```")) {
      flushPara(); flushList();
      html += inCode ? "</code></pre>" : '<pre class="code"><code>';
      inCode = !inCode;
      continue;
    }
    if (inCode) { html += escapeHtml(line) + "\n"; continue; }
    if (!t) { flushPara(); flushList(); continue; }

    let m;
    if ((m = t.match(/^(#{1,4})\s+(.*)$/))) {
      flushPara(); flushList();
      const lv = m[1].length;
      html += `<h${lv}>${inlineMd(m[2])}</h${lv}>`;
      continue;
    }
    if (/^(-{3,}|\*{3,}|_{3,})$/.test(t)) { flushPara(); flushList(); html += "<hr>"; continue; }
    if ((m = t.match(/^[-*]\s+\[( |x|X)\]\s+(.*)$/))) {
      flushPara();
      if (listType !== "ul") { flushList(); html += "<ul>"; listType = "ul"; }
      html += `<li class="task"><input type="checkbox" disabled ${m[1] === " " ? "" : "checked"}> ${inlineMd(m[2])}</li>`;
      continue;
    }
    if ((m = t.match(/^[-*]\s+(.*)$/))) {
      flushPara();
      if (listType !== "ul") { flushList(); html += "<ul>"; listType = "ul"; }
      html += `<li>${inlineMd(m[1])}</li>`;
      continue;
    }
    if ((m = t.match(/^\d+\.\s+(.*)$/))) {
      flushPara();
      if (listType !== "ol") { flushList(); html += "<ol>"; listType = "ol"; }
      html += `<li>${inlineMd(m[1])}</li>`;
      continue;
    }
    if ((m = t.match(/^>\s?(.*)$/))) {
      flushPara(); flushList();
      html += `<blockquote>${inlineMd(m[1])}</blockquote>`;
      continue;
    }
    flushList();
    para.push(t);
  }
  if (inCode) html += "</code></pre>";
  flushPara(); flushList();
  return html;
}

function buildPathIndex() {
  S.pathIndex = new Map();
  const walk = (nodes) => {
    for (const n of nodes) {
      if (n.type === "file") {
        const p = n.path;
        S.pathIndex.set(p, p);
        S.pathIndex.set(p.replace(/\.md$/i, ""), p);
        const stem = p.split("/").pop().replace(/\.md$/i, "");
        S.pathIndex.set(stem, p);
        S.pathIndex.set(stem.toLowerCase(), p);
      } else if (n.children) walk(n.children);
    }
  };
  walk(S.tree);
}

async function resolveWiki(target) {
  if (!target || !S.slug) return;
  const t = target.trim().replace(/^\.\//, "");
  const direct = S.pathIndex.get(t) || S.pathIndex.get(t + ".md") || S.pathIndex.get(t.toLowerCase());
  if (direct) return openFile(direct);
  try {
    const res = await api.search(S.slug, t, 3);
    if (res.results.length) return openFile(res.results[0].path);
  } catch { /* fall through */ }
  toast(`No memory file found for [[${target}]]`, "error");
}

/* ============================== transcript ============================== */

function messageNode(m) {
  if (m.role === "player") {
    return el("div", { class: "msg player" },
      el("div", { class: "msg-label", text: "You" }),
      el("div", { class: "msg-body", text: m.content }));
  }
  if (m.role === "gm") {
    return el("div", { class: "msg gm" },
      el("div", { class: "msg-body", html: mdToHtml(m.content) }));
  }
  return el("div", { class: `msg system${m.kind === "error" ? " error" : ""}` },
    el("div", { class: "msg-body", text: m.content }));
}

function renderTranscript() {
  const t = $("#transcript");
  t.innerHTML = "";
  if (!S.messages.length) {
    renderTranscriptEmpty("The story begins with your first action.");
    return;
  }
  for (const m of S.messages) t.append(messageNode(m));
  appendTrailingNotice(t);
  scrollTranscript(true);
}

/* A player message with no reply means its turn was interrupted (app restart,
   page closed mid-turn) or failed. Flag it in red and offer a retry. */
function appendTrailingNotice(t) {
  if (S.busy || !S.messages.length) return;
  const last = S.messages[S.messages.length - 1];
  if (!last || last.role !== "player") return;
  if (!last.id || last.id < 0) return; // optimistic echo — not confirmed by the server yet
  const state = S.campState ? S.campState.turn_state : "idle";
  if (state !== "idle") return; // a turn is active — not dangling
  const node = t.lastElementChild;
  if (node && node.classList && node.classList.contains("player")) {
    node.classList.add("failed");
  }
  t.append(el("div", { class: "turn-failed" },
    el("div", { class: "tf-icon", text: "⚠" }),
    el("div", { class: "tf-body" },
      el("div", { class: "tf-title", text: "This message didn't get a reply." }),
      el("div", { class: "tf-hint", text: "The turn was interrupted (app restart, page closed) or failed. Your message is saved — retry it whenever you're ready." }),
      el("button", { class: "primary-btn small", text: "Retry", onclick: retryLastTurn })),
  ));
}

function renderTranscriptEmpty(text) {
  const t = $("#transcript");
  t.innerHTML = "";
  t.append(el("div", { class: "msg system" },
    el("div", { class: "msg-body", text })));
}

function scrollTranscript(force = false) {
  const t = $("#transcript");
  const nearBottom = t.scrollHeight - t.scrollTop - t.clientHeight < 140;
  if (force || nearBottom) t.scrollTop = t.scrollHeight;
}

/* ============================== turn flow ============================== */

function setBusy(busy) {
  S.busy = busy;
  $("#playerInput").disabled = busy;
  $("#btnSend").disabled = busy;
  $("#btnCancel").classList.toggle("hidden", !busy);
  $("#composerHint").textContent = busy ? "The GM is playing…" : "Ready — the world waits for your action.";
  if (!busy) endStreamMessage();
}

function showTurnStatus(text, kind = "info") {
  const box = $("#turnStatus");
  box.classList.toggle("hidden", !text);
  box.classList.toggle("error", kind === "error");
  box.textContent = text || "";
}

function ensureStreamNode() {
  if (S.stream) return S.stream;
  const node = el("div", { class: "msg gm" },
    el("div", { class: "msg-body streaming-caret" }));
  $("#transcript").append(node);
  S.stream = { node, buffer: "" };
  return S.stream;
}

function appendStreamingDelta(chunk) {
  const st = ensureStreamNode();
  st.buffer += chunk;
  st.node.querySelector(".msg-body").innerHTML = mdToHtml(st.buffer);
  scrollTranscript();
}

function endStreamMessage() {
  if (!S.stream) return;
  S.stream.node.remove();
  S.stream = null;
}

function toolLine(name, ok, detail) {
  const node = el("div", { class: "msg-tool" },
    el("span", { class: "tool-tag", text: ok ? "✓ GM tool" : "✗ GM tool" }),
    el("span", { text: name }),
    detail ? el("span", { text: "· " + String(detail).slice(0, 90) }) : null);
  $("#transcript").append(node);
  scrollTranscript();
}

function turnStreamHandlers() {
  return {
    onDelta: appendStreamingDelta,
    onEvent: (event, data) => {
      if (event === "status") {
        const labels = {
          generating: "The GM is narrating…",
          applying_changes: "Applying campaign memory changes…",
          error_recovery: "Transient error — retrying…",
        };
        showTurnStatus(labels[data.state] || "");
      } else if (event === "message") {
        endStreamMessage();
        S.messages.push(data);
        $("#transcript").append(messageNode(data));
        scrollTranscript();
      } else if (event === "tool") {
        toolLine(data.name, data.ok, data.detail);
      } else if (event === "error") {
        showTurnStatus(data.message, "error");
      }
    },
    onError: (message) => showTurnStatus(message, "error"),
  };
}

async function sendTurn() {
  const input = $("#playerInput");
  const text = input.value.trim();
  if (!text || S.busy) return;
  if (!S.slug) return toast("Create or select a campaign first", "error");

  input.value = "";
  setBusy(true);  // busy BEFORE the optimistic render: the trailing-notice
                  // guard keys off S.busy, so the "didn't get a reply"
                  // banner can never flash while the turn is starting
  S.messages.push({ role: "player", kind: "narrative", content: text, id: -Date.now() });
  renderTranscript();
  showTurnStatus("The GM is considering your action…");

  let doneResult = null;
  try {
    doneResult = await streamTurn(S.slug, text, turnStreamHandlers());
  } catch (err) {
    showTurnStatus(err.message, "error");
    toast(err.message, "error");
  } finally {
    endStreamMessage();
    setBusy(false);
    showTurnStatus("");
    await refreshAll();
    if (doneResult && doneResult.turn_id) {
      renderGmChanges(doneResult.turn_id);
      if (doneResult.status === "cancelled") toast("Turn cancelled.", "info");
    }
  }
}

/* Re-run the dangling last player message (interrupted or failed turn). */
async function retryLastTurn() {
  if (S.busy || !S.slug) return;
  let last = null;
  for (let i = S.messages.length - 1; i >= 0; i--) {
    if (S.messages[i].role === "player") { last = S.messages[i]; break; }
  }
  if (!last) return;
  if (!last.id || last.id < 0) {
    return toast("That message isn't saved yet — refresh the page and retry.", "error");
  }
  document.querySelectorAll(".turn-failed").forEach((n) => n.remove());
  document.querySelectorAll(".msg.player.failed")
    .forEach((n) => n.classList.remove("failed"));

  setBusy(true);
  showTurnStatus("Retrying your last message…");
  let doneResult = null;
  try {
    doneResult = await retryTurn(S.slug, last.id, turnStreamHandlers());
  } catch (err) {
    showTurnStatus(err.message, "error");
    toast(err.message, "error");
  } finally {
    endStreamMessage();
    setBusy(false);
    showTurnStatus("");
    await refreshAll();
    if (doneResult && doneResult.turn_id) {
      renderGmChanges(doneResult.turn_id);
      if (doneResult.status === "cancelled") toast("Turn cancelled.", "info");
    }
  }
}

async function cancelTurn() {
  try {
    const res = await api.cancelTurn(S.slug);
    if (res.ok) toast("Cancelling the turn…", "info", 2000);
    else toast(res.detail || "No active turn", "info", 2000);
  } catch (e) {
    toast(`Cancel failed: ${e.message}`, "error");
  }
}

async function renderGmChanges(turnId) {
  const box = $("#gmChanges");
  const list = $("#gmChangesList");
  list.innerHTML = "";
  try {
    const res = await api.changes(S.slug, turnId);
    const rows = (res.changes || []).filter((c) => c.author === "gm");
    if (!rows.length) { box.classList.add("hidden"); return; }
    for (const c of rows) {
      const isImage = (c.path || "").startsWith("images/");
      list.append(el("div", { class: "change-row" },
        el("span", { class: "ch-op", text: c.op }),
        isImage
          ? el("img", { src: api.imageUrl(S.slug, c.path), style: "max-width:120px;border-radius:4px;margin-top:4px" })
          : el("span", { class: "ch-path ch-author-gm", dataset: { path: c.path }, text: c.path }),
        c.detail ? el("span", { text: "· " + String(c.detail).slice(0, 60) }) : null));
    }
    box.classList.remove("hidden");
  } catch {
    box.classList.add("hidden");
  }
}

/* ============================== lock UI ============================== */

function applyLockUI(turnState) {
  const locked = turnState && turnState !== "idle";
  $("#lockBanner").classList.toggle("hidden", !locked);
  if (S.openFile) $("#fileEditor").readOnly = !!locked;
  for (const id of ["#btnSaveFile", "#btnMoveFile", "#btnArchiveFile", "#btnDeleteFile", "#btnNewFile"]) {
    const btn = $(id);
    if (btn) btn.disabled = !!locked || S.busy;
  }
}

/* ============================== explorer ============================== */

function renderTree() {
  const box = $("#fileTree");
  box.innerHTML = "";
  for (const node of S.tree) box.append(treeNode(node));
}

function treeNode(node) {
  if (node.type === "dir") {
    const kids = el("div", { class: "tree-children dir-children" });
    for (const c of node.children || []) kids.append(treeNode(c));
    const row = el("div", {
      class: "tree-row",
      title: node.path,
      onclick: () => kids.classList.toggle("collapsed"),
    }, el("span", { class: "row-icon", text: "▾" }), el("span", { text: node.name }));
    return el("div", { class: "tree-dir" }, row, kids);
  }
  const selected = S.openFile && S.openFile.path === node.path;
  const warn = node.pct != null && node.pct >= 90
    ? el("span", {
        class: "tree-warn" + (node.pct > 100 ? " over" : ""), text: "⚠",
        title: `${node.chars.toLocaleString()} / ${node.max_chars.toLocaleString()} chars `
             + `(${node.pct}%) — at/over the file limit`,
      })
    : null;
  return el("div", {
    class: "tree-row" + (selected ? " selected" : ""),
    title: node.path,
    onclick: () => openFile(node.path),
  }, el("span", { class: "row-icon", text: "📄" }), el("span", { text: node.name }), warn);
}

async function openFile(path) {
  if (!S.slug) return;
  try {
    const data = await api.getFile(S.slug, path);
    S.openFile = {
      path: data.file.path,
      content: data.file.content,
      hash: data.file.hash,
      mtime: data.file.mtime,
      frontmatter: data.file.frontmatter,
      versions: data.versions || [],
      size: data.size_info || null,
      dirty: false,
      preview: true,
      history: false,
    };
    $("#searchInput").value = "";
    $("#searchResults").classList.add("hidden");
    $("#fileTree").classList.remove("hidden");
    renderFileDetail();
    renderTree();
  } catch (e) {
    toast(`Could not open ${path}: ${e.message}`, "error");
  }
}

function closeFile() {
  S.openFile = null;
  $("#fileDetail").classList.add("hidden");
  renderTree();
}

function setSaveState(kind, text) {
  const box = $("#saveState");
  box.className = "save-state" + (kind ? " " + kind : "");
  box.textContent = text || "";
}

function renderFileDetail() {
  const f = S.openFile;
  if (!f) return;
  $("#fileDetail").classList.remove("hidden");
  $("#fileName").textContent = f.path;
  const lastAuthor = f.versions.length ? f.versions[0].author : "";
  $("#fileAuthor").textContent = lastAuthor ? `last edit: ${lastAuthor}` : "";
  $("#fileMeta").textContent =
    `${f.versions.length ? f.versions.length + " version(s) · " : ""}${shortHash(f.hash)} · ${fmtTime(f.mtime)}`;
  renderSizeRow();
  const editor = $("#fileEditor");
  editor.value = f.content;
  editor.readOnly = !!S.busy || (S.campState && S.campState.turn_state !== "idle");
  setSaveState("", "");
  $("#filePreview").classList.toggle("hidden", !f.preview);
  $("#fileVersions").classList.toggle("hidden", !f.history);
  $("#btnPreview").textContent = f.preview ? "Edit" : "Preview";
  $("#btnHistory").textContent = f.history ? "Hide history" : "History";
  if (f.preview) {
    $("#filePreview").innerHTML = mdToHtml(f.content);
    editor.classList.add("hidden");
  } else {
    editor.classList.remove("hidden");
  }
  if (f.history) renderVersions();
  applyLockUI(S.campState ? S.campState.turn_state : "idle");
}

function togglePreview() {
  if (!S.openFile) return;
  S.openFile.preview = !S.openFile.preview;
  S.openFile.history = false;
  renderFileDetail();
}

/* Char-count row under the file header: current chars / limit, warning colours
   at 90%+ (amber) and over (red), plus the per-file max_chars override input. */
function renderSizeRow() {
  const f = S.openFile;
  const row = $("#fileSizeRow");
  row.innerHTML = "";
  if (!f || !f.size) { row.classList.add("hidden"); return; }
  row.classList.remove("hidden");
  const s = f.size;
  const cls = s.pct != null && s.pct > 100 ? " over"
            : s.pct != null && s.pct >= 90 ? " warn" : "";
  const capText = s.max_chars != null ? s.max_chars.toLocaleString() + " chars" : "no limit";
  row.append(el("span", { class: "size-count" + cls,
    text: `${s.chars.toLocaleString()} / ${capText}${s.pct != null ? " (" + s.pct + "%)" : ""}` }));
  if (s.override) row.append(el("span", { class: "size-badge", text: "custom limit" }));
  const input = el("input", { type: "number", class: "size-input", min: "200", max: "200000",
    value: s.max_chars != null ? String(s.max_chars) : "", placeholder: "default" });
  row.append(input,
    el("button", { class: "ghost-btn small", text: "Set limit", onclick: () => setLimit(input) }),
    el("span", { class: "hint", text: "empty = default" }));
  input.addEventListener("keydown", (e) => {
    if (e.key === "Enter") { e.preventDefault(); setLimit(input); }
  });
}

async function setLimit(input) {
  const f = S.openFile;
  if (!f) return;
  const v = input.value.trim();
  if (v !== "" && (!/^\d+$/.test(v) || parseInt(v, 10) < 200 || parseInt(v, 10) > 200000)) {
    toast("Limit must be an integer between 200 and 200000 (or empty for the default)", "error");
    return;
  }
  try {
    const res = await api.setFileMaxChars(S.slug, f.path, v === "" ? null : parseInt(v, 10));
    f.size = { chars: res.chars, max_chars: res.max_chars, pct: res.pct, override: res.override };
    toast(v === "" ? "Limit cleared — back to the default"
                   : `Char limit set to ${res.max_chars}`, "ok");
    renderSizeRow();
    await refreshTreeQuiet();
  } catch (e) {
    toast(`Could not set limit: ${e.message}`, "error");
  }
}

function toggleHistory() {
  if (!S.openFile) return;
  S.openFile.history = !S.openFile.history;
  S.openFile.preview = false;
  renderFileDetail();
}

function renderVersions() {
  const box = $("#fileVersions");
  box.innerHTML = "";
  const f = S.openFile;
  if (!f.versions.length) {
    box.append(el("p", { class: "empty", text: "No versions recorded yet." }));
    return;
  }
  for (const v of f.versions) {
    box.append(el("div", { class: "version-row" },
      el("span", { class: "v-meta" },
        el("span", { class: v.author === "gm" ? "v-author-gm" : "", text: `#${v.id} · ${v.author} · ${v.op}` }),
        el("span", { text: ` · ${fmtTime(v.created_at || v.ts)}${v.size ? " · " + v.size + "B" : ""}` })),
      el("button", {
        class: "ghost-btn small", text: "Restore",
        onclick: () => restoreVersion(v.id),
      })));
  }
}

async function restoreVersion(versionId) {
  const ok = await confirmModal({
    title: "Restore version",
    message: `Restore version #${versionId}? The current content is kept in history — nothing is lost.`,
    confirmLabel: "Restore",
  });
  if (!ok) return;
  try {
    await api.restoreFile(S.slug, versionId);
    toast(`Restored version #${versionId}`, "ok");
    await openFile(S.openFile.path);
    await refreshAll();
  } catch (e) {
    toast(`Restore failed: ${e.message}`, "error");
  }
}

async function saveOpenFile(force) {
  const f = S.openFile;
  if (!f) return;
  try {
    const res = await api.updateFile(S.slug, f.path, f.content, force ? null : f.hash);
    f.hash = res.file.hash;
    f.dirty = false;
    if (res.size_info) f.size = res.size_info;
    setSaveState("saved", "Saved ✓");
    renderSizeRow();
    await refreshTreeQuiet();
  } catch (e) {
    if (e.status === 409 && !force) {
      const choice = await choiceModal({
        title: "File changed on disk",
        message: "This file was modified since you loaded it (by the GM, or in another window).\n\n" +
                 "• Reload discards your unsaved edits and shows the current version.\n" +
                 "• Overwrite keeps your version and becomes the new authoritative one.",
        options: [
          { label: "Cancel", value: null },
          { label: "Reload", value: "reload" },
          { label: "Overwrite", value: "overwrite", danger: true },
        ],
      });
      if (choice === "overwrite") return saveOpenFile(true);
      if (choice === "reload") return openFile(f.path);
      return;
    }
    setSaveState("conflict", e.message);
    toast(`Save failed: ${e.message}`, "error");
  }
}

async function refreshTreeQuiet() {
  try {
    const tree = await api.getTree(S.slug);
    S.tree = tree.tree;
    buildPathIndex();
    renderTree();
  } catch { /* non-fatal */ }
}

async function runSearch(q) {
  const results = $("#searchResults");
  const treeBox = $("#fileTree");
  q = (q || "").trim();
  if (!q || !S.slug) {
    results.classList.add("hidden");
    treeBox.classList.remove("hidden");
    return;
  }
  try {
    const res = await api.search(S.slug, q, 12);
    results.innerHTML = "";
    if (!res.results.length) {
      results.append(el("p", { class: "empty", style: "color:var(--text-faint);font-style:italic", text: "No matches." }));
    }
    for (const r of res.results) {
      results.append(el("div", {
        class: "search-result",
        onclick: () => openFile(r.path),
      }, el("div", { class: "sr-path", text: r.path }),
      r.snippet ? el("div", { class: "sr-snippet", text: r.snippet }) : null));
    }
    results.classList.remove("hidden");
    treeBox.classList.add("hidden");
  } catch (e) {
    toast(`Search failed: ${e.message}`, "error");
  }
}

/* ------------------------------ file ops ------------------------------ */

async function newFileFlow() {
  const values = await promptModal({
    title: "New memory file",
    fields: [
      { key: "path", label: "Path", placeholder: "Notes/new-entry.md", hint: "Markdown files only, inside the campaign." },
      { key: "content", label: "Content", multiline: true, rows: 6, value: "# New entry\n\n" },
    ],
    submitLabel: "Create",
  });
  if (!values || !values.path) return;
  try {
    await api.createFile(S.slug, values.path, values.content || "");
    await refreshTreeQuiet();
    await openFile(values.path);
    toast("File created", "ok");
  } catch (e) {
    toast(`Create failed: ${e.message}`, "error");
  }
}

async function moveFileFlow() {
  const f = S.openFile;
  if (!f) return;
  const values = await promptModal({
    title: "Rename / move file",
    fields: [{ key: "to", label: "New path", value: f.path, hint: "Wiki-links using the file's frontmatter id keep working." }],
    submitLabel: "Move",
  });
  if (!values || !values.to || values.to === f.path) return;
  try {
    await api.moveFile(S.slug, f.path, values.to);
    toast(`Moved to ${values.to}`, "ok");
    await refreshTreeQuiet();
    await refreshAll();
    await openFile(values.to);
  } catch (e) {
    toast(`Move failed: ${e.message}`, "error");
  }
}

async function archiveFileFlow() {
  const f = S.openFile;
  if (!f) return;
  const ok = await confirmModal({
    title: "Archive file",
    message: `Move ${f.path} to Archive/? Archived files stay searchable and can be restored. This is the recommended way to retire an entity.`,
    confirmLabel: "Archive",
  });
  if (!ok) return;
  try {
    const res = await api.archiveFile(S.slug, f.path);
    toast(`Archived to ${res.file.path}`, "ok");
    closeFile();
    await refreshTreeQuiet();
    await refreshAll();
  } catch (e) {
    toast(`Archive failed: ${e.message}`, "error");
  }
}

async function deleteFileFlow() {
  const f = S.openFile;
  if (!f) return;
  const ok = await confirmModal({
    title: "Delete file",
    message: `Permanently delete ${f.path}?\n\nVersion history is kept in the database, but consider archiving instead.`,
    confirmLabel: "Delete",
    danger: true,
  });
  if (!ok) return;
  try {
    await api.deleteFile(S.slug, f.path);
    toast("File deleted", "ok");
    closeFile();
    await refreshTreeQuiet();
    await refreshAll();
  } catch (e) {
    toast(`Delete failed: ${e.message}`, "error");
  }
}

/* ============================== settings ============================== */

function numInput(value, step = "1") {
  return el("input", { type: "number", step, value: value ?? 0 });
}

function openSettings(onDone) {
  const s = S.settings || { llm: {}, image: {}, turn: {}, context: {} };
  const llm = s.llm || {}, img = s.image || {}, turn = s.turn || {}, ctx = s.context || {};

  const f = {};
  const field = (key, label, input, hint) => {
    f[key] = input;
    return el("div", { class: "form-row" }, el("label", { text: label }), input,
      hint ? el("div", { class: "hint", text: hint }) : null);
  };

  const llmBase = el("input", { type: "text", value: llm.base_url || "", placeholder: "https://strata.estoult.fr/v1" });
  const llmModel = el("input", { type: "text", value: llm.model || "", placeholder: "model identifier" });
  const llmKey = el("input", { type: "password", placeholder: llm.api_key_set ? `(kept: ${llm.api_key_masked || "set"}) — type to replace` : "not set" });
  const llmThinking = el("select", {});
  for (const [v, label] of [["", "Default (server/model)"], ["none", "None"], ["low", "Low"],
                            ["medium", "Medium"], ["high", "High"], ["xhigh", "XHigh"]]) {
    llmThinking.appendChild(el("option", { value: v, text: label }));
  }
  llmThinking.value = llm.reasoning_effort || "";
  const llmTemp = numInput(llm.temperature, "0.1");
  const llmMaxTokens = numInput(llm.max_tokens);
  const llmBudget = numInput(llm.context_budget);
  const llmWindow = numInput(llm.context_window);
  const llmTimeout = numInput(llm.request_timeout);
  const llmTools = el("input", { type: "checkbox" }); llmTools.checked = llm.supports_tools !== false;
  const llmStream = el("input", { type: "checkbox" }); llmStream.checked = llm.supports_stream !== false;

  const imgBase = el("input", { type: "text", value: img.base_url || "", placeholder: "optional — separate image endpoint" });
  const imgModel = el("input", { type: "text", value: img.model || "" });
  const imgKey = el("input", { type: "password", placeholder: img.api_key_set ? `(kept: ${img.api_key_masked || "set"})` : "not set" });
  const imgSize = el("input", { type: "text", value: img.size || "1024x1024" });

  const tIter = numInput(turn.max_iterations);
  const tTools = numInput(turn.max_tool_calls);
  const tRetry = numInput(turn.retry_delay, "0.5");

  const cRecent = numInput(ctx.recent_messages_min);
  const cSumm = numInput(ctx.summarize_after_messages);
  const cReserve = numInput(ctx.response_reserve);
  const cRetrieved = numInput(ctx.retrieved_files_max);

  const testResult = el("div", { class: "conn-test-result" });

  const body = el("div", {},
    el("fieldset", { class: "settings-group" }, el("legend", { text: "LLM provider (OpenAI-compatible)" }),
      field("base_url", "API base URL", llmBase),
      field("model", "Model", llmModel),
      field("key", "API key", llmKey, "Stored locally in data/settings.json. Never shown again after saving; never logged."),
      el("div", { class: "form-grid" },
        field("temperature", "Temperature", llmTemp),
        field("max_tokens", "Max response tokens", llmMaxTokens),
        field("context_budget", "Context budget (tokens)", llmBudget, "0 = use context window"),
        field("context_window", "Context window override", llmWindow, "0 = auto"),
        field("request_timeout", "Request timeout (s)", llmTimeout),
        field("thinking", "Thinking effort", llmThinking, "Sent to the provider as reasoning_effort. Default omits it; support depends on your server/model."),
        el("div", { class: "form-row" },
          el("label", {}, llmTools, " Supports tool calls"),
          el("label", {}, llmStream, " Supports streaming")))),
    el("fieldset", { class: "settings-group" }, el("legend", { text: "Image generation (optional)" }),
      el("div", { class: "hint", style: "margin-bottom:8px" },
        text("Leave blank to play without illustrations — the GM keeps narrating. Image generation is never assumed from the chat model.")),
      field("img_base", "Image API base URL", imgBase),
      field("img_model", "Image model", imgModel),
      field("img_key", "Image API key", imgKey),
      field("img_size", "Default size", imgSize)),
    el("fieldset", { class: "settings-group" }, el("legend", { text: "Turn limits" }),
      el("div", { class: "form-grid" },
        field("t_iter", "Max model iterations / turn", tIter),
        field("t_tools", "Max tool calls / turn", tTools),
        field("t_retry", "Retry delay (s)", tRetry))),
    el("fieldset", { class: "settings-group" }, el("legend", { text: "Context assembly" }),
      el("div", { class: "form-grid" },
        field("c_recent", "Recent messages kept", cRecent),
        field("c_summ", "Summarize after N messages", cSumm),
        field("c_reserve", "Response reserve (tokens)", cReserve),
        field("c_retr", "Max retrieved files", cRetrieved))),
    testResult);

  const runTest = async () => {
    testResult.className = "conn-test-result";
    testResult.textContent = "Testing…";
    testResult.style.display = "block";
    try {
      const report = await api.testSettings();
      const models = (report.models || []).slice(0, 6).join(", ");
      testResult.className = "conn-test-result " + (report.model_present ? "ok" : "bad");
      testResult.textContent = report.model_present
        ? `✓ Connected. Models: ${models || "(not listed)"}. Note: this proves reachability — tool/streaming behavior is detected per request and degrades gracefully.`
        : `✗ Reachable, but model "${report.model || "?"}" was not found. Available: ${models || "(none listed)"}`;
      setConnDot(report.model_present ? "ok" : "bad");
    } catch (e) {
      testResult.className = "conn-test-result bad";
      testResult.textContent = "✗ " + e.message;
      setConnDot("bad");
    }
  };

  const save = async () => {
    const keyOf = (input) => input.value.trim();
    const llmValues = {
      base_url: keyOf(llmBase), model: keyOf(llmModel),
      temperature: parseFloat(llmTemp.value) || 0.7,
      max_tokens: parseInt(llmMaxTokens.value, 10) || 2048,
      context_budget: parseInt(llmBudget.value, 10) || 0,
      context_window: parseInt(llmWindow.value, 10) || 0,
      request_timeout: parseInt(llmTimeout.value, 10) || 180,
      reasoning_effort: llmThinking.value,
      supports_tools: llmTools.checked, supports_stream: llmStream.checked,
    };
    if (keyOf(llmKey)) llmValues["api" + "_key"] = keyOf(llmKey);
    const imgValues = {
      base_url: keyOf(imgBase), model: keyOf(imgModel), size: keyOf(imgSize) || "1024x1024",
    };
    if (keyOf(imgKey)) imgValues["api" + "_key"] = keyOf(imgKey);
    const turnValues = {
      max_iterations: parseInt(tIter.value, 10) || 8,
      max_tool_calls: parseInt(tTools.value, 10) || 24,
      retry_delay: parseFloat(tRetry.value) || 2,
    };
    const ctxValues = {
      recent_messages_min: parseInt(cRecent.value, 10) || 8,
      summarize_after_messages: parseInt(cSumm.value, 10) || 24,
      response_reserve: parseInt(cReserve.value, 10) || 1500,
      retrieved_files_max: parseInt(cRetrieved.value, 10) || 5,
    };
    try {
      S.settings = await api.putSettings("llm", llmValues);
      S.settings = await api.putSettings("image", imgValues);
      S.settings = await api.putSettings("turn", turnValues);
      S.settings = await api.putSettings("context", ctxValues);
      close();
      toast("Settings saved", "ok");
      checkConnection();
      if (onDone) onDone();
    } catch (e) {
      toast(`Save failed: ${e.message}`, "error");
    }
  };

  const { close } = openModal({
    title: "Settings",
    body, wide: true,
    footer: [
      el("button", { class: "ghost-btn", text: "Test connection", onclick: runTest }),
      el("span", { class: "spacer" }),
      el("button", { class: "ghost-btn", text: "Cancel", onclick: () => close() }),
      el("button", { class: "primary-btn", text: "Save", onclick: save }),
    ],
  });
}

function text(s) { return document.createTextNode(s); }

function setConnDot(kind) {
  const dot = $("#connDot");
  dot.className = "conn-dot " + kind;
  dot.title = { ok: "LLM endpoint reachable", bad: "LLM endpoint unreachable or model missing", unknown: "LLM connection not tested" }[kind] || "";
}

async function checkConnection() {
  const llm = (S.settings || {}).llm || {};
  if (!llm.base_url || !llm.model) { setConnDot("unknown"); return; }
  setConnDot("unknown");
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), 10000);
  try {
    const report = await api.testSettings();
    setConnDot(report.model_present ? "ok" : "bad");
  } catch {
    setConnDot("bad");
  } finally {
    clearTimeout(timer);
  }
}

/* ============================== onboarding ============================== */

function showOnboarding() {
  const s = (S.settings || {}).llm || {};
  const name = el("input", { type: "text", placeholder: "The Melancholy Coast" });
  const charName = el("input", { type: "text", placeholder: "Your character's name" });
  const charDesc = el("textarea", { rows: 2, placeholder: "Optional — who are you in this world?" });
  const premise = el("textarea", { rows: 4, placeholder: "Themes, tone, setting, boundaries… e.g. a melancholic fantasy about isolation, belonging, and the gradual discovery of an abandoned civilization." });
  const themes = el("input", { type: "text", placeholder: "melancholy, discovery, slow burn (comma-separated)" });

  const baseUrl = el("input", { type: "text", value: s.base_url || "", placeholder: "https://strata.estoult.fr/v1" });
  const model = el("input", { type: "text", value: s.model || "", placeholder: "model identifier" });
  const apiKey = el("input", { type: "password", placeholder: s.api_key_set ? `(kept: ${s.api_key_masked || "set"})` : "required only if the endpoint needs one" });
  const testResult = el("div", { class: "conn-test-result" });

  const steps = el("div", { class: "onboard-steps" },
    el("div", { class: "onboard-step active" }),
    el("div", { class: "onboard-step" }));

  const step1 = el("div", {},
    el("p", { style: "color:var(--text-dim);margin-top:0", text: "Welcome. This is a persistent world: the GM narrates slowly, remembers through Markdown files you can read and edit, and never plays your character for you." }),
    el("div", { class: "form-row" }, el("label", { text: "Campaign name *" }), name),
    el("div", { class: "form-row" }, el("label", { text: "Your character" }), charName),
    el("div", { class: "form-row" }, el("label", { text: "Character description" }), charDesc),
    el("div", { class: "form-row" }, el("label", { text: "Premise & themes *" }), premise,
      el("div", { class: "hint", text: "The GM will help populate the world during play — you don't need to define everything now." })),
    el("div", { class: "form-row" }, el("label", { text: "Themes (optional)" }), themes));

  const step2 = el("div", { class: "hidden" },
    el("p", { style: "color:var(--text-dim);margin-top:0", text: "Point the GM at any OpenAI-compatible endpoint. You can change this later in Settings." }),
    el("div", { class: "form-row" }, el("label", { text: "API base URL" }), baseUrl),
    el("div", { class: "form-row" }, el("label", { text: "Model" }), model),
    el("div", { class: "form-row" }, el("label", { text: "API key" }), apiKey),
    testResult);

  const runTest = async () => {
    testResult.className = "conn-test-result";
    testResult.textContent = "Testing…";
    testResult.style.display = "block";
    try {
      // save first so the test uses these values
      await persistProvider();
      const report = await api.testSettings();
      testResult.className = "conn-test-result " + (report.model_present ? "ok" : "bad");
      testResult.textContent = report.model_present
        ? "✓ Connected — the model answered."
        : `✗ Model not found. Available: ${(report.models || []).slice(0, 5).join(", ") || "(none)"}`;
    } catch (e) {
      testResult.className = "conn-test-result bad";
      testResult.textContent = "✗ " + e.message;
    }
  };

  const persistProvider = async () => {
    const values = { base_url: baseUrl.value.trim(), model: model.value.trim() };
    if (apiKey.value.trim()) values["api" + "_key"] = apiKey.value.trim();
    S.settings = await api.putSettings("llm", values);
  };

  const create = async () => {
    if (!name.value.trim() || !premise.value.trim()) {
      toast("Campaign name and premise are required", "error");
      return;
    }
    try {
      if (baseUrl.value.trim() && model.value.trim()) await persistProvider();
      const themesList = themes.value.split(",").map((t) => t.trim()).filter(Boolean);
      const info = await api.createCampaign({
        name: name.value.trim(),
        character_name: charName.value.trim() || "The Player",
        character_description: charDesc.value.trim(),
        premise: premise.value.trim(),
        themes: themesList,
      });
      close();
      await loadCampaigns();
      await selectCampaign(info.slug);
      checkConnection();
      toast(`Welcome to "${info.name}". Write your first action whenever you're ready.`, "ok", 6000);
    } catch (e) {
      toast(`Creation failed: ${e.message}`, "error");
    }
  };

  const { close } = openModal({
    title: "Begin a new campaign",
    dismissable: S.campaigns.length > 0,
    body: el("div", {}, steps, step1, step2),
    footer: [
      el("button", { class: "ghost-btn", text: "Test connection", onclick: runTest }),
      el("span", { class: "spacer" }),
      S.campaigns.length ? el("button", { class: "ghost-btn", text: "Cancel", onclick: () => close() }) : null,
      el("button", { class: "primary-btn", text: "Create campaign", onclick: create }),
    ],
  });
}

/* ============================== go ============================== */

init();