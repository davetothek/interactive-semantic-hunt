// The Search view against a stand-in for VS Code: what it searches,
// what it posts to its page, and what it opens.

import "./vscode_stub";

import * as assert from "node:assert/strict";
import { test } from "node:test";

import * as vscode from "./fake_vscode";
import type { Searcher } from "../src/find";
import { type Reading, type SearchHost, SearchView } from "../src/searchView";
import type { Found } from "../src/server";

const settle = () => new Promise((resolve) => setImmediate(resolve));

function entry(path: string, type: string) {
  return { path, type, kind: "function", symbol: "f", score: 0.5, location: { kind: "lines", start: 3, end: 9 } };
}

function found(...paths: string[]): Found {
  return { lines: [], entries: paths.map((path) => entry(path, path.endsWith(".md") ? "doc" : "code")) };
}

/** A side whose replies the test gives, one for each search. */
function manual() {
  const waiting: Array<(found: Found) => void> = [];
  const failures: Array<(error: Error) => void> = [];
  const searcher: Searcher = {
    search: () =>
      new Promise((resolve, reject) => {
        waiting.push(resolve);
        failures.push(reject);
      }),
    complete: async (query) => ({ text: `${query}code`, candidates: ["code"] }),
  };
  return { searcher, waiting, failures };
}

interface State {
  type: string;
  version: number;
  server: boolean;
  switch: string;
  facets: string;
  notices: string;
  recent: string;
  list: string;
  order: number[];
  selected: number;
  clickOpens: boolean;
}

/** A view with its page stood in for, over the sides *reading*. */
function started(reading: () => Reading, more: Partial<SearchHost> = {}) {
  const calls: string[] = [];
  const posted: Array<Record<string, unknown>> = [];
  /** Whether each choice of the sides was a quiet one. */
  const quietly: boolean[] = [];
  const view = new SearchView({
    root: () => "/tree",
    limit: () => 40,
    debounceMs: () => 0,
    preview: () => true,
    choose: async (_root, quiet) => {
      quietly.push(quiet);
      return reading();
    },
    refresh: (root) => {
      calls.push(`refresh ${root}`);
    },
    reads: async () => ({ local: true, remote: false }),
    serverSet: async () => false,
    hasIndex: async () => true,
    recent: () => [],
    keepRecent: () => undefined,
    setSide: async (mode) => {
      calls.push(`side ${mode}`);
      return true;
    },
    marks: () => undefined,
    copies: {
      look: async () => assert.fail("a result of this machine reads no server"),
      want: async () => assert.fail("a result of this machine reads no server"),
    },
    ask: (query) => calls.push(`ask ${query}`),
    askAbout: (draft) => calls.push(`draft ${draft}`),
    install: () => calls.push("install"),
    askAgain: () => calls.push("ask again"),
    ...more,
  });
  let receive: (message: unknown) => void = () => undefined;
  view.resolveWebviewView({
    webview: {
      options: {},
      html: "",
      onDidReceiveMessage: (listener: (message: unknown) => void) => {
        receive = listener;
      },
      postMessage: async (message: Record<string, unknown>) => posted.push(message),
    },
    onDidDispose: () => undefined,
  } as never);
  receive({ type: "ready" });
  const send = async (message: Record<string, unknown>) => {
    receive(message);
    await settle();
  };
  const type = async (text: string) => {
    await send({ type: "query", text });
    await new Promise((resolve) => setTimeout(resolve, 5));
  };
  const state = () => posted.filter((message) => message.type === "state").at(-1) as unknown as State;
  return { view, calls, posted, quietly, send, type, state, receive: (message: unknown) => receive(message) };
}

test("a query shows its results, its facets, and the first row highlighted", async () => {
  const local = manual();
  const page = started(() => ({ local: local.searcher }));
  await page.type("watchdog");
  assert.match(page.state().facets, /searching…/);
  local.waiting[0](found("src/a.py", "docs/b.md"));
  await settle();
  const state = page.state();
  assert.deepEqual(state.order, [0, 1]);
  assert.equal(state.selected, 0);
  assert.match(state.facets, />Code 1</);
  assert.match(state.facets, /\d+ ms/);
  assert.match(state.list, /a\.py/);
  assert.equal(state.switch, "");
});

test("a late reply of an older query never replaces a newer one", async () => {
  const local = manual();
  const page = started(() => ({ local: local.searcher }));
  await page.type("old");
  await page.type("new");
  local.waiting[1](found("new.py"));
  await settle();
  local.waiting[0](found("old.py"));
  await settle();
  assert.match(page.state().list, /new\.py/);
  assert.doesNotMatch(page.state().list, /old\.py/);
});

