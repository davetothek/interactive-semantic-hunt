import * as assert from "node:assert/strict";
import { test } from "node:test";

import { candidatesFor, Latest, Pause, type Searcher, searchSides } from "../src/find";

function side(lines: string[], note?: string): Searcher & { asked: string[] } {
  const asked: string[] = [];
  return {
    asked,
    search: async (query, path, limit) => {
      asked.push(`${query} ${path} ${limit}`);
      return { lines, note };
    },
    complete: async (query) => ({ text: query, candidates: ["code", "doc"] }),
  };
}

const LINE = "[0.71] src/app.py:14-31  function  parse_config";

test("a search asks each side, and this tree comes first", async () => {
  const local = side([LINE]);
  const remote = side([LINE], "partial");
  const found = await searchSides({ remote, local }, "q", "/tree", 7);
  assert.deepEqual(found.map((part) => [part.onServer, part.results.length, part.note]), [
    [false, 1, undefined],
    [true, 1, "partial"],
  ]);
  assert.deepEqual(local.asked, ["q /tree 7"]);
});

test("a side that fails gives its reason, and the other side still answers", async () => {
  const local: Searcher = {
    search: async () => {
      throw new Error("no index of this tree");
    },
    complete: async () => ({ text: "", candidates: [] }),
  };
  const found = await searchSides({ local, remote: side([LINE]) }, "q", "/tree", 7);
  assert.equal(found[0].failed, "no index of this tree");
  assert.equal(found[1].results.length, 1);
});

test("only a filter word costs a call for candidates", async () => {
  const from = side([]);
  assert.deepEqual(await candidatesFor(from, "retry backoff", "/t"), []);
  assert.deepEqual(await candidatesFor(from, "type:", "/t"), ["code", "doc"]);
  const broken: Searcher = {
    ...from,
    complete: async () => {
      throw new Error("gone");
    },
  };
  assert.deepEqual(await candidatesFor(broken, "type:", "/t"), []);
});

test("a newer query makes the older one stale", () => {
  const latest = new Latest();
  const first = latest.next();
  assert.ok(first());
  const second = latest.next();
  assert.ok(!first());
  assert.ok(second());
  latest.drop();
  assert.ok(!second());
});

test("a pause runs the last call alone, and a cancel runs none", (t) => {
  t.mock.timers.enable({ apis: ["setTimeout"] });
  const pause = new Pause(() => 100);
  const ran: string[] = [];
  pause.then(() => ran.push("a"));
  t.mock.timers.tick(50);
  pause.then(() => ran.push("b"));
  t.mock.timers.tick(100);
  assert.deepEqual(ran, ["b"]);
  pause.then(() => ran.push("c"));
  pause.cancel();
  t.mock.timers.tick(200);
  assert.deepEqual(ran, ["b"]);
});
