import { callNeighborhood, renderCallGraph } from "./dependency-graph.js?v=2";
import { setupAsk } from "./ask.js?v=3";
import { setupInvestigation } from "./investigation.js?v=3";

const byId = (id) => document.getElementById(id);
const say = (id, text) => {
  const element = byId(id);
  if (element.textContent !== text) element.textContent = text;
};
const base = "/api/v1/repositories";
const pageSize = 25;
const repositoryPageSize = 100;
const callLimit = 24;
const maxCallDepth = 3;
const state = { repository: "", revision: null, symbol: null, view: "callers", search: null };
let repoRequest, snapshotRequest, searchRequest, symbolRequest, viewRequest, refreshTimer;
let siteRequest;
let callMode = "graph", callDepth = 1, callData;
let scanPending = false;
let folderRequest, currentFolder = "", nextFolderOffset = null;
let indexMode = "new", indexActionPending = false;
let suggestionTimer, suggestionRequest;
let activeSuggestion = -1;
const selectedFolders = new Set();
const starterQueries = ["process an order payment", "load a customer record", "generate a report"];
const resetAsk = setupAsk({
  scope: () => state.revision && state.symbol && !byId("details").hidden
    ? { path: repoPath(), revision: state.revision, symbol: state.symbol } : null,
  openEvidence,
});
const resetInvestigation = setupInvestigation({
  scope: () => state.revision ? { path: repoPath(), revision: state.revision, symbol: state.symbol } : null,
  openEvidence,
});

async function openEvidence(item) {
    const id = item.symbol_version_id;
    const revision = state.revision;
    const isCall = item.data?.relationship === "CALLS";
    await openSymbol(id, isCall ? "callees" : "callers");
    if (isCall && state.symbol === id && state.revision === revision && !byId("details").hidden) {
      showCallSites({
        source: { qualified_name: item.data.source },
        target: { qualified_name: item.data.target },
        sites: [{
          source: { symbol_id: id }, site_file_path: item.file_path,
          site_start_line: item.start_line, site_end_line: item.end_line,
        }],
      });
    }
}

async function api(path, signal, body, showError = false, method = body ? "POST" : "GET") {
  const response = await fetch(path, {
    signal, method,
    ...(body ? { headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) } : {}),
  });
  if (!response.ok) {
    let message = response.status === 401
      ? "This explorer requires a local server without API-key authentication. Ask the server owner for help."
      : `The server could not complete this request (HTTP ${response.status}).`;
    if (showError && response.status === 400) {
      const result = await response.json();
      if (typeof result.error?.message === "string") message = result.error.message;
    }
    throw Object.assign(new Error(message), { status: response.status });
  }
  if (response.status === 204) return;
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

function timestamp(value) {
  return Date.parse(/(?:Z|[+-]\d\d:\d\d)$/.test(value) ? value : `${value}Z`);
}

