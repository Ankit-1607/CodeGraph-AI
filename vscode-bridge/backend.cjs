const http = require("node:http");
const { spawn } = require("node:child_process");
const { existsSync } = require("node:fs");
const path = require("node:path");
const { setTimeout: sleep } = require("node:timers/promises");

function health(url) {
  return new Promise((resolve) => {
    const req = http.get(`${url}/health`, (res) => {
      res.resume();
      resolve({ occupied: true, ready: res.statusCode === 200 });
    });
    req.setTimeout(500, () => req.destroy());
    req.on("error", (error) => resolve({ occupied: error.code !== "ECONNREFUSED", ready: false }));
  });
}

async function startBackend(root, token, signal, log, onExit, { pythonPath, port = 8767 } = {}) {
  if (!Number.isInteger(port) || port < 1024 || port > 65535) {
    throw new Error("CodeGraph: API Port must be an integer from 1024 to 65535.");
  }
  const url = `http://127.0.0.1:${port}`;
  const python = pythonPath || path.join(root, ".venv", ...(process.platform === "win32"
    ? ["Scripts", "python.exe"] : ["bin", "python"]));
  if (!path.isAbsolute(python) || !existsSync(python)) {
    throw new Error("Run uv sync in the CodeGraph checkout or set CodeGraph: Python Path to an existing interpreter.");
  }
  if ((await health(url)).occupied) {
    throw new Error(`Port ${port} is already in use. Stop the standalone API before launching with Copilot.`);
  }
  signal.throwIfAborted();
  const child = spawn(python, ["-m", "uvicorn", "apps.api.main:app", "--host", "127.0.0.1", "--port", String(port)], {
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
      if ((await health(url)).ready) {
        signal.throwIfAborted();
        if (failure) throw failure;
        running = true;
        log(`CodeGraph API ready at ${url}.`);
        return url;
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
