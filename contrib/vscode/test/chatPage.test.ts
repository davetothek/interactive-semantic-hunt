// Run the script of the page of the Chat view against stand-ins for the
// page, and test how Tab finishes a filter word in its text box.

import { strict as assert } from "node:assert";
import { test } from "node:test";
import * as vm from "node:vm";

import { candidateHtml, page } from "../src/chat";
import { pageScript } from "./page_script";

interface Element {
  value: string;
  textContent: string;
  hidden: boolean;
  innerHTML: string;
  selectionStart: number;
  focused: boolean;
  dataset: Record<string, string>;
  listeners: Map<string, (event: unknown) => void>;
  addEventListener(name: string, listener: (event: unknown) => void): void;
  focus(): void;
  setSelectionRange(start: number, end: number): void;
  setAttribute(name: string, value: string): void;
}

function element(): Element {
  const listeners = new Map<string, (event: unknown) => void>();
  return {
    value: "",
    textContent: "",
    hidden: false,
    innerHTML: "",
    selectionStart: 0,
    focused: false,
    dataset: {},
    listeners,
    addEventListener: (name, listener) => listeners.set(name, listener),
    focus() {
      this.focused = true;
    },
    setSelectionRange(start) {
      this.selectionStart = start;
    },
    setAttribute: () => undefined,
  };
}

/** The page, started, with the text of the box and what it sends. */
function started() {
  const script = pageScript(page("n"), "n");
  const elements = new Map<string, Element>();
  const window = new Map<string, (event: unknown) => void>();
  const sent: Array<Record<string, unknown>> = [];
  vm.runInNewContext(script, {
    acquireVsCodeApi: () => ({
      postMessage: (message: Record<string, unknown>) => sent.push(JSON.parse(JSON.stringify(message))),
    }),
    document: {
      getElementById: (id: string) => {
        if (!elements.has(id)) {
          elements.set(id, element());
        }
        return elements.get(id);
      },
      addEventListener: () => undefined,
      body: { ...element(), classList: { toggle: () => undefined } },
    },
    window: { addEventListener: (name: string, listener: (event: unknown) => void) => window.set(name, listener) },
  });
  const question = elements.get("question") as Element;
  const slash = elements.get("slash") as Element;
  const type = (text: string) => {
    question.value = text;
    question.selectionStart = text.length;
    question.listeners.get("input")?.({});
  };
  const press = (key: string, extra: Record<string, unknown> = {}) => {
    const event = { key, defaultPrevented: false, preventDefault() { this.defaultPrevented = true; }, ...extra };
    question.listeners.get("keydown")?.(event);
    return event;
  };
  const reply = (data: Record<string, unknown>) => window.get("message")?.({ data });
  const slashMouse = (target: Element | null) =>
    slash.listeners.get("mousedown")?.({ target: { closest: () => target }, preventDefault() {} });
  const byId = (id: string) => {
    if (!elements.has(id)) {
      elements.set(id, element());
    }
    return elements.get(id) as Element;
  };
  return { element: byId, question, slash, sent, type, press, reply, slashMouse, window };
}

test("Tab on a filter word asks the server to finish it, and keeps the focus in the box", () => {
  const page = started();
  page.type("how does it work ty");
  const event = page.press("Tab");
  assert.equal(event.defaultPrevented, true);
  assert.deepEqual(page.sent.at(-1), { type: "complete", text: "how does it work ty" });
});

test("Tab on a word that is no filter word leaves the key to the browser", () => {
  const page = started();
  page.type("how does it work");
  const event = page.press("Tab");
  assert.equal(event.defaultPrevented, false);
  page.type("");
  assert.equal(page.press("Tab").defaultPrevented, false);
  page.type("ty");
  // Shift+Tab and a chord move the focus as a browser does.
  assert.equal(page.press("Tab", { shiftKey: true }).defaultPrevented, false);
  assert.equal(page.press("Tab", { ctrlKey: true }).defaultPrevented, false);
  assert.deepEqual(page.sent, [{ type: "ready" }]);
});

test("a reply grows the word, then lists several candidates to take with Tab", () => {
  const page = started();
  page.type("ty");
  page.press("Tab");
  page.reply({ type: "completed", text: "ty", completion: { text: "type:", candidates: ["type:"] } });
  // The word grew, so the page asks again for the values.
  assert.equal(page.question.value, "type:");
  page.type("type:");
  page.press("Tab");
  page.reply({
    type: "completed",
    text: "type:",
    completion: { text: "type:", candidates: ["code", "doc"] },
  });
  assert.equal(page.slash.hidden, false);
  assert.ok(page.slash.innerHTML.includes('data-candidate="code"'));
  assert.ok(page.slash.innerHTML.includes('data-candidate="doc"'));
  // Down to the second, and Tab takes it.
  page.press("ArrowDown");
  const taken = page.press("Tab");
  assert.equal(taken.defaultPrevented, true);
  assert.equal(page.question.value, "type:doc ");
  assert.equal(page.slash.hidden, true);
});

