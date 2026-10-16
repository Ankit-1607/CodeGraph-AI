const vscode = require("vscode");
const { startBridge } = require("./bridge.cjs");

const PORT = 8769;
let bridge;
let starting = false;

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
  bridge?.close();
  bridge = undefined;
}

function activate(context) {
  context.subscriptions.push(
    vscode.commands.registerCommand("codegraph.startBridge", async () => {
      if (bridge || starting) {
        void vscode.window.showInformationMessage("The CodeGraph Copilot bridge is running or starting.");
        return;
      }
      starting = true;
      try {
        const approved = await vscode.window.showWarningMessage(
          "Allow local CodeGraph AI questions to use your Copilot account? Copilot may process the prompts remotely.",
          { modal: true }, "Continue",
        );
        if (approved !== "Continue") return;
        const models = await vscode.lm.selectChatModels({ vendor: "copilot" });
        if (!models.length) {
          void vscode.window.showWarningMessage("No Copilot models are available. Sign in and check Copilot access in VS Code.");
          return;
        }
        const choice = await vscode.window.showQuickPick(
          models.map((model) => ({ label: model.name, description: model.id, model })),
          { placeHolder: "Choose the Copilot model for CodeGraph AI" },
        );
        if (!choice) return;
        bridge = await startBridge(PORT, (...args) => generate(choice.model, ...args));
        void vscode.window.showInformationMessage(
          `CodeGraph Copilot bridge is running on 127.0.0.1:${PORT}. Use “Copy Copilot Bridge Token” to connect.`,
        );
      } catch {
        void vscode.window.showErrorMessage(
          `Could not start the CodeGraph bridge. Check Copilot permissions and make sure port ${PORT} is free.`,
        );
      } finally {
        starting = false;
      }
    }),
    vscode.commands.registerCommand("codegraph.copyBridgeToken", async () => {
      if (!bridge) {
        void vscode.window.showWarningMessage("Start the CodeGraph Copilot bridge first.");
        return;
      }
      await vscode.env.clipboard.writeText(bridge.token);
      void vscode.window.showInformationMessage("Bridge token copied. Keep it private; it changes each time the bridge starts.");
    }),
    vscode.commands.registerCommand("codegraph.stopBridge", () => {
      deactivate();
      void vscode.window.showInformationMessage("The CodeGraph Copilot bridge is stopped.");
    }),
  );
}

module.exports = { activate, deactivate };
