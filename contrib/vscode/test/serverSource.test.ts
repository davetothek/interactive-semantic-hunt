// What a result of the server asks of ish, and what it opens.

import * as assert from "node:assert/strict";
import { test } from "node:test";

import type { Result } from "../src/results";
import { copyOfReply, NO_LINES, ServerSources, TOO_OLD } from "../src/serverSource";

const settle = () => new Promise((resolve) => setImmediate(resolve));

function result(path: string, more: Partial<Result> = {}): Result {
  return { score: 0.5, path, kind: "function", symbol: "f", startLine: 3, endLine: 9, ...more };
}

/** The sources over a server whose replies the test gives, in the order of the calls. */
function sources() {
  const calls: Array<{ root: string; name: string; args: Record<string, unknown> }> = [];
  const answers: Array<{ resolve: (text: string) => void; reject: (error: Error) => void }> = [];
  const made = new ServerSources((root) => ({
    callTool: (name, args) => {
      calls.push({ root, name, args });
      return new Promise((resolve, reject) => answers.push({ resolve, reject }));
    },
  }));
  const files = () => calls.map((call) => call.args.file);
  return { made, calls, answers, files };
}

const reply = (file: string) => JSON.stringify({ file, line: 3, first: 3, last: 9, note: "" });

test("a result asks for its file by its lines, its name, and the query", async () => {
  const { made, calls, answers } = sources();
  const copy = made.want("/tree", result("src/a.py"), " watchdog ");
  assert.deepEqual(calls, [
    {
      root: "/tree",
      name: "open_source",
      args: { file: "src/a.py", line: 3, last: 9, symbol: "f", query: "watchdog" },
    },
  ]);
  answers[0].resolve(reply("/run/ish/a.py"));
  assert.deepEqual(await copy, { file: "/run/ish/a.py", first: 3, last: 9, note: "" });
});

test("a page asks by the lines beside its place, and says what to update without them", async () => {
  const { made, calls } = sources();
  const page = { startLine: undefined, endLine: undefined, place: "page 3", symbol: "" };
  void made.want("/tree", result("a.pdf", { ...page, lines: [40, 52] }), "");
  assert.deepEqual(calls[0].args, { file: "a.pdf", line: 40, last: 52 });
  await assert.rejects(made.want("/tree", result("a.pdf", page), ""), { message: NO_LINES });
  assert.equal(calls.length, 1);
});

test("a run down the list reads the first file and the last one", async () => {
  const { made, answers, files } = sources();
  const first = made.look("/tree", result("a"), "q");
  await settle();
  const second = made.look("/tree", result("b"), "q");
  const third = made.look("/tree", result("c"), "q");
  await settle();
  assert.deepEqual(files(), ["a"]);
  answers[0].resolve(reply("/run/a"));
  await settle();
  assert.deepEqual(files(), ["a", "c"]);
  answers[1].resolve(reply("/run/c"));
  // The preview that a newer one replaced shows nothing.
  assert.equal(await first, undefined);
  assert.equal(await second, undefined);
  assert.equal((await third)?.file, "/run/c");
});

test("a preview that fails holds no later one", async () => {
  const { made, answers, files } = sources();
  const first = made.look("/tree", result("a"), "q");
  await settle();
  answers[0].reject(new Error("the server did not answer"));
  await assert.rejects(first, /did not answer/);
  void made.look("/tree", result("b"), "q");
  await settle();
  assert.deepEqual(files(), ["a", "b"]);
});

test("an open drops the preview that waits, and waits for none", async () => {
  const { made, answers, files } = sources();
  void made.look("/tree", result("a"), "q");
  await settle();
  const waiting = made.look("/tree", result("b"), "q");
  const open = made.want("/tree", result("c"), "q");
  assert.deepEqual(files(), ["a", "c"]);
  answers[0].resolve(reply("/run/a"));
  answers[1].resolve(reply("/run/c"));
  assert.equal(await waiting, undefined);
  assert.equal((await open).file, "/run/c");
  assert.deepEqual(files(), ["a", "c"]);
});

test("an older ish says to update, and another failure keeps its reason", async () => {
  const { made, answers } = sources();
  const older = made.want("/tree", result("a"), "q");
  answers[0].reject(new Error("Unknown tool: open_source"));
  await assert.rejects(older, { message: TOO_OLD });
  const gone = made.want("/tree", result("a"), "q");
  answers[1].reject(new Error("The server holds no result at a:3."));
  await assert.rejects(gone, { message: "The server holds no result at a:3." });
});

test("a reply that names no file opens nothing, and odd lines stay in the file", () => {
  for (const text of ["", "null", "[]", "{}", '{"file": ""}', '{"file": 7}']) {
    assert.throws(() => copyOfReply(text), /names no file/);
  }
  assert.deepEqual(copyOfReply('{"file": "/a", "first": 0, "last": "x"}'), {
    file: "/a",
    first: 1,
    last: 1,
    note: "",
  });
  assert.equal(copyOfReply('{"file": "/a", "first": 5, "last": 2}').last, 5);
  assert.equal(copyOfReply('{"file": "/a", "note": "Too large."}').note, "Too large.");
});

test("the reply of open_source names the web page beside the copy", () => {
  const page = "https://wiki.example.com/pages/viewpage.action?pageId=12345";
  const copy = { file: "/run/ish/a.md", first: 1, last: 4, note: "" };
  assert.deepEqual(copyOfReply(JSON.stringify({ ...copy, page })), { ...copy, page });
  assert.deepEqual(copyOfReply(JSON.stringify({ ...copy, page: "file:///etc/passwd" })), copy);
  assert.deepEqual(copyOfReply(JSON.stringify(copy)), copy);
});
