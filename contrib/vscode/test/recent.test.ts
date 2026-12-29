// The searches that the empty Search view offers again.

import * as assert from "node:assert/strict";
import { test } from "node:test";

import { forgotten, readRecent, RECENT_SEARCHES, remembered } from "../src/recent";

test("the newest search is first, each one once, and at most eight stay", () => {
  let kept: string[] = [];
  for (const query of ["a", "b", " a ", "c"]) {
    kept = remembered(kept, query);
  }
  assert.deepEqual(kept, ["c", "a", "b"]);
  for (let n = 0; n < 20; n++) {
    kept = remembered(kept, `query ${n}`);
  }
  assert.equal(RECENT_SEARCHES, 8);
  assert.equal(kept.length, 8);
  assert.equal(kept[0], "query 19");
});

test("an empty query is no search", () => {
  assert.deepEqual(remembered(["a"], "  "), ["a"]);
});

test("a search goes away alone", () => {
  assert.deepEqual(forgotten(["a", "b", "c"], "b"), ["a", "c"]);
});

test("a value of another shape in the state of the workspace gives no search", () => {
  assert.deepEqual(readRecent(undefined), []);
  assert.deepEqual(readRecent("a"), []);
  assert.deepEqual(readRecent(["a", 3, "", "b"]), ["a", "b"]);
});
