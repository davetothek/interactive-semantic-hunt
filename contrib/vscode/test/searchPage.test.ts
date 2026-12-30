// The rules of a row, a group, a facet, and a key of the Search view,
// and the script of its page, run against stand-ins for the page.

import * as assert from "node:assert/strict";
import { test } from "node:test";
import * as vm from "node:vm";

import { canvas, deleting, measuring, pageScript } from "./page_script";
import { pythonDict } from "./python_words";

import {
  type Entry,
  FACET_LABELS,
  facetsHtml,
  facetsOf,
  groupsOf,
  KEY_BAR,
  listHtml,
  noticesHtml,
  optionsHtml,
  orderOf,
  recentHtml,
  searchKey,
  searchPage,
  switchHtml,
  TEXT_TAGS,
  tagOf,
} from "../src/searchPage";
import { escapeHtml } from "../src/html";
import type { Result } from "../src/results";

test("a row has the tag that the picker of the terminal gives its kind", () => {
  assert.deepEqual(TEXT_TAGS, pythonDict("results.py", "TEXT_TAGS"));
  assert.equal(tagOf("async_method"), "mth");
  assert.equal(tagOf("widget"), "wid");
});

test("a facet has the label that the window gives its type", () => {
  assert.deepEqual(FACET_LABELS, pythonDict("gui/search.py", "FACET_LABELS"));
});

function entry(path: string, type: string | undefined, more: Partial<Result> = {}, onServer = false): Entry {
  return {
    result: { score: 0.5, path, kind: "function", symbol: "f", type, startLine: 3, endLine: 9, ...more },
    onServer,
  };
}

const LISTING = [
  entry("src/a.py", "code"),
  entry("docs/b.md", "doc", { kind: "section", symbol: "Guide > Chunks" }),
  entry("src/a.py", "code"),
  entry("src/a.py", "spec", {}, true),
  entry("tests/t.py", "test"),
];

test("the facets count each type, the built-in ones first", () => {
  assert.deepEqual(facetsOf(LISTING), [
    ["code", 2],
    ["test", 1],
    ["doc", 1],
    ["spec", 1],
  ]);
  const html = facetsHtml(LISTING, "doc", "38 ms");
  assert.match(html, /data-facet="" aria-pressed="false">All 5</);
  assert.match(html, /data-facet="doc" aria-pressed="true">Docs 1</);
  assert.match(html, />Spec 1</);
  assert.match(html, /38 ms/);
});

test("a listing with no type, as of an older server, has no facet", () => {
  assert.equal(facetsHtml([entry("a", undefined)], "", ""), "");
  assert.equal(facetsHtml([entry("a", undefined)], "", "5 ms"), '<span class="time">5 ms</span>');
});

test("a file groups at its best result, and each side keeps its own groups", () => {
  assert.deepEqual(
    groupsOf(LISTING).map((group) => [group.path, group.onServer, group.members]),
    [
      ["src/a.py", false, [0, 2]],
      ["docs/b.md", false, [1]],
      ["src/a.py", true, [3]],
      ["tests/t.py", false, [4]],
    ],
  );
  assert.deepEqual(orderOf(LISTING), [0, 2, 1, 3, 4]);
  assert.deepEqual(orderOf(LISTING, "code"), [0, 2]);
});

test("a row shows the tag, the name, the lines, and the score as a width", () => {
  const html = listHtml(LISTING, "", 1);
  assert.match(html, /<span class="kind">sec<\/span><span class="name prose">Chunks</);
  assert.match(html, /<span class="lines">3–9<\/span>/);
  assert.match(html, /aria-label="Score 0.50"/);
  assert.match(html, /class="fill" width="19"/);
  assert.match(html, /id="r1" role="option" data-index="1" aria-selected="true"/);
  assert.match(html, /<span class="folder"><bdi>src\/<\/bdi><\/span><span class="file">a.py</);
  assert.match(html, /<span class="count">2</);
  assert.match(html, /class="row server"/);
  assert.match(html, /<span class="from">server</);
  // The policy of the page allows no inline style.
  assert.ok(!html.includes("style="));
});

test("the tip of a row says when it opens as a web page", () => {
  const page = "https://wiki.example.com/pages/viewpage.action?pageId=12345";
  const html = listHtml([entry("wiki/a.md", "doc", { summary: "Kick it.", page })], "", 0);
  assert.ok(html.includes("— Kick it.\nEnter opens the web page\""));
});

