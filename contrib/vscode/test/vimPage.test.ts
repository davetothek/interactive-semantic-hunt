// The keys of Vim in the text fields of the two views: the script of each
// page, run with the shipped editing rules against stand-ins for the page.

import { strict as assert } from "node:assert";
import { test } from "node:test";
import * as vm from "node:vm";

import { page } from "../src/chat";
import { searchPage } from "../src/searchPage";
import { canvas, deleting, measuring, pageScript } from "./page_script";

type Listener = (event: unknown) => void;

/** A row of the list of sources. */
interface Row {
  dataset: { turn: string; source: string };
  classList: { toggle(name: string, on: boolean): void; contains(name: string): boolean };
  firstElementChild: null;
  folded: { open: boolean } | null;
  closest(): { open: boolean } | null;
  scrollIntoView(): void;
}

function row(turn: number, source: number, folded = false): Row {
  const names = new Set<string>();
  const made: Row = {
    dataset: { turn: String(turn), source: String(source) },
    classList: {
      toggle: (name, on) => void (on ? names.add(name) : names.delete(name)),
      contains: (name) => names.has(name),
    },
    firstElementChild: null,
    folded: folded ? { open: false } : null,
    closest: () => made.folded,
    scrollIntoView: () => undefined,
  };
  return made;
}

/** A page, started, with the text field *fieldId* and its keys. */
function started(html: string, fieldId: string, tagName: string) {
  const bodyClasses = new Set<string>();
  const body = {
    dataset: {} as Record<string, string>,
    classList: {
      toggle: (name: string, on: boolean) => void (on ? bodyClasses.add(name) : bodyClasses.delete(name)),
      contains: (name: string) => bodyClasses.has(name),
    },
  };
  const elements = new Map<string, ReturnType<typeof element>>();
  const rows: Row[] = [];
  const copies: Array<{ dataset: { turn: string } }> = [];
  const scrolled: number[] = [];

  function element(id: string) {
    const listeners = new Map<string, Listener>();
    return {
      value: "",
      textContent: "",
      innerHTML: "",
      hidden: id === "help",
      dataset: {},
      classList: { toggle: () => undefined },
      selectionStart: 0,
      selectionEnd: 0,
      scrollTop: 0,
      scrollHeight: 900,
      clientHeight: 300,
      tagName: id === fieldId ? tagName : "DIV",
      listeners,
      addEventListener: (name: string, listener: Listener) => listeners.set(name, listener),
      closest: (selector: string) =>
        selector === ".ish-vim"
          ? bodyClasses.has("ish-vim") ? body : null
          : body.dataset.ishMode === undefined ? null : body,
      dispatchEvent(event: { type: string }) {
        listeners.get(event.type)?.(event);
      },
      setSelectionRange(start: number, end: number) {
        this.selectionStart = start;
        this.selectionEnd = end;
      },
      setAttribute: () => undefined,
      focus: () => undefined,
      scrollBy: (_x: number, y: number) => scrolled.push(y),
      scrollIntoView: () => undefined,
      querySelector: () => null,
      querySelectorAll: (selector: string) => (selector === ".row" ? rows : copies),
    };
  }
  const byId = (id: string) => {
    if (!elements.has(id)) {
      elements.set(id, element(id));
    }
    return elements.get(id) as ReturnType<typeof element>;
  };
  const listeners = new Map<string, Listener>();
  const window = new Map<string, Listener>();
  const sent: Array<Record<string, unknown>> = [];
  /** The commands of the browser that the page ran on the field. */
  const ran: string[] = [];
  const navigator = { platform: "Linux x86_64" };
  vm.runInNewContext(pageScript(html, "n"), {
    acquireVsCodeApi: () => ({
      postMessage: (message: unknown) => sent.push(JSON.parse(JSON.stringify(message))),
    }),
    document: {
      getElementById: byId,
      createElement: canvas,
      hasFocus: () => true,
      execCommand: deleting(() => byId(fieldId), ran),
      body,
      addEventListener: (name: string, listener: Listener) => listeners.set(name, listener),
    },
    window: {
      addEventListener: (name: string, listener: Listener) => window.set(name, listener),
      getSelection: () => selection.text,
    },
    navigator,
    ...measuring(() => undefined),
    CSS: { escape: (value: string) => value },
    Event: class {
      constructor(readonly type: string) {}
    },
    setTimeout: (run: () => void) => run(),
    clearTimeout: () => undefined,
  });
  const field = byId(fieldId);
  const reply = (data: Record<string, unknown>) => window.get("message")?.({ data });
  const press = (key: string, extra: Record<string, unknown> = {}) => {
    const event = {
      key,
      target: field,
      defaultPrevented: false,
      stopped: false,
      preventDefault() {
        this.defaultPrevented = true;
      },
      stopPropagation() {
        this.stopped = true;
      },
      getModifierState: () => false,
      ...extra,
    };
    (field.listeners.get("keydown") ?? listeners.get("keydown"))?.(event);
    return event;
  };
  /** An element that has the focus in place of the field, by the selectors it matches. */
  const at = (...matches: string[]) => ({
    closest: (selector: string) =>
      matches.some((name) => selector.split(", ").includes(name)) ? {} : null,
  });
  const pressOn = (target: unknown, key: string, extra: Record<string, unknown> = {}) => {
    const event = {
      key,
      target,
      defaultPrevented: false,
      stopped: false,
      preventDefault() {
        this.defaultPrevented = true;
      },
      stopPropagation() {
        this.stopped = true;
      },
      getModifierState: () => false,
      ...extra,
    };
    listeners.get("keydown")?.(event);
    return event;
  };
  const selection = { text: "" };
  const keys = (...names: string[]) => names.map((name) => press(name)).at(-1);
  const type = (text: string) => {
    field.value = text;
    field.setSelectionRange(text.length, text.length);
    field.listeners.get("input")?.({ type: "input" });
  };
  const keymap = (name: string) => reply({ type: "keymap", keymap: name });
  return {
    field, byId, body, bodyClasses, press, keys, type, reply, keymap, sent, rows, copies, scrolled,
    at, pressOn, selection, navigator, ran,
  };
}

