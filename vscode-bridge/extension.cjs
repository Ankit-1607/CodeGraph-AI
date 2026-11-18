const vscode = require("vscode");
const path = require("node:path");
const { startBackend } = require("./backend.cjs");
const { startBridge } = require("./bridge.cjs");
const { isCheckout, resolvePython } = require("./setup.cjs");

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

async function chooseCheckout(context) {
  const bundled = path.resolve(context.extensionPath, "..");
  if (context.extensionMode === vscode.ExtensionMode.Development && isCheckout(bundled)) return bundled;
  const active = vscode.workspace.workspaceFolders
    ?.find((folder) => folder.uri.scheme === "file" && isCheckout(folder.uri.fsPath));
  if (active) return active.uri.fsPath;
  const previous = context.globalState.get("checkout");
  if (isCheckout(previous)) return previous;
  const [folder] = await vscode.window.showOpenDialog({
    title: "Select the CodeGraph AI installation folder",
    canSelectFiles: false, canSelectFolders: true, openLabel: "Use CodeGraph Folder",
  }) ?? [];
  if (!folder) return;
  if (folder.scheme !== "file" || !isCheckout(folder.fsPath)) {
    throw new Error("Choose the local CodeGraph AI application folder, not a repository you want to index.");
  }
  return folder.fsPath;
}

async function choosePython(context, root) {
  const configured = vscode.workspace.getConfiguration("codegraph").get("pythonPath");
  const saved = context.globalState.get("pythonPaths") ?? {};
  const python = resolvePython(root, configured) ?? resolvePython(root, saved[root]) ?? resolvePython(root);
  if (python) return python;
  const [file] = await vscode.window.showOpenDialog({
    title: "Select Python with CodeGraph AI dependencies installed",
    canSelectFiles: true, canSelectFolders: false, openLabel: "Use Python Interpreter",
  }) ?? [];
  if (!file) return;
  if (file.scheme !== "file" || !resolvePython(root, file.fsPath)) {
    throw new Error("Choose an existing local Python executable (for example, .venv\\Scripts\\python.exe).");
  }
  return file.fsPath;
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
      const current = new AbortController();
      session = current;
      try {
        const root = await chooseCheckout(context);
        if (!root) return;
        current.signal.throwIfAborted();
        const python = await choosePython(context, root);
        if (!python) return;
        current.signal.throwIfAborted();
        const approved = await vscode.window.showWarningMessage(
          `Start CodeGraph AI from ${root} using ${python}? Copilot may process your questions remotely.`,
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
        current.url = await startBackend(
          root, bridge.token, current.signal, (message) => output.appendLine(message),
          (error) => {
            if (session === current) deactivate();
            void vscode.window.showErrorMessage(error.message);
          },
          python,
        );
        if (!current.signal.aborted) {
          await context.globalState.update("checkout", root);
          const saved = context.globalState.get("pythonPaths") ?? {};
          await context.globalState.update("pythonPaths", { ...saved, [root]: python });
        }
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