test("the view says that there is no folder, no result, a failure, or a partial answer", async () => {
  const none = started(() => ({}), { root: () => undefined });
  await none.type("x");
  assert.match(none.state().notices, /Open a folder or a file first/);

  const local = manual();
  const page = started(() => ({ local: local.searcher }));
  assert.match(page.state().notices, /Type what the code does/);
  await page.type("watchdog");
  local.waiting[0]({ lines: [], entries: [] });
  await settle();
  assert.match(page.state().notices, /No results for watchdog/);
  await page.type("again");
  local.failures[1](new Error("ish has no index of /tree. <run> ish index"));
  await settle();
  assert.match(page.state().notices, /notice error">ish has no index of \/tree. &lt;run&gt;/);
  await page.type("partial");
  local.waiting[2]({ ...found("a.py"), note: "No index here. The sources answered." });
  await settle();
  assert.match(page.state().notices, /notice warn">No index here/);

  const refused = started(() => ({ refused: "no server answers" }));
  await refused.type("x");
  assert.match(refused.state().notices, /no server answers/);
});

test("a refresh that runs shows above the results", async () => {
  const page = started(() => ({}));
  page.view.setRefreshing("embedding 3 of 9 chunks");
  assert.match(page.state().notices, /Refreshing the index: embedding 3 of 9 chunks/);
  page.view.setRefreshing(undefined);
  assert.doesNotMatch(page.state().notices, /Refreshing/);
});

async function withResults(more: Partial<SearchHost> = {}) {
  const local = manual();
  const page = started(() => ({ local: local.searcher }), more);
  await page.type("watchdog");
  local.waiting[0](found("src/a.py", "docs/b.md"));
  await settle();
  vscode.documents.length = 0;
  return { ...page, local };
}

test("a highlighted result previews with the focus kept, and the cursor at its first line", async () => {
  const page = await withResults();
  await page.send({ type: "preview", index: 1, version: page.state().version });
  const [{ options }] = vscode.documents as Array<{
    options: { preview: boolean; preserveFocus: boolean; selection: vscode.Range };
  }>;
  assert.equal(options.preview, true);
  assert.equal(options.preserveFocus, true);
  assert.deepEqual(options.selection.start, options.selection.end);
  assert.equal(options.selection.start.line, 2);
});

/** A view of the server with one result, and copies that the test gives. */
async function withServerResult(copies: SearchHost["copies"], preview = true) {
  const remote = manual();
  const page = started(() => ({ remote: remote.searcher }), { copies, preview: () => preview });
  await page.type("watchdog");
  remote.waiting[0](found("src/a.py"));
  await settle();
  vscode.documents.length = 0;
  vscode.shown.length = 0;
  return page;
}

const COPY = { file: "/run/ish/a.py", first: 5, last: 11, note: "" };

test("a result of the server previews and opens its copy, never a path of this tree", async () => {
  const asked: unknown[] = [];
  const page = await withServerResult({
    look: async (root, result, query) => {
      asked.push(["look", root, result.path, query]);
      return COPY;
    },
    want: async (root, result, query) => {
      asked.push(["want", root, result.path, query]);
      return { ...COPY, note: "The file is too large." };
    },
  });
  await page.send({ type: "preview", index: 0, version: page.state().version });
  await page.send({ type: "open", how: "here", index: 0, version: page.state().version });
  assert.deepEqual(asked, [
    ["look", "/tree", "src/a.py", "watchdog"],
    ["want", "/tree", "src/a.py", "watchdog"],
  ]);
  const opened = vscode.documents as Array<{
    uri: { fsPath: string };
    options: { preview: boolean; selection: vscode.Range };
  }>;
  assert.deepEqual(opened.map(({ uri }) => uri.fsPath), ["/run/ish/a.py", "/run/ish/a.py"]);
  assert.deepEqual(opened.map(({ options }) => options.preview), [true, false]);
  assert.equal(opened[1].options.selection.start.line, 4);
  assert.ok(vscode.shown.includes("ish: The file is too large."));
});

test("a copy that arrives after a newer preview shows nothing", async () => {
  let arrive: (copy: typeof COPY) => void = () => undefined;
  const page = await withServerResult({
    look: () => new Promise((resolve) => (arrive = resolve)),
    want: async () => ({ ...COPY, file: "/run/ish/b.py" }),
  });
  await page.send({ type: "preview", index: 0, version: page.state().version });
  await page.send({ type: "open", how: "here", index: 0, version: page.state().version });
  arrive(COPY);
  await settle();
  assert.deepEqual(
    (vscode.documents as Array<{ uri: { fsPath: string } }>).map(({ uri }) => uri.fsPath),
    ["/run/ish/b.py"],
  );
});

test("a source that the server does not give says why", async () => {
  const fails = async () => {
    throw new Error("The server did not answer.");
  };
  const page = await withServerResult({ look: fails, want: fails });
  await page.send({ type: "preview", index: 0, version: page.state().version });
  assert.deepEqual(vscode.shown, ["ish: cannot show src/a.py: The server did not answer."]);
  await page.send({ type: "open", how: "here", index: 0, version: page.state().version });
  assert.equal(vscode.shown.at(-1), "ish: cannot open src/a.py: The server did not answer.");
  assert.equal(vscode.documents.length, 0);
});

test("ish.preview off shows no preview", async () => {
  const off = await withResults({ preview: () => false });
  await off.send({ type: "preview", index: 0, version: off.state().version });
  assert.equal(vscode.documents.length, 0);
});

test("ish.preview off lets a click open the result, also after a change of the setting", async () => {
  let preview = true;
  const page = await withResults({ preview: () => preview });
  assert.equal(page.state().clickOpens, false);
  preview = false;
  page.view.previewChanged();
  assert.equal(page.state().clickOpens, true);
  await page.send({ type: "open", how: "here", index: 1, version: page.state().version });
  const [{ options }] = vscode.documents as Array<{ options: { preview: boolean } }>;
  assert.equal(options.preview, false);
});

test("a message about an old list does nothing", async () => {
  const page = await withResults();
  await page.send({ type: "preview", index: 0, version: page.state().version - 1 });
  await page.send({ type: "open", index: 0, version: 0, text: "watchdog", how: "here" });
  assert.equal(vscode.documents.length, 0);
});

test("Enter opens for good, ctrl+Enter to the side, and ctrl+y copies path:line", async () => {
  const page = await withResults();
  const version = page.state().version;
  await page.send({ type: "open", index: 0, version, text: "watchdog", how: "here" });
  await page.send({ type: "open", index: 0, version, text: "watchdog", how: "side" });
  const options = vscode.documents.map((shown) => shown.options) as Array<Record<string, unknown>>;
  assert.deepEqual(options.map((o) => [o.preview, o.preserveFocus, o.viewColumn]), [
    [false, undefined, vscode.ViewColumn.Active],
    [false, undefined, vscode.ViewColumn.Beside],
  ]);
  await page.send({ type: "copy", index: 1, version });
  assert.equal(vscode.clipboard.at(-1), "docs/b.md:3");
});

test("Enter on a text that no search read yet searches it, and opens nothing", async () => {
  const page = await withResults();
  await page.send({ type: "open", index: 0, version: page.state().version, text: "watchdog timer", how: "here" });
  assert.equal(vscode.documents.length, 0);
  assert.equal(page.local.waiting.length, 2);
});

test("a facet narrows the list and moves the highlight to its first row", async () => {
  const page = await withResults();
  const before = page.state().version;
  await page.send({ type: "facet", name: "doc" });
  assert.deepEqual(page.state().order, [1]);
  assert.equal(page.state().selected, 1);
  assert.ok(page.state().version > before);
});

test("alt+Enter takes a query to the chat, and filters alone ask nothing", async () => {
  const page = await withResults();
  await page.send({ type: "ask", text: " why type:doc " });
  await page.send({ type: "ask", text: "type:doc" });
  assert.deepEqual(page.calls, ["ask why type:doc"]);
});

test("the switch changes the side, and a change chooses the sides again", async () => {
  let chosen = 0;
  const local = manual();
  const remote = manual();
  const page = started(() => (chosen++ === 0 ? { local: local.searcher } : { remote: remote.searcher }), {
    serverSet: async () => true,
  });
  await settle();
  assert.match(page.state().switch, /data-mode="remote"/);
  await page.type("watchdog");
  local.waiting[0](found("a.py"));
  await settle();
  await page.send({ type: "switch", mode: "remote" });
  assert.deepEqual(page.calls, ["side remote"]);
  void page.view.sideChanged();
  await settle();
  remote.waiting[0](found("there.py"));
  await settle();
  assert.equal(page.state().server, true);
  assert.match(page.state().list, /there\.py/);
});

test("Tab completes on the side a search reads", async () => {
  const local = manual();
  const page = started(() => ({ local: local.searcher }));
  await page.send({ type: "complete", text: "type:" });
  assert.deepEqual(page.posted.at(-1), {
    type: "completed",
    text: "type:",
    completion: { text: "type:code", candidates: ["code"] },
  });
});

const opened = () => vscode.documents.map((shown) => (shown.uri as { fsPath: string }).fsPath);

/** A promise that the test resolves. */
function held<T>() {
  let give: (value: T) => void = () => undefined;
  const promise = new Promise<T>((resolve) => {
    give = resolve;
  });
  return { promise, give };
}

test("a result opens under the folder of its own list, not of a newer query", async () => {
  let folder = "/a";
  const page = await withResults({ root: () => folder });
  folder = "/b";
  await page.type("another");
  const version = page.state().version;
  await page.send({ type: "preview", index: 0, version });
  await page.send({ type: "open", index: 0, version, how: "here" });
  assert.deepEqual(opened(), ["/a/src/a.py", "/a/src/a.py"]);
});

test("a change of the side asks no question, and the next search of the person asks", async () => {
  const local = manual();
  let answer: Reading = { local: local.searcher };
  const page = started(() => answer);
  await page.type("watchdog");
  local.waiting[0](found("a.py"));
  await settle();
  answer = { unchosen: true };
  void page.view.sideChanged();
  await settle();
  assert.deepEqual(page.quietly, [false, true]);
  assert.match(page.state().notices, /No side is chosen\. Press Enter to search\./);
  await page.send({ type: "open", index: -1, version: page.state().version, text: "watchdog", how: "here" });
  assert.deepEqual(page.quietly, [false, true, false]);
});

test("Tab asks no question", async () => {
  const page = started(() => ({ unchosen: true }));
  await page.send({ type: "complete", text: "type:" });
  assert.deepEqual(page.quietly, [true]);
});

test("the Refresh of the view refreshes the folder of the view", async () => {
  let folder = "/a";
  const page = await withResults({ root: () => folder });
  folder = "/outside";
  page.view.refreshIndex();
  assert.deepEqual(page.calls, ["refresh /a"]);
});

test("a reset during a search searches again with no question", async () => {
  const local = manual();
  const page = started(() => ({ local: local.searcher }));
  await page.type("watchdog");
  page.view.reset();
  await settle();
  assert.equal(local.waiting.length, 2);
  assert.deepEqual(page.quietly, [false, true]);
  local.waiting[1](found("a.py"));
  await settle();
  assert.doesNotMatch(page.state().facets, /searching/);
  assert.match(page.state().list, /a\.py/);
});

test("a reset runs the query that waits in the pause", async () => {
  const local = manual();
  const page = started(() => ({ local: local.searcher }), { debounceMs: () => 60_000 });
  await page.send({ type: "query", text: "watchdog" });
  page.view.reset();
  await settle();
  assert.equal(local.waiting.length, 1);
  page.view.dispose();
});

test("an older answer about the switch never replaces a newer one", async () => {
  const answers = [held<{ local: boolean; remote: boolean }>(), held<{ local: boolean; remote: boolean }>()];
  let asked = 0;
  const page = started(() => ({}), {
    reads: () => answers[asked++].promise,
    serverSet: async () => true,
  });
  void page.view.sideChanged();
  await settle();
  answers[1].give({ local: false, remote: true });
  await settle();
  answers[0].give({ local: true, remote: false });
  await settle();
  assert.equal(page.state().server, true);
});

test("an answer about the switch never replaces the sides of a later search", async () => {
  const reads = held<{ local: boolean; remote: boolean }>();
  const remote = manual();
  const page = started(() => ({ remote: remote.searcher }), {
    reads: () => reads.promise,
    serverSet: async () => true,
  });
  await page.type("watchdog");
  reads.give({ local: true, remote: false });
  await settle();
  assert.equal(page.state().server, true);
  assert.match(page.state().switch, /data-mode="remote" aria-pressed="true"/);
});

test("ctrl+y with no result says that there is none", async () => {
  const page = started(() => ({}));
  vscode.shown.length = 0;
  await page.send({ type: "copy", index: -1, version: page.state().version });
  assert.deepEqual(vscode.shown, ["ish: no result to copy"]);
});

test("a copy says the place on the page, and nothing in the status bar", async () => {
  const page = await withResults();
  vscode.shown.length = 0;
  await page.send({ type: "copy", index: 1, version: page.state().version });
  assert.deepEqual(page.posted.at(-1), { type: "toast", text: "Copied docs/b.md:3" });
  assert.deepEqual(vscode.shown, []);
});

test("ask about this puts the place and the query in the chat, for a row of the list in view alone", async () => {
  const page = await withResults();
  const version = page.state().version;
  assert.match(page.state().list, /data-action="askAbout"/);
  await page.send({ type: "askAbout", index: 1, version: version - 1 });
  assert.deepEqual(page.calls.filter((call) => call.startsWith("draft")), []);
  await page.send({ type: "askAbout", index: 1, version });
  assert.deepEqual(page.calls.filter((call) => call.startsWith("draft")), ["draft About f in docs/b.md:3-9: watchdog"]);
});

test("the menu of a row opens it, opens it to the side, and copies its place", async () => {
  const page = await withResults();
  const version = page.state().version;
  page.view.runRow("open", { index: 0, version });
  await settle();
  page.view.runRow("openSide", { index: 0, version });
  page.view.runRow("copyPlace", { index: 0, version });
  await settle();
  const options = vscode.documents.map((shown) => shown.options) as Array<Record<string, unknown>>;
  assert.deepEqual(options.map((o) => o.viewColumn), [vscode.ViewColumn.Active, vscode.ViewColumn.Beside]);
  assert.equal(vscode.clipboard.at(-1), "src/a.py:3");
});

test("the keymap reaches the page once it listens, and each change after", () => {
  const { view, posted, receive } = started(() => ({}));
  const keymaps = () => posted.filter((message) => message.type === "keymap").map((m) => m.keymap);
  assert.deepEqual(keymaps(), ["standard"]);
  view.setKeymap("vim");
  assert.deepEqual(keymaps(), ["standard", "vim"]);
  receive({ type: "ready" });
  assert.deepEqual(keymaps(), ["standard", "vim", "vim"]);
});

test("the page learns whether the keymap is known, at the start and with each change", () => {
  const { view, posted, receive } = started(() => ({}));
  const known = () => posted.filter((message) => message.type === "keymap").map((m) => m.known);
  assert.deepEqual(known(), [false]);
  view.setKnown(true);
  assert.deepEqual(known(), [false, true]);
  receive({ type: "ready" });
  assert.deepEqual(known(), [false, true, true]);
});

test("J and K scroll the editor in view half its height, within the file", () => {
  const { receive } = started(() => ({}));
  const revealed: number[] = [];
  const editor = (top: number) => ({
    visibleRanges: [{ start: { line: top }, end: { line: top + 20 } }],
    document: { lineCount: 100 },
    revealRange: (range: { start: { line: number } }) => revealed.push(range.start.line),
  });
  const window = vscode.window as unknown as { activeTextEditor?: unknown };
  window.activeTextEditor = undefined;
  receive({ type: "scroll", step: 1 });
  window.activeTextEditor = editor(30);
  receive({ type: "scroll", step: 1 });
  receive({ type: "scroll", step: -1 });
  window.activeTextEditor = editor(95);
  receive({ type: "scroll", step: 1 });
  window.activeTextEditor = undefined;
  assert.deepEqual(revealed, [40, 20, 99]);
});

test("the view reads the folder of its search", () => {
  const { view } = started(() => ({}));
  assert.equal(typeof view.folder(), "string");
});

test("a search with ish missing offers a button, and the button asks for the install", async () => {
  const page = started(() => ({ refused: "ish is not installed.", missing: true }));
  await page.type("reset");
  assert.match(page.state().notices, /ish is not installed\.<button [^>]*data-action="install">Install ish<\/button>/);
  assert.deepEqual(page.calls, []);
  await page.send({ type: "install" });
  assert.deepEqual(page.calls, ["install"]);
});

const RETRY = '<button type="button" class="act" data-action="retry">Try again</button>';

test("a refusal of another kind has the button that tries again, below the reason and the step", async () => {
  const page = started(() => ({ refused: "no server answers", step: "Restart it." }));
  await page.type("reset");
  assert.equal(
    page.state().notices,
    `<div class="notice error">no server answers<div class="step">Restart it.</div>${RETRY}</div>`,
  );
});

test("a press on Try again after a refusal asks the server again, once, and says so", async () => {
  const answers: Array<(reading: Reading) => void> = [];
  const local = manual();
  const page = started(() => ({}), {
    choose: () => new Promise((resolve) => void answers.push(resolve)),
    serverSet: async () => answers.length > 2,
  });
  await page.type("reset");
  answers[0]({ refused: "no server answers" });
  await settle();
  assert.deepEqual(page.calls, []);
  page.receive({ type: "retry" });
  await page.send({ type: "retry" });
  assert.deepEqual(page.calls, ["ask again"]);
  assert.equal(answers.length, 2);
  assert.equal(page.state().notices, '<div class="notice info">Trying again…</div>');
  assert.match(page.state().facets, /searching…/);
  // A letter in the meantime starts a new search, which waits for the same answer.
  await page.type("reset b");
  assert.equal(page.state().notices, '<div class="notice info">Trying again…</div>');
  const count = page.posted.length;
  await page.send({ type: "retry" });
  assert.equal(page.posted.length, count, "a further press starts nothing");
  assert.deepEqual(page.calls, ["ask again"]);
  assert.equal(answers.length, 2);
  answers[1]({ refused: "still no server" });
  await settle();
  assert.equal(page.state().notices, `<div class="notice error">still no server${RETRY}</div>`);
  // A letter after a refusal tries nothing again, and the reason stays until the answer.
  await page.type("reset c");
  assert.match(page.state().notices, /still no server/);
  assert.deepEqual(page.calls, ["ask again"]);
  answers[2]({ refused: "still no server" });
  await settle();
  await page.send({ type: "retry" });
  assert.deepEqual(page.calls, ["ask again", "ask again"]);
  answers[3]({ remote: local.searcher });
  await settle();
  local.waiting[0](found("a.py"));
  await settle();
  assert.match(page.state().list, /a\.py/);
  assert.equal(page.state().notices, "");
  assert.match(page.state().switch, /data-mode="remote"/, "the switch shows with a server that answers");
});

test("a refusal that another press cannot change has no Try again", async () => {
  const missing = started(() => ({ refused: "ish is not installed", missing: true }));
  await missing.type("reset");
  assert.doesNotMatch(missing.state().notices, /Try again/);
  assert.equal(missing.state().notices.match(/<button/g)?.length, 1);
  const nowhere = started(() => ({}), { root: () => undefined });
  await nowhere.type("reset");
  assert.doesNotMatch(nowhere.state().notices, /<button/);
});

test("a refusal says what helps, on a line of its own", async () => {
  const page = started(() => ({ refused: "no server answers", step: "Restart the server, then search again." }));
  await page.type("reset");
  assert.match(
    page.state().notices,
    /notice error">no server answers<div class="step">Restart the server, then search again\.<\/div>/,
  );
});

const TYPING: Found = { lines: [], entries: [], typing: true, nothing: { text: "No type has the name c.", step: "" } };

test("a search with no result shows the reason of the server and the step", async () => {
  const local = manual();
  const page = started(() => ({ local: local.searcher }));
  await page.type("walrus type:x");
  local.waiting[0]({ lines: [], nothing: { text: "No type has the name x.", step: "Press Tab after type:." } });
  await settle();
  assert.match(page.state().notices, /No type has the name x\.<div class="step">Press Tab after type:\.<\/div>/);
});

test("a half-typed filter word keeps the results, and Enter searches with it", async () => {
  const page = await withResults();
  const before = page.state();
  await page.type("watchdog type:c");
  page.local.waiting[1](TYPING);
  await settle();
  const kept = page.state();
  assert.equal(kept.list, before.list);
  assert.equal(kept.version, before.version);
  assert.equal(kept.notices, "");
  assert.doesNotMatch(kept.facets, /searching/);
  // Enter opens no result of the older query, and asks for no more letters.
  await page.send({ type: "open", index: 0, version: kept.version, text: "watchdog type:c", how: "here" });
  assert.equal(vscode.documents.length, 0);
  page.local.waiting[2](TYPING);
  await settle();
  assert.match(page.state().notices, /No type has the name c\./);
  assert.equal(page.state().list, "");
});

/** A view that keeps the results of "watchdog" while its field holds "watchdog type:c". */
async function withKeptRows() {
  const page = await withResults();
  await page.type("watchdog type:c");
  page.local.waiting[1](TYPING);
  await settle();
  vscode.documents.length = 0;
  return page;
}

test("a double click on a row that a half-typed word keeps opens it", async () => {
  const page = await withKeptRows();
  const { version, list } = page.state();
  await page.send({ type: "open", how: "here", index: 1, version });
  assert.deepEqual(opened(), ["/tree/docs/b.md"]);
  assert.equal(page.local.waiting.length, 2);
  assert.equal(page.state().list, list);
});

test("Enter opens a kept row that the person moved to, and a letter after the move searches", async () => {
  const page = await withKeptRows();
  const { version } = page.state();
  const enter = (text: string) => page.send({ type: "open", how: "here", index: 1, version, text });
  await page.send({ type: "preview", index: 1, version });
  vscode.documents.length = 0;
  await enter("watchdog type:c");
  assert.deepEqual(opened(), ["/tree/docs/b.md"]);
  assert.equal(page.local.waiting.length, 2);
  await page.type("watchdog type:co");
  page.local.waiting[2](TYPING);
  await settle();
  vscode.documents.length = 0;
  await enter("watchdog type:co");
  assert.deepEqual(opened(), []);
  assert.equal(page.local.waiting.length, 4);
});

test("a type pressed after a move leaves Enter to search the text", async () => {
  const page = await withKeptRows();
  await page.send({ type: "preview", index: 1, version: page.state().version });
  await page.send({ type: "facet", name: "code" });
  vscode.documents.length = 0;
  await page.send({ type: "open", how: "here", index: 0, version: page.state().version, text: "watchdog type:c" });
  assert.deepEqual(opened(), []);
  assert.equal(page.local.waiting.length, 3);
});

test("Enter while the search of a half-typed word runs asks for its answer", async () => {
  const page = await withResults();
  await page.type("watchdog type:c");
  await page.send({ type: "open", how: "here", index: 0, version: page.state().version, text: "watchdog type:c" });
  page.local.waiting[1](TYPING);
  await settle();
  assert.equal(page.local.waiting.length, 2);
  assert.deepEqual(opened(), []);
  assert.match(page.state().notices, /No type has the name c\./);
  assert.equal(page.state().list, "");
});

test("a half-typed word as the first thing in the field keeps the prompt", async () => {
  const local = manual();
  const page = started(() => ({ local: local.searcher }));
  await page.type("type:");
  local.waiting[0](TYPING);
  await settle();
  assert.match(page.state().notices, /Type what the code does/);
});

test("a search sends the space at the end, which says that a filter word is whole", async () => {
  const asked: string[] = [];
  const searcher: Searcher = {
    search: async (query) => {
      asked.push(query);
      return found("a.py");
    },
    complete: async (text) => ({ text, candidates: [] }),
  };
  const page = started(() => ({ local: searcher }));
  await page.type("  watchdog type:c ");
  assert.deepEqual(asked, ["watchdog type:c "]);
});

test("a tree with no index shows the text of the server and a button that builds the index", async () => {
  const local = manual();
  const page = started(() => ({ local: local.searcher }), { hasIndex: async () => false });
  await page.type("watchdog");
  local.failures[0](new Error("ish has no index of /tree."));
  await settle();
  assert.match(page.state().notices, /ish has no index of \/tree\.<button [^>]*data-action="build">Build the index</);
  assert.doesNotMatch(page.state().notices, /Try again/);
  await page.send({ type: "build" });
  assert.deepEqual(page.calls, ["refresh /tree"]);
  // The build runs, so its step shows and the button does not.
  page.view.setRefreshing("embedding 3 of 9 chunks");
  assert.doesNotMatch(page.state().notices, /data-action="build"/);
  // The index is there, so the query runs again, with no question.
  page.view.setRefreshing(undefined);
  await settle();
  assert.equal(local.waiting.length, 2);
  assert.deepEqual(page.quietly, [false, true]);
});

/** A view of a tree with no index, after a press on "Build the index". *reading* gives its sides. */
async function building(reading: (local: Searcher) => Reading = (local) => ({ local })) {
  const local = manual();
  let asked = 0;
  const page = started(() => (asked++ === 0 ? { local: local.searcher } : reading(local.searcher)), {
    hasIndex: async () => false,
  });
  await page.type("watchdog");
  local.failures[0](new Error("ish has no index of /tree."));
  await settle();
  await page.send({ type: "build" });
  page.view.reset();
  return { ...page, local };
}

test("a build that ends before its first step was seen searches again", async () => {
  const page = await building();
  page.view.refreshEnded("/other", undefined);
  await settle();
  assert.equal(page.local.waiting.length, 1, "the build of another tree");
  page.view.refreshEnded("/tree", undefined);
  page.view.setRefreshing(undefined);
  await settle();
  assert.deepEqual(page.quietly, [false, true]);
  page.local.waiting[1](found("a.py"));
  await settle();
  assert.match(page.state().list, /a\.py/);
  assert.equal(page.state().notices, "");
  // The search starts a refresh of its own, and the end of that one searches no more.
  page.view.refreshEnded("/tree", undefined);
  await settle();
  assert.equal(page.local.waiting.length, 2);
});

test("a build with a step searches once when it ends", async () => {
  const page = await building();
  page.view.setRefreshing("embedding 3 of 9 chunks");
  page.view.refreshEnded("/tree", undefined);
  page.view.setRefreshing(undefined);
  await settle();
  assert.equal(page.local.waiting.length, 2);
});

test("a build that is refused shows its reason and keeps its button", async () => {
  const page = await building(() => ({ unchosen: true }));
  page.view.refreshEnded("/tree", "ish cannot start its daemon: <no disk>");
  await settle();
  const pane = /notice error">ish cannot start its daemon: &lt;no disk&gt;<button [^>]*data-action="build">Build the index</;
  assert.match(page.state().notices, pane);
  assert.doesNotMatch(page.state().notices, /No side is chosen/);
  assert.doesNotMatch(page.state().facets, /searching/);
  // The button works again, and an end with no reason keeps what the pane says.
  await page.send({ type: "build" });
  assert.deepEqual(page.calls, ["refresh /tree", "refresh /tree"]);
  page.view.refreshEnded("/tree", undefined);
  await settle();
  assert.match(page.state().notices, pane);
});

test("a build that fails after a step shows its reason", async () => {
  const page = await building(() => ({ unchosen: true }));
  page.view.setRefreshing("reading 3 of 9 files");
  page.view.refreshEnded("/tree", "cannot reach the embedder");
  page.view.setRefreshing(undefined);
  await settle();
  assert.match(page.state().notices, /cannot reach the embedder<button [^>]*data-action="build"/);
});

test("a refresh that no button of the view asked for searches nothing again", async () => {
  const page = await withResults();
  page.view.refreshEnded("/tree", "ish cannot start its daemon.");
  await settle();
  assert.equal(page.local.waiting.length, 1);
  assert.equal(page.state().notices, "");
});

test("a failure and the results of the other side wait for no answer about the index", async () => {
  const local = manual();
  const remote = manual();
  const indexed = held<boolean>();
  const page = started(() => ({ local: local.searcher, remote: remote.searcher }), { hasIndex: () => indexed.promise });
  await page.type("watchdog");
  local.failures[0](new Error("the server gave no answer in 60 s"));
  remote.waiting[0](found("there.py"));
  await settle();
  assert.match(page.state().list, /there\.py/);
  assert.doesNotMatch(page.state().facets, /searching/);
  assert.match(page.state().notices, /no answer in 60 s<button [^>]*data-action="retry">Try again</);
  indexed.give(false);
  await settle();
  assert.match(page.state().notices, /no answer in 60 s<button [^>]*data-action="build">Build the index</);
});

test("a change of the side ends with its search, and not with an answer about the index", async () => {
  const searcher: Searcher = {
    search: async () => {
      throw new Error("the server gave no answer");
    },
    complete: async (text) => ({ text, candidates: [] }),
  };
  const page = started(() => ({ local: searcher }), { hasIndex: () => new Promise(() => undefined) });
  await page.type("watchdog");
  let ended = false;
  void page.view.sideChanged().then(() => (ended = true));
  await settle();
  assert.ok(ended);
});

test("a late answer about the index changes no button of a newer search", async () => {
  const local = manual();
  const indexed = held<boolean>();
  const page = started(() => ({ local: local.searcher }), { hasIndex: () => indexed.promise });
  await page.type("one");
  local.failures[0](new Error("first"));
  await settle();
  await page.type("two");
  local.waiting[1](found("a.py"));
  await settle();
  const { version, notices } = page.state();
  indexed.give(false);
  await settle();
  assert.deepEqual([page.state().version, page.state().notices], [version, notices]);
});

test("a search that failed shows its reason and runs again", async () => {
  const local = manual();
  const page = started(() => ({ local: local.searcher }), {
    hasIndex: async () => {
      throw new Error("the server stopped");
    },
  });
  await page.type("watchdog");
  local.failures[0](new Error("cannot reach the model"));
  await settle();
  assert.match(page.state().notices, /cannot reach the model<button [^>]*data-action="retry">Try again</);
  page.view.setRefreshing("reading");
  page.view.setRefreshing(undefined);
  await settle();
  assert.equal(local.waiting.length, 1, "a refresh repeats no other failure");
  await page.send({ type: "retry" });
  await page.send({ type: "retry" });
  assert.equal(local.waiting.length, 2, "a second press starts no second search");
  assert.match(page.state().notices, /Trying again…/);
  assert.deepEqual(page.calls, [], "the side was chosen, so only the search runs again");
  local.waiting[1](found("a.py"));
  await settle();
  assert.match(page.state().list, /a\.py/);
});

test("two failures have one button that tries again", async () => {
  const local = manual();
  const remote = manual();
  const page = started(() => ({ local: local.searcher, remote: remote.searcher }));
  await page.type("watchdog");
  local.failures[0](new Error("one"));
  remote.failures[0](new Error("two"));
  await settle();
  assert.equal(page.state().notices.match(/Try again/g)?.length, 1);
});

/** The searches that a view keeps, as the state of the workspace holds them. */
function recents(...kept: string[]) {
  const store = { kept, host: {} as Partial<SearchHost> };
  store.host = {
    recent: () => store.kept,
    keepRecent: (queries) => {
      store.kept = [...queries];
    },
  };
  return store;
}

test("an empty query shows the last searches, and a search hides them", async () => {
  const store = recents("reset cause");
  const page = await withResults(store.host);
  assert.equal(page.state().recent, "");
  await page.type("");
  assert.match(page.state().recent, /data-again="reset cause"/);
  assert.match(page.state().notices, /Type what the code does/);
});

test("a search is kept when the person uses a result of it, not at each pause", async () => {
  const store = recents();
  const page = await withResults(store.host);
  assert.deepEqual(store.kept, []);
  await page.send({ type: "preview", index: 1, version: page.state().version });
  assert.deepEqual(store.kept, ["watchdog"]);
  for (const [query, message] of [
    ["one", { type: "open", how: "here" }], ["two", { type: "copy" }], ["three", { type: "askAbout" }],
  ] as const) {
    await page.type(query);
    page.local.waiting.at(-1)?.(found("src/a.py"));
    await settle();
    await page.send({ index: 0, version: page.state().version, ...message });
    assert.equal(store.kept[0], query);
  }
  await page.send({ type: "ask", text: "why does it reset" });
  assert.equal(store.kept[0], "why does it reset");
});

test("a kept search runs again at once, and goes away on request", async () => {
  const store = recents("reset cause", "watchdog");
  const local = manual();
  const page = started(() => ({ local: local.searcher }), { ...store.host, debounceMs: () => 60_000 });
  await page.send({ type: "forget", text: "watchdog" });
  assert.deepEqual(store.kept, ["reset cause"]);
  assert.doesNotMatch(page.state().recent, /watchdog/);
  await page.send({ type: "again", text: "reset cause" });
  assert.equal(local.waiting.length, 1);
  local.waiting[0](found("a.py"));
  await settle();
  // The page of a view that opens again gets the text of the field.
  page.receive({ type: "ready" });
  assert.equal(page.posted.filter((message) => message.type === "fill").at(-1)?.text, "reset cause");
});

test("a cleared query looks as an empty one at once, and the search that runs draws nothing", async () => {
  const store = recents("reset cause");
  const page = await withResults(store.host);
  page.receive({ type: "again", text: "slow" });
  await settle();
  assert.match(page.state().facets, /searching…/);
  await page.send({ type: "clear" });
  const cleared = page.state();
  assert.equal(cleared.list, "");
  assert.equal(cleared.facets, "");
  assert.match(cleared.notices, /Type what the code does/);
  assert.match(cleared.recent, /data-again="reset cause"/);
  const count = page.posted.length;
  page.local.waiting[1](found("late.py"));
  await settle();
  assert.equal(page.posted.length, count);
  assert.equal(page.local.waiting.length, 2);
  // A page that opens again starts with the empty field.
  page.receive({ type: "ready" });
  assert.equal(page.posted.filter((message) => message.type === "fill").at(-1)?.text, "");
});

test("a cleared query is kept when its results are in view, and else not", async () => {
  const store = recents();
  const page = await withResults(store.host);
  await page.send({ type: "clear" });
  assert.deepEqual(store.kept, ["watchdog"]);
  assert.match(page.state().recent, /data-again="watchdog"/);
  // No result, a search that runs, and a text that waits for its search.
  await page.type("walrus");
  page.local.waiting[1]({ lines: [] });
  await settle();
  await page.send({ type: "clear" });
  await page.type("one");
  page.local.waiting[2](found("a.py"));
  await settle();
  await page.type("one two");
  await page.send({ type: "clear" });
  assert.deepEqual(store.kept, ["watchdog"]);
});

test("a text that is cleared in the pause before its search starts none", async () => {
  const store = recents();
  const local = manual();
  const page = started(() => ({ local: local.searcher }), { ...store.host, debounceMs: () => 20 });
  await page.send({ type: "again", text: "one" });
  local.waiting[0](found("a.py"));
  await settle();
  page.receive({ type: "query", text: "one two" });
  await page.send({ type: "clear" });
  await new Promise((resolve) => setTimeout(resolve, 40));
  assert.equal(local.waiting.length, 1);
  assert.deepEqual(store.kept, []);
});

test("the pressed facet goes back to All", async () => {
  const page = await withResults();
  await page.send({ type: "facet", name: "doc" });
  await page.send({ type: "facet", name: "doc" });
  assert.deepEqual(page.state().order, [0, 1]);
  assert.match(page.state().facets, /data-facet="" aria-pressed="true"/);
});

test("Both sets the automatic side, and says so when a tree has one side alone", async () => {
  let changes = true;
  let reads = { local: true, remote: false };
  const page = started(() => ({}), {
    serverSet: async () => true,
    reads: async () => reads,
    setSide: async (mode) => {
      page.calls.push(`side ${mode}`);
      return changes;
    },
  });
  await settle();
  const toasts = () => page.posted.filter((message) => message.type === "toast").map((message) => message.text);
  const alone = (side: string) => `Both is set, and only ${side} answers for this tree`;
  // The view still holds the side that it read before the click.
  reads = { local: false, remote: true };
  await page.send({ type: "switch", mode: "auto" });
  assert.deepEqual(page.calls, ["side auto"]);
  assert.deepEqual(toasts(), [alone("the server")]);
  changes = false;
  await page.send({ type: "switch", mode: "auto" });
  assert.deepEqual(toasts(), [alone("the server"), alone("the server")]);
  reads = { local: true, remote: true };
  await page.send({ type: "switch", mode: "auto" });
  await page.send({ type: "switch", mode: "local" });
  assert.equal(toasts().length, 2);
  await page.send({ type: "switch", mode: "elsewhere" });
  assert.equal(page.calls.length, 4);
});

test("a click on another side drops the message of the click on Both", async () => {
  const reads = [held<{ local: boolean; remote: boolean }>(), held<{ local: boolean; remote: boolean }>()];
  let asked = 0;
  const page = started(() => ({}), { serverSet: async () => true, reads: () => reads[asked++].promise });
  reads[0].give({ local: true, remote: false });
  await settle();
  await page.send({ type: "switch", mode: "auto" });
  await page.send({ type: "switch", mode: "remote" });
  reads[1].give({ local: true, remote: false });
  await settle();
  assert.deepEqual(page.posted.filter((message) => message.type === "toast"), []);
});
