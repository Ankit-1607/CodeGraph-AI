import { expect } from "@playwright/test";
import { createBdd } from "playwright-bdd";
import { checkout, expectActiveSnapshot, openSymbol, search, submitIndex } from "../support/explorer.js";

const { Given, When, Then } = createBdd();
const colorSchemes = { light: "rgb(240, 244, 249)", dark: "rgb(18, 26, 39)" };
const themePicker = page => page.getByLabel("Theme");
const sampleFiles = {
  "app/main.py": "def launch():\n    return 7\n",
  "other/hidden.py": "def unindexed():\n    return 4\n",
};

Given("the Explorer is open with no repository selected", async ({ page }) => {
  await page.goto("/");
  await expect(page.locator("#repository-status")).toHaveText(/No repositories yet|Choose a repository to explore/);
});

When("I try to index a folder that does not exist", async ({ page, $testInfo }) => {
  await submitIndex(page, $testInfo.outputPath("missing-checkout"));
});

Given("a sample checkout has app and other folders", async ({ page, $testInfo }) => {
  await checkout($testInfo, sampleFiles);
  await page.goto("/");
});

When("I index only the {string} folder", async ({ page, $testInfo }, folder) => {
  await submitIndex(page, $testInfo.outputPath("checkout"), folder);
});

Then("a completed snapshot is active", async ({ page }) => {
  await expectActiveSnapshot(page);
});

Then("I can open the {string} symbol", async ({ page }, name) => {
  await openSymbol(page, name);
});

Then("searching for {string} finds no results", async ({ page }, name) => {
  await search(page, name);
  await expect(page.locator("#search-status")).toContainText("No results");
});

Then("the Explorer says the repository root does not exist", async ({ page }) => {
  await expect(page.locator("#index-status")).toContainText("repository root does not exist");
});

Then("search stays disabled", async ({ page }) => {
  await expect(page.getByRole("combobox", { name: "Search query" })).toBeDisabled();
});

Then("no snapshot is shown", async ({ page }) => {
  await expect(page.locator("#snapshot")).toBeEmpty();
});

Given("the Explorer is open on a narrow screen with a {string} system theme", async ({ page }, colorScheme) => {
  await page.setViewportSize({ width: 390, height: 844 });
  await page.emulateMedia({ colorScheme });
  await page.goto("/");
});

When("the system changes to {string}", async ({ page }, colorScheme) => {
  await page.emulateMedia({ colorScheme });
});

When("I choose the {string} theme", async ({ page }, label) => {
  await themePicker(page).selectOption({ label });
});

When("I reload the Explorer", async ({ page }) => {
  await page.reload();
});

Then("the theme preference is {string}", async ({ page }, label) => {
  await expect(themePicker(page).locator("option:checked")).toHaveText(label);
});

Then("the Explorer uses the {string} appearance", async ({ page }, appearance) => {
  const background = colorSchemes[appearance];
  if (!background) throw new Error(`Unknown appearance: ${appearance}`);
  await expect(page.locator("body")).toHaveCSS("background-color", background);
});
