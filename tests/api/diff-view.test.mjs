import assert from "node:assert/strict";
import test from "node:test";
import { parseDiff } from "../../apps/api/explorer/diff-view.js";

test("groups files and hunks without treating header-like source lines as headers", () => {
  const draft = [
    "--- a/src/A.java", "+++ b/src/A.java",
    "@@ -4,2 +7,2 @@ method", " unchanged", "--- old", "+++ new",
    "@@ -12,0 +16 @@", "+inserted",
    "--- a/src/B.java", "+++ b/src/B.java",
    "@@ -3 +2,0 @@", "-removed",
    "",
  ].join("\n");
  const [first, second] = parseDiff(draft);
  assert.deepEqual([first.path, first.added, first.removed], ["src/A.java", 2, 1]);
  assert.deepEqual(first.hunks.map(({ rows }) => rows), [
    [
      { old: 4, current: 7, prefix: " ", text: "unchanged" },
      { old: 5, current: "", prefix: "-", text: "-- old" },
      { old: "", current: 8, prefix: "+", text: "++ new" },
    ],
    [{ old: "", current: 16, prefix: "+", text: "inserted" }],
  ]);
  assert.deepEqual([second.path, second.added, second.removed], ["src/B.java", 0, 1]);
});

test("rejects incomplete and overfilled hunks, including before a valid file header", () => {
  const header = "--- a/A.java\n+++ b/A.java\n@@ -1 +1 @@\n";
  assert.equal(parseDiff(`${header}-old\n`), null);
  assert.equal(parseDiff(`${header}-old\n+new\n+extra\n`), null);
  assert.equal(parseDiff(`${header}-old\n--- a/B.java\n+++ b/B.java\n@@ -1 +1 @@\n-b\n+B\n`), null);
});