test("Enter takes the chosen candidate and sends nothing", () => {
  const page = started();
  page.type("under:");
  page.reply({
    type: "completed",
    text: "under:",
    completion: { text: "under:", candidates: ["/src/", "/docs/"] },
  });
  const before = page.sent.length;
  const event = page.press("Enter");
  assert.equal(event.defaultPrevented, true);
  assert.equal(page.question.value, "under:/src/ ");
  assert.equal(page.sent.length, before);
});

test("a click takes a candidate, and Escape hides the list", () => {
  const page = started();
  page.type("type:");
  const reply = { type: "completed", text: "type:", completion: { text: "type:", candidates: ["code", "doc"] } };
  page.reply(reply);
  const row = element();
  row.dataset = { candidate: "doc" };
  page.slashMouse(row);
  assert.equal(page.question.value, "type:doc ");
  page.type("type:");
  page.reply(reply);
  assert.equal(page.slash.hidden, false);
  assert.equal(page.press("Escape").defaultPrevented, true);
  assert.equal(page.slash.hidden, true);
  assert.equal(page.question.value, "type:");
});

test("a reply for a text that changed since is dropped", () => {
  const page = started();
  page.type("ty");
  page.press("Tab");
  page.type("tyx");
  page.reply({ type: "completed", text: "ty", completion: { text: "type:", candidates: ["type:", "typo:"] } });
  assert.equal(page.question.value, "tyx");
  assert.equal(page.slash.hidden, true);
});

test("the cursor decides the word, and the text after it stays", () => {
  const page = started();
  page.type("ty and more");
  page.question.selectionStart = 2;
  page.press("Tab");
  assert.deepEqual(page.sent.at(-1), { type: "complete", text: "ty" });
  page.reply({ type: "completed", text: "ty", completion: { text: "type:", candidates: ["type:"] } });
  assert.equal(page.question.value, "type: and more");
});

test("the commands keep Tab while the text is a command", () => {
  const page = started();
  page.reply({ type: "turns", html: "", commands: [{ cmd: "/type", what: "Narrow" }] });
  page.type("/ty");
  const event = page.press("Tab");
  assert.equal(event.defaultPrevented, true);
  assert.equal(page.question.value, "/type ");
  assert.deepEqual(page.sent, [{ type: "ready" }]);
});

test("a candidate that comes from a tree is escaped as HTML", () => {
  const html = candidateHtml(['a"><img src=x onerror=alert(1)>', "b&c"], 0);
  assert.ok(!html.includes("<img"));
  assert.ok(html.includes("&lt;img"));
  assert.ok(html.includes("b&amp;c"));
  assert.ok(html.includes("&quot;"));
  assert.ok(html.includes('class="slash-row selected"'));
});

test("a candidate row of the Chat view holds the candidate alone", () => {
  const html = candidateHtml(["code"], 0);
  assert.ok(!html.includes("finish the filter word"));
  assert.ok(!html.includes("slash-what"));
});

test("F1 shows the keys of the chat, and Escape closes them", () => {
  const page = started();
  const help = () => page.element("help");
  const event = page.press("F1", { stopPropagation: () => undefined });
  assert.equal(event.defaultPrevented, true);
  assert.equal(help().hidden, false);
  page.press("Escape");
  assert.equal(help().hidden, true);
});

test("the title of a chat and the pill of its side head the view", () => {
  const page = started();
  page.reply({ type: "turns", html: "", title: "Why chunks are capped", side: "This machine" });
  assert.equal(page.element("head").hidden, false);
  assert.equal(page.element("title").textContent, "Why chunks are capped");
  assert.equal(page.element("pill").textContent, "This machine");
  page.reply({ type: "turns", html: "", title: "" });
  assert.equal(page.element("head").hidden, true);
});

test("the page takes the accent of the side from its theme", () => {
  const html = page("n");
  assert.match(html, /body\.remote \{ --ish-accent: var\(--ish-server\); \}/);
  assert.match(html, /--ish-local: #b4460a; --ish-server: #0b6e7f;/);
});

test("the box takes no focus that no command asks for, so a selection stays", () => {
  const page = started();
  page.window.get("focus")?.({});
  assert.equal(page.question.focused, false);
});

test("a command that shows the chat puts the cursor in the box", () => {
  const page = started();
  page.reply({ type: "focus" });
  assert.equal(page.question.focused, true);
});
