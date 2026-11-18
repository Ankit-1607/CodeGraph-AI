const assert = require("node:assert/strict");
const http = require("node:http");
const { once } = require("node:events");
const { mkdtempSync, mkdirSync, writeFileSync, rmSync } = require("node:fs");
const { tmpdir } = require("node:os");
const path = require("node:path");
const test = require("node:test");
const { choosePort } = require("./backend.cjs");
const { startBridge } = require("./bridge.cjs");
const { isCheckout, localPython, resolvePython } = require("./setup.cjs");

const payload = {
  instruction: "Use indexed evidence only.",
  prompt: "Fixture question",
  schema: { type: "object" },
  maxOutputTokens: 100,
};

function post(bridge, auth, body = JSON.stringify(payload), headers = {}) {
  return fetch(`http://127.0.0.1:${bridge.port}/generate`, {
    method: "POST",
    headers: { "Content-Type": "application/json", Authorization: `Bearer ${auth}`, ...headers },
    body,
  });
}

test("bridge only forwards authenticated, bounded JSON requests to the chosen model", async (t) => {
  const calls = [];
  const bridge = await startBridge(0, async (instruction, prompt) => {
    calls.push([instruction, prompt]);
    return { model: "mock-model", text: "{}" };
  });
  t.after(() => bridge.close());
  assert.equal((await post(bridge, "wrong")).status, 401);
  assert.equal((await post(bridge, bridge.token, "{}", { Origin: "http://127.0.0.1:8000" })).status, 401);
  assert.equal((await post(bridge, bridge.token, "{}")).status, 422);
  assert.equal((await post(bridge, bridge.token, " ".repeat(257 * 1024))).status, 413);
  assert.deepEqual(calls, []);
  const response = await post(bridge, bridge.token);
  assert.equal(response.status, 200);
  assert.deepEqual(await response.json(), { model: "mock-model", text: "{}" });
  assert.deepEqual(calls.map(([, prompt]) => prompt), [payload.prompt]);
  assert.match(calls[0][0], /Use indexed evidence only\.[\s\S]*JSON schema: \{"type":"object"\}/);
});

test("restarting invalidates the previous bridge token and failures stay sanitized", async (t) => {
  const original = await startBridge(0, async () => ({ model: "mock", text: "{}" }));
  original.close();
  const replacement = await startBridge(0, async () => { throw Error("sensitive upstream content"); });
  t.after(() => replacement.close());
  assert.equal((await post(replacement, original.token)).status, 401);
  const response = await post(replacement, replacement.token);
  assert.equal(response.status, 502);
  assert.deepEqual(await response.json(), { error: "model_unavailable" });
});

test("launcher prefers its usual port and leaves a running server alone", async (t) => {
  const existing = http.createServer((_req, res) => res.end("healthy"));
  existing.listen(0, "127.0.0.1");
  await once(existing, "listening");
  t.after(() => existing.close());
  const { port } = existing.address();
  const fallback = await choosePort(port);
  assert.notEqual(fallback, port);
  assert.ok(fallback > 0);
  assert.equal(existing.listening, true);
  await new Promise((resolve) => existing.close(resolve));
  assert.equal(await choosePort(port), port);
});

test("installed extension can identify the app folder and find a Python runtime outside it", (t) => {
  const root = mkdtempSync(path.join(tmpdir(), "codegraph-setup-"));
  t.after(() => rmSync(root, { recursive: true }));
  const api = path.join(root, "apps", "api");
  mkdirSync(api, { recursive: true });
  writeFileSync(path.join(api, "main.py"), "");
  assert.equal(isCheckout(root), false);
  writeFileSync(path.join(root, "pyproject.toml"), "");
  assert.equal(isCheckout(root), true);
  assert.equal(resolvePython(root), undefined);
  assert.equal(resolvePython(root, api), undefined);
  assert.equal(resolvePython(root, process.execPath), process.execPath);
  const local = localPython(root);
  mkdirSync(path.dirname(local), { recursive: true });
  writeFileSync(local, "");
  assert.equal(resolvePython(root), local);
});
