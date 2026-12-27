import { execFileSync } from "node:child_process";
import { mkdir, writeFile } from "node:fs/promises";
import { dirname, join } from "node:path";
import { expect } from "@playwright/test";

export async function checkout(testInfo, files) {
  const root = testInfo.outputPath("checkout");
  await mkdir(root, { recursive: true });
  for (const [path, content] of Object.entries(files)) {
    const file = join(root, path);
    await mkdir(dirname(file), { recursive: true });
    await writeFile(file, content);
  }
  const git = (...args) => execFileSync("git", [
    "-c", "core.autocrlf=false", "-c", "core.hooksPath=.git/no-hooks", "-c", "commit.gpgsign=false", ...args,
  ], { cwd: root, encoding: "utf8" }).trim();
  git("init");
  git("add", ".");
  git("-c", "user.name=Browser Fixture", "-c", "user.email=fixture@example.invalid", "commit", "-m", "Fixture");
  return { root, git };
}

export async function submitIndex(page, root, folder) {
  await page.locator("#index-title").click();
  await page.getByLabel("Path on the CodeGraph AI server").fill(root);
  if (folder) {
    await page.getByRole("button", { name: "Browse folders" }).click();
    await page.getByRole("checkbox", { name: `Include ${folder}`, exact: true }).check();
  }
  await page.locator("#start-index").click();
}

export async function expectActiveSnapshot(page) {
  await expect(page.locator("#scan-status")).toContainText("completed", { timeout: 15_000 });
  await expect(page.locator("#snapshot")).toContainText("Active snapshot");
}

export async function search(page, name) {
  await page.getByRole("combobox", { name: "Search query" }).fill(name);
  await page.getByRole("button", { name: "Search", exact: true }).click();
}

export async function openSymbol(page, name) {
  await search(page, name);
  await page.locator("#results").getByRole("button", { name: new RegExp(name, "i") }).click();
  await expect(page.locator("#qualified")).toContainText(name);
}
