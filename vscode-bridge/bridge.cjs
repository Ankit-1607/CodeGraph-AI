const http = require("node:http");
const { randomBytes, timingSafeEqual } = require("node:crypto");

const MAX_BODY = 256 * 1024;
const MAX_REPLY = 128 * 1024;

function respond(res, status, body) {
  res.writeHead(status, { "Content-Type": "application/json", "Cache-Control": "no-store" });
  res.end(JSON.stringify(body));
}

async function startBridge(port, generate) {
  const token = randomBytes(32).toString("hex");
  const expected = Buffer.from(`Bearer ${token}`);
  let busy = false;
  const server = http.createServer({ requestTimeout: 15000 }, async (req, res) => {
    if (req.method !== "POST" || req.url !== "/generate") {
      respond(res, 404, { error: "not_found" });
      return;
    }
    const supplied = Buffer.from(req.headers.authorization || "");
    if (req.headers.origin || supplied.length !== expected.length || !timingSafeEqual(supplied, expected)) {
      respond(res, 401, { error: "unauthorized" });
      return;
    }
    if (req.headers["content-type"]?.split(";")[0] !== "application/json") {
      respond(res, 415, { error: "expected_json" });
      return;
    }
    if (busy) {
      respond(res, 429, { error: "busy" });
      return;
    }
    busy = true;
    const abort = new AbortController();
    res.once("close", () => abort.abort());
    const deadline = setTimeout(() => {
      abort.abort();
      if (!res.writableEnded && !res.destroyed) respond(res, 504, { error: "timeout" });
    }, 90000);
    try {
      let size = 0;
      const chunks = [];
      for await (const chunk of req.iterator({ destroyOnReturn: false })) {
        size += chunk.length;
        if (size > MAX_BODY) {
          res.setHeader("Connection", "close");
          respond(res, 413, { error: "request_too_large" });
          return;
        }
        chunks.push(chunk);
      }
      let body;
      try {
        body = JSON.parse(Buffer.concat(chunks).toString("utf8"));
      } catch {
        respond(res, 400, { error: "invalid_json" });
        return;
      }
      if (typeof body?.instruction !== "string" || typeof body?.prompt !== "string"
          || body?.schema?.type !== "object" || !Number.isInteger(body.maxOutputTokens)
          || body.maxOutputTokens <= 0) {
        respond(res, 422, { error: "invalid_request" });
        return;
      }
      const instruction = `${body.instruction}\nReturn exactly one JSON object, without Markdown. `
        + `Aim for no more than ${body.maxOutputTokens} output tokens.\nJSON schema: ${JSON.stringify(body.schema)}`;
      const output = await generate(instruction, body.prompt, abort.signal, MAX_REPLY);
      if (!abort.signal.aborted) {
        if (output.status) respond(res, output.status, { error: "model_request_failed" });
        else respond(res, 200, { model: output.model, text: output.text });
      }
    } catch {
      if (!abort.signal.aborted) respond(res, 502, { error: "model_unavailable" });
    } finally {
      clearTimeout(deadline);
      busy = false;
    }
  });
  await new Promise((resolve, reject) => {
    server.once("error", reject);
    server.listen(port, "127.0.0.1", () => {
      server.removeListener("error", reject);
      resolve();
    });
  });
  return {
    port: server.address().port,
    token,
    close() {
      server.close();
      server.closeAllConnections();
    },
  };
}

module.exports = { startBridge };