function duration(seconds) {
  const total = Math.max(0, Math.round(seconds));
  if (total < 60) return `${total}s`;
  return `${Math.floor(total / 60)}m ${total % 60}s`;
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
  closeCallSites();
  resetAsk();
  resetInvestigation();
  state.search = null;
  state.symbol = null;
  state.symbolFile = null;
  byId("use-symbol-file").hidden = true;
  byId("results").replaceChildren();
  byId("more").hidden = true;
  byId("details").hidden = true;
  say("symbol-status", "Select a search result to explore it.");
  say("search-status", state.revision ? "Search the active snapshot." : "Select a repository with an active snapshot.");
  byId("search-controls").disabled = !state.revision;
  queueSuggestions();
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
    state.repo = null;
    setIndexMode("new");
    state.repository = repository;
    state.revision = null;
    scanPending = false;
    clearExplorer();
    say("snapshot", "");
    say("scan-status", "");
    say("scan-progress", "");
    say("index-action-status", "");
    renderIndexActions();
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
    state.repo = repo;
    const revision = revisions.find((item) => item.revision_id === repo.active_revision_id);
    if (state.revision !== repo.active_revision_id) {
      state.revision = repo.active_revision_id;
      clearExplorer();
    }
    say("repository-status", "");
    byId("setup").hidden = Boolean(state.revision);
    byId("search-controls").disabled = !state.revision;
    const metadata = [revision?.branch_name, revision?.commit_sha?.slice(0, 12), date(revision?.completed_at)].filter(Boolean);
    const scope = repo.scan_folders?.length ? ` Selected folders: ${repo.scan_folders.join(", ")}.` : "";
    const partial = runs.find((run) => run.revision_id === revision?.revision_id)?.stats?.partial_refresh;
    say("snapshot", (state.revision
      ? `Active snapshot${partial ? " · Partial refresh" : ""}${metadata.length ? ` · ${metadata.join(" · ")}` : ""}`
      : "No completed snapshot is available.") + scope);
    if (runs.length) {
      const run = runs[0];
      const labels = { RUNNING: "in progress", QUEUED: "queued", SUCCEEDED: "completed", FAILED: "failed", CANCELLED: "cancelled" };
      const running = ["RUNNING", "QUEUED"].includes(run.status);
      scanPending = running;
      const stage = run.stage && run.status !== "SUCCEEDED"
        ? ` · ${run.stage.toLowerCase().replaceAll("_", " ")}` : "";
      const detail = run.status === "FAILED" ? ` — ${run.error_message || "Check the server logs and try again."}` : "";
      const started = running && run.started_at ? ` · Started ${date(run.started_at)}` : "";
      say("scan-status", `Latest scan: ${labels[run.status] || run.status}${stage}${started}${detail}`
        + (running && state.revision ? " · Showing the last completed snapshot." : ""));
      const live = run.progress;
      const limited = run.stats?.files_skipped_by_reason?.max_files_exceeded;
      const elapsed = run.started_at
        ? Math.max(live?.elapsed_seconds ?? 0, (Date.now() - timestamp(run.started_at)) / 1000)
        : live?.elapsed_seconds;
      const count = live?.processed != null
        ? `${live.processed}${live.total != null ? `/${live.total}` : ""} ${live.unit ?? "processed"}` : null;
      say("scan-progress", run.status === "RUNNING" ? [
        elapsed != null ? `Elapsed: ${duration(elapsed)}` : null,
        count, live?.file_path ? `File (last reported): ${live.file_path}` : null,
        live?.detail,
        live?.stage_remaining_seconds != null
          ? `Estimated parsing time left: ${duration(live.stage_remaining_seconds)}` : null,
        "Time left for full scan: not enough data to estimate.",
      ].filter(Boolean).join(" · ") : [
        run.stats?.duration_seconds != null ? `Scan duration: ${duration(run.stats.duration_seconds)}` : null,
        run.status === "FAILED" && run.started_at && run.completed_at
          ? `Elapsed before failure: ${duration((timestamp(run.completed_at) - timestamp(run.started_at)) / 1000)}` : null,
        limited ? `File limit reached: ${limited} paths were skipped after the limit. Select a smaller scope or review MAX_REPOSITORY_FILES.` : null,
        ...(run.stats?.resolver_warnings ?? []),
      ].filter(Boolean).join(" · "));
      if (running) refreshTimer = setTimeout(() => selectRepository(repository), 2000);
    } else {
      scanPending = false;
      say("scan-status", "");
      say("scan-progress", "");
    }
    renderIndexActions();
  } catch (error) {
    if (request.signal.aborted) return;
    say("repository-status", errorText(error));
    if (!state.revision) say("snapshot", "Snapshot status unavailable.");
    if (scanPending) refreshTimer = setTimeout(() => selectRepository(repository), 5000);
  }
}

