// Run the script of the page of the Chat view against stand-ins for the
// page, and test how Tab finishes a filter word in its text box.

import { strict as assert } from "node:assert";
import { test } from "node:test";
import * as vm from "node:vm";

import { page } from "../src/chat";
import { candidateHtml } from "../src/html";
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
  querySelector(selector: string): unknown;
  addEventListener(name: string, listener: (event: unknown) => void): void;
  focus(): void;
  blur(): void;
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
    querySelector: () => null,
    blur: () => undefined,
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
  /** The listeners of the document. */
  const listeners = new Map<string, (event: unknown) => void>();
  const sent: Array<Record<string, unknown>> = [];
  const bodyClasses = new Set<string>();
  const timers: Array<{ run: () => void; after: number }> = [];
  const doc = {
    activeElement: null as unknown,
    hasFocus: () => true,
    getElementById: (id: string) => {
      if (!elements.has(id)) {
        elements.set(id, element());
      }
      return elements.get(id);
    },
    addEventListener: (name: string, listener: (event: unknown) => void) => void listeners.set(name, listener),
    body: {
      ...element(),
      classList: {
        toggle: (name: string, on: boolean) => void (on ? bodyClasses.add(name) : bodyClasses.delete(name)),
      },
    },
  };
  vm.runInNewContext(script, {
    acquireVsCodeApi: () => ({
      postMessage: (message: Record<string, unknown>) => sent.push(JSON.parse(JSON.stringify(message))),
    }),
    document: doc,
    setTimeout: (run: () => void, after: number) => timers.push({ run, after }),
    clearTimeout: (id?: number) => void (id !== undefined && delete timers[id - 1]),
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
  /** Click the button of the key bar that presses *keys*, as the page draws it. */
  const bar = (keys: string) => {
    assert.ok(page("n").includes(`data-press="${keys}"`), keys);
    byId("bars").listeners.get("click")?.({ target: { closest: () => ({ dataset: { press: keys } }) } });
  };
  return { listeners, bar, element: byId, doc, bodyClasses, question, slash, sent, type, press, reply, slashMouse, window, timers };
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

test("an example question goes in the field, and nothing is sent", () => {
  const page = started();
  page.question.focused = false;
  // The button has no answer and no turn around it.
  const button = {
    dataset: { action: "example" },
    textContent: "How do I run the tests?",
    closest: (selector: string) => (selector.includes("[data-action]") ? button : null),
  } as { dataset: Record<string, string>; textContent: string; closest(selector: string): unknown };
  const before = page.sent.length;
  const click = () =>
    page.element("turns").listeners.get("click")?.({ target: button, preventDefault: () => undefined });
  click();
  assert.equal(page.question.value, "How do I run the tests?");
  assert.equal(page.question.selectionStart, page.question.value.length);
  assert.ok(page.question.focused);
  // Another example takes its place, and a text of the person stays.
  button.textContent = "What does this tree do?";
  click();
  assert.equal(page.question.value, "What does this tree do?");
  page.type("my own question");
  click();
  assert.equal(page.question.value, "my own question");
  assert.equal(page.element("notice").textContent, "The field holds a text. Clear it first.");
  assert.equal(page.sent.length, before);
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

test("the size of the field changes by a message alone, and the text and the cursor stay", () => {
  const page = started();
  const pressed: string[] = [];
  page.element("large").setAttribute = (name, value) => void pressed.push(`${name}=${value}`);
  page.type("why does it stop");
  page.question.selectionStart = 3;
  page.reply({ type: "large", large: true });
  assert.ok(page.bodyClasses.has("ish-large"));
  assert.equal(page.question.value, "why does it stop");
  assert.equal(page.question.selectionStart, 3);
  page.press("Enter");
  assert.ok(page.bodyClasses.has("ish-large"), "a question that is sent keeps the size");
  page.reply({ type: "large", large: false });
  assert.ok(!page.bodyClasses.has("ish-large"));
  assert.deepEqual(pressed, ["aria-pressed=true", "aria-pressed=false"]);
});

test("the button beside Send asks for the other size, and keeps the cursor in the box", () => {
  const page = started();
  page.element("large").listeners.get("click")?.({});
  assert.deepEqual(page.sent.at(-1), { type: "large" });
  assert.equal(page.question.focused, true);
});

test("ctrl+g in the box asks for the other size once, and VS Code does not get the key", () => {
  const page = started();
  page.type("why");
  let stopped = 0;
  const stopPropagation = () => void stopped++;
  const event = page.press("g", { ctrlKey: true, stopPropagation });
  assert.equal(event.defaultPrevented, true);
  assert.equal(stopped, 1);
  assert.deepEqual(page.sent, [{ type: "ready" }, { type: "large" }]);
  assert.equal(page.question.value, "why");
});

test("g alone, and ctrl+g with one more modifier, change no size", () => {
  const page = started();
  for (const extra of [{}, { ctrlKey: true, shiftKey: true }, { ctrlKey: true, altKey: true }, { ctrlKey: true, metaKey: true }]) {
    assert.equal(page.press("g", extra).defaultPrevented, false);
  }
  assert.deepEqual(page.sent, [{ type: "ready" }]);
});

test("Enter sends in the large field, and Shift+Enter is left to the field for a new line", () => {
  const page = started();
  page.reply({ type: "large", large: true });
  page.type("one");
  assert.equal(page.press("Enter", { shiftKey: true }).defaultPrevented, false);
  assert.deepEqual(page.sent, [{ type: "ready" }]);
  assert.equal(page.press("Enter").defaultPrevented, true);
  assert.deepEqual(page.sent.at(-1), { type: "ask", text: "one", editing: false });
});

test("a list scrolls to its chosen row, which a large field leaves less room for", () => {
  const page = started();
  let scrolled = 0;
  page.slash.querySelector = (selector) =>
    selector === ".selected" ? { scrollIntoView: () => void scrolled++ } : null;
  page.reply({ type: "turns", html: "", commands: [{ cmd: "/type", what: "Narrow" }, { cmd: "/more", what: "More" }] });
  page.type("/");
  page.press("ArrowDown");
  assert.equal(scrolled, 2);
});

test("the large field and the answer share only the height that the small field leaves", () => {
  const html = page("n");
  // Neither the field nor the part around it starts from more than its small
  // size, so a large field never overflows a view that holds the small one.
  assert.match(html, /body\.ish-large #turns \{ flex: 4 1 0; \}/);
  assert.match(html, /body\.ish-large #bottom \{ flex: 3 0 auto; display: flex; flex-direction: column; \}/);
  assert.match(html, /body\.ish-large #ask \{ flex: 1 0 auto; \}/);
  assert.match(html, /body\.ish-large :is\(#slash, #help\) \{ box-sizing: border-box; max-height: 30vh; overflow-y: auto; \}/);
});

test("F1, the key bar, and the button name ctrl+g", () => {
  const html = page("n");
  assert.ok(html.includes("<dt>ctrl+g</dt><dd>make the question field large, or small again</dd>"));
  assert.ok(html.includes(
    '<button type="button" class="key" data-press="ctrl+g" title="Make the question field large, or small again" ' +
      'aria-label="large (^g)"><b>^g</b>large</button>',
  ));
  assert.match(html, /<button id="large" type="button" title="Make the question field large, or small again \(ctrl\+g\)"/);
});

test("a change of size brings the cursor of a box with the focus back into view", () => {
  const page = started();
  const calls: string[] = [];
  page.question.blur = () => void calls.push("blur");
  page.question.focus = () => void calls.push("focus");
  page.reply({ type: "large", large: true });
  assert.deepEqual(calls, [], "a box with no focus takes none");
  page.doc.activeElement = page.question;
  page.reply({ type: "large", large: false });
  assert.deepEqual(calls, ["blur", "focus"]);
});

test("a change of size follows an answer that shows its end, and leaves another one alone", () => {
  const page = started();
  const turns = Object.assign(page.element("turns"), { scrollHeight: 1700, clientHeight: 420, scrollTop: 1280 });
  // The large field takes height from the answer, so the end moves out of view.
  const toggle = page.doc.body.classList.toggle;
  page.doc.body.classList.toggle = (name, on) => {
    toggle(name, on);
    turns.clientHeight = on ? 160 : 420;
  };
  page.reply({ type: "large", large: true });
  assert.equal(turns.scrollTop, 1700);
  turns.scrollTop = 300;
  page.reply({ type: "large", large: false });
  assert.equal(turns.scrollTop, 300);
});

test("Tab finishes a filter word at the start of a line, and keeps the lines around it", () => {
  const page = started();
  page.type("why\ntype:co\nmore");
  page.question.selectionStart = "why\ntype:co".length;
  assert.equal(page.press("Tab").defaultPrevented, true);
  assert.deepEqual(page.sent.at(-1), { type: "complete", text: "why\ntype:co" });
  page.reply({ type: "completed", text: "why\ntype:co", completion: { text: "why\ntype:co", candidates: ["code", "config"] } });
  page.press("Enter");
  assert.equal(page.question.value, "why\ntype:code \nmore");
});

/** The page while an answer runs. */
function answering() {
  const page = started();
  page.reply({ type: "turns", html: "", busy: true });
  return page;
}

test("Enter with a follow-up while an answer runs keeps the text and the answer, and says to wait", () => {
  const page = answering();
  page.type("and then?");
  assert.equal(page.press("Enter").defaultPrevented, true);
  assert.deepEqual(page.sent, [{ type: "ready" }]);
  assert.equal(page.question.value, "and then?");
  assert.equal(page.element("notice").textContent, "Wait for the reply to finish.");
  // The reply takes the line away, and Enter then asks the follow-up.
  page.reply({ type: "turns", html: "", busy: false });
  assert.equal(page.element("notice").textContent, "");
  page.press("Enter");
  assert.deepEqual(page.sent.at(-1), { type: "ask", text: "and then?", editing: false });
});

test("the line that says to wait stays as the view is drawn again, until the reply is there", () => {
  const page = answering();
  page.type("and then?");
  page.press("Enter");
  page.reply({ type: "turns", html: "", busy: true, notice: "" });
  assert.equal(page.element("notice").textContent, "Wait for the reply to finish.");
  page.reply({ type: "turns", html: "", busy: false, notice: "Stopped. The last answer stays." });
  assert.equal(page.element("notice").textContent, "Stopped. The last answer stays.");
  // The next answer starts with no such line.
  page.reply({ type: "turns", html: "", busy: true, notice: "" });
  assert.equal(page.element("notice").textContent, "");
});

test("the Stop button stops the answer with a follow-up in the field, and Enter in an empty field does", () => {
  const page = answering();
  page.type("and then?");
  page.element("ask").listeners.get("submit")?.({ preventDefault: () => undefined });
  assert.deepEqual(page.sent, [{ type: "ready" }, { type: "stop" }]);
  assert.equal(page.question.value, "and then?");
  page.type("");
  page.press("Enter");
  assert.deepEqual(page.sent.at(-1), { type: "stop" });
  assert.equal(page.sent.length, 3);
});

/**
 * The page with *height* pixels of turns in a pane of 400. The last
 * question is at *asked* and takes *tall* pixels. The line of an `/about`
 * is at *aside*.
 */
function scrolling(height: number, asked: number, at: number, tall = 40, aside = 0) {
  const page = started();
  let top = at;
  const turns = Object.defineProperty(
    Object.assign(page.element("turns"), { scrollHeight: height, clientHeight: 400 }),
    "scrollTop",
    // A browser stops at the end.
    { get: () => top, set: (to: number) => void (top = Math.max(0, Math.min(to, turns.scrollHeight - 400))) },
  ) as Element & { scrollHeight: number; clientHeight: number; scrollTop: number };
  Object.assign(page.element("list"), {
    querySelectorAll: (selector: string) =>
      selector.endsWith(".aside")
        ? [{ offsetTop: aside, offsetHeight: 40 }]
        : [{ offsetTop: 20, offsetHeight: 40 }, { offsetTop: asked, offsetHeight: tall }],
  });
  /** Show the turns, which then take *next* pixels. */
  const show = (next: number, data: Record<string, unknown>) => {
    Object.defineProperty(page.element("list"), "innerHTML", {
      configurable: true,
      get: () => "",
      set: () => void (turns.scrollHeight = next),
    });
    page.reply({ type: "turns", html: "", ...data });
  };
  return { ...page, turns, show };
}

test("a long reply shows from its question, and stays there as the view is drawn again", () => {
  const { turns, show } = scrolling(500, 460, 100);
  show(1500, { scroll: "reply" });
  assert.equal(turns.scrollTop, 452);
  show(1500, {});
  assert.equal(turns.scrollTop, 452);
});

test("a reply a little longer than the pane keeps its question in view as the view is drawn again", () => {
  const { turns, show } = scrolling(500, 460, 100);
  show(880, { scroll: "reply" });
  assert.equal(turns.scrollTop, 452);
  show(880, {});
  assert.equal(turns.scrollTop, 452);
});

test("a short reply shows whole", () => {
  const { turns, show } = scrolling(500, 460, 100);
  show(700, { scroll: "reply" });
  assert.equal(turns.scrollTop, 300);
});

test("a reply to a question taller than a third of the pane shows the start of the answer", () => {
  // The question ends at 1060, a third of the pane above the answer.
  const { turns, show } = scrolling(1100, 460, 700, 600);
  show(2500, { scroll: "reply" });
  assert.ok(Math.abs(turns.scrollTop - (1060 - 400 / 3)) < 1, `${turns.scrollTop}`);
  const placed = turns.scrollTop;
  show(2500, {});
  assert.equal(turns.scrollTop, placed);
});

test("a short reply to a tall question shows whole", () => {
  const { turns, show } = scrolling(1100, 460, 700, 600);
  show(1200, { scroll: "reply" });
  assert.equal(turns.scrollTop, 800);
});

test("an answer above an /about shows from its question, and an /about from its line", () => {
  // The page put the line of the /about at the top, with the new answer above it.
  const { turns, show } = scrolling(1300, 460, 100, 40, 900);
  show(1300, { scroll: "turn" });
  assert.equal(turns.scrollTop, 452);
  show(2500, { scroll: "reply" });
  assert.equal(turns.scrollTop, 452);
  show(2500, { scroll: "end" });
  show(2600, { scroll: "about" });
  assert.equal(turns.scrollTop, 892);
});

test("an /about leaves a person who scrolled where they are", () => {
  const { turns, show } = scrolling(1300, 460, 100, 40, 900);
  show(1500, { scroll: "about" });
  assert.equal(turns.scrollTop, 100);
});

test("a reply leaves a person who scrolled where they are, and a question shows the end", () => {
  const { turns, show } = scrolling(900, 860, 100);
  show(1500, { scroll: "reply" });
  assert.equal(turns.scrollTop, 100);
  show(1600, { scroll: "end" });
  assert.equal(turns.scrollTop, 1200);
});

test("a short message shows over the turns for two seconds, and leaves the notice alone", () => {
  const view = started();
  view.reply({ type: "turns", html: "", notice: "Change the question." });
  view.reply({ type: "toast", text: "Copied the answer" });
  assert.equal(view.element("toast").textContent, "Copied the answer");
  assert.equal(view.element("notice").textContent, "Change the question.");
  // A second message starts the two seconds again.
  view.reply({ type: "toast", text: "Copied the answer" });
  const waiting = view.timers.filter((timer) => timer !== undefined);
  assert.deepEqual(waiting.map((timer) => timer.after), [2000]);
  waiting[0].run();
  assert.equal(view.element("toast").textContent, "");
  // The message takes no place in the layout.
  assert.match(page("n"), /#toast \{ position: absolute;/);
});

test("a click on an entry of the key bar does what its key does", () => {
  const view = started();
  view.reply({ type: "turns", html: "", commands: [{ cmd: "/new", what: "Start a new chat" }] });
  view.type("why?");
  view.bar("Enter");
  assert.deepEqual(view.sent.at(-1), { type: "ask", text: "why?", editing: false });
  view.bar("ctrl+g");
  assert.deepEqual(view.sent.at(-1), { type: "large" });
  view.type("type:");
  view.bar("Tab");
  assert.deepEqual(view.sent.at(-1), { type: "complete", text: "type:" });
  view.type("why");
  view.bar("Tab");
  assert.equal(view.question.value, "why");
  assert.match(view.slash.innerHTML, /data-candidate="type:"/);
});

test("complete in the key bar cuts no word of a question, and leaves it as it is until a choice", () => {
  const view = started();
  const complete = (at: number) => {
    view.type("why does\nit stop");
    view.question.selectionStart = at;
    view.bar("Tab");
    assert.equal(view.slash.hidden, false);
    assert.equal(view.question.value, "why does\nit stop");
    assert.equal(view.question.selectionStart, at);
  };
  complete(5);
  view.press("Escape");
  assert.equal(view.question.value, "why does\nit stop");
  complete(5);
  view.press("Enter");
  assert.equal(view.question.value, "why does lang:\nit stop");
  complete(9);
  view.press("Enter");
  assert.equal(view.question.value, "why does\nit lang: stop");
});

test("ask in the key bar asks while a list shows", () => {
  const view = started();
  view.reply({ type: "turns", html: "", commands: [{ cmd: "/new", what: "Start a new chat" }] });
  view.type("what is it");
  view.bar("Tab");
  view.bar("Enter");
  assert.deepEqual(view.sent.at(-1), { type: "ask", text: "what is it", editing: false });
  assert.equal(view.question.value, "");
  view.type("/ne");
  assert.equal(view.slash.hidden, false);
  view.bar("Enter");
  assert.deepEqual(view.sent.at(-1), { type: "ask", text: "/ne", editing: false });
  // The entry with the name of the list still takes the entry of the list.
  view.type("/ne");
  view.bar("Tab");
  assert.equal(view.question.value, "/new ");
});

test("commands in the key bar lists the commands, and keeps a text that is no command", () => {
  const view = started();
  view.reply({ type: "turns", html: "", commands: [{ cmd: "/new", what: "Start a new chat" }] });
  view.type("");
  view.bar("commands");
  assert.equal(view.question.value, "/");
  assert.equal(view.slash.hidden, false);
  assert.match(view.slash.innerHTML, /data-cmd="\/new"/);
  view.type("why?");
  view.bar("commands");
  assert.equal(view.question.value, "why?");
  assert.equal(view.element("notice").textContent, "A command starts the text. Clear the field first.");
});

test("stop shows in the key bar while an answer runs, and keeps the text of the field", () => {
  const view = started();
  view.reply({ type: "turns", html: "", busy: true });
  assert.ok(view.bodyClasses.has("ish-busy"));
  view.type("the next question");
  view.bar("stop");
  assert.deepEqual(view.sent.at(-1), { type: "stop" });
  assert.equal(view.question.value, "the next question");
  view.reply({ type: "turns", html: "", busy: false });
  assert.ok(!view.bodyClasses.has("ish-busy"));
  assert.ok(page("n").includes(
    'body:not(.ish-busy) .key[data-press="stop"], body.ish-busy .key[data-press="Enter"] { display: none; }',
  ));
});

test("stop in the key bar names its key only while the field is empty", () => {
  const view = started();
  view.reply({ type: "turns", html: "", busy: true });
  const shows = () => (view.bodyClasses.has("ish-text") ? "stop alone" : "stop with its key");
  view.type("later");
  assert.equal(shows(), "stop alone");
  // Enter does not stop the answer, so a text of blanks counts as empty, as Enter reads it.
  view.type("  ");
  assert.equal(shows(), "stop with its key");
  view.reply({ type: "fill", text: "why?", editing: true });
  assert.equal(shows(), "stop alone");
  view.press("Escape");
  assert.equal(view.question.value, "");
  assert.equal(shows(), "stop with its key");
  view.reply({ type: "turns", html: "", busy: false });
  view.type("why?");
  view.press("Enter");
  assert.equal(shows(), "stop with its key");
  const html = page("n");
  const stops = [...html.matchAll(/<button [^>]*data-press="stop"[^>]*>.*?<\/button>/g)].map(([button]) => button);
  const about = 'data-press="stop" title="Stop the answer that runs"';
  const pair = [
    `<button type="button" class="key" ${about} aria-label="stop (↵)"><b>↵</b>stop</button>`,
    `<button type="button" class="key bare" ${about} aria-label="stop">stop</button>`,
  ];
  // One pair for the bar of each keymap and mode.
  assert.deepEqual(stops, [...pair, ...pair, ...pair]);
  assert.ok(html.includes(
    'body.ish-text .key[data-press="stop"]:not(.bare), body:not(.ish-text) .key.bare { display: none; }',
  ));
});

test("the key card of the chat opens and closes from the box, the bar, and any place of the page", () => {
  const view = started();
  const card = () => view.element("help").hidden === false;
  const beside = { closest: () => null };
  const key = (name: string) => {
    const event = { key: name, target: beside, stopped: false, preventDefault() {}, stopPropagation() { this.stopped = true; } };
    view.listeners.get("keydown")?.(event);
    return event.stopped;
  };
  view.bar("F1");
  assert.ok(card());
  view.listeners.get("mousedown")?.({ target: beside });
  assert.ok(!card());
  assert.ok(key("F1"), "F1 on a source stops before the command palette of VS Code");
  assert.ok(card());
  assert.ok(key("Escape"));
  assert.ok(!card());
  view.press("F1", { stopPropagation() {} });
  view.press("Escape");
  assert.ok(!card());
  assert.ok(!key("Escape"), "with no card, Esc stays with the page");
});

test("the buttons and the keys of a source open it to the side, and copy its place", () => {
  const view = started();
  view.element("list").querySelector = () => null;
  Object.assign(view.element("list"), { querySelectorAll: () => [] });
  const dataset = { turn: "0", source: "2" };
  const click = (action: string) => {
    const button = { dataset: { ...dataset, action }, closest: () => null };
    view.element("turns").listeners.get("click")?.({ target: { closest: () => button }, preventDefault() {} });
    return view.sent.at(-1);
  };
  assert.deepEqual(click("openSide"), { type: "openSide", turn: 0, source: 2 });
  assert.deepEqual(click("copyPlace"), { type: "copyPlace", turn: 0, source: 2 });
  const target = { closest: (selector: string) => (selector === ".source" ? { querySelector: () => ({ dataset }) } : null) };
  const key = (name: string, extra: Record<string, unknown>) => {
    view.listeners.get("keydown")?.({ key: name, target, preventDefault() {}, stopPropagation() {}, ...extra });
    return view.sent.at(-1);
  };
  view.type("why?");
  view.press("Enter", { ctrlKey: true });
  assert.deepEqual(view.sent.at(-1), { type: "ask", text: "why?", editing: false }, "in the field, the key asks");
  view.sent.length = 0;
  assert.deepEqual(key("Enter", { ctrlKey: true }), { type: "openSide", turn: 0, source: 2 });
  assert.deepEqual(key("y", { ctrlKey: true }), { type: "copyPlace", turn: 0, source: 2 });
  assert.equal(view.sent.length, 2);
  key("Enter", {});
  key("y", { ctrlKey: true, shiftKey: true });
  assert.equal(view.sent.length, 2, "Enter alone stays with the link");
});

test("a list of sources that a person opened stays open when the page is drawn again", () => {
  const view = started();
  const fold = (turn: string) => ({ open: false, dataset: { turn } });
  let folds = [fold("0"), fold("1")];
  Object.assign(view.element("list"), { querySelectorAll: (selector: string) => (selector === ".read-list" ? folds : []) });
  const toggle = (target: unknown) => view.element("list").listeners.get("toggle")?.({ target });
  const draw = (title: string) => {
    folds = [fold("0"), fold("1")];
    view.reply({ type: "turns", html: "", title });
    return folds.map(({ open }) => open);
  };
  draw("why?");
  folds[1].open = true;
  toggle(folds[1]);
  assert.deepEqual(draw("why?"), [false, true]);
  folds[1].open = false;
  toggle(folds[1]);
  assert.deepEqual(draw("why?"), [false, false]);
  folds[0].open = true;
  toggle(folds[0]);
  assert.deepEqual(draw("another chat"), [false, false]);
});

test("the buttons of a source stay in the layout, so Tab reaches them from the source", () => {
  assert.match(page("n"), /\.source \.row-actions \{ [^}]*display: flex; opacity: 0; pointer-events: none; \}/);
  assert.match(
    page("n"),
    /\.source:is\(:hover, :has\(:focus-visible\)\) \.row-actions \{ opacity: 1; pointer-events: auto; \}/,
  );
});
