import { readFile, writeFile } from "node:fs/promises";
import { join } from "node:path";
import { expect, test } from "@playwright/test";
import { checkout, expectActiveSnapshot, openSymbol, search, submitIndex } from "./support/explorer.js";

const sources = {
  "app.py": "from service import amount\n\ndef checkout():\n    return amount()\n",
  "service.py": "def amount():\n    return 7\n",
  "view.js": "export function renderCart() { return 1; }\n",
  "format.ts": "export function formatCart(): number { return 2; }\n",
  "Example.java": "class Example { int javaTotal() { return 3; } }\n",
  "native.c": "int c_total(void) { return 4; }\n",
  "native.cpp": "int cpp_total() { return 5; }\n",
};
const pythonSources = { "app.py": sources["app.py"], "service.py": sources["service.py"] };

async function index(page, root, folder) {
  await page.goto("/");
  await submitIndex(page, root, folder);
  await expectActiveSnapshot(page);
}

function pdf() {
  const text = "BT /F1 14 Tf 10 100 Td (Browser test report) Tj ET";
  const objects = [
    "<< /Type /Catalog /Pages 2 0 R >>",
    "<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
    "<< /Type /Page /Parent 2 0 R /MediaBox [0 0 300 200] /Contents 4 0 R /Resources << /Font << /F1 5 0 R >> >> >>",
    `<< /Length ${text.length} >>\nstream\n${text}\nendstream`,
    "<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
  ];
  let document = "%PDF-1.4\n";
  const offsets = ["0000000000 65535 f \n"];
  for (const [i, object] of objects.entries()) {
    offsets.push(`${String(document.length).padStart(10, "0")} 00000 n \n`);
    document += `${i + 1} 0 obj\n${object}\nendobj\n`;
  }
  return Buffer.from(`${document}xref\n0 6\n${offsets.join("")}trailer\n<< /Size 6 /Root 1 0 R >>\nstartxref\n${document.length}\n%%EOF\n`);
}

test("indexes a mixed checkout and navigates search, graph, call sites and impact", async ({ page }, testInfo) => {
  const query = page.getByRole("combobox", { name: "Search query" });
  await test.step("Given I index a checkout containing all six supported languages", async () => {
    const { root } = await checkout(testInfo, sources);
    await index(page, root);
  });
  await test.step("Then I can open symbols from JavaScript, TypeScript, Java, C, and C++", async () => {
    for (const name of ["renderCart", "formatCart", "javaTotal", "c_total", "cpp_total"]) {
      await openSymbol(page, name);
    }
  });
  await test.step("When I choose the Python checkout suggestion with the keyboard", async () => {
    await query.fill("checko");
    await expect(page.getByRole("listbox", { name: "Search suggestions" })
      .getByRole("option", { name: "app.checkout", exact: true })).toBeVisible();
    await query.press("ArrowDown");
    await query.press("Enter");
  });
  await test.step("Then the suggestion closes without submitting a search", async () => {
    await expect(page.locator("#suggestions")).toBeHidden();
    await expect(page.locator("#results")).not.toContainText("app.checkout");
  });
  await test.step("When I submit the search and inspect what checkout calls", async () => {
    await page.getByRole("button", { name: "Search", exact: true }).click();
    await page.locator("#results").getByRole("button", { name: /checkout/ }).click();
    await page.getByRole("button", { name: /^Callees:/ }).click();
  });
  await test.step("Then both graph and list views lead to the same call site", async () => {
    const edge = page.getByRole("link", { name: /checkout.*calls.*amount/ });
    await edge.focus();
    await expect(edge).toBeFocused();
    await page.keyboard.press("Enter");
    await expect(page.locator("#call-site-source")).toContainText("return amount()");
    await page.getByRole("button", { name: "List", exact: true }).click();
    await page.getByRole("button", { name: /Inspect call sites/ }).click();
    await expect(page.locator("#call-site-source")).toContainText("return amount()");
  });
  await test.step("And I can open the called function and see checkout in its Callers and Impact views", async () => {
    await page.getByRole("button", { name: /Callee:.*amount/ }).click();
    await expect(page.locator("#source")).toContainText("return 7");
    await page.getByRole("button", { name: /^Callers:/ }).click();
    await expect(page.locator("#relationships")).toContainText("checkout");
    await page.getByRole("button", { name: "Impact", exact: true }).click();
    await expect(page.locator("#relationships")).toContainText("checkout");
  });
  await test.step("When I switch to feature-description search, the old query clears", async () => {
    await page.getByLabel("Search by").selectOption("phrase");
    await expect(query).toHaveValue("");
    await search(page, "checkout amount");
  });
  await test.step("Then the Explorer shows ranked matches for my description", async () => {
    await expect(page.locator("#search-status")).toContainText("ranked matches");
  });
});