function renderIndexActions() {
  const update = byId("refresh-index");
  const remove = byId("delete-index");
  update.hidden = !state.repo?.is_local || !state.revision;
  remove.hidden = !state.repo;
  update.disabled = remove.disabled = scanPending || indexActionPending;
}

function setIndexMode(mode) {
  indexMode = mode;
  const refreshing = mode === "refresh";
  folderRequest?.abort();
  selectedFolders.clear();
  byId("folder-browser").hidden = true;
  byId("refresh-paths").hidden = !refreshing;
  byId("checkout-path").hidden = refreshing;
  byId("checkout").disabled = refreshing;
  byId("new-index-help").hidden = refreshing;
  byId("use-symbol-file").hidden = !state.symbolFile;
  byId("refresh-files").value = "";
  byId("refresh-folders").value = "";
  say("refresh-target", refreshing ? `Updating: ${state.repo.name}` : "");
  say("index-title", refreshing ? "Update an existing index" : "Index a local checkout");
  say("index-status", "");
  renderSelectedFolders();
}

function pathLines(id) {
  return byId(id).value.split(/\r?\n/).map((line) => line.trim()).filter(Boolean);
}

byId("refresh-index").onclick = () => {
  setIndexMode("refresh");
  byId("index-panel").open = true;
  byId("refresh-files").focus();
};
byId("cancel-refresh").onclick = () => {
  setIndexMode("new");
  byId("checkout").focus();
};
byId("use-symbol-file").onclick = () => {
  if (!state.symbolFile) return;
  byId("refresh-files").value = [...new Set([...pathLines("refresh-files"), state.symbolFile])].join("\n");
};
byId("delete-index").onclick = async () => {
  const { repository, repo } = state;
  if (!repo || !window.confirm(`Delete the index for "${repo.name}" and all its scan history? `
    + "Checkout files and other indexes will not be deleted.")) return;
  indexActionPending = true;
  renderIndexActions();
  say("index-action-status", "Deleting index...");
  try {
    await api(`${base}/${encodeURIComponent(repository)}`, undefined, undefined, true, "DELETE");
    await loadRepositories();
    say("index-action-status", "Index deleted. Checkout files were not changed.");
  } catch (error) {
    say("index-action-status", errorText(error));
  } finally {
    indexActionPending = false;
    renderIndexActions();
  }
};

function renderSelectedFolders() {
  byId("selected-folders").replaceChildren();
  for (const folder of selectedFolders) {
    const row = document.createElement("li");
    const button = document.createElement("button");
    button.type = "button";
    button.textContent = `Remove ${folder}`;
    button.onclick = () => {
      selectedFolders.delete(folder);
      renderSelectedFolders();
      for (const check of byId("folder-list").querySelectorAll("input")) {
        if (check.value === folder) check.checked = false;
      }
    };
    row.append(button);
    byId("selected-folders").append(row);
  }
  say("start-index", indexMode === "refresh" ? "Update index"
    : selectedFolders.size ? `Index selected folders (${selectedFolders.size})` : "Index entire checkout");
}