test("the tip of a row holds the credit of its source below its text", () => {
  const html = listHtml([entry("wiki/a.md", "doc", { summary: "Kick it.", credit: "Example Wiki" })], "", 0);
  assert.match(html, /title="[^"]* — Kick it.\nCredit: Example Wiki"/);
  assert.ok(!listHtml(LISTING, "", 1).includes("redit"));
});

test("a result with a place shows the place", () => {
  const html = listHtml(
    [entry("a.pdf", "doc", { startLine: undefined, endLine: undefined, place: "pages 3–4" })],
    "",
    0,
  );
  assert.match(html, /<span class="lines">pages 3–4</);
});

test("each text of a server is escaped", () => {
  const bad = '"><img src=x onerror=alert(1)>';
  const hostile = entry(bad, bad, {
    symbol: bad, kind: bad, summary: bad, place: bad, credit: bad, startLine: undefined,
  });
  const html = listHtml([hostile], "", 0) + facetsHtml([hostile], "", bad) + optionsHtml([bad], 0, escapeHtml);
  assert.ok(!html.includes("<img"));
});

test("the switch shows only when a server is set, with the side pressed", () => {
  assert.equal(switchHtml({ local: true, remote: false }, false), "");
  const html = switchHtml({ local: false, remote: true }, true);
  assert.match(html, /data-mode="local" aria-pressed="false" title="Search this machine">This machine</);
  assert.match(html, /data-mode="remote" aria-pressed="true" title="Search the server">The server</);
  assert.match(html, /data-mode="auto" aria-pressed="false" title="[^"]*A search reads both\.[^"]*">Both</);
});

test("the switch presses one part: Both for a search of both sides", () => {
  const pressed = (local: boolean, remote: boolean) =>
    [...switchHtml({ local, remote }, true).matchAll(/data-mode="(\w+)" aria-pressed="true"/g)].map(([, mode]) => mode);
  assert.deepEqual(pressed(true, true), ["auto"]);
  assert.deepEqual(pressed(true, false), ["local"]);
  assert.deepEqual(pressed(false, true), ["remote"]);
  assert.deepEqual(pressed(false, false), []);
});

test("an empty list says the reason, and the step below it", () => {
  const html = noticesHtml([{ text: "No results for <a>.", level: "info", step: "Remove type:x to search all." }]);
  assert.equal(
    html,
    '<div class="notice info">No results for &lt;a&gt;.<div class="step">Remove type:x to search all.</div></div>',
  );
  assert.ok(!noticesHtml([{ text: "None.", level: "info", step: "" }]).includes("step"));
});

test("a notice has the button that helps", () => {
  const button = (action: "install" | "build" | "retry") =>
    /<button type="button" class="act" data-action="(\w+)">([^<]+)<\/button>/
      .exec(noticesHtml([{ text: "a", level: "error", action }]))?.slice(1);
  assert.deepEqual(button("install"), ["install", "Install ish"]);
  assert.deepEqual(button("build"), ["build", "Build the index"]);
  assert.deepEqual(button("retry"), ["retry", "Try again"]);
});

test("the last searches show as buttons, each with a button that removes it", () => {
  assert.equal(recentHtml([]), "");
  const html = recentHtml(["reset cause", 'a "b" <c>']);
  assert.match(html, /^<h2 id="recent-title">Recent searches<\/h2><ul aria-labelledby="recent-title">/);
  assert.match(html, /<button type="button" class="again" data-again="reset cause" title="reset cause">reset cause<\/button>/);
  assert.match(html, /<button type="button" class="forget" data-forget="a &quot;b&quot; &lt;c&gt;" /);
  assert.match(html, /title="Remove from the list" aria-label="Remove reset cause from the list"/);
  assert.ok(!html.includes("<c>"));
});

test("the key bar has the shared keys in the order of every screen", () => {
  assert.deepEqual(KEY_BAR.map(([, label]) => label), ["open", "copy", "ask", "complete", "keys"]);
});

test("each key of the view does one thing", () => {
  const press = (key: string, more = {}, listed = false, help = false) =>
    searchKey({ key, ...more }, listed, help);
  assert.equal(press("ArrowDown"), "down");
  assert.equal(press("n", { ctrlKey: true }), "down");
  assert.equal(press("p", { ctrlKey: true }), "up");
  assert.equal(press("Enter"), "open");
  assert.equal(press("Enter", { ctrlKey: true }), "side");
  assert.equal(press("Enter", { metaKey: true }), "side");
  assert.equal(press("Enter", { altKey: true }), "ask");
  assert.equal(press("Enter", { shiftKey: true }), undefined);
  assert.equal(press("y", { ctrlKey: true }), "copy");
  assert.equal(press("y"), undefined);
  assert.equal(press("Tab"), "complete");
  assert.equal(press("Tab", { shiftKey: true }), undefined);
  assert.equal(press("F1"), "keys");
  assert.equal(press("F1", {}, false, true), "closeKeys");
  assert.equal(press("Escape"), undefined);
  assert.equal(press("Escape", {}, true), "closeList");
  assert.equal(press("ArrowDown", {}, true), "next");
  assert.equal(press("ArrowUp", {}, true), "previous");
  assert.equal(press("Enter", {}, true), "take");
  assert.equal(press("Tab", {}, true), "take");
  assert.equal(press("Enter", { isComposing: true }), undefined);
});

