const byId = (id) => document.getElementById(id);
const say = (id, text) => {
  const element = byId(id);
  if (element.textContent !== text) element.textContent = text;
};
const base = "/api/v1/repositories";
const pageSize = 25;
const repositoryPageSize = 100;
const state = { repository: "", revision: null, symbol: null, view: "callers", search: null };
let repoRequest, snapshotRequest, searchRequest, symbolRequest, viewRequest, refreshTimer;

async function api(path, signal, body) {
  const response = await fetch(path, {
    signal,
    ...(body ? { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) } : {}),
  });
  if (!response.ok) {
    const message = response.status === 401
      ? "This explorer requires a local server without API-key authentication. Ask the server owner for help."
      : `The server could not complete this request (HTTP ${response.status}).`;
    throw Object.assign(new Error(message), { status: response.status });
  }
  return response.json();
}

function repoPath() {
  return `${base}/${encodeURIComponent(state.repository)}`;
}

function scoped(path, options = {}) {
  const params = new URLSearchParams({ revision_id: state.revision });
  for (const [name, value] of Object.entries(options)) {
    for (const item of [].concat(value)) params.append(name, item);
  }
  return `${path}?${params}`;
}

function errorText(error) {
  return error.status ? error.message : "Cannot reach the server. Check that CodeGraph AI is running and retry.";
}

function date(value) {
  return value ? new Date(value).toLocaleString() : "";
}

function range(file, start, end) {
  if (!file) return "Location unavailable";
  return start == null ? file : `${file}:${start}${end != null && end !== start ? `–${end}` : ""}`;
}

function entry(list, symbol, note, view = "callers") {
  const li = document.createElement("li");
  const button = document.createElement("button");
  button.type = "button";
  button.dataset.symbol = symbol.symbol_id;
  if (list === "results" && state.symbol === symbol.symbol_id) button.setAttribute("aria-current", "true");
  button.textContent = symbol.qualified_name;
  const meta = document.createElement("small");
  meta.textContent = note;
  button.append(meta);
  button.addEventListener("click", () => openSymbol(symbol.symbol_id, view));
  li.append(button);
  byId(list).append(li);
}

function clearExplorer() {
  searchRequest?.abort();
  symbolRequest?.abort();
  viewRequest?.abort();
  state.search = null;
  state.symbol = null;
  byId("results").replaceChildren();
  byId("more").hidden = true;
  byId("details").hidden = true;
  say("symbol-status", "Select a search result to explore it.");
  say("search-status", state.revision ? "Search the active snapshot." : "Select a repository with an active snapshot.");
  byId("search-controls").disabled = !state.revision;
}

async function loadRepositories() {
  repoRequest?.abort();
  const request = repoRequest = new AbortController();
  say("repository-status", "Loading repositories...");
  try {
    const repos = [];
    for (let offset = 0; ; offset += repositoryPageSize) {
      const page = await api(`${base}?limit=${repositoryPageSize}&offset=${offset}`, request.signal);
      repos.push(...page);
      if (page.length < repositoryPageSize) break;
    }
    if (request.signal.aborted) return;
    const select = byId("repository");
    const previous = state.repository;
    select.replaceChildren(new Option(repos.length ? "Choose a repository" : "No repositories", ""));
    for (const repo of repos) select.add(new Option(repo.name, repo.repository_id));
    select.disabled = !repos.length;
    select.value = repos.some((repo) => repo.repository_id === previous) ? previous : "";
    byId("setup").hidden = Boolean(repos.length);
    say("repository-status", repos.length ? (select.value ? "" : "Choose a repository to explore.") : "No repositories yet.");
    await selectRepository(select.value);
  } catch (error) {
    if (!request.signal.aborted) say("repository-status", errorText(error));
  }
}

