const http = require("node:http");
const { spawn } = require("node:child_process");
const { existsSync } = require("node:fs");
const path = require("node:path");
const { setTimeout: sleep } = require("node:timers/promises");

const URL = "http://127.0.0.1:8767";

function health() {
  return new Promise((resolve) => {
    const req = http.get(`${URL}/health`, (res) => {
      res.resume();
      resolve({ occupied: true, ready: res.statusCode === 200 });
    });
    req.setTimeout(500, () => req.destroy());
    req.on("error", (error) => resolve({ occupied: error.code !== "ECONNREFUSED", ready: false }));
  });
}

async function startBackend(root, token, signal, log, onExit, pythonPath) {
  const python = pythonPath || path.join(root, ".venv", ...(process.platform === "win32"
    ? ["Scripts", "python.exe"] : ["bin", "python"]));
  if (!path.isAbsolute(python) || !existsSync(python)) {
    throw new Error("Run uv sync in the CodeGraph checkout or set CodeGraph: Python Path to an existing interpreter.");
  }
  if ((await health()).occupied) {
    throw new Error("Port 8767 is already in use. Stop the other app or CodeGraph instance before retrying.");
  }
  signal.throwIfAborted();
  const child = spawn(python, ["-m", "uvicorn", "apps.api.main:app", "--host", "127.0.0.1", "--port", "8767"], {
    cwd: root,
    env: {
      ...process.env,
      CODEGRAPH_REASONING_CONFIG: path.join(__dirname, "copilot.launch.xml"),
      CODEGRAPH_COPILOT_TOKEN: token,
      EMBEDDINGS_ENABLED: "true",
      EMBEDDING_PROVIDER: "hashing",
    },
    stdio: ["ignore", "pipe", "pipe"],
    windowsHide: true,
  });
  const stop = () => { child.kill(); };
  signal.addEventListener("abort", stop, { once: true });
  // Do not stream arbitrary child diagnostics: they can include a local secret or filesystem data.
  child.stdout.resume();
  child.stderr.resume();
  let failure;
  let running = false;
  const failed = (message) => {
    signal.removeEventListener("abort", stop);
    failure = new Error(message);
    if (running && !signal.aborted) onExit(failure);
  };
  child.once("error", () => failed("Could not run the configured Python interpreter."));
  child.once("exit", (code) => failed(
    `CodeGraph API exited (${code ?? "signal"}). Check your Python dependencies, .env and PostgreSQL setup.`,
  ));
  try {
    const deadline = Date.now() + 60000;
    while (Date.now() < deadline) {
      signal.throwIfAborted();
      if (failure) throw failure;
      if ((await health()).ready) {
        signal.throwIfAborted();
        if (failure) throw failure;
        running = true;
        log(`CodeGraph API ready at ${URL}.`);
        return URL;
      }
      await sleep(200, undefined, { signal });
    }
    throw new Error("CodeGraph API did not become ready. Check your .env and PostgreSQL setup.");
  } catch (error) {
    stop();
    throw error;
  }
}

module.exports = { startBackend };