test("Escape clears a query, once no list and no key card is open", () => {
  const press = (more = {}, listed = false, help = false, written = true) =>
    searchKey({ key: "Escape", ...more }, listed, help, written);
  assert.equal(press(), "clear");
  assert.equal(press({}, true), "closeList");
  assert.equal(press({}, false, true), "closeKeys");
  assert.equal(press({}, false, false, false), undefined);
  // The end of a composition, a key that stays down, and another shortcut.
  for (const more of [{ isComposing: true }, { repeat: true }, { shiftKey: true }, { ctrlKey: true }, { altKey: true }]) {
    assert.equal(press(more), undefined, JSON.stringify(more));
  }
});

interface Element {
  value: string;
  hidden: boolean;
  innerHTML: string;
  textContent: string;
  selectionStart: number;
  scrollTop: number;
  dataset: Record<string, string>;
  attributes: Record<string, string>;
  classes: Set<string>;
  classList: { toggle(name: string, on: boolean): void };
  listeners: Map<string, (event: unknown) => void>;
  addEventListener(name: string, listener: (event: unknown) => void): void;
  focus(): void;
  setSelectionRange(start: number): void;
  setAttribute(name: string, value: string): void;
  scrollIntoView(): void;
  querySelector(): null;
}

function element(): Element {
  const classes = new Set<string>();
  const made: Element = {
    value: "",
    hidden: false,
    innerHTML: "",
    textContent: "",
    selectionStart: 0,
    scrollTop: 0,
    dataset: {},
    attributes: {},
    classes,
    classList: { toggle: (name, on) => void (on ? classes.add(name) : classes.delete(name)) },
    listeners: new Map(),
    addEventListener: (name, listener) => made.listeners.set(name, listener),
    focus: () => undefined,
    setSelectionRange: (start) => {
      made.selectionStart = start;
    },
    setAttribute: (name, value) => {
      made.attributes[name] = value;
    },
    scrollIntoView: () => undefined,
    querySelector: () => null,
  };
  return made;
}

/** The page, started, with the keys, the replies, and what it sends. */
function started() {
  const script = pageScript(searchPage("n"), "n");
  const elements = new Map<string, Element>();
  const get = (id: string) => {
    if (!elements.has(id)) {
      elements.set(id, element());
    }
    return elements.get(id) as Element;
  };
  get("help").hidden = true;
  const body = element();
  const listeners = new Map<string, (event: unknown) => void>();
  const window = new Map<string, (event: unknown) => void>();
  const sent: Array<Record<string, unknown>> = [];
  const timers: Array<{ run: () => void; after: number }> = [];
  let resize: () => void = () => undefined;
  vm.runInNewContext(script, {
    setTimeout: (run: () => void, after: number) => timers.push({ run, after }),
    clearTimeout: () => undefined,
    ...measuring((run) => (resize = run)),
    acquireVsCodeApi: () => ({
      postMessage: (message: Record<string, unknown>) => sent.push(JSON.parse(JSON.stringify(message))),
    }),
    document: {
      getElementById: get,
      createElement: canvas,
      hasFocus: () => true,
      execCommand: deleting(() => get("query")),
      body,
      addEventListener: (name: string, listener: (event: unknown) => void) => listeners.set(name, listener),
    },
    window: { addEventListener: (name: string, listener: (event: unknown) => void) => window.set(name, listener) },
    CSS: { escape: (value: string) => value },
  });
  const query = get("query");
  const press = (key: string, extra: Record<string, unknown> = {}, target: unknown = query) => {
    const event = {
      key,
      target,
      taken: false,
      stopped: false,
      preventDefault() {
        this.taken = true;
      },
      stopPropagation() {
        this.stopped = true;
      },
      ...extra,
    };
    listeners.get("keydown")?.(event);
    return event;
  };
  const type = (text: string) => {
    query.value = text;
    query.selectionStart = text.length;
    query.listeners.get("input")?.({});
  };
  const reply = (data: Record<string, unknown>) => window.get("message")?.({ data });
  const state = (more: Record<string, unknown> = {}) =>
    reply({ type: "state", version: 4, order: [0, 2, 1], selected: 0, ...more });
  /** Press the mouse on a place that *matches* a selector, or on none. */
  const mouse = (...matches: string[]) =>
    listeners.get("mousedown")?.({
      target: { closest: (selector: string) => (matches.some((name) => selector.split(", ").includes(name)) ? {} : null) },
    });
  /** Click the button of the key bar that presses *keys*, as the page draws it. */
  const bar = (keys: string) => {
    assert.ok(searchPage("n").includes(`data-press="${keys}"`), keys);
    get("bars").listeners.get("click")?.({ target: { closest: () => ({ dataset: { press: keys } }) } });
  };
  return { get, body, query, press, type, reply, state, sent, timers, mouse, bar, resize: () => resize() };
}