async function selectRepository(repository) {
  clearTimeout(refreshTimer);
  snapshotRequest?.abort();
  if (state.repository !== repository) {
    state.repository = repository;
    state.revision = null;
    clearExplorer();
    say("snapshot", "");
    say("scan-status", "");
  }
  if (!repository) return;
  byId("setup").hidden = true;
  const request = snapshotRequest = new AbortController();
  const url = repoPath();
  try {
    const [repo, revisions, runs] = await Promise.all([
      api(url, request.signal),
      api(`${url}/revisions`, request.signal),
      api(`${url}/analysis-runs?limit=1`, request.signal),
    ]);
    if (request.signal.aborted) return;
    const revision = revisions.find((item) => item.revision_id === repo.active_revision_id);
    if (state.revision !== repo.active_revision_id) {
      state.revision = repo.active_revision_id;
      clearExplorer();
    }
    say("repository-status", "");
    byId("setup").hidden = Boolean(state.revision);
    byId("search-controls").disabled = !state.revision;
    const metadata = [revision?.branch_name, revision?.commit_sha?.slice(0, 12), date(revision?.completed_at)].filter(Boolean);
    say("snapshot", state.revision
      ? `Active snapshot${metadata.length ? ` · ${metadata.join(" · ")}` : ""}`
      : "No completed snapshot is available.");
    if (runs.length) {
      const run = runs[0];
      const labels = { RUNNING: "in progress", QUEUED: "queued", SUCCEEDED: "completed", FAILED: "failed", CANCELLED: "cancelled" };
      const running = ["RUNNING", "QUEUED"].includes(run.status);
      const stage = run.stage && run.status !== "SUCCEEDED"
        ? ` · ${run.stage.toLowerCase().replaceAll("_", " ")}` : "";
      const detail = run.status === "FAILED" ? ` — ${run.error_message || "Check the server logs and try again."}` : "";
      const started = running && run.started_at ? ` · Started ${date(run.started_at)}` : "";
      say("scan-status", `Latest scan: ${labels[run.status] || run.status}${stage}${started}${detail}`
        + (running && state.revision ? " · Showing the last completed snapshot." : ""));
      if (running) refreshTimer = setTimeout(() => selectRepository(repository), 5000);
    } else {
      say("scan-status", "");
    }
  } catch (error) {
    if (request.signal.aborted) return;
    say("repository-status", errorText(error));
    if (!state.revision) say("snapshot", "Snapshot status unavailable.");
  }
}

async function find(append = false) {
  if (!state.revision) return;
  const query = append ? state.search?.query : byId("query").value.trim();
  if (!query) {
    say("search-status", "Enter a name or a short feature description.");
    return;
  }
  searchRequest?.abort();
  const request = searchRequest = new AbortController();
  const mode = append ? state.search.mode : byId("mode").value;
  const offset = append ? state.search.offset : 0;
  if (!append) {
    byId("results").replaceChildren();
    state.search = null;
  }
  byId("more").hidden = true;
  say("search-status", "Searching the active snapshot...");
  try {
    const url = repoPath();
    const result = mode === "phrase"
      ? await api(`${url}/search`, request.signal, {
          query, revision_id: state.revision, limit: pageSize, expand_graph: false,
        })
      : await api(scoped(`${url}/symbols`, {
          q: query, limit: pageSize, offset, kind: ["CLASS", "INTERFACE", "ENUM", "METHOD", "CONSTRUCTOR"],
        }), request.signal);
    if (request.signal.aborted) return;
    const items = mode === "phrase" ? result.hits : result.items;
    for (const symbol of items) entry("results", symbol,
      `${symbol.kind.toLowerCase()} · ${range(symbol.file_path, symbol.start_line, symbol.end_line)}`);
    const shown = offset + items.length;
    state.search = { query, mode, offset: shown };
    byId("more").hidden = mode === "phrase" || shown >= result.total;
    say("search-status", shown
      ? (mode === "phrase" ? `${shown} ranked matches. No AI assistant required.` : `Showing ${shown} of ${result.total} matches.`)
      : "No results. Try a shorter name or a different feature description.");
  } catch (error) {
    if (request.signal.aborted) return;
    say("search-status", errorText(error));
    byId("more").hidden = !append;
  }
}