const chat = () => started(page("n"), "question", "TEXTAREA");
const search = () => started(searchPage("n"), "query", "INPUT");

for (const [name, open] of [["the Chat view", chat], ["the Search view", search]] as const) {
  test(`${name}: under vim, Esc starts the normal mode and the keys edit`, () => {
    const view = open();
    view.keymap("vim");
    assert.ok(view.bodyClasses.has("ish-vim"));
    view.type("one two");
    const escape = view.press("Escape");
    assert.ok(escape.defaultPrevented && escape.stopped);
    assert.equal(view.body.dataset.ishMode, "normal");
    const word = view.press("b");
    assert.ok(word?.defaultPrevented && word.stopped);
    view.keys("x");
    assert.equal(view.field.value, "one wo");
    view.keys("i");
    assert.equal(view.body.dataset.ishMode, "insert");
  });

  test(`${name}: under vim, a shortcut and an Esc with nothing to close reach VS Code`, () => {
    const view = open();
    view.keymap("vim");
    view.type("one");
    view.press("Escape");
    for (const extra of [{ ctrlKey: true, shiftKey: true }, { ctrlKey: true }, { metaKey: true }]) {
      const event = view.press("p", { ...extra, ctrlKey: false, altKey: true });
      assert.ok(!event.defaultPrevented && !event.stopped);
    }
    const palette = view.press("P", { ctrlKey: true, shiftKey: true });
    assert.ok(!palette.defaultPrevented && !palette.stopped);
    const escape = view.press("Escape");
    assert.ok(!escape.stopped);
  });

  test(`${name}: under vim, a character that Option types on macOS is a key`, () => {
    const view = open();
    view.keymap("vim");
    view.navigator.platform = "MacIntel";
    view.type("a [b c]");
    view.press("Escape");
    view.keys("0", "f");
    view.press("[", { altKey: true });
    view.keys("d", "i");
    const bracket = view.press("[", { altKey: true });
    assert.ok(bracket.defaultPrevented && bracket.stopped);
    assert.equal(view.field.value, "a []");
  });

  test(`${name}: a change to standard leaves the normal mode at once`, () => {
    const view = open();
    view.keymap("vim");
    view.press("Escape");
    view.keymap("standard");
    assert.ok(!view.bodyClasses.has("ish-vim"));
    assert.equal(view.body.dataset.ishMode, undefined);
    view.keymap("vim");
    assert.equal(view.body.dataset.ishMode, "insert");
  });

  test(`${name}: ? shows and hides the keys, and Esc closes them first`, () => {
    const view = open();
    view.keymap("vim");
    view.press("Escape");
    view.press("Shift");
    view.press("?");
    assert.equal(view.byId("help").hidden, false);
    view.press("Shift");
    view.press("?");
    assert.equal(view.byId("help").hidden, true);
    view.press("i");
    view.press("F1");
    view.press("Escape");
    assert.equal(view.byId("help").hidden, true);
    assert.equal(view.body.dataset.ishMode, "insert");
  });

  test(`${name}: under vim, the keys act from a place with no control`, () => {
    const view = open();
    view.keymap("vim");
    view.type("one two");
    view.press("Escape");
    const word = view.pressOn(view.at(), "b");
    assert.ok(word.defaultPrevented && word.stopped);
    view.pressOn(view.at(), "x");
    assert.equal(view.field.value, "one wo");
    // A button takes Enter, and a text control takes each key.
    assert.ok(!view.pressOn(view.at("button"), "Enter").defaultPrevented);
    assert.ok(!view.pressOn(view.at("input"), "x").defaultPrevented);
    view.selection.text = "a selected line";
    assert.ok(!view.pressOn(view.at(), "x").defaultPrevented);
    view.selection.text = "";
    assert.equal(view.field.value, "one wo");
    view.pressOn(view.at(), "i");
    assert.equal(view.body.dataset.ishMode, "insert");
    assert.ok(!view.pressOn(view.at(), "x").defaultPrevented);
  });

  test(`${name}: under standard, a key from a place with no control does nothing`, () => {
    const view = open();
    view.keymap("standard");
    view.type("one two");
    for (const key of ["Escape", "b", "x", "Enter"]) {
      assert.ok(!view.pressOn(view.at(), key).defaultPrevented, key);
    }
    assert.equal(view.field.value, "one two");
  });

  test(`${name}: under vim, the keys that scroll keep the list of keys open`, () => {
    const view = open();
    view.keymap("vim");
    view.press("Escape");
    view.press("?");
    view.byId("help").clientHeight = 200;
    view.scrolled.length = 0;
    view.press("j");
    view.press("ArrowDown");
    view.press("k");
    view.press("ArrowUp");
    view.press("Control", { ctrlKey: true });
    view.press("d", { ctrlKey: true });
    view.press("u", { ctrlKey: true });
    view.press("PageDown");
    view.press("PageUp");
    assert.deepEqual(view.scrolled, [40, 40, -40, -40, 100, -100, 200, -200]);
    view.press("x");
    assert.equal(view.byId("help").hidden, false);
    const palette = view.press("P", { ctrlKey: true, shiftKey: true });
    assert.ok(!palette.defaultPrevented && !palette.stopped);
    view.press("?");
    assert.equal(view.byId("help").hidden, true);
  });

  test(`${name}: under vim, the list of keys shows the keys of the mode first`, () => {
    const html = name === "the Chat view" ? page("n") : searchPage("n");
    assert.match(html, /body\.ish-vim\[data-ish-mode="normal"\] #help \.vim \{ order: -1; \}/);
    assert.match(html, /<dt class="vim">/);
  });
}

test("the Chat view: under standard, Esc and the letters stay with the field", () => {
  const view = chat();
  view.keymap("standard");
  view.type("one two");
  for (const key of ["Escape", "b", "x"]) {
    const event = view.press(key);
    assert.ok(!event.defaultPrevented && !event.stopped, key);
  }
  assert.equal(view.field.value, "one two");
  assert.equal(view.body.dataset.ishMode, undefined);
});

test("the Search view: under standard, the letters stay with the field, and Esc clears it once", () => {
  const view = search();
  view.keymap("standard");
  view.type("one two");
  for (const key of ["b", "x"]) {
    const event = view.press(key);
    assert.ok(!event.defaultPrevented && !event.stopped, key);
  }
  assert.equal(view.field.value, "one two");
  view.sent.length = 0;
  const clears = view.press("Escape");
  assert.ok(clears.defaultPrevented && clears.stopped);
  assert.equal(view.field.value, "");
  assert.deepEqual(view.ran, ["delete"], "the browser deletes the text, so its undo gives it back");
  assert.deepEqual(view.sent, [{ type: "clear" }]);
  assert.equal(view.body.dataset.ishMode, undefined);
  // An empty field leaves Esc to VS Code.
  const free = view.press("Escape");
  assert.ok(!free.defaultPrevented && !free.stopped);
  assert.deepEqual(view.sent, [{ type: "clear" }]);
});

test("the Search view: under vim, Esc clears the query in no mode", () => {
  const view = search();
  view.keymap("vim");
  view.type("one two");
  view.sent.length = 0;
  view.keys("Escape", "Escape", "Escape");
  assert.equal(view.field.value, "one two");
  assert.deepEqual(view.sent, []);
  assert.equal(view.body.dataset.ishMode, "normal");
});

test("the Search view: j and k move the highlight, and Enter opens", () => {
  const view = search();
  view.keymap("vim");
  view.reply({ type: "state", version: 4, order: [0, 2, 1, 3], files: [0, 1], selected: 0 });
  view.type("watchdog");
  view.press("Escape");
  const last = () => view.sent.at(-1);
  view.keys("j");
  assert.deepEqual(last(), { type: "preview", index: 2, version: 4 });
  view.keys("k");
  assert.deepEqual(last(), { type: "preview", index: 0, version: 4 });
  view.keys("G");
  assert.deepEqual(last(), { type: "preview", index: 3, version: 4 });
  view.keys("g", "g");
  assert.deepEqual(last(), { type: "preview", index: 0, version: 4 });
  view.keys("]", "f");
  assert.deepEqual(last(), { type: "preview", index: 1, version: 4 });
  view.keys("[", "f");
  assert.deepEqual(last(), { type: "preview", index: 0, version: 4 });
  view.press("d", { ctrlKey: true });
  assert.deepEqual(last(), { type: "preview", index: 3, version: 4 });
  view.keys("J");
  assert.deepEqual(last(), { type: "scroll", step: 1 });
  view.keys("K");
  assert.deepEqual(last(), { type: "scroll", step: -1 });
  view.keys("y", "y");
  assert.deepEqual(last(), { type: "copy", index: 3, version: 4 });
  view.keys("o");
  assert.equal(last()?.type, "open");
  view.press("Enter");
  assert.deepEqual(last(), { type: "open", how: "here", index: 3, version: 4, text: "watchdog" });
});

test("the Search view: a count moves that many results, and that far round a list", () => {
  const view = search();
  view.keymap("vim");
  view.reply({ type: "state", version: 4, order: [0, 2, 1, 3], files: [0, 1], selected: 0 });
  view.type("ty");
  view.press("Escape");
  view.keys("2", "j");
  assert.deepEqual(view.sent.at(-1), { type: "preview", index: 1, version: 4 });
  view.keys("9", "j");
  assert.deepEqual(view.sent.at(-1), { type: "preview", index: 3, version: 4 });
  view.keys("3", "k");
  assert.deepEqual(view.sent.at(-1), { type: "preview", index: 0, version: 4 });
  view.reply({ type: "completed", text: "ty", completion: { text: "ty", candidates: ["a:", "b:", "c:"] } });
  view.keys("4", "k");
  assert.match(view.byId("options").innerHTML, /class="option selected" id="c2"/);
});

test("the Search view: an object, the dot, and a put edit the query", () => {
  const view = search();
  view.keymap("vim");
  view.type("one two six");
  view.press("Escape");
  view.keys("0", "c", "i", "w");
  view.type("x two six");
  view.field.setSelectionRange(1, 1);
  view.press("Escape");
  view.keys("w", ".");
  assert.equal(view.field.value, "x x six");
  // The field holds one line, so a line goes in with no line feed.
  view.keys("d", "d", "p");
  assert.equal(view.field.value, "x x six");
  assert.deepEqual(view.sent.at(-1), { type: "query", text: "x x six" });
});

test("the Search view: an edit in the normal mode searches again", () => {
  const view = search();
  view.keymap("vim");
  view.type("one two");
  view.press("Escape");
  view.keys("d", "d");
  assert.deepEqual(view.sent.at(-1), { type: "query", text: "" });
});

test("the Search view: Tab in the normal mode reads the word under the cursor", () => {
  const view = search();
  view.keymap("vim");
  view.type("ty");
  view.press("Escape");
  view.press("Tab");
  assert.deepEqual(view.sent.at(-1), { type: "complete", text: "ty" });
});

/** A chat view with two answers: two sources, then two with the second folded. */
function answered() {
  const view = chat();
  view.keymap("vim");
  view.rows.push(row(0, 0), row(0, 1), row(1, 0), row(1, 1, true));
  view.copies.push({ dataset: { turn: "0" } }, { dataset: { turn: "1" } });
  view.press("Escape");
  return view;
}

const marked = (view: ReturnType<typeof answered>) =>
  view.rows.filter((entry) => entry.classList.contains("on")).map((entry) => entry.dataset);

test("the Chat view: J and K select a source, o opens it, and Enter does not", () => {
  const view = answered();
  view.keys("J");
  assert.deepEqual(marked(view), [{ turn: "1", source: "0" }]);
  view.keys("J", "J");
  assert.deepEqual(marked(view), [{ turn: "1", source: "1" }]);
  assert.equal(view.rows[3].folded?.open, true);
  view.press("Enter");
  assert.ok(!view.sent.some((message) => message.type === "open"));
  view.keys("o");
  assert.deepEqual(view.sent.at(-1), { type: "open", turn: 1, source: 1 });
  view.keys("K");
  assert.deepEqual(marked(view), [{ turn: "1", source: "0" }]);
  view.keys("[", "f");
  assert.deepEqual(marked(view), [{ turn: "0", source: "0" }]);
  view.keys("]", "f");
  assert.deepEqual(marked(view), [{ turn: "1", source: "0" }]);
});

test("the Chat view: ctrl+Enter and ctrl+y act on the source that J marked, in the normal mode alone", () => {
  const view = answered();
  view.type("why?");
  view.press("Escape");
  view.sent.length = 0;
  // With no source marked, ctrl+y stays with VS Code.
  const free = view.press("y", { ctrlKey: true });
  assert.ok(!free.defaultPrevented && !free.stopped);
  view.keys("J", "J");
  const copy = view.press("y", { ctrlKey: true });
  assert.ok(copy.defaultPrevented && copy.stopped);
  view.press("Enter", { ctrlKey: true });
  view.pressOn(view.at(), "Enter", { metaKey: true });
  const source = { turn: 1, source: 1 };
  assert.deepEqual(view.sent, [
    { type: "copyPlace", ...source }, { type: "openSide", ...source }, { type: "openSide", ...source },
  ]);
  assert.equal(view.field.value, "why?");
  // In the insert mode the source stays marked, and the keys belong to the field.
  view.keys("i");
  view.sent.length = 0;
  assert.ok(!view.press("y", { ctrlKey: true }).defaultPrevented);
  assert.equal(marked(view).length, 1);
  view.press("Enter", { ctrlKey: true });
  assert.deepEqual(view.sent, [{ type: "ask", text: "why?", editing: false }]);
});

test("the Chat view: ctrl+Enter in the normal mode asks while no source is marked", () => {
  const view = answered();
  view.type("why?");
  view.press("Escape");
  view.press("Enter", { ctrlKey: true });
  assert.deepEqual(view.sent.at(-1), { type: "ask", text: "why?", editing: false });
});

test("the Chat view: j, gg, and ctrl+d scroll the chat, and yy copies the last answer", () => {
  const view = answered();
  const turns = view.byId("turns");
  view.keys("j");
  view.press("d", { ctrlKey: true });
  view.press("u", { ctrlKey: true });
  assert.deepEqual(view.scrolled, [40, 150, -150]);
  view.keys("1", "2", "j", "3", "k");
  assert.deepEqual(view.scrolled.splice(3), [480, -120]);
  view.keys("G");
  assert.equal(turns.scrollTop, 900);
  view.keys("g", "g");
  assert.equal(turns.scrollTop, 0);
  view.keys("y", "y");
  assert.deepEqual(view.sent.at(-1), { type: "copy", turn: 1 });
});

test("the Chat view: o with no source selected, and yy with no answer, send nothing", () => {
  const view = chat();
  view.keymap("vim");
  view.press("Escape");
  view.keys("o", "J", "]", "f", "y", "y");
  assert.deepEqual(view.sent, [{ type: "ready" }]);
  assert.match(view.byId("notice").textContent, /no answer yet/);
});

test("the Chat view: the normal mode lists no command, and Enter asks", () => {
  const view = chat();
  view.keymap("vim");
  view.reply({ type: "turns", html: "", commands: [{ cmd: "/type", what: "Narrow" }] });
  view.type("/ty");
  assert.equal(view.byId("slash").hidden, false);
  // The list is open, so the first Esc closes it, and the second changes the mode.
  view.press("Escape");
  assert.equal(view.body.dataset.ishMode, "insert");
  view.press("Escape");
  assert.equal(view.byId("slash").hidden, true);
  const enter = view.press("Enter");
  assert.ok(enter.defaultPrevented && enter.stopped);
  assert.deepEqual(view.sent.at(-1), { type: "ask", text: "/ty", editing: false });
  assert.equal(view.body.dataset.ishMode, "normal");
});

test("the Chat view: Esc cancels an edit in the normal mode, and stops there", () => {
  const view = chat();
  view.keymap("vim");
  view.reply({ type: "fill", text: "why?", editing: true });
  view.press("Escape");
  const escape = view.press("Escape");
  assert.ok(escape.defaultPrevented && escape.stopped);
  assert.deepEqual(view.sent.at(-1), { type: "cancelEdit" });
  assert.equal(view.field.value, "");
});

for (const [name, open] of [["the Chat view", chat], ["the Search view", search]] as const) {
  test(`${name}: a dead key moves and types nothing, and AltGr is no shortcut`, () => {
    const view = open();
    view.keymap("vim");
    view.type("find the cap");
    const caret = { code: "BracketRight", shiftKey: true, keyCode: 229, isComposing: true };
    // In the insert mode, a dead key belongs to the text.
    assert.ok(!view.press("Dead", caret).defaultPrevented);
    view.press("Escape");
    assert.equal(view.field.selectionStart, 11);
    const dead = view.press("Dead", caret);
    assert.ok(dead.defaultPrevented && dead.stopped);
    assert.equal(view.field.selectionStart, 0);
    // Windows reports AltGr as ctrl and alt together.
    view.press("$", {
      ctrlKey: true,
      altKey: true,
      getModifierState: (key: string) => key === "AltGraph",
    });
    assert.equal(view.field.selectionStart, 11);
    // The page passes the key on to the field with all that names it.
    view.pressOn(view.at(), "Dead", { ...caret, isComposing: false });
    assert.equal(view.field.selectionStart, 0);
    assert.equal(view.field.value, "find the cap");
  });
}

test("the Chat view: ctrl+g changes the size in the normal mode too, and keeps the mode", () => {
  const view = chat();
  view.keymap("vim");
  view.type("one two");
  view.press("Escape");
  const event = view.press("g", { ctrlKey: true });
  assert.ok(event.defaultPrevented && event.stopped);
  assert.deepEqual(view.sent.at(-1), { type: "large" });
  assert.equal(view.sent.filter((message) => message.type === "large").length, 1);
  assert.equal(view.field.value, "one two");
  assert.equal(view.body.dataset.ishMode, "normal");
});