test("the arrows and ctrl+n move the highlight in the order shown, and preview it", () => {
  const page = started();
  page.state();
  const event = page.press("ArrowDown");
  assert.ok(event.taken && event.stopped);
  assert.deepEqual(page.sent.at(-1), { type: "preview", index: 2, version: 4 });
  assert.ok(page.get("r2").classes.has("selected"));
  assert.equal(page.query.attributes["aria-activedescendant"], "r2");
  page.press("n", { ctrlKey: true });
  page.press("n", { ctrlKey: true });
  assert.deepEqual(page.sent.at(-1), { type: "preview", index: 1, version: 4 });
  page.press("p", { ctrlKey: true });
  assert.deepEqual(page.sent.at(-1), { type: "preview", index: 2, version: 4 });
});

test("the keys of a result send what they do, with the list they are for", () => {
  const page = started();
  page.state();
  page.type("watchdog");
  page.press("Enter");
  assert.deepEqual(page.sent.at(-1), { type: "open", how: "here", index: 0, version: 4, text: "watchdog" });
  page.press("Enter", { ctrlKey: true });
  assert.equal(page.sent.at(-1)?.how, "side");
  page.press("y", { ctrlKey: true });
  assert.deepEqual(page.sent.at(-1), { type: "copy", index: 0, version: 4 });
  page.press("Enter", { altKey: true });
  assert.deepEqual(page.sent.at(-1), { type: "ask", text: "watchdog" });
});

test("a click on the button of a notice asks for the install, and a click on its text does not", () => {
  const page = started();
  page.state({ notices: noticesHtml([{ text: "ish is missing.", level: "error", action: "install" }]) });
  const [, action] = /<button[^>]* data-action="(\w+)"/.exec(page.get("notices").innerHTML) ?? [];
  const click = (action?: string) =>
    page.get("notices").listeners.get("click")?.({
      target: { closest: (selector: string) => (action && selector === "[data-action]" ? { dataset: { action } } : null) },
    });
  const before = page.sent.length;
  click();
  assert.equal(page.sent.length, before);
  click(action);
  assert.deepEqual(page.sent.slice(before), [{ type: "install" }]);
});

/** Click a button with *dataset* in the part *id* of the page. */
function click(page: ReturnType<typeof started>, id: string, dataset: Record<string, string>, more = {}) {
  const attribute = (name: string) => `[data-${name}]`;
  const names = Object.keys(dataset).map(attribute);
  page.get(id).listeners.get("click")?.({
    target: {
      closest: (selector: string) => (selector.split(", ").some((part) => names.includes(part)) ? { dataset } : null),
    },
    ...more,
  });
}

test("the button of a notice sends its own action", () => {
  const page = started();
  for (const action of ["build", "retry"]) {
    click(page, "notices", { action });
    assert.deepEqual(page.sent.at(-1), { type: action });
  }
});

test("the field takes the focus of a button that goes with the next state", () => {
  const page = started();
  let focused = 0;
  page.query.focus = () => void focused++;
  click(page, "notices", { action: "build" });
  assert.equal(focused, 1);
  click(page, "notices", { action: "retry" });
  assert.equal(focused, 2);
  // The dialog of the install takes the focus itself.
  click(page, "notices", { action: "install" });
  assert.equal(focused, 2);
});