async function openSymbol(id, view = "callers") {
  symbolRequest?.abort();
  viewRequest?.abort();
  const request = symbolRequest = new AbortController();
  state.symbol = id;
  state.dependencies = null;
  byId("details").hidden = true;
  say("symbol-status", "Loading symbol...");
  byId("symbol-title").focus();
  for (const button of byId("results").querySelectorAll("button")) {
    if (button.dataset.symbol === id) button.setAttribute("aria-current", "true");
    else button.removeAttribute("aria-current");
  }
  const url = `${repoPath()}/symbols/${encodeURIComponent(id)}`;
  try {
    const symbol = await api(scoped(url), request.signal);
    if (request.signal.aborted) return;
    say("symbol-status", "");
    say("kind", symbol.kind.toLowerCase());
    say("qualified", symbol.qualified_name);
    say("signature", symbol.signature || "No separate signature");
    say("location", range(symbol.file_path, symbol.start_line, symbol.end_line));
    byId("details").hidden = false;
    showView(view);
    say("source-status", "Loading source...");
    byId("source").hidden = true;
    try {
      const source = await api(scoped(`${url}/source`), request.signal);
      if (request.signal.aborted) return;
      say("source-status", source.content ? range(source.file_path, source.start_line, source.end_line) : "No stored source text.");
      say("source", source.content);
      byId("source").hidden = !source.content;
    } catch (error) {
      if (!request.signal.aborted) say("source-status", error.status === 404 ? "Source was not stored for this symbol." : errorText(error));
    }
  } catch (error) {
    if (!request.signal.aborted) say("symbol-status", errorText(error));
  }
}

const descriptions = {
  callers: "Direct calls into this symbol: code the scanner found calling it.",
  callees: "Direct calls made by this symbol: other code it calls.",
  impact: "Code that could be affected by a change, up to three dependency steps away. This does not predict runtime failures.",
};

async function showView(view) {
  viewRequest?.abort();
  const request = viewRequest = new AbortController();
  state.view = view;
  for (const button of byId("views").querySelectorAll("button")) {
    button.setAttribute("aria-pressed", String(button.dataset.view === view));
  }
  say("view-description", descriptions[view]);
  say("coverage", "");
  say("relationship-status", "Loading relationships...");
  byId("relationships").replaceChildren();
  const url = `${repoPath()}/symbols/${encodeURIComponent(state.symbol)}`;
  try {
    if (view === "impact") {
      const data = await api(scoped(`${url}/impact`, { depth: 3, limit: 50 }), request.signal);
      if (request.signal.aborted) return;
      say("coverage", "Only resolved, internal dependencies are included. Missing edges may hide additional impact.");
      for (const item of [...data.direct, ...data.transitive]) {
        entry("relationships", item.symbol,
          `${item.depth === 1 ? "Direct" : `${item.depth} steps`} · ${item.via_edge_type.toLowerCase()} · ${range(item.symbol.file_path, item.symbol.start_line, item.symbol.end_line)}`,
          view);
      }
      say("relationship-status", data.truncated ? "Results truncated at 50. Open a related symbol to explore further."
        : data.direct.length + data.transitive.length ? "" : "No affected symbols found in the resolved graph.");
      return;
    }
    const data = state.dependencies || await api(scoped(`${url}/dependencies`), request.signal);
    if (request.signal.aborted) return;
    state.dependencies = data;
    const outside = data.reference_status_counts.EXTERNAL || 0;
    const unresolved = data.unresolved_reference_count;
    const limits = [
      unresolved && `${unresolved} unresolved or ambiguous references`,
      outside && `${outside} external references`,
    ].filter(Boolean).join("; ");
    say("coverage", (limits ? `This symbol has ${limits}; they are not shown as edges. ` : "")
      + (view === "callers" ? "Unresolved calls elsewhere cannot be attributed to this symbol." : "Only resolved calls within the repository are listed."));
    for (const edge of data[view]) {
      const symbol = view === "callers" ? edge.source : edge.target;
      entry("relationships", symbol, edge.site_file_path
        ? `Call site · ${range(edge.site_file_path, edge.site_start_line, edge.site_end_line)}`
        : range(symbol.file_path, symbol.start_line, symbol.end_line), view);
    }
    say("relationship-status", data[view].length ? "" : `No resolved ${view} found in this snapshot.`);
  } catch (error) {
    if (!request.signal.aborted) say("relationship-status", errorText(error));
  }
}

byId("repository").addEventListener("change", (event) => {
  byId("setup").hidden = true;
  say("repository-status", event.target.value ? "Loading snapshot..." : "Choose a repository to explore.");
  selectRepository(event.target.value);
});
byId("refresh").addEventListener("click", loadRepositories);
byId("mode").addEventListener("change", () => {
  byId("query").placeholder = byId("mode").value === "phrase" ? "e.g. process an order payment" : "e.g. processPayment";
});
byId("search").addEventListener("submit", (event) => {
  event.preventDefault();
  find();
});
byId("more").addEventListener("click", () => find(true));
for (const button of byId("views").querySelectorAll("button")) {
  button.addEventListener("click", () => showView(button.dataset.view));
}
loadRepositories();