test("refreshes a changed dependency and deletes only the index", async ({ page }, testInfo) => {
  const { root } = await test.step("Given a checkout has app and other folders", () => checkout(testInfo, {
    "app/main.py": "from .worker import target\n\ndef launch():\n    return target()\n",
    "app/worker.py": "def target():\n    return 7\n",
    "other/hidden.py": "def unindexed():\n    return 4\n",
  }));
  await test.step("When I index only the app folder", () => index(page, root, "app"));
  await test.step("Then I can see the call before changing the called function", async () => {
    await openSymbol(page, "launch");
    await page.getByRole("button", { name: /^Callees:/ }).click();
    await page.getByRole("button", { name: "List", exact: true }).click();
    await expect(page.getByRole("button", { name: "Callee: app.worker.target", exact: true })).toBeVisible();
  });
  await test.step("When I rename the called function on disk and refresh only that file", async () => {
    await writeFile(join(root, "app/worker.py"), "def replacement():\n    return 9\n");
    await page.getByRole("button", { name: "Update selected files or folders" }).click();
    await page.locator("#refresh-files").fill("app/worker.py");
    await page.locator("#start-index").click();
  });
  await test.step("Then the refreshed snapshot no longer shows the old call as resolved", async () => {
    await expect(page.locator("#snapshot")).toContainText("Partial refresh", { timeout: 15_000 });
    await openSymbol(page, "launch");
    await page.getByRole("button", { name: /^Callees:/ }).click();
    await expect(page.locator("#relationship-status")).toContainText("No resolved callees");
  });
  const deleteIndex = page.getByRole("button", { name: "Delete index" });
  await test.step("When I cancel deletion, the active snapshot stays available", async () => {
    page.once("dialog", dialog => dialog.dismiss());
    await deleteIndex.click();
    await expect(page.locator("#snapshot")).toContainText("Active snapshot");
  });
  await test.step("When I confirm deletion of the index", async () => {
    page.once("dialog", dialog => dialog.accept());
    await deleteIndex.click();
  });
  await test.step("Then the index is deleted but my source file is untouched", async () => {
    await expect(page.locator("#index-action-status")).toContainText("Index deleted");
    expect(await readFile(join(root, "app/worker.py"), "utf8")).toContain("replacement");
  });
});

test("shows offline AI evidence and handles a disabled provider without losing source", async ({ page }, testInfo) => {
  await test.step("Given I have opened an indexed Python function", async () => {
    const { root } = await checkout(testInfo, pythonSources);
    await index(page, root);
    await openSymbol(page, "amount");
  });
  const question = page.getByLabel("Question about this symbol");
  const ask = page.getByRole("button", { name: "Ask", exact: true });
  await test.step("When I ask what the function does", async () => {
    await page.getByText("Ask about this", { exact: true }).click();
    await question.fill("What does amount do?");
    await ask.click();
  });
  await test.step("Then the Explorer shows an AI interpretation", async () => {
    await expect(page.locator("#ask-result")).toContainText("AI interpretation");
  });
  await test.step("When I ask another question and the provider is disabled", async () => {
    await page.route("**/questions", route => route.fulfill({ status: 503, json: { detail: "Disabled" } }));
    await question.fill("What calls this function?");
    await ask.click();
  });
  await test.step("Then I see a message explaining that reasoning is disabled without losing the source view", async () => {
    await expect(page.locator("#ask-status")).toContainText("Reasoning is disabled");
    await expect(page.locator("#source")).toContainText("return 7");
  });
});