test("a recent search goes in the field and runs, and its other button removes it", () => {
  const page = started();
  let focused = 0;
  page.query.focus = () => void focused++;
  page.state({ recent: recentHtml(["reset cause"]) });
  assert.match(page.get("recent").innerHTML, /reset cause/);
  click(page, "recent", { again: "reset cause" });
  assert.equal(page.query.value, "reset cause");
  assert.equal(page.query.selectionStart, "reset cause".length);
  assert.deepEqual(page.sent.at(-1), { type: "again", text: "reset cause" });
  click(page, "recent", { forget: "reset cause" });
  assert.deepEqual(page.sent.at(-1), { type: "forget", text: "reset cause" });
  assert.equal(page.query.value, "reset cause");
  assert.equal(focused, 2);
  const before = page.sent.length;
  click(page, "recent", {});
  assert.equal(page.sent.length, before);
});

test("a click on a facet gives the focus back to the field, and a key on it keeps the focus", () => {
  const page = started();
  let focused = 0;
  page.query.focus = () => void focused++;
  // A browser counts no click for a key on a button.
  click(page, "facets", { facet: "doc" }, { detail: 0 });
  assert.equal(focused, 0);
  click(page, "facets", { facet: "doc" }, { detail: 1 });
  assert.equal(focused, 1);
  assert.deepEqual(page.sent.at(-1), { type: "facet", name: "doc" });
});

test("Tab finishes a filter word, and takes a candidate", () => {
  const page = started();
  page.type("watchdog");
  assert.ok(!page.press("Tab").taken);
  page.type("type:");
  assert.ok(page.press("Tab").taken);
  assert.deepEqual(page.sent.at(-1), { type: "complete", text: "type:" });
  page.reply({ type: "completed", text: "type:", completion: { text: "type:", candidates: ["code", "doc"] } });
  assert.equal(page.get("options").hidden, false);
  page.press("ArrowDown");
  page.press("Tab");
  assert.equal(page.query.value, "type:doc ");
  assert.deepEqual(page.sent.at(-1), { type: "query", text: "type:doc " });
  assert.equal(page.get("options").hidden, true);
});

test("a reply of completion for a text that changed since is dropped", () => {
  const page = started();
  page.type("ty");
  page.type("tyx");
  page.reply({ type: "completed", text: "ty", completion: { text: "type:", candidates: ["type:"] } });
  assert.equal(page.query.value, "tyx");
});

test("F1 shows the keys from anywhere, and Escape closes them", () => {
  const page = started();
  page.press("F1", {}, {});
  assert.equal(page.get("help").hidden, false);
  page.press("Escape");
  assert.equal(page.get("help").hidden, true);
  // Another key outside the query field stays with the page.
  assert.ok(!page.press("Enter", {}, {}).taken);
});

test("Escape closes the list and the card on its own press, and the next one clears the query", () => {
  const page = started();
  page.reply({ type: "keymap", keymap: "standard", known: true });
  page.type("ty");
  page.reply({ type: "completed", text: "ty", completion: { text: "ty", candidates: ["type:", "tyx:"] } });
  page.press("Escape");
  assert.equal(page.get("options").hidden, true);
  assert.equal(page.query.value, "ty");
  page.press("F1");
  page.press("Escape");
  assert.equal(page.get("help").hidden, true);
  assert.equal(page.query.value, "ty");
  page.sent.length = 0;
  // Esc on a button of the page is not for the field.
  assert.ok(!page.press("Escape", {}, {}).taken);
  assert.ok(page.press("Escape").taken);
  assert.equal(page.query.value, "");
  assert.deepEqual(page.sent, [{ type: "clear" }]);
  page.type("a");
  assert.deepEqual(page.sent.at(-1), { type: "query", text: "a" });
});

test("the undo of a cleared query puts the cursor back, and selects nothing", () => {
  const page = started();
  page.reply({ type: "keymap", keymap: "standard", known: true });
  page.type("one two");
  page.query.selectionStart = 3;
  page.press("Escape");
  // The browser selects the text that its undo gives back.
  page.query.value = "one two";
  page.query.selectionStart = 0;
  page.query.listeners.get("input")?.({ inputType: "historyUndo" });
  assert.equal(page.query.selectionStart, 3);
  assert.deepEqual(page.sent.at(-1), { type: "query", text: "one two" });
  // Another undo is not of this query.
  page.query.value = "one";
  page.query.selectionStart = 0;
  page.query.listeners.get("input")?.({ inputType: "historyUndo" });
  assert.equal(page.query.selectionStart, 0);
});

