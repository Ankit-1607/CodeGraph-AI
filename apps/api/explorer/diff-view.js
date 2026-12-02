const hunkHeader = /^@@ -(\d{1,9})(?:,(\d{1,9}))? \+(\d{1,9})(?:,(\d{1,9}))? @@(?: .*)?$/;
const maxPreviewLines = 2500;

export function parseDiff(text) {
  const lines = text.split(/\r?\n/);
  if (lines.at(-1) === "") lines.pop();
  const files = [];
  let i = 0;
  while (i < lines.length) {
    const path = /^--- a\/(.+)$/.exec(lines[i++])?.[1];
    if (!path || lines[i++] !== `+++ b/${path}`) return null;
    const file = { path, added: 0, removed: 0, hunks: [] };
    while (lines[i]?.startsWith("@@ ")) {
      const header = lines[i++];
      const match = hunkHeader.exec(header);
      if (!match) return null;
      let oldLine = Number(match[1]), newLine = Number(match[3]);
      let oldLeft = Number(match[2] ?? 1), newLeft = Number(match[4] ?? 1);
      const rows = [];
      while (oldLeft || newLeft) {
        const line = lines[i++];
        const prefix = line?.[0];
        if (![" ", "+", "-"].includes(prefix)) return null;
        const old = prefix !== "+", current = prefix !== "-";
        if (old) oldLeft--;
        if (current) newLeft--;
        if (oldLeft < 0 || newLeft < 0) return null;
        rows.push({ old: old ? oldLine++ : "", current: current ? newLine++ : "", prefix, text: line.slice(1) });
        if (prefix === "+") file.added++;
        if (prefix === "-") file.removed++;
      }
      file.hunks.push({ header, rows });
    }
    if (!file.hunks.length) return null;
    files.push(file);
  }
  return files;
}

export function renderDiff(container, text) {
  const folded = new Set([...container.querySelectorAll("details:not([open])")].map((item) => item.dataset.path));
  container.replaceChildren();
  const add = (parent, tag, content, className) => {
    const node = document.createElement(tag);
    if (content != null) node.textContent = content;
    if (className) node.className = className;
    parent.append(node);
    return node;
  };
  if (!text.trim()) return;
  if (text.split("\n", maxPreviewLines + 2).length > maxPreviewLines + 1) {
    add(container, "p", "Preview unavailable for this large diff. Open Edit unified diff or download the draft to review it.");
    return;
  }
  const files = parseDiff(text);
  if (!files?.length) {
    add(container, "p", "Preview unavailable. Check the unified diff headers and hunk line counts.");
    return;
  }
  add(container, "p", `${files.length} ${files.length === 1 ? "file changed" : "files changed"}`, "diff-overview");
  for (const file of files) {
    const card = add(container, "details", null, "diff-file");
    card.dataset.path = file.path;
    card.open = !folded.has(file.path);
    const summary = add(card, "summary");
    add(summary, "span", file.path, "diff-path");
    const added = add(summary, "span", `+${file.added}`, "diff-count diff-add");
    added.setAttribute("aria-label", `${file.added} ${file.added === 1 ? "addition" : "additions"}`);
    const removed = add(summary, "span", `-${file.removed}`, "diff-count diff-remove");
    removed.setAttribute("aria-label", `${file.removed} ${file.removed === 1 ? "deletion" : "deletions"}`);
    const scroll = add(card, "div", null, "diff-scroll");
    scroll.tabIndex = 0;
    scroll.setAttribute("role", "region");
    scroll.setAttribute("aria-label", `Changes in ${file.path}`);
    const table = add(scroll, "table");
    const head = add(add(table, "thead"), "tr");
    for (const label of ["Old line", "New line", "Change", "Source"]) add(head, "th", label).scope = "col";
    for (const hunk of file.hunks) {
      const body = add(table, "tbody");
      add(add(body, "tr", null, "diff-hunk"), "td", hunk.header).colSpan = 4;
      for (const row of hunk.rows) {
        const tr = add(body, "tr", null, row.prefix === "+" ? "diff-add" : row.prefix === "-" ? "diff-remove" : "");
        add(tr, "td", row.old, "diff-line");
        add(tr, "td", row.current, "diff-line");
        add(tr, "td", row.prefix, "diff-marker");
        add(add(tr, "td"), "code", row.text);
      }
    }
  }
}