test("imports a PDF, reviews and revises a draft, downloads it, then applies only after approval", async ({ page }, testInfo) => {
  const { root, git, originalCommit } = await test.step("Given I am investigating an indexed Python function in a clean checkout", async () => {
    const { root, git } = await checkout(testInfo, pythonSources);
    await index(page, root);
    await openSymbol(page, "amount");
    return { root, git, originalCommit: git("rev-parse", "HEAD") };
  });
  const input = page.locator("#investigation-pdf");
  await test.step("When I try to import an invalid PDF", async () => {
    await input.setInputFiles({ name: "broken.pdf", mimeType: "application/pdf", buffer: Buffer.from("not a PDF") });
  });
  await test.step("Then the Explorer explains the problem and leaves the text preview empty", async () => {
    await expect(page.locator("#investigation-pdf-status")).toContainText("does not have a valid PDF header");
    await expect(page.locator("#investigation-text")).toHaveValue("");
  });
  await test.step("When I import a valid PDF and describe the requested change", async () => {
    await input.setInputFiles({ name: "report.pdf", mimeType: "application/pdf", buffer: pdf() });
    await expect(page.locator("#investigation-text")).toHaveValue(/Browser test report/);
    await page.locator("#investigation-kind").selectOption("feature");
    await page.locator("#investigation-expected").fill("Return a different fixture value.");
  });
  const consent = page.locator("#investigation-share");
  const investigate = page.getByRole("button", { name: "Investigate", exact: true });
  await test.step("Then I cannot submit the report until I consent to share it", async () => {
    await expect(consent).not.toBeChecked();
    await investigate.click();
    await expect(consent).toBeFocused();
    await expect(page.locator("#investigation-review")).toBeHidden();
  });
  await test.step("When I give consent and submit the report", async () => {
    await consent.check();
    await investigate.click();
  });
  const preview = page.locator("#investigation-diff-preview");
  await test.step("Then I can review the proposed change by file and collapse its details", async () => {
    await expect(preview.locator("summary")).toContainText("service.py");
    await preview.locator("summary").click();
    await expect(preview.getByRole("table")).toBeHidden();
  });
  const draft = page.locator("#investigation-draft");
  const edited = await test.step("When I edit the draft, a malformed diff cannot be previewed", async () => {
    await page.getByText("Edit unified diff", { exact: true }).click();
    const proposal = await draft.inputValue();
    await draft.fill("invalid draft");
    await expect(preview).toContainText("Preview unavailable");
    const edited = proposal.replace("+    return 8", "+    return 9");
    expect(edited).not.toBe(proposal);
    await draft.fill(edited);
    return edited;
  });
  await test.step("Then I can download my corrected draft exactly as edited", async () => {
    const downloadPromise = page.waitForEvent("download");
    await page.getByRole("button", { name: "Download .diff" }).click();
    expect(await readFile(await (await downloadPromise).path(), "utf8")).toBe(edited);
  });
  await test.step("When I request another change, the follow-up uses my edited draft", async () => {
    await page.locator("#investigation-followup").fill("Use eleven instead");
    await page.locator("#investigation-followup-share").check();
    const revisionRequest = page.waitForRequest(request => request.method() === "POST"
      && request.postData()?.includes("Use eleven instead"));
    await page.locator("#investigation-revise").click();
    expect((await revisionRequest).postDataJSON().diff_revision).toEqual({ instruction: "Use eleven instead", draft: edited });
  });
  await test.step("Then I can see the revision and restore my previous draft", async () => {
    await expect(draft).toHaveValue(/\+    return 11/);
    await page.getByRole("button", { name: "Restore previous draft" }).click();
    await expect(draft).toHaveValue(edited);
  });
  const apply = page.getByRole("button", { name: "Apply reviewed diff to checkout" });
  const file = join(root, "service.py");
  await test.step("When I cancel application, my checkout stays unchanged", async () => {
    page.once("dialog", dialog => dialog.dismiss());
    await apply.click();
    expect(await readFile(file, "utf8")).toBe(sources["service.py"]);
  });
  await test.step("When I approve the patch after editing the same file locally, my edits are protected", async () => {
    const dirtySource = sources["service.py"].replace("return 7", "return 10");
    await writeFile(file, dirtySource);
    page.once("dialog", dialog => dialog.accept());
    await apply.click();
    await expect(page.locator("#investigation-review-status")).toContainText("dirty or no longer matches", { timeout: 15_000 });
    expect(await readFile(file, "utf8")).toBe(dirtySource);
  });
  await test.step("When I restore the clean file and approve the reviewed patch", async () => {
    await writeFile(file, sources["service.py"]);
    page.once("dialog", dialog => dialog.accept());
    await apply.click();
  });
  await test.step("Then only my reviewed change is applied, without staging, committing, or refreshing the index", async () => {
    await expect(page.locator("#investigation-review-status")).toContainText("Applied to service.py", { timeout: 15_000 });
    expect(await readFile(file, "utf8")).toBe(sources["service.py"].replace("return 7", "return 9"));
    expect(git("rev-parse", "HEAD")).toBe(originalCommit);
    expect(git("diff", "--cached", "--name-only")).toBe("");
    await expect(page.locator("#source")).toContainText("return 7");
  });
});

