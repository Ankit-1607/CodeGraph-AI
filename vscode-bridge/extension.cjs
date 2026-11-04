const vscode = require("vscode");
const path = require("node:path");
const { existsSync } = require("node:fs");
const { startBackend } = require("./backend.cjs");
const { startBridge } = require("./bridge.cjs");

const PORT = 8769;
let session;

async function generate(model, instruction, prompt, signal, limit) {
  if (signal.aborted) return { status: 504 };
  const cancellation = new vscode.CancellationTokenSource();
  const cancel = () => cancellation.cancel();
  signal.addEventListener("abort", cancel, { once: true });
  try {
    const messages = [vscode.LanguageModelChatMessage.User(instruction), vscode.LanguageModelChatMessage.User(prompt)];
    const response = await model.sendRequest(messages, {}, cancellation.token);
    let text = "";
    let bytes = 0;
    for await (const chunk of response.text) {
      bytes += Buffer.byteLength(chunk);
      if (bytes > limit) {
        cancel();
        return { status: 422 };
      }
      text += chunk;
    }
    return { model: model.id, text };
  } catch (error) {
    if (error instanceof vscode.LanguageModelError) {
      if (error.code === "NoPermissions" || error.code === "NotFound") return { status: 503 };
      if (error.code === "Blocked") return { status: 422 };
    }
    return { status: 502 };
  } finally {
    signal.removeEventListener("abort", cancel);
    cancellation.dispose();
  }
}

function deactivate() {
  session?.abort();
  session = undefined;
}

function activate(context) {
  const output = vscode.window.createOutputChannel("CodeGraph AI");
  context.subscriptions.push(
    output,
    vscode.commands.registerCommand("codegraph.startCopilot", async () => {
      if (session) {
        if (session.url) await vscode.env.openExternal(vscode.Uri.parse(session.url));
        else void vscode.window.showInformationMessage("CodeGraph AI is starting.");
        return;
      }
      if (!vscode.workspace.isTrusted) {
        void vscode.window.showWarningMessage("Trust the CodeGraph workspace before launching the API.");
        return;
      }
      const root = path.resolve(context.extensionPath, "..");
      if (!existsSync(path.join(root, "apps", "api", "main.py"))) {
        void vscode.window.showErrorMessage("Open the bundled extension from the CodeGraph checkout (see README).");
        return;
      }
      const current = new AbortController();
      session = current;
      try {
        const approved = await vscode.window.showWarningMessage(
          "Allow local CodeGraph AI questions to use your Copilot account? Copilot may process the prompts remotely.",
          { modal: true }, "Continue",
        );
        if (approved !== "Continue") return;
        current.signal.throwIfAborted();
        const models = await vscode.lm.selectChatModels({ vendor: "copilot" }).then(undefined, () => {
          throw new Error("VS Code could not access Copilot models. Check your sign-in and extension permissions.");
        });
        if (!models.length) {
          void vscode.window.showWarningMessage("No Copilot models are available. Sign in and check Copilot access in VS Code.");
          return;
        }
        const choice = await vscode.window.showQuickPick(
          models.map((model) => ({ label: model.name, description: model.id, model })),
          { placeHolder: "Choose the Copilot model for CodeGraph AI" },
        );
        if (!choice) return;
        current.signal.throwIfAborted();
        const bridge = await startBridge(PORT, (...args) => generate(choice.model, ...args));
        if (current.signal.aborted) {
          bridge.close();
          return;
        }
        current.signal.addEventListener("abort", () => bridge.close(), { once: true });
        const settings = vscode.workspace.getConfiguration("codegraph");
        current.url = await startBackend(
          root, bridge.token, current.signal, (message) => output.appendLine(message),
          (error) => {
            if (session === current) deactivate();
            void vscode.window.showErrorMessage(error.message);
          },
          { pythonPath: settings.get("pythonPath"), port: settings.get("apiPort") },
        );
        if (!current.signal.aborted) await vscode.env.openExternal(vscode.Uri.parse(current.url));
      } catch (error) {
        if (!current.signal.aborted) {
          void vscode.window.showErrorMessage(error.code === "EADDRINUSE"
            ? `Copilot bridge port ${PORT} is already in use. Stop the other bridge before retrying.`
            : `Could not launch CodeGraph with Copilot: ${error.message}`);
        }
        current.url = undefined;
      } finally {
        if (!current.url) {
          current.abort();
          if (session === current) session = undefined;
        }
      }
    }),
    vscode.commands.registerCommand("codegraph.stopCopilot", () => {
      deactivate();
      void vscode.window.showInformationMessage("The CodeGraph Copilot session is stopped.");
    }),
  );
}

module.exports = { activate, deactivate };
