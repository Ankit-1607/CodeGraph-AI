const svg = (name, attributes = {}, text) => {
  const element = document.createElementNS("http://www.w3.org/2000/svg", name);
  for (const [key, value] of Object.entries(attributes)) element.setAttribute(key, value);
  if (text !== undefined) element.textContent = text;
  return element;
};

export function callNeighborhood(target, relationships, incoming) {
  const nodes = new Map([[target.symbol_id, { symbol: target, level: 0 }]]);
  const pairs = new Map();
  function record(symbol, level) {
    const node = nodes.get(symbol.symbol_id);
    if (!node || level < node.level) nodes.set(symbol.symbol_id, { symbol, level });
  }
  for (const edge of relationships) {
    if (edge.resolution_status !== "RESOLVED" || edge.edge_type !== "CALLS") continue;
    record(edge.source, edge.depth - (incoming ? 0 : 1));
    record(edge.target, edge.depth - (incoming ? 1 : 0));
    const key = `${edge.source.symbol_id}:${edge.target.symbol_id}`;
    const pair = pairs.get(key) ?? { source: edge.source, target: edge.target, sites: [], depth: edge.depth };
    pair.sites.push(edge);
    pairs.set(key, pair);
  }
  return { nodes, pairs: [...pairs.values()] };
}

function action(label, invoke) {
  const link = svg("a", { href: "#", "aria-label": label });
  link.addEventListener("click", (event) => {
    event.preventDefault();
    invoke();
  });
  return link;
}

export function renderCallGraph(container, model, target, incoming, openSymbol, openSites) {
  const columns = Array.from({ length: Math.max(...[...model.nodes.values()].map((node) => node.level)) + 1 }, () => []);
  for (const node of model.nodes.values()) columns[node.level].push(node.symbol);
  if (incoming) columns.reverse();
  const nodeWidth = 210, nodeHeight = 46, columnWidth = 278, rowHeight = 66, pad = 16;
  const positions = new Map();
  const rows = Math.max(...columns.map((column) => column.length));
  const height = rows * rowHeight + 2 * pad;
  const width = columns.length * columnWidth + 2 * pad;
  const image = svg("svg", { width, height, "aria-label": "Directed call graph", role: "group" });
  const defs = svg("defs");
  const marker = svg("marker", {
    id: "call-arrow", markerWidth: 8, markerHeight: 8, refX: 7, refY: 4, orient: "auto",
  });
  marker.append(svg("path", { d: "M0,0 L8,4 L0,8 Z", class: "call-arrowhead" }));
  defs.append(marker);
  image.append(defs);

  columns.forEach((column, index) => {
    column.forEach((symbol, row) => positions.set(symbol.symbol_id, {
      x: pad + index * columnWidth,
      y: (height - column.length * rowHeight) / 2 + row * rowHeight + (rowHeight - nodeHeight) / 2,
    }));
  });
  const edges = svg("g", { class: "call-edges" });
  for (const pair of model.pairs) {
    const src = positions.get(pair.source.symbol_id);
    const dst = positions.get(pair.target.symbol_id);
    const forward = src.x < dst.x;
    const sameColumn = src.x === dst.x;
    const x1 = src.x + (forward || sameColumn ? nodeWidth : 0);
    const x2 = dst.x + (sameColumn || !forward ? nodeWidth : 0);
    const y1 = src.y + nodeHeight / 2 - (sameColumn ? 8 : 0);
    const y2 = dst.y + nodeHeight / 2 + (sameColumn ? 8 : 0);
    const bend = sameColumn ? 42 : (forward ? 1 : -1) * Math.max(25, Math.abs(x2 - x1) / 2);
    const path = `M${x1},${y1} C${x1 + bend},${y1} ${x2 + (sameColumn ? bend : -bend)},${y2} ${x2},${y2}`;
    const label = `${pair.source.qualified_name} calls ${pair.target.qualified_name}`;
    const edge = action(`${label} — inspect call sites`, () => openSites(pair));
    edge.append(svg("title", {}, label),
      svg("path", { d: path, class: "call-edge-hit" }),
      svg("path", { d: path, class: "call-line", "marker-end": "url(#call-arrow)" }));
    edges.append(edge);
  }
  image.append(edges);
  for (const { symbol, level } of model.nodes.values()) {
    const { x, y } = positions.get(symbol.symbol_id);
    const focused = symbol.symbol_id === target.symbol_id;
    const signatureStart = symbol.qualified_name.indexOf("(");
    const nameEnd = signatureStart === -1 ? symbol.qualified_name.length : signatureStart;
    const scope = symbol.qualified_name.lastIndexOf("::", nameEnd - 1);
    const labelStart = scope === -1 ? symbol.qualified_name.lastIndexOf(".", nameEnd - 1) + 1 : scope + 2;
    const label = symbol.qualified_name.slice(labelStart);
    const link = action(`${symbol.qualified_name}${focused ? " (focus)" : ""}`, () => openSymbol(symbol.symbol_id));
    link.setAttribute("class", focused ? "call-node call-focus" : "call-node");
    link.append(svg("title", {}, symbol.qualified_name),
      svg("rect", { x, y, width: nodeWidth, height: nodeHeight, rx: 7 }),
      svg("text", { x: x + 8, y: y + 18 }, label.length > 29 ? `${label.slice(0, 28)}…` : label),
      svg("text", { x: x + 8, y: y + 36, class: "call-node-note" },
        focused ? "Selected symbol" : level === 0 ? "Member of selected type" : `${level} hop${level === 1 ? "" : "s"}`));
    image.append(link);
  }
  container.replaceChildren(image);
}
