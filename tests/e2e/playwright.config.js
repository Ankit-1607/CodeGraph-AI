import { fileURLToPath } from "node:url";
import { defineConfig, devices } from "@playwright/test";
import { defineBddConfig } from "playwright-bdd";

const port = Number(process.env.CODEGRAPH_E2E_PORT ?? 8765);
if (!Number.isInteger(port) || port < 1 || port > 65535) {
  throw new Error("CODEGRAPH_E2E_PORT must be an integer from 1 to 65535.");
}
const baseURL = `http://127.0.0.1:${port}`;
const outputDir = fileURLToPath(new URL("./test-results/", import.meta.url));
const bddDir = defineBddConfig({
  features: "features/**/*.feature",
  steps: "steps/**/*.steps.js",
  outputDir: ".features-gen",
});
const chromium = { ...devices["Desktop Chrome"] };

export default defineConfig({
  testDir: ".",
  outputDir,
  timeout: 60_000,
  workers: 1,
  forbidOnly: Boolean(process.env.CI),
  reporter: [["list"], ["html", { open: "never" }]],
  use: { baseURL, actionTimeout: 10_000, trace: "retain-on-failure" },
  projects: [
    { name: "chromium", testMatch: "explorer.spec.js", use: chromium },
    { name: "gherkin", testDir: bddDir, use: chromium },
  ],
  webServer: {
    command: `uv run --locked python -m tests.e2e.server ${port}`,
    cwd: fileURLToPath(new URL("../../", import.meta.url)),
    env: { CODEGRAPH_E2E_OUTPUT_DIR: outputDir },
    gracefulShutdown: { signal: "SIGTERM", timeout: 5_000 },
    url: baseURL,
    reuseExistingServer: false,
    timeout: 60_000,
  },
});
