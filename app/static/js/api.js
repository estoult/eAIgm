/* Thin API client: JSON helpers + SSE turn streaming over fetch. */

const JSON_HEADERS = { "Content-Type": "application/json" };

async function parseError(res) {
  let detail = `${res.status} ${res.statusText}`;
  try {
    const j = await res.json();
    if (j && j.detail !== undefined) {
      const d = j.detail;
      detail = typeof d === "string" ? d : (d.detail || JSON.stringify(d));
    }
  } catch { /* body was not json */ }
  const err = new Error(detail);
  err.status = res.status;
  return err;
}

async function req(method, url, body) {
  const res = await fetch(url, {
    method,
    headers: body !== undefined ? JSON_HEADERS : undefined,
    body: body !== undefined ? JSON.stringify(body) : undefined,
  });
  if (!res.ok) throw await parseError(res);
  return res.json();
}

const enc = encodeURIComponent;

export const api = {
  health: () => req("GET", "/api/health"),

  getSettings: () => req("GET", "/api/settings"),
  putSettings: (section, values) => req("PUT", "/api/settings", { section, values }),
  testSettings: () => req("POST", "/api/settings/test"),

  listCampaigns: () => req("GET", "/api/campaigns"),
  createCampaign: (body) => req("POST", "/api/campaigns", body),
  deleteCampaign: (slug) => req("DELETE", `/api/campaigns/${enc(slug)}?confirm=true`),
  exportUrl: (slug) => `/api/campaigns/${enc(slug)}/export`,
  importCampaign: async (file) => {
    const fd = new FormData();
    fd.append("file", file);
    const res = await fetch("/api/campaigns/import", { method: "POST", body: fd });
    if (!res.ok) throw await parseError(res);
    return res.json();
  },

  getCampaign: (slug) => req("GET", `/api/campaigns/${enc(slug)}`),
  getState: (slug) => req("GET", `/api/campaigns/${enc(slug)}/state`),
  getMessages: (slug, after = 0) =>
    req("GET", `/api/campaigns/${enc(slug)}/messages?after=${after}`),
  deleteMessage: (slug, messageId) =>
    req("DELETE", `/api/campaigns/${enc(slug)}/messages/${messageId}?confirm=true`),

  getTree: (slug) => req("GET", `/api/campaigns/${enc(slug)}/files/tree`),
  getFile: (slug, path) =>
    req("GET", `/api/campaigns/${enc(slug)}/file?path=${enc(path)}`),
  createFile: (slug, path, content, frontmatter = null) =>
    req("POST", `/api/campaigns/${enc(slug)}/file`,
        frontmatter ? { path, content, frontmatter } : { path, content }),
  updateFile: (slug, path, content, expected) =>
    req("PUT", `/api/campaigns/${enc(slug)}/file`,
        expected ? { path, content, ["expected_" + "hash"]: expected } : { path, content }),
  deleteFile: (slug, path) =>
    req("DELETE", `/api/campaigns/${enc(slug)}/file?path=${enc(path)}&confirm=true`),
  moveFile: (slug, from, to) =>
    req("POST", `/api/campaigns/${enc(slug)}/file/move`, { from_path: from, to_path: to }),
  archiveFile: (slug, path) =>
    req("POST", `/api/campaigns/${enc(slug)}/file/archive`, { path }),
  restoreFile: (slug, versionId) =>
    req("POST", `/api/campaigns/${enc(slug)}/file/restore`, { version_id: versionId }),
  setFileMaxChars: (slug, path, maxChars) =>
    req("POST", `/api/campaigns/${enc(slug)}/file/max_chars`,
        { path, max_chars: maxChars }),
  search: (slug, q, limit = 10) =>
    req("GET", `/api/campaigns/${enc(slug)}/search?q=${enc(q)}&limit=${limit}`),
  changes: (slug, turnId = null) =>
    req("GET", `/api/campaigns/${enc(slug)}/changes` +
        (turnId ? `?turn_id=${turnId}` : "")),
  turnState: (slug) => req("GET", `/api/campaigns/${enc(slug)}/turn-state`),
  cancelTurn: (slug) => req("POST", `/api/campaigns/${enc(slug)}/cancel`),
  imageUrl: (slug, path) => `/api/campaigns/${enc(slug)}/image?path=${enc(path)}`,
};

/**
 * POST a JSON body to an SSE endpoint and consume the stream.
 * handlers: { onDelta(text), onEvent(name, data), onError(message) }
 * Resolves with the `done` result, or throws on transport/turn errors.
 */
async function _streamPost(url, body, handlers = {}) {
  const res = await fetch(url, {
    method: "POST",
    headers: JSON_HEADERS,
    body: JSON.stringify(body),
  });
  if (!res.ok) throw await parseError(res);

  const reader = res.body.getReader();
  const decoder = new TextDecoder();
  let buf = "";
  let doneResult = null;

  const handleFrame = (raw) => {
    let event = "message";
    const dataLines = [];
    for (const line of raw.split("\n")) {
      if (line.startsWith("event:")) event = line.slice(6).trim();
      else if (line.startsWith("data:")) dataLines.push(line.slice(5).trim());
    }
    if (!dataLines.length) return;
    let data;
    try { data = JSON.parse(dataLines.join("\n")); } catch { data = dataLines.join("\n"); }

    if (event === "delta") handlers.onDelta?.(data.text ?? "");
    else if (event === "done") doneResult = data;
    else if (event === "error") handlers.onError?.(data.message || "The turn failed.");
    else handlers.onEvent?.(event, data);
  };

  for (;;) {
    const { done, value } = await reader.read();
    if (done) break;
    buf += decoder.decode(value, { stream: true });
    let idx;
    while ((idx = buf.indexOf("\n\n")) >= 0) {
      const frame = buf.slice(0, idx);
      buf = buf.slice(idx + 2);
      handleFrame(frame);
    }
  }
  if (buf.trim()) handleFrame(buf);

  if (doneResult && doneResult.status === "error") {
    throw new Error(doneResult.error || "The GM turn failed.");
  }
  return doneResult;
}

/** POST a new player turn and stream the GM's reply. */
export async function streamTurn(slug, text, handlers = {}) {
  return _streamPost(`/api/campaigns/${enc(slug)}/turns`, { text }, handlers);
}

/** Re-run the dangling last player message (interrupted/failed turn) and stream. */
export async function retryTurn(slug, messageId, handlers = {}) {
  return _streamPost(`/api/campaigns/${enc(slug)}/turns/retry`,
                     { message_id: messageId }, handlers);
}

/** Run a coherence archivist pass and stream its progress + report. */
export async function runArchivist(slug, handlers = {}) {
  return _streamPost(`/api/campaigns/${enc(slug)}/archivist`, {}, handlers);
}