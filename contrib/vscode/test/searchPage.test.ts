// The rules of a row, a group, a facet, and a key of the Search view,
// and the script of its page, run against stand-ins for the page.

import * as assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { join } from "node:path";
import { test } from "node:test";
import * as vm from "node:vm";

import { pageScript } from "./page_script";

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
  searchKey,
  searchPage,
  switchHtml,
  TEXT_TAGS,
  tagOf,
} from "../src/searchPage";
import { escapeHtml } from "../src/chat";
import type { Result } from "../src/results";

const repo = join(__dirname, "..", "..", "..", "..");

/** The `"key": "value"` pairs of the dict *name* in the Python file *file*. */
function pythonDict(file: string, name: string): Record<string, string> {
  const source = readFileSync(join(repo, "src", "ish", "interfaces", file), "utf8");
  const body = source.slice(source.indexOf(`${name} = {`));
  const pairs = body.slice(0, body.indexOf("}")).matchAll(/"(\w+)": "([^"]+)"/g);
  return Object.fromEntries([...pairs].map((pair) => [pair[1], pair[2]]));
}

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
  assert.match(html, /data-mode="local" aria-pressed="false">This machine</);
  assert.match(html, /data-mode="remote" aria-pressed="true">The server</);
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

interface Element {
  value: string;
  hidden: boolean;
  innerHTML: string;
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
  const listeners = new Map<string, (event: unknown) => void>();
  const window = new Map<string, (event: unknown) => void>();
  const sent: Array<Record<string, unknown>> = [];
  vm.runInNewContext(script, {
    acquireVsCodeApi: () => ({
      postMessage: (message: Record<string, unknown>) => sent.push(JSON.parse(JSON.stringify(message))),
    }),
    document: {
      getElementById: get,
      body: element(),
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
  return { get, query, press, type, reply, state, sent };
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
  page.state({ notices: noticesHtml([{ text: "ish is missing.", level: "error", install: true }]) });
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
