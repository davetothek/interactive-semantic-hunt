import * as assert from "node:assert/strict";
import { test } from "node:test";

import {
  iconFor,
  noteOnce,
  parseEntry,
  parseResult,
  parseResults,
  resultsOf,
} from "../src/results";

test("a plain result line is read apart", () => {
  assert.deepEqual(parseResult("[0.71] src/app.py:14-31  function  parse_config"), {
    score: 0.71,
    path: "src/app.py",
    startLine: 14,
    endLine: 31,
    kind: "function",
    symbol: "parse_config",
  });
});

test("a path with a colon is kept whole", () => {
  const result = parseResult("[0.50] C:/work/a.py:1-2  class  A");
  assert.equal(result?.path, "C:/work/a.py");
  assert.equal(result?.startLine, 1);
});

test("an anonymous symbol is kept as printed", () => {
  const result = parseResult("[0.30] docs/x.md:1-3  document  <anonymous>");
  assert.equal(result?.symbol, "<anonymous>");
});

test("prose is not a result", () => {
  assert.equal(parseResult("No results for 'x' under /tree."), undefined);
  assert.equal(parseResult(""), undefined);
});

test("a listing keeps only the results", () => {
  const results = parseResults([
    "[0.71] src/app.py:14-31  function  parse_config",
    "some warning",
    "[0.52] docs/guide.md:1-9  section  Guide",
  ]);
  assert.deepEqual(
    results.map((r) => r.symbol),
    ["parse_config", "Guide"],
  );
});

test("a kind maps to an icon", () => {
  assert.equal(iconFor("class"), "symbol-class");
  assert.equal(iconFor("method"), "symbol-method");
  assert.equal(iconFor("section"), "book");
  assert.equal(iconFor("mapping"), "symbol-misc");
});

test("a picker session keeps each note once", () => {
  const fresh = noteOnce();
  assert.deepEqual(fresh(["no index here"]), ["no index here"]);
  assert.deepEqual(fresh(["no index here"]), []);
  assert.deepEqual(fresh(["no index here", "another"]), ["another"]);
  assert.deepEqual(fresh([]), []);
});

test("a new picker session shows the note again", () => {
  noteOnce()(["no index here"]);
  assert.deepEqual(noteOnce()(["no index here"]), ["no index here"]);
});

const ENTRY = {
  path: "src/app.py",
  name: null,
  type: "code",
  location: { kind: "lines", start: 14, end: 31 },
  kind: "function",
  symbol: "parse_config",
  url: "file:///tree/src/app.py#L14-31",
  score: 0.71,
  summary: "Read the config file.",
};

test("an entry of _meta is read as a result with its summary", () => {
  assert.deepEqual(parseEntry(ENTRY), {
    score: 0.71,
    path: "src/app.py",
    startLine: 14,
    endLine: 31,
    kind: "function",
    symbol: "parse_config",
    summary: "Read the config file.",
  });
});

test("an entry with an empty summary or no score still reads", () => {
  const result = parseEntry({ ...ENTRY, summary: "", score: undefined });
  assert.equal(result?.summary, undefined);
  assert.equal(result?.score, 0);
});

test("an entry with no lines, or that is no entry, is not a result", () => {
  assert.equal(parseEntry({ ...ENTRY, location: { kind: "page", start: 1, end: 2 } }), undefined);
  assert.equal(parseEntry({ ...ENTRY, location: undefined }), undefined);
  assert.equal(parseEntry({ ...ENTRY, symbol: 3 }), undefined);
  assert.equal(parseEntry("[0.71] src/app.py:14-31  function  parse_config"), undefined);
  assert.equal(parseEntry(null), undefined);
});

test("the entries stand for the results when the server sends them", () => {
  const found = { lines: ["[0.10] other.py:1-2  function  other"], entries: [ENTRY, 7] };
  assert.deepEqual(
    resultsOf(found).map((r) => r.symbol),
    ["parse_config"],
  );
});

test("the lines stand for the results when the server sends no entries", () => {
  const found = { lines: ["[0.10] other.py:1-2  function  other", "a note"] };
  assert.deepEqual(
    resultsOf(found).map((r) => r.symbol),
    ["other"],
  );
  assert.deepEqual(resultsOf({ lines: [], entries: [] }), []);
});
