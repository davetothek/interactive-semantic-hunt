import * as assert from "node:assert/strict";
import { test } from "node:test";

import { sourceLabel } from "../src/chat";

import {
  iconFor,
  lineSpan,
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
    type: "code",
  });
});

test("an entry with an empty summary or no score still reads", () => {
  assert.equal(parseEntry({ ...ENTRY, credit: "Example Wiki" })?.credit, "Example Wiki");
  assert.equal(parseEntry({ ...ENTRY, credit: 7 })?.credit, undefined);
  const result = parseEntry({ ...ENTRY, summary: "", score: undefined });
  assert.equal(result?.summary, undefined);
  assert.equal(result?.score, 0);
});

test("an entry gives the web page that is its original, for http and https alone", () => {
  const page = (value: unknown) => parseEntry({ ...ENTRY, page: value })?.page;
  assert.equal(page("https://wiki.example.com/a?pageId=12345"), "https://wiki.example.com/a?pageId=12345");
  assert.equal(page("http://wiki.example.com/a"), "http://wiki.example.com/a");
  for (const other of [undefined, "", 7, "file:///etc/passwd", "vscode://a/b", "javascript:alert(1)", "https://", "https:// a"]) {
    assert.equal(page(other), undefined);
  }
  // An older ish sends none, and the result has no such field.
  assert.ok(!("page" in (parseEntry(ENTRY) ?? {})));
});

test("an entry with a page, a slide, a section, or cells gives the place, and no line", () => {
  const read = (location: unknown) => parseEntry({ ...ENTRY, location });
  assert.equal(read({ kind: "page", start: 3, end: 3 })?.place, "page 3");
  assert.equal(read({ kind: "page", start: 3, end: 5 })?.place, "pages 3–5");
  assert.equal(read({ kind: "slide", start: 2, end: 2 })?.place, "slide 2");
  assert.equal(read({ kind: "section", number: "1.2", title: "Gate" })?.place, "section 1.2");
  assert.equal(read({ kind: "cells", sheet: "Data", cells: "A2:F40" })?.place, "Data!A2:F40");
  assert.equal(read({ kind: "page", start: 3, end: 3 })?.startLine, undefined);
});

test("an entry with no place to show, or that is no entry, is not a result", () => {
  const page = { ...ENTRY, location: { kind: "page", start: 3, end: 3 } };
  assert.deepEqual(parseEntry({ ...page, lines: [40, 52] })?.lines, [40, 52]);
  assert.equal(parseEntry(page)?.lines, undefined);
  assert.equal(parseEntry({ ...page, lines: [40] })?.lines, undefined);
  assert.equal(parseEntry({ ...ENTRY, location: { kind: "page" } }), undefined);
  assert.equal(parseEntry({ ...ENTRY, location: { kind: "unit", start: 1 } }), undefined);
  assert.equal(parseEntry({ ...ENTRY, location: { kind: "lines", start: 1 } }), undefined);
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

test("the picker and the Chat view read the lines of a place the same way", () => {
  assert.equal(lineSpan(41, 118), "41–118");
  assert.equal(lineSpan(7, 7), "7");
  assert.equal(lineSpan(7), "7");
  assert.equal(sourceLabel({ n: 1, path: "a.py", symbol: "", type: "", url: "", line: 41, end: 118 }), "a.py:41–118");
});