async function browseFolders(folder = "", offset = 0) {
  if (!byId("index-form").reportValidity()) return;
  folderRequest?.abort();
  const request = folderRequest = new AbortController();
  byId("more-folders").hidden = true;
  say("index-status", "Loading folders...");
  try {
    const refreshing = indexMode === "refresh";
    const page = await api(`${refreshing ? repoPath() : base}/local-folders`, request.signal,
      refreshing ? { folder, offset } : { local_path: byId("checkout").value.trim(), folder, offset }, true);
    if (request.signal.aborted) return;
    currentFolder = folder;
    nextFolderOffset = page.next_offset;
    byId("folder-browser").hidden = false;
    byId("parent-folder").disabled = !folder;
    byId("more-folders").hidden = nextFolderOffset == null;
    say("folder-location", folder || "Checkout root");
    const list = byId("folder-list");
    if (!offset) list.replaceChildren();
    for (const path of page.folders) {
      const name = path.split("/").at(-1);
      const row = document.createElement("li");
      const label = document.createElement("label");
      const check = document.createElement("input");
      check.type = "checkbox";
      check.value = path;
      check.checked = selectedFolders.has(path);
      if (refreshing && state.repo.scan_folders.length) {
        check.disabled = !state.repo.scan_folders.some((scope) => path === scope || path.startsWith(`${scope}/`));
      }
      check.onchange = () => {
        if (check.checked && selectedFolders.size >= 100) {
          check.checked = false;
          say("index-status", "Select up to 100 folders, or select a parent folder.");
          return;
        }
        if (check.checked) selectedFolders.add(path);
        else selectedFolders.delete(path);
        say("index-status", "");
        renderSelectedFolders();
      };
      label.append(check, ` Include ${name} `);
      const open = document.createElement("button");
      open.type = "button";
      open.textContent = `Open ${name}`;
      open.onclick = () => browseFolders(path);
      row.append(label, open);
      list.append(row);
    }
    say("index-status", page.folders.length ? "" : "No subfolders here. Use Up to select this folder from its parent.");
  } catch (error) {
    if (!request.signal.aborted) say("index-status", errorText(error));
  }
}

byId("checkout").addEventListener("input", () => {
  folderRequest?.abort();
  selectedFolders.clear();
  renderSelectedFolders();
  byId("folder-browser").hidden = true;
  say("index-status", "");
});
byId("browse-folders").onclick = () => browseFolders();
byId("parent-folder").onclick = () => browseFolders(currentFolder.split("/").slice(0, -1).join("/"));
byId("more-folders").onclick = () => browseFolders(currentFolder, nextFolderOffset);
byId("index-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  folderRequest?.abort();
  const refreshing = indexMode === "refresh";
  const repository = state.repository;
  const folders = [...new Set([...selectedFolders, ...(refreshing ? pathLines("refresh-folders") : [])])];
  const files = refreshing ? [...new Set(pathLines("refresh-files"))] : [];
  if (refreshing && !folders.length && !files.length) {
    say("index-status", "Enter a source file path or select one or more folders.");
    return;
  }
  byId("index-controls").disabled = true;
  indexActionPending = true;
  renderIndexActions();
  say("index-status", refreshing ? "Starting partial refresh..." : "Starting scan...");
  try {
    if (refreshing) {
      await api(`${base}/${encodeURIComponent(repository)}/scans`, undefined, { folders, files }, true);
      if (state.repository === repository) {
        scanPending = true;
        await selectRepository(repository);
        say("index-status", "Refresh requested. Follow its status in the Repository section.");
      }
    } else {
      const repo = await api(base, undefined, { local_path: byId("checkout").value.trim(), folders }, true);
      await api(`${base}/${repo.repository_id}/scans`, undefined, {}, true);
      await selectRepository(repo.repository_id);
      await loadRepositories();
      say("index-status", "Scan queued. Follow its status in the Repository section.");
    }
  } catch (error) {
    say("index-status", errorText(error));
  } finally {
    byId("index-controls").disabled = false;
    indexActionPending = false;
    renderIndexActions();
  }
});

function clearSuggestions() {
  clearTimeout(suggestionTimer);
  suggestionTimer = undefined;
  suggestionRequest?.abort();
  suggestionRequest = undefined;
  const list = byId("suggestions");
  list.hidden = true;
  list.replaceChildren();
  const input = byId("query");
  input.setAttribute("aria-expanded", "false");
  input.removeAttribute("aria-activedescendant");
  activeSuggestion = -1;
  say("suggestion-status", "");
}

