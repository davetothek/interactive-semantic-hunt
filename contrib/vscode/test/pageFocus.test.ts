// Where the focus of the keyboard goes on the two pages: the script of
// each page, run against a stand-in that knows which element has the
// focus, and whether the page or the editor beside it has it.

import { strict as assert } from "node:assert";
import { test } from "node:test";
import * as vm from "node:vm";

import { page } from "../src/chat";
import { searchPage } from "../src/searchPage";
import { canvas, measuring, pageScript } from "./page_script";

type Listener = (event: unknown) => void;
type Target = { closest(selector: string): unknown };

/** The listeners of one element, by event. */
class Listeners {
  private readonly by = new Map<string, Listener[]>();

  readonly addEventListener = (name: string, listener: Listener): void => {
    this.by.set(name, [...(this.by.get(name) ?? []), listener]);
  };

  fire(name: string, event: unknown): void {
    for (const listener of this.by.get(name) ?? []) {
      listener(event);
    }
  }
}

/** A place of a page that matches each of *selectors*, with *more* as its fields. */
function place(selectors: string[], more: Record<string, unknown> = {}): Target & Record<string, unknown> {
  const made: Target & Record<string, unknown> = {
    ...more,
    closest: (selector) => (selector.split(", ").some((one) => selectors.includes(one)) ? made : null),
  };
  return made;
}

/** A page, started, with the focus in the page or, with *inPage* false, in the editor beside it. */
function started(html: string, fieldId: string, inPage: boolean) {
  const elements = new Map<string, ReturnType<typeof element>>();
  /** The id of each element that the script gave the focus, in order. */
  const focused: string[] = [];
  const documentListeners = new Listeners();
  const window = new Listeners();
  const body = { dataset: {}, classList: { toggle: () => undefined } };
  const doc = {
    body,
    activeElement: body as unknown,
    inPage,
    hasFocus: () => doc.inPage,
    getElementById: (id: string) => byId(id),
    createElement: canvas,
    addEventListener: documentListeners.addEventListener,
  };

  function element(id: string) {
    const listeners = new Listeners();
    const made = {
      ...place([]),
      value: "", textContent: "", innerHTML: "", hidden: id === "help", dataset: {}, classList: { toggle: () => undefined },
      selectionStart: 0, selectionEnd: 0, scrollTop: 0, scrollHeight: 900, clientHeight: 300,
      listeners,
      addEventListener: listeners.addEventListener,
      focus() {
        focused.push(id);
        doc.activeElement = made;
        doc.inPage = true;
      },
      blur: () => void (doc.activeElement = body),
      setSelectionRange: () => undefined,
      setAttribute: () => undefined,
      scrollIntoView: () => undefined,
      querySelector: (): unknown => null,
      querySelectorAll: () => [],
    };
    return made;
  }
  function byId(id: string): ReturnType<typeof element> {
    const made = elements.get(id) ?? element(id);
    elements.set(id, made);
    return made;
  }
  vm.runInNewContext(pageScript(html, "n"), {
    acquireVsCodeApi: () => ({ postMessage: () => undefined }),
    document: doc,
    window: { addEventListener: window.addEventListener, getSelection: () => "" },
    navigator: { platform: "Linux x86_64" },
    ...measuring(() => undefined),
    CSS: { escape: (value: string) => value },
    setTimeout: () => 0,
    clearTimeout: () => undefined,
  });

  const event = (more: Record<string, unknown>) => ({
    defaultPrevented: false,
    preventDefault() {
      this.defaultPrevented = true;
    },
    stopPropagation: () => undefined,
    getModifierState: () => false,
    ...more,
  });
  /** Press the mouse on *target* of the element *id*, and say whether the press can move the focus. */
  const mouse = (id: string, target: Target) => {
    const down = event({ target });
    byId(id).listeners.fire("mousedown", down);
    documentListeners.fire("mousedown", down);
    return !down.defaultPrevented;
  };
  /** The button of the key bar that presses *keys*. */
  const button = (keys: string) => {
    assert.ok(html.includes(`data-press="${keys}"`), keys);
    return place(["[data-press]", `[data-press="${keys}"]`], { dataset: { press: keys } });
  };
  return {
    doc, body, focused, byId, mouse, button,
    field: byId(fieldId),
    card: () => byId("help").hidden === false,
    /** Give the focus to the editor. */
    toEditor(): void {
      doc.activeElement = body;
      doc.inPage = false;
      focused.length = 0;
    },
    reply: (data: Record<string, unknown>) => window.fire("message", { data }),
    /** Click *target* of the key bar, with the press before it. */
    click(target: Target): void {
      if (mouse("bars", target)) {
        doc.activeElement = target;
        doc.inPage = true;
      }
      byId("bars").listeners.fire("click", event({ target }));
    },
    /** Press *key* where the focus is. The editor takes it when it has the focus. */
    press(key: string): void {
      if (!doc.inPage) {
        return;
      }
      const down = event({ key, target: doc.activeElement === body ? place([]) : doc.activeElement });
      if (doc.activeElement === byId(fieldId)) {
        byId(fieldId).listeners.fire("keydown", down);
      }
      documentListeners.fire("keydown", down);
    },
  };
}

