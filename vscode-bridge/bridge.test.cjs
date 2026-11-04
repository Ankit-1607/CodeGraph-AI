const assert = require("node:assert/strict");
const http = require("node:http");
const { once } = require("node:events");
const test = require("node:test");
const { startBackend } = require("./backend.cjs");
const { startBridge } = require("./bridge.cjs");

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

test("launcher refuses to reuse another server, even when it reports healthy", async (t) => {
  const existing = http.createServer((_req, res) => res.end("healthy"));
  existing.listen(0, "127.0.0.1");
  await once(existing, "listening");
  t.after(() => existing.close());
  const { port } = existing.address();
  await assert.rejects(
    startBackend(__dirname, "not-a-real-token", new AbortController().signal, () => {}, () => {}, {
      pythonPath: process.execPath, port,
    }),
    new RegExp(`Port ${port} is already in use`),
  );
  assert.equal(existing.listening, true);
});

test("launcher rejects an invalid API port before spawning", async () => {
  await assert.rejects(
    startBackend(__dirname, "not-a-real-token", new AbortController().signal, () => {}, () => {}, { port: 65536 }),
    /integer from 1024 to 65535/,
  );
});