function addSuggestion(label) {
  const list = byId("suggestions");
  const row = document.createElement("li");
  row.id = `suggestion-${list.children.length}`;
  row.setAttribute("role", "option");
  row.setAttribute("aria-selected", "false");
  row.textContent = label;
  row.addEventListener("mousedown", (event) => event.preventDefault());
  row.addEventListener("click", () => {
    byId("query").value = label;
    clearSuggestions();
    say("suggestion-status", "Suggestion selected. Press Search to run the query.");
  });
  list.append(row);
  list.hidden = false;
  byId("query").setAttribute("aria-expanded", "true");
}

function queueSuggestions() {
  clearSuggestions();
  if (!state.revision || document.activeElement !== byId("query")) return;
  const query = byId("query").value.trim();
  if (byId("mode").value === "phrase") {
    const matches = starterQueries.filter((text) => text.includes(query.toLowerCase()));
    if (matches.length) say("suggestion-status", "Example feature searches");
    for (const text of matches) addSuggestion(text);
    return;
  }
  if (query.length === 1) {
    say("suggestion-status", "Type at least two characters for suggestions, or press Enter to search.");
    return;
  }
  suggestionTimer = setTimeout(async () => {
    suggestionTimer = undefined;
    const request = suggestionRequest = new AbortController();
    try {
      const options = query ? { q: query } : {};
      const items = await api(scoped(`${repoPath()}/symbols/suggestions`, options), request.signal);
      if (request.signal.aborted) return;
      say("suggestion-status", items.length
        ? (query ? "Matching symbols · Select one to fill the search box." : "Suggested symbols")
        : (query ? "No symbol suggestions." : "No symbols available to suggest."));
      for (const symbol of items) addSuggestion(symbol.qualified_name);
    } catch (error) {
      if (!request.signal.aborted) say("suggestion-status", `Suggestions unavailable. ${errorText(error)}`);
    } finally {
      if (suggestionRequest === request) suggestionRequest = undefined;
    }
  }, query ? 180 : 0);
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
    clearSuggestions();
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
          q: query, limit: pageSize, offset, kind: ["CLASS", "INTERFACE", "ENUM", "METHOD", "CONSTRUCTOR", "FUNCTION"],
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
  closeCallSites();
  resetAsk();
  const request = symbolRequest = new AbortController();
  state.symbol = id;
  state.symbolFile = null;
  byId("use-symbol-file").hidden = true;
  callDepth = 1;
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
    state.symbolFile = symbol.file_path;
    byId("use-symbol-file").hidden = !state.symbolFile;
    say("symbol-status", "");
    say("kind", symbol.kind.toLowerCase());
    say("qualified", symbol.qualified_name);
    say("ask-context", `Question context: ${symbol.qualified_name} in the selected snapshot.`);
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
  callers: "Follow incoming calls to find the code that calls this symbol.",
  callees: "Follow outgoing calls to find the code this symbol calls.",
  impact: "Code that could be affected by a change, up to three dependency steps away. This does not predict runtime failures.",
};

function closeCallSites() {
  siteRequest?.abort();
  byId("call-sites").hidden = true;
}

function buttonFor(label, onClick) {
  const button = document.createElement("button");
  button.type = "button";
  button.textContent = label;
  button.addEventListener("click", onClick);
  return button;
}

function showCallSites(pair) {
  closeCallSites();
  byId("call-sites").hidden = false;
  say("call-site-pair", `${pair.source.qualified_name} calls ${pair.target.qualified_name}`);
  byId("call-site-source").hidden = true;
  const list = byId("call-site-options");
  list.replaceChildren();
  const locations = pair.sites.filter((site) => site.site_file_path && site.site_start_line != null);
  for (const site of locations) {
    const row = document.createElement("li");
    row.append(buttonFor(range(site.site_file_path, site.site_start_line, site.site_end_line), () => openCallSite(site)));
    list.append(row);
  }
  say("call-site-status", locations.length === pair.sites.length ? "" : "Some recorded calls have no stored location.");
  byId("call-site-title").focus();
  if (locations.length === 1) openCallSite(locations[0]);
}