test("an undo by hand of the same text moves no cursor", () => {
  const page = started();
  page.reply({ type: "keymap", keymap: "standard", known: true });
  const input = (value: string, inputType: string, at = 0) => {
    page.query.value = value;
    page.query.selectionStart = at;
    page.query.listeners.get("input")?.({ inputType });
    return page.query.selectionStart;
  };
  page.type("one two");
  page.query.selectionStart = 3;
  page.press("Escape");
  // A letter in the empty field, and then two undos: the second one is of the Esc.
  input("x", "insertText", 1);
  input("", "historyUndo");
  assert.equal(input("one two", "historyUndo"), 3);
  // The undo of an edit ends at the same text. The cursor belongs at the edit.
  input("xone two", "insertText", 1);
  assert.equal(input("one two", "historyUndo"), 0);
  // So does the undo of a deletion by hand. An Esc comes first, with undos past it and back.
  page.query.selectionStart = 3;
  page.press("Escape");
  assert.equal(input("one two", "historyUndo"), 3);
  input("one", "historyUndo");
  input("one two", "historyRedo");
  input("", "historyRedo");
  assert.equal(input("one two", "historyUndo"), 3);
  input("", "deleteContentBackward");
  assert.equal(input("one two", "historyUndo"), 0);
});

test("Escape clears nothing while the keymap is not known, and the key card says nothing of it", () => {
  const page = started();
  const kept = (what: string) => {
    page.type("one two");
    page.sent.length = 0;
    assert.ok(!page.press("Escape").taken, what);
    assert.equal(page.query.value, "one two", what);
    assert.deepEqual(page.sent, [], what);
    assert.ok(!page.body.classes.has("ish-known"), what);
  };
  kept("before the first message");
  page.reply({ type: "keymap", keymap: "standard", known: false });
  kept("before a server gave the keymap");
  page.reply({ type: "keymap", keymap: "standard", known: true });
  assert.ok(page.body.classes.has("ish-known"));
  assert.ok(page.press("Escape").taken);
  assert.equal(page.query.value, "");
  assert.match(searchPage("n"), /body:not\(\.ish-known\) \.standard, /);
});

test("the key card names Esc for the query under the keymap standard alone", () => {
  const html = searchPage("n");
  assert.ok(html.includes('<dt>Esc</dt><dd>close a list</dd><dt class="standard">Esc</dt><dd class="standard">clear the query</dd>'));
  assert.match(html, /body\.ish-vim \.standard \{ display: none !important; \}/);
});

test("a click previews and keeps the focus in the query, a double click opens", () => {
  const page = started();
  page.state();
  const row = element();
  row.dataset = { index: "1" };
  const target = { closest: () => row };
  let prevented = false;
  page.get("list").listeners.get("mousedown")?.({ preventDefault: () => (prevented = true) });
  assert.ok(prevented);
  page.get("list").listeners.get("click")?.({ target });
  assert.deepEqual(page.sent.at(-1), { type: "preview", index: 1, version: 4 });
  page.get("list").listeners.get("dblclick")?.({ target });
  assert.equal(page.sent.at(-1)?.type, "open");
  assert.equal(page.sent.at(-1)?.index, 1);
});

test("a double click opens the row it points at, whatever the query says since", () => {
  const page = started();
  page.state();
  page.type("watchdog type:c");
  const row = element();
  row.dataset = { index: "1" };
  const target = { closest: () => row };
  page.get("list").listeners.get("click")?.({ target, detail: 1 });
  page.get("list").listeners.get("click")?.({ target, detail: 2 });
  page.get("list").listeners.get("dblclick")?.({ target, detail: 2 });
  assert.deepEqual(page.sent.at(-1), { type: "open", how: "here", index: 1, version: 4 });
});

test("with the preview off, a click opens the result, and a double click opens it once", () => {
  const page = started();
  page.state({ clickOpens: true });
  const row = element();
  row.dataset = { index: "1" };
  const target = { closest: () => row };
  const before = page.sent.length;
  // A browser sends both clicks of a double click before the double click.
  page.get("list").listeners.get("click")?.({ target, detail: 1 });
  page.get("list").listeners.get("click")?.({ target, detail: 2 });
  page.get("list").listeners.get("dblclick")?.({ target, detail: 2 });
  assert.deepEqual(page.sent.slice(before), [{ type: "open", how: "here", index: 1, version: 4 }]);
  // The arrows still only move the highlight.
  page.press("ArrowDown");
  assert.equal(page.sent.at(-1)?.type, "preview");
});

test("the facets and the switch report a click", () => {
  const page = started();
  const click = (id: string, dataset: Record<string, string>) => {
    const button = element();
    button.dataset = dataset;
    page.get(id).listeners.get("click")?.({ target: { closest: () => button } });
    return page.sent.at(-1);
  };
  assert.deepEqual(click("facets", { facet: "doc" }), { type: "facet", name: "doc" });
  assert.deepEqual(click("switch", { mode: "remote" }), { type: "switch", mode: "remote" });
});

