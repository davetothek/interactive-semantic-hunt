import * as assert from "node:assert/strict";
import { test } from "node:test";

import {
  candidatesFor, halfTyped, Latest, Pause, type Searcher, searchSides, type SideResults, whyNothing,
} from "../src/find";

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

/** The answer of one side that found nothing. */
function empty(more: Partial<SideResults> = {}): SideResults {
  return { onServer: false, results: [], ...more };
}

const REASON = { text: "No type has the name x.", step: "Press Tab after type: to see the names." };

test("an empty list says the reason of the side, and once when both sides say the same", () => {
  assert.deepEqual(whyNothing([empty({ nothing: REASON })], "a type:x"), [REASON]);
  assert.deepEqual(whyNothing([empty({ nothing: REASON }), empty({ onServer: true, nothing: REASON })], "a"), [REASON]);
});

test("two reasons name their sides", () => {
  const other = { text: "No results for a.", step: "" };
  assert.deepEqual(whyNothing([empty({ nothing: other }), empty({ onServer: true, nothing: REASON })], "a"), [
    { text: "This machine: No results for a.", step: "" },
    { text: "The server: No type has the name x.", step: REASON.step },
  ]);
});

test("a server that sends no reason leaves the client a text of its own", () => {
  assert.deepEqual(whyNothing([empty()], "watchdog"), [{ text: "No results for watchdog.", step: "" }]);
  // The reason of a newer side says more than the text of the client.
  assert.deepEqual(whyNothing([empty(), empty({ onServer: true, nothing: REASON })], "watchdog"), [REASON]);
});

test("a list with a result, and a side that failed, are not empty", async () => {
  const [full] = await searchSides({ local: side([LINE]) }, "q", "/tree", 7);
  assert.deepEqual(whyNothing([full, empty({ onServer: true, nothing: REASON })], "q"), []);
  assert.deepEqual(whyNothing([empty({ failed: "gone" }), empty({ onServer: true, nothing: REASON })], "q"), []);
});

test("a side passes on the reason and the half-typed word of its server", async () => {
  const from: Searcher = {
    ...side([]),
    search: async () => ({ lines: [], nothing: REASON, typing: true }),
  };
  const [found] = await searchSides({ local: from }, "q", "/tree", 7);
  assert.deepEqual([found.nothing, found.typing], [REASON, true]);
});

test("a half-typed word holds the list back, unless a side has results or failed", async () => {
  const [full] = await searchSides({ local: side([LINE]) }, "q", "/tree", 7);
  assert.equal(halfTyped([empty({ typing: true })]), true);
  assert.equal(halfTyped([empty()]), false);
  // The other side knows no name that starts so, and found nothing.
  assert.equal(halfTyped([empty(), empty({ typing: true })]), true);
  assert.equal(halfTyped([full, empty({ typing: true })]), false);
  assert.equal(halfTyped([empty({ failed: "gone" }), empty({ typing: true })]), false);
  // `type:` alone finds what the words before it find, in another order.
  assert.equal(halfTyped([{ ...full, typing: true }]), true);
});