async function openCallSite(site) {
  siteRequest?.abort();
  const request = siteRequest = new AbortController();
  const source = byId("call-site-source");
  source.hidden = true;
  const location = range(site.site_file_path, site.site_start_line, site.site_end_line);
  say("call-site-status", `Loading ${location}…`);
  try {
    const url = `${repoPath()}/symbols/${encodeURIComponent(site.source.symbol_id)}/source`;
    const data = await api(scoped(url, { context_lines: 3 }), request.signal);
    if (request.signal.aborted) return;
    if (!data.content || data.file_path !== site.site_file_path
      || data.start_line > site.site_start_line || data.end_line < site.site_start_line) {
      say("call-site-status", `${location} — source excerpt unavailable.`);
      return;
    }
    const lines = data.content.split("\n");
    const start = Math.max(data.start_line, site.site_start_line - 3);
    const end = Math.min(data.end_line, site.site_start_line + 3);
    const excerpt = lines.slice(start - data.start_line, end - data.start_line + 1).map((line, index) => {
      const number = start + index;
      return `${number === site.site_start_line ? ">" : " "} ${number} | ${line}`;
    });
    say("call-site-source", excerpt.join("\n"));
    source.hidden = false;
    say("call-site-status", location);
  } catch (error) {
    if (!request.signal.aborted) say("call-site-status", `${location} — ${error.status === 404
      ? "source excerpt unavailable." : errorText(error)}`);
  }
}

function renderCalls() {
  const graph = byId("call-graph");
  const list = byId("relationships");
  byId("graph-mode").setAttribute("aria-pressed", String(callMode === "graph"));
  byId("list-mode").setAttribute("aria-pressed", String(callMode === "list"));
  graph.hidden = !callData || callMode !== "graph";
  list.hidden = callMode !== "list";
  if (!callData) return;
  const { target, model, incoming } = callData;
  const focus = (id) => openSymbol(id, state.view);
  if (callMode === "graph") {
    renderCallGraph(graph, model, target, incoming, focus, showCallSites);
    graph.scrollLeft = incoming ? graph.scrollWidth : 0;
  } else {
    list.replaceChildren();
    for (const pair of model.pairs) {
      const row = document.createElement("li");
      row.className = "call-list-item";
      const direction = document.createElement("p");
      direction.textContent = `Calls → · ${pair.depth} hop${pair.depth === 1 ? "" : "s"} from focus`;
      row.append(buttonFor(`Caller: ${pair.source.qualified_name}`, () => focus(pair.source.symbol_id)), direction,
        buttonFor(`Callee: ${pair.target.qualified_name}`, () => focus(pair.target.symbol_id)),
        buttonFor(`Inspect call sites (${pair.sites.length})`, () => showCallSites(pair)));
      list.append(row);
    }
  }
}