const PAGES = [
  ["the Search view", (inPage = true) => started(searchPage("n"), "query", inPage)],
  ["the Chat view", (inPage = true) => started(page("n"), "question", inPage)],
] as const;

for (const [name, open] of PAGES) {
  test(`${name}: a page that starts or gets its keymap leaves the focus in the editor`, () => {
    const view = open(false);
    view.reply({ type: "keymap", keymap: "vim" });
    view.reply({ type: "keymap", keymap: "standard" });
    assert.deepEqual(view.focused, []);
  });

  test(`${name}: a keymap that arrives with the card open leaves the focus in the editor`, () => {
    const view = open();
    view.press("F1");
    assert.ok(view.card());
    view.toEditor();
    view.reply({ type: "keymap", keymap: "vim" });
    assert.deepEqual(view.focused, []);
  });

  test(`${name}: a keymap with no card open moves no focus, so a selection on the page stays`, () => {
    const view = open();
    view.doc.activeElement = view.body;
    view.focused.length = 0;
    view.reply({ type: "keymap", keymap: "vim" });
    assert.deepEqual(view.focused, []);
  });

  test(`${name}: a click on keys from the editor opens a card that Esc and F1 close`, () => {
    for (const key of ["Escape", "F1"]) {
      const view = open();
      view.toEditor();
      view.click(view.button("F1"));
      assert.ok(view.card());
      assert.equal(view.doc.activeElement, view.field);
      view.press(key);
      assert.ok(!view.card(), key);
    }
  });

  test(`${name}: a click on keys gives the focus to the field from a control of the page`, () => {
    const view = open();
    view.doc.activeElement = place(["button"]);
    view.click(view.button("F1"));
    assert.equal(view.doc.activeElement, view.field);
  });

  test(`${name}: keys pressed with the keyboard keeps the focus, so a second Enter closes the card`, () => {
    const view = open();
    const keys = view.button("F1");
    view.doc.activeElement = keys;
    view.focused.length = 0;
    view.click(keys);
    assert.ok(view.card());
    assert.equal(view.doc.activeElement, keys);
    view.click(keys);
    assert.ok(!view.card());
    assert.deepEqual(view.focused, []);
  });

  test(`${name}: a press on the key bar moves no focus, and a click on an entry closes the card and gives it to the field`, () => {
    const view = open();
    assert.ok(!view.mouse("bars", view.button("Tab")));
    view.press("F1");
    view.doc.activeElement = place(["button"]);
    // The keyboard clicks a button with no press of the mouse, so nothing else closes the card.
    view.byId("bars").listeners.fire("click", { target: view.button("Tab") });
    assert.ok(!view.card());
    assert.equal(view.doc.activeElement, view.field);
  });

  test(`${name}: a card that closes gives the focus back that a press in it took, and no other`, () => {
    const view = open();
    view.press("F1");
    view.doc.activeElement = view.body;
    view.focused.length = 0;
    view.press("Escape");
    assert.ok(!view.card());
    assert.equal(view.focused.length, 1);
    view.press("F1");
    const link = place(["a"]);
    view.doc.activeElement = link;
    view.focused.length = 0;
    view.press("Escape");
    assert.ok(!view.card());
    assert.equal(view.doc.activeElement, link);
    assert.deepEqual(view.focused, []);
  });
}

test("the Search view: the query field takes the focus that its page has", () => {
  assert.deepEqual(started(searchPage("n"), "query", true).focused, ["query"]);
});

test("the Chat view: a press on a button of a source leaves the focus in the field", () => {
  const view = started(page("n"), "question", true);
  assert.ok(!view.mouse("turns", place([".row-action"])));
  assert.ok(view.mouse("turns", place([".row"])), "a press on the text of an answer can select it");
});
