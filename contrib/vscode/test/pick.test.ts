import * as assert from "node:assert/strict";
import { test } from "node:test";

import {
  chatDraft,
  counted,
  cutLeft,
  fileLabel,
  fileOf,
  groupByFile,
  linesOf,
  locator,
  pickerTitle,
  rowOf,
  SEED_CHARS,
  SEPARATOR_CHARS,
  selectionSeed,
  sideName,
} from "../src/pick";
import type { Result } from "../src/results";

function result(path: string, symbol = "f", extra: Partial<Result> = {}): Result {
  return { score: 0.5, path, startLine: 69, endLine: 84, kind: "function", symbol, ...extra };
}

test("a long place is cut from the left, the way the terminal cuts it", () => {
  // The cases of cut_left in tests/unit/interfaces/test_format.py.
  assert.equal(cutLeft("a/b.py:1", 10), "a/b.py:1");
  assert.equal(cutLeft("one/two/three/deep_module.py:1", 20), "…/deep_module.py:1");
  assert.equal(cutLeft("a_long_file_name.py", 8), "…name.py");
  assert.equal(cutLeft("abc", 1), "…");
  assert.equal(cutLeft("abc", 0), "");
});

test("a cut never splits a character of two code units", () => {
  assert.equal(cutLeft("😀😀😀.py", 5), "…😀.py");
});

test("a path gives its file name, with either separator", () => {
  assert.equal(fileOf("src/ish/application/ranking.py"), "ranking.py");
  assert.equal(fileOf("src\\ish\\ranking.py"), "ranking.py");
  assert.equal(fileOf("CLAUDE.md"), "CLAUDE.md");
});

test("results group by file, each file at the place of its best result", () => {
  // Two files of one folder are two groups.
  const groups = groupByFile([
    result("src/app/ranking.py", "fuse"),
    result("src/store/sqlite.py", "query"),
    result("src/app/ranking.py", "rank"),
    result("README.md", "Intro"),
    result("src/app/search.py", "search"),
  ]);
  assert.deepEqual(
    groups.map((group) => [group.path, group.results.map((r) => r.symbol)]),
    [
      ["src/app/ranking.py", ["fuse", "rank"]],
      ["src/store/sqlite.py", ["query"]],
      ["README.md", ["Intro"]],
      ["src/app/search.py", ["search"]],
    ],
  );
  assert.deepEqual(groupByFile([]), []);
});

test("the separator is the path of the file, and a server says so", () => {
  assert.equal(fileLabel("src/app/ranking.py"), "src/app/ranking.py");
  assert.equal(fileLabel("README.md"), "README.md");
  assert.equal(fileLabel("docs/a.md", true), "docs/a.md · server");
});

test("a long path of a separator is cut from the left, and keeps its file name", () => {
  const path = `${"deep/".repeat(20)}leaf.py`;
  const label = fileLabel(path, true);
  assert.ok(label.startsWith("…/"));
  assert.ok(label.endsWith("/leaf.py · server"));
  assert.equal(Array.from(label.replace(" · server", "")).length <= SEPARATOR_CHARS, true);
});

test("the lines of a result are a range, or one number for one line", () => {
  assert.equal(linesOf(result("a.py", "f", { startLine: 41, endLine: 118 })), "41–118");
  assert.equal(linesOf(result("a.py", "f", { startLine: 7, endLine: 7 })), "7");
});

test("a result with no lines shows the place the server gives, and invents no line", () => {
  const page = { path: "a.pdf", kind: "section", symbol: "Intro", score: 0, place: "pages 3–4" };
  assert.equal(linesOf(page), "pages 3–4");
  assert.equal(rowOf(page).description, "pages 3–4");
  assert.equal(linesOf({ path: "a.pdf", kind: "x", symbol: "y", score: 0 }), "");
  assert.equal(locator(page), "a.pdf");
  assert.equal(chatDraft(page), "About Intro in a.pdf (pages 3–4): ");
});

test("a row has the kind, the name, and the lines, and the file stays out", () => {
  const row = rowOf(
    result("src/ish/application/ranking.py", "fuse_rankings", {
      summary: "Merge weighted ranked lists with Reciprocal Rank Fusion.",
    }),
  );
  assert.deepEqual(row, {
    label: "$(symbol-method) fuse_rankings",
    description: "69–84",
    detail: "function · Merge weighted ranked lists with Reciprocal Rank Fusion.",
  });
  // The separator names the file, and the order says the score.
  assert.ok(!JSON.stringify(row).includes("ranking.py"));
  assert.ok(!JSON.stringify(row).includes("0.5"));
});

test("a row with no summary shows the kind as a word", () => {
  assert.equal(rowOf(result("a.py", "go")).detail, "function");
});

test("a section shows its last heading, and the path of its headings below", () => {
  const row = rowOf(
    result(".claude/CLAUDE.md", "The evidence > Ranking > The gate", {
      kind: "section",
      summary: "The gate, measured on this repo",
    }),
  );
  assert.equal(row.label, "$(book) The gate");
  assert.equal(row.detail, "section · The evidence › Ranking › The gate");
});

test("a count reads with separators and the plural it needs", () => {
  assert.equal(counted(1, "result"), "1 result");
  assert.equal(counted(0, "result"), "0 results");
  assert.equal(counted(12431, "chunk"), "12,431 chunks");
});

test("the side names where a search goes", () => {
  assert.equal(sideName({ local: true, remote: false }), "this machine");
  assert.equal(sideName({ local: false, remote: true }), "the server");
  assert.equal(sideName({ local: true, remote: true }), "this machine and the server");
});

test("the title names the tree and the side, then the count and the time", () => {
  assert.equal(pickerTitle("ish", "this machine"), "ish: ish · this machine");
  assert.equal(
    pickerTitle("ish", "this machine", { count: 6, ms: 37.6 }),
    "ish: ish · this machine · 6 results · 38 ms",
  );
});

test("a selection starts the query as one line of its words", () => {
  assert.equal(selectionSeed("  fuse\n   vector\tranking  "), "fuse vector ranking");
  assert.equal(selectionSeed(" \n "), "");
});

test("a long selection is cut at a word", () => {
  const seed = selectionSeed("word ".repeat(100));
  assert.ok(seed.length <= SEED_CHARS);
  assert.ok(seed.endsWith("word"));
  assert.equal(selectionSeed("x".repeat(SEED_CHARS + 5)), "x".repeat(SEED_CHARS));
});

test("a copied place is path:line", () => {
  assert.equal(locator(result("src/a.py")), "src/a.py:69");
});

test("a chat about a result names its last heading and its lines", () => {
  assert.equal(chatDraft(result("src/a.py", "fuse")), "About fuse in src/a.py:69-84: ");
  assert.equal(
    chatDraft(result("docs/a.md", "Guide > Timers", { kind: "section" })),
    "About Timers in docs/a.md:69-84: ",
  );
});