async function showView(view) {
  viewRequest?.abort();
  const request = viewRequest = new AbortController();
  state.view = view;
  closeCallSites();
  callData = undefined;
  byId("call-graph").hidden = true;
  byId("call-controls").hidden = view === "impact";
  byId("expand-calls").disabled = true;
  for (const button of byId("views").querySelectorAll("button")) {
    button.setAttribute("aria-pressed", String(button.dataset.view === view));
  }
  say("view-description", descriptions[view]);
  say("coverage", "");
  say("relationship-status", "Loading relationships...");
  byId("relationships").replaceChildren();
  byId("relationships").hidden = view !== "impact";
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
    const incoming = view === "callers";
    const data = await api(scoped(`${url}/transitive`, {
      direction: incoming ? "INCOMING" : "OUTGOING", depth: callDepth, limit: callLimit, edge_types: "CALLS",
      include_focus_coverage: true,
    }), request.signal);
    if (request.signal.aborted) return;
    const model = callNeighborhood(data.target, data.relationships, incoming);
    callData = { target: data.target, model, incoming };
    renderCalls();
    const type = ["CLASS", "INTERFACE", "ENUM"].includes(data.target.kind);
    const counts = data.focus_reference_status_counts || {};
    const unknown = (counts.UNRESOLVED || 0) + (counts.AMBIGUOUS || 0);
    const omitted = [unknown && `${unknown} unresolved or ambiguous`, counts.EXTERNAL && `${counts.EXTERNAL} external`]
      .filter(Boolean).join("; ");
    say("coverage", "An arrow points from caller to callee. Select it to inspect one or more call sites. "
      + "Unresolved, ambiguous, and external calls are not shown. "
      + (omitted ? `References recorded on the selected symbol: ${omitted}. ` : "")
      + (type ? "A type’s calls are shown through its members; calls within the selected type are omitted."
        : "Direct self-calls at the focus are omitted."));
    const truncated = data.truncated ? ` Results limited to ${callLimit} recorded calls. Focus a neighbor to explore further.` : "";
    const maxDepth = callDepth === maxCallDepth ? " Maximum depth reached; focus a neighbor to continue." : "";
    say("relationship-status", model.pairs.length
      ? `${model.pairs.length} caller–callee pairs within ${callDepth} hop${callDepth === 1 ? "" : "s"}.${truncated}${maxDepth}`
      : `No resolved ${view} found in this neighborhood. This does not rule out unresolved calls.${truncated}`);
    byId("expand-calls").disabled = data.truncated || callDepth >= maxCallDepth
      || !model.pairs.some((pair) => pair.depth === callDepth);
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
  searchRequest?.abort();
  state.search = null;
  byId("query").value = "";
  byId("results").replaceChildren();
  byId("more").hidden = true;
  say("search-status", "Search the active snapshot.");
  byId("query").placeholder = byId("mode").value === "phrase" ? "e.g. process an order payment" : "e.g. processPayment";
  queueSuggestions();
});
byId("query").addEventListener("input", queueSuggestions);
byId("query").addEventListener("focus", queueSuggestions);
byId("query").addEventListener("blur", clearSuggestions);
byId("query").addEventListener("keydown", (event) => {
  if (event.isComposing) return;
  const options = byId("suggestions").children;
  if (event.key === "Escape" && (options.length || suggestionTimer || suggestionRequest)) {
    event.preventDefault();
    clearSuggestions();
  } else if (event.key === "ArrowDown" || event.key === "ArrowUp") {
    event.preventDefault();
    if (!options.length) {
      queueSuggestions();
      return;
    }
    options[activeSuggestion]?.setAttribute("aria-selected", "false");
    const next = activeSuggestion + (event.key === "ArrowDown" ? 1 : -1);
    activeSuggestion = next < 0 ? options.length - 1 : next % options.length;
    const option = options[activeSuggestion];
    option.setAttribute("aria-selected", "true");
    event.currentTarget.setAttribute("aria-activedescendant", option.id);
    option.scrollIntoView({ block: "nearest" });
  } else if (event.key === "Enter" && activeSuggestion >= 0) {
    event.preventDefault();
    options[activeSuggestion].click();
  } else if (event.key === "Enter") {
    event.preventDefault();
  }
});
byId("search").addEventListener("submit", (event) => {
  event.preventDefault();
  find();
});
byId("more").addEventListener("click", () => find(true));
for (const button of byId("views").querySelectorAll("button")) {
  button.addEventListener("click", () => {
    callDepth = 1;
    showView(button.dataset.view);
  });
}
for (const mode of ["graph", "list"]) {
  byId(`${mode}-mode`).addEventListener("click", () => {
    if (callMode === mode) return;
    callMode = mode;
    closeCallSites();
    renderCalls();
  });
}
byId("expand-calls").addEventListener("click", () => {
  if (callDepth < maxCallDepth) {
    callDepth += 1;
    showView(state.view);
  }
});
loadRepositories();