test("the page loads nothing and runs its own script and style alone", () => {
  const html = searchPage("abc");
  assert.match(html, /default-src 'none'; style-src 'nonce-abc'; script-src 'nonce-abc';/);
  assert.ok(!/https?:\/\//.test(html));
  assert.ok(!html.includes("style="));
  assert.match(html, /role="combobox"/);
  assert.match(html, /role="listbox" aria-label="Results"/);
});

test("a click on an entry of the key bar does what its key does", () => {
  const page = started();
  page.state();
  page.type("watchdog");
  page.bar("Enter");
  assert.deepEqual(page.sent.at(-1), { type: "open", how: "here", index: 0, version: 4, text: "watchdog" });
  page.bar("ctrl+y");
  assert.deepEqual(page.sent.at(-1), { type: "copy", index: 0, version: 4 });
  page.bar("alt+Enter");
  assert.deepEqual(page.sent.at(-1), { type: "ask", text: "watchdog" });
  page.type("type:");
  page.bar("Tab");
  assert.deepEqual(page.sent.at(-1), { type: "complete", text: "type:" });
});

test("complete in the key bar lists the filter words after a word that is none", () => {
  const page = started();
  page.type("watchdog");
  page.bar("Tab");
  assert.equal(page.get("options").hidden, false);
  assert.match(page.get("options").innerHTML, /data-candidate="0">lang:</);
  assert.equal(page.query.value, "watchdog");
  page.press("Enter");
  assert.equal(page.query.value, "watchdog lang:");
});

test("complete in the key bar cuts no word, and leaves the query as it is until a choice", () => {
  const page = started();
  const complete = (at: number) => {
    page.type("refresh start");
    page.query.selectionStart = at;
    page.sent.length = 0;
    page.bar("Tab");
    assert.equal(page.get("options").hidden, false);
    assert.equal(page.query.value, "refresh start");
    assert.equal(page.query.selectionStart, at);
    assert.deepEqual(page.sent, []);
  };
  complete(3);
  page.press("Escape");
  assert.equal(page.get("options").hidden, true);
  assert.equal(page.query.value, "refresh start");
  // The word goes in after the one that the cursor is in, or stands before.
  for (const [at, value] of [[3, "refresh lang: start"], [7, "refresh lang: start"], [8, "refresh start lang:"]] as const) {
    complete(at);
    page.press("Enter");
    assert.equal(page.query.value, value);
    assert.equal(page.query.selectionStart, value.indexOf(":") + 1);
    assert.deepEqual(page.sent, [{ type: "query", text: value }]);
  }
});

test("open and ask in the key bar do what they say while the filter words show", () => {
  const page = started();
  page.state();
  for (const [keys, sent] of [
    ["Enter", { type: "open", how: "here", index: 0, version: 4, text: "watchdog" }],
    ["alt+Enter", { type: "ask", text: "watchdog" }],
  ] as const) {
    page.type("watchdog");
    page.bar("Tab");
    page.sent.length = 0;
    page.bar(keys);
    assert.deepEqual(page.sent, [sent]);
    assert.equal(page.query.value, "watchdog");
    assert.equal(page.get("options").hidden, true);
  }
  // The entry with the name of the list still takes the entry of the list.
  page.bar("Tab");
  page.bar("Tab");
  assert.equal(page.query.value, "watchdog lang:");
});

test("each entry of the key bar is a button with a name and a tooltip", () => {
  const html = searchPage("n");
  assert.ok(html.includes(
    '<div class="bar" id="keys"><button type="button" class="key" data-press="Enter" ' +
      'title="Open the highlighted result or source" aria-label="open (↵)"><b>↵</b>open</button>',
  ));
  assert.ok(html.includes(
    '<button type="button" class="key" data-press="F1" title="Show these keys" aria-label="keys (f1)"><b>f1</b>keys</button>',
  ));
  assert.match(html, /\.key:hover \{ background: var\(--vscode-toolbar-hoverBackground\)/);
});

test("the key card closes with its button, a press outside it, Esc, and F1", () => {
  const page = started();
  const card = () => page.get("help").hidden === false;
  page.bar("F1");
  assert.ok(card());
  // The press on the button comes before its click, which closes the card.
  page.mouse('[data-press="F1"]');
  page.bar("F1");
  assert.ok(!card());
  page.bar("F1");
  page.mouse("#help");
  assert.ok(card(), "a press in the card leaves it open");
  page.mouse();
  assert.ok(!card());
  page.press("F1");
  page.press("F1");
  assert.ok(!card());
  page.press("F1");
  page.press("Escape");
  assert.ok(!card());
});

test("the key card lies over the page and scrolls, and its button stays in view", () => {
  const html = searchPage("n");
  assert.match(html, /#help \{ position: absolute;[^}]*max-height: calc\(100% - 16px\);[^}]*overflow-y: auto;/);
  assert.ok(html.indexOf('id="help"') < html.indexOf('id="bars"'));
  assert.ok(html.includes("<h2>Query</h2><dl><dt>alt+Enter</dt><dd>ask the question or the query, and read the answer in the chat</dd>"));
});

test("a row has a button for each action, with its key in the tooltip", () => {
  const html = listHtml(LISTING.slice(0, 1), "", 0, { version: 4, asks: true });
  const buttons = [...html.matchAll(/<button type="button" class="row-action" ([^>]*)>/g)].map(([, about]) => about);
  assert.deepEqual(buttons, [
    'data-action="openSide" data-index="0" tabindex="-1" title="Open to the side (ctrl+Enter)" aria-label="Open to the side (ctrl+Enter)"',
    'data-action="copyPlace" data-index="0" tabindex="-1" title="Copy path:line (ctrl+y)" aria-label="Copy path:line (ctrl+y)"',
    'data-action="askAbout" data-index="0" tabindex="-1" title="Ask about this" aria-label="Ask about this"',
  ]);
  assert.ok(!listHtml(LISTING.slice(0, 1), "", 0, { version: 4, asks: false }).includes("askAbout"));
});

test("a row under the pointer shows its buttons, in place of its lines in a narrow view", () => {
  const html = searchPage("n");
  assert.match(html, /\n  \.row:hover \.row-actions, [^{}]*\{ display: flex; \}/);
  assert.match(html, /@media \(max-width: 379px\) \{\s*\.row:hover \.lines, [^{}]*\{ display: none; \}/);
});

test("a right click on a row names the row, its list, and whether there is a query to ask", () => {
  const html = listHtml(LISTING.slice(0, 1), "", 0, { version: 4, asks: true });
  const [, context] = /data-vscode-context="([^"]*)"/.exec(html) ?? [];
  assert.deepEqual(JSON.parse(context.replaceAll("&quot;", '"')), {
    webviewSection: "ish.row", preventDefaultContextMenuItems: true, ishView: "search", ishAsk: true, index: 0, version: 4,
  });
});

test("a button of a row does its action, and a second click on it opens nothing", () => {
  const page = started();
  page.state();
  const button = (action: string) => {
    const made = element();
    made.dataset = { action, index: "1" };
    return { target: { closest: () => made } };
  };
  const list = page.get("list").listeners;
  const before = page.sent.length;
  list.get("click")?.(button("openSide"));
  assert.ok(page.get("r1").classes.has("selected"), "the row that opens has the highlight");
  list.get("click")?.(button("copyPlace"));
  list.get("click")?.(button("askAbout"));
  list.get("dblclick")?.(button("copyPlace"));
  assert.deepEqual(page.sent.slice(before), [
    { type: "open", how: "side", index: 1, version: 4 },
    { type: "copy", index: 1, version: 4 },
    { type: "askAbout", index: 1, version: 4 },
  ]);
});

test("the empty query field says what the field of every search says", () => {
  assert.ok(searchPage("n").includes('placeholder="Search, or narrow with lang:cpp type:doc under:/src/"'));
});

test("a narrow query field ends its placeholder with a whole word", () => {
  const page = started();
  const at = (width: number) => {
    Object.assign(page.query, { clientWidth: width });
    page.resize();
    return (page.query as unknown as { placeholder: string }).placeholder;
  };
  // The stand-in measures one for each character.
  assert.equal(at(80), "Search, or narrow with lang:cpp type:doc under:/src/");
  assert.equal(at(45), "Search, or narrow with lang:cpp type:doc…");
  assert.equal(at(40), "Search, or narrow with lang:cpp…");
  assert.equal(at(3), "…");
});

test("a copy shows a short message for two seconds, also over the key card", () => {
  const page = started();
  page.state();
  page.press("F1");
  page.press("y", { ctrlKey: true });
  page.reply({ type: "toast", text: "Copied src/a.py:3" });
  assert.equal(page.get("help").hidden, false);
  assert.equal(page.get("toast").textContent, "Copied src/a.py:3");
  assert.equal(page.timers.at(-1)?.after, 2000);
  page.timers.at(-1)?.run();
  assert.equal(page.get("toast").textContent, "");
});
