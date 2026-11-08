const http = require("node:http");
const { spawn } = require("node:child_process");
const { existsSync } = require("node:fs");
const net = require("node:net");
const path = require("node:path");
const { setTimeout: sleep } = require("node:timers/promises");

function health(url) {
  return new Promise((resolve) => {
    const req = http.get(`${url}/health`, (res) => {
      res.resume();
      resolve({ ready: res.statusCode === 200 });
    });
    req.setTimeout(500, () => req.destroy());
    req.on("error", () => resolve({ ready: false }));
  });
}

function freePort(port) {
  return new Promise((resolve, reject) => {
    const probe = net.createServer();
    probe.once("error", reject);
    probe.listen(port, "127.0.0.1", () => {
      const selected = probe.address().port;
      probe.close((error) => error ? reject(error) : resolve(selected));
    });
  });
}

async function choosePort(preferred = 8000) {
  try {
    return await freePort(preferred);
  } catch (error) {
    if (error.code !== "EADDRINUSE" && error.code !== "EACCES") throw error;
    return freePort(0);
  }
}

async function startBackend(root, token, signal, log, onExit, pythonPath) {
  const python = pythonPath || path.join(root, ".venv", ...(process.platform === "win32"
    ? ["Scripts", "python.exe"] : ["bin", "python"]));
  if (!path.isAbsolute(python) || !existsSync(python)) {
    throw new Error("Run uv sync in the CodeGraph checkout or set CodeGraph: Python Path to an existing interpreter.");
  }
  const port = await choosePort();
  const url = `http://127.0.0.1:${port}`;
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

module.exports = { startBackend, choosePort };
