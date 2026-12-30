import { strict as assert } from "node:assert";
import { test } from "node:test";
import * as vm from "node:vm";

import { pageScript } from "./page_script";

import {
  bodyOf,
  CHAT_ACTIONS_AFTER,
  ChatBook,
  chatActionAdvice,
  chatIsGone,
  filterArgs,
  filtersLine,
  MAX_KEPT,
  needsLogin,
  parseChanged,
  parseKept,
  parseKeptTurns,
  parseListing,
  placeLine,
  titleOf,
  lacksChat,
  linkCitations,
  NEEDS_ISH,
  page,
  parseReply,
  turnNote,
  searchedElse,
  sourceLabel,
  type Turn,
  withoutValue,
  readsLine,
  turnsHtml,
  updateAdvice,
} from "../src/chat";

/** A reply as the chat tool of ish-mcp writes one. */
const REPLY = JSON.stringify({
  covered: true,
  chat: "4e77995ede6e",
  searched: ["how is the watchdog configured"],
  text: "# How is the watchdog set up?\n\nThe boot code arms it [1], and a test checks it [2].\n",
  cited: [
    {
      n: 1,
      path: "src/boot.c",
      name: null,
      type: "code",
      location: { kind: "lines", start: 12, end: 27 },
      kind: "function",
      symbol: "arm_watchdog",
      url: "file:///srv/fw/src/boot.c#L12-27",
    },
    {
      n: 2,
      path: "docs/plan.pptx",
      type: "doc",
      location: { kind: "slides", start: 3, end: 3 },
      symbol: "Plan",
      url: "https://docs.example.com/plan.pptx",
    },
  ],
});

test("a reply gives the chat, the text, and the source of each marker", () => {
  const reply = parseReply(REPLY);
  assert.equal(reply.chat, "4e77995ede6e");
  assert.deepEqual(reply.searched, ["how is the watchdog configured"]);
  assert.deepEqual(reply.cited[0], {
    n: 1,
    path: "src/boot.c",
    symbol: "arm_watchdog",
    type: "code",
    url: "file:///srv/fw/src/boot.c#L12-27",
    line: 12,
    end: 27,
  });
  // A source with no lines, such as a slide, has a path and no line.
  assert.equal(reply.cited[1].line, undefined);
});

test("a reply of a partial answer gives its note", () => {
  const reply = parseReply(JSON.stringify({ ...JSON.parse(REPLY), note: "no index here" }));
  assert.equal(reply.note, "no index here");
  assert.equal(parseReply(REPLY).note, undefined);
  assert.equal(parseReply(JSON.stringify({ ...JSON.parse(REPLY), note: "" })).note, undefined);
});

test("the note of a turn joins how it was asked and the note of the reply", () => {
  assert.equal(turnNote(undefined, undefined), undefined);
  assert.equal(turnNote("started again.", undefined), "started again.");
  assert.equal(turnNote(undefined, "no index here"), "no index here");
  assert.equal(turnNote("started again.", "no index here"), "started again. no index here");
});

test("a reply that is no reply is an error, not an answer", () => {
  assert.throws(() => parseReply("the server broke"), /not JSON/);
  assert.throws(() => parseReply("null"), /no chat/);
  assert.throws(() => parseReply('{"text": "an answer"}'), /no chat/);
  assert.throws(() => parseReply('{"chat": "", "text": "an answer"}'), /no chat/);
});

test("a reply with parts that are missing or wrong still reads", () => {
  const reply = parseReply(
    JSON.stringify({ chat: "c1", text: "Short.", cited: [3, { n: "1" }, null], searched: [7] }),
  );
  assert.deepEqual(reply, { chat: "c1", text: "Short.", cited: [], searched: [] });
});

test("the heading that repeats the question is left out", () => {
  const text = parseReply(REPLY).text;
  assert.equal(
    bodyOf(text, "How is the watchdog set up?"),
    "The boot code arms it [1], and a test checks it [2].\n",
  );
  // Another heading is part of the answer.
  assert.equal(bodyOf("# Steps\n\nFirst.", "How?"), "# Steps\n\nFirst.");
  assert.equal(bodyOf("It resets. [1]", "It resets. [1]"), "It resets. [1]");
});

test("a source reads as its path and its lines", () => {
  const [code, slide] = parseReply(REPLY).cited;
  assert.equal(sourceLabel(code), "src/boot.c:12–27");
  assert.equal(sourceLabel({ ...code, end: 12 }), "src/boot.c:12");
  assert.equal(sourceLabel(slide), "docs/plan.pptx");
});

test("each marker of a reply becomes a chip that links to its source", () => {
  const html = "<p>It arms it [1], and <em>checks</em> it [2]. See [3].</p>";
  assert.equal(
    linkCitations(html, 2),
    '<p>It arms it <a class="chip" href="#" data-cite="1" aria-label="Source 1">1</a>, and ' +
      '<em>checks</em> it <a class="chip" href="#" data-cite="2" aria-label="Source 2">2</a>. ' +
      "See [3].</p>",
  );
});

test("a marker in code, or in a tag, stays as it is", () => {
  const html = '<p title="[1]">a[1]</p><pre><code>x = y[1]</code></pre><p>b [1]</p>';
  const linked = linkCitations(html, 1);
  assert.equal(linked.match(/data-cite/g)?.length, 2);
  assert.ok(linked.includes('<p title="[1]">'));
  assert.ok(linked.includes("<pre><code>x = y[1]</code></pre>"));
});

test("a search for other words than the question is named", () => {
  assert.equal(searchedElse({ question: "why?", searched: ["why?"] }), false);
  assert.equal(searchedElse({ question: "why?", searched: [] }), false);
  assert.equal(searchedElse({ question: "and then?", searched: ["the watchdog timeout"] }), true);
});

test("an ish with no chat tool gets the version to update to", () => {
  assert.equal(lacksChat("Unknown tool: chat"), true);
  assert.equal(lacksChat("No language model is set."), false);
  assert.ok(updateAdvice().includes(NEEDS_ISH));
});

test("the turns show the question, the answer, and its sources", () => {
  const reply = parseReply(REPLY);
  const turn: Turn = {
    question: "How is the <watchdog> set up?",
    html: "<p>The boot code arms it [1].</p>",
    cited: reply.cited,
    searched: ["the watchdog setup"],
  };
  const html = turnsHtml([turn]);
  assert.ok(html.includes('<div class="question">How is the &lt;watchdog&gt; set up?</div>'));
  assert.ok(html.includes('<div class="searched">Searched for: the watchdog setup</div>'));
  assert.ok(html.includes('<a class="chip" href="#" data-cite="1" aria-label="Source 1">1</a>'));
  assert.ok(
    html.includes(
      '<a class="row" href="#" data-turn="0" data-source="0"><span class="chip">1</span>' +
        '<span class="row-name">arm_watchdog</span><span class="dim row-where">src/boot.c:12–27</span>',
    ),
  );
  // A server that reports no steps and no footer gets none.
  assert.ok(!html.includes('class="steps"'));
  assert.ok(!html.includes('class="footer"'));
});

test("the note of a turn is escaped before it goes into the HTML", () => {
  const turn: Turn = {
    question: "q",
    html: "<p>a</p>",
    cited: [],
    searched: [],
    note: turnNote(undefined, "ish has no index of /tmp/<b>a&b</b>."),
  };
  const html = turnsHtml([turn]);
  assert.ok(html.includes('<div class="searched">ish has no index of /tmp/&lt;b&gt;a&amp;b&lt;/b&gt;.</div>'));
  assert.ok(!html.includes("<b>"));
});

test("a turn on its way, a turn that failed, and no turn each say so", () => {
  const waiting: Turn = { question: "why?", cited: [], searched: [] };
  assert.ok(turnsHtml([waiting]).includes('class="waiting"'));
  const failed: Turn = { ...waiting, error: "No language <model> is set." };
  assert.ok(turnsHtml([failed]).includes('<div class="error">No language &lt;model&gt; is set.</div>'));
  assert.ok(turnsHtml([]).includes('class="empty"'));
  // An answer with no source has no list.
  assert.ok(!turnsHtml([{ ...waiting, html: "<p>Short.</p>" }]).includes("<ol"));
});

test("the page runs its own script alone, and loads nothing", () => {
  const html = page("abc123");
  assert.ok(html.includes("default-src 'none'"));
  assert.ok(html.includes("script-src 'nonce-abc123'"));
  assert.ok(html.includes('<script nonce="abc123">'));
  assert.ok(!/src=|https?:\/\//.test(html));
});

test("the page puts a filled text in the question field, and sends nothing", () => {
  // "Chat about this" of the picker sends the start of a question. Run
  // the script of the page against stand-ins for the page and the API.
  const script = pageScript(page("abc123"), "abc123");
  const listeners = new Map<string, (event: unknown) => void>();
  const element = () => ({
    value: "",
    focused: false,
    selection: [0, 0],
    disabled: false,
    textContent: "",
    innerHTML: "",
    scrollTop: 0,
    scrollHeight: 0,
    dataset: {},
    addEventListener: () => undefined,
    focus() {
      this.focused = true;
    },
    setSelectionRange(start: number, end: number) {
      this.selection = [start, end];
    },
  });
  const elements = new Map<string, ReturnType<typeof element>>();
  const sent: unknown[] = [];
  vm.runInNewContext(script, {
    acquireVsCodeApi: () => ({ postMessage: (message: unknown) => sent.push(message) }),
    document: {
      getElementById: (id: string) => {
        if (!elements.has(id)) {
          elements.set(id, element());
        }
        return elements.get(id);
      },
      addEventListener: () => undefined,
      body: { classList: { toggle: () => undefined } },
    },
    window: {
      addEventListener: (name: string, listener: (event: unknown) => void) =>
        listeners.set(name, listener),
    },
  });
  listeners.get("message")?.({ data: { type: "fill", text: "About fuse in a.py:1-9: " } });
  const question = elements.get("question");
  assert.equal(question?.value, "About fuse in a.py:1-9: ");
  assert.equal(question?.focused, true);
  assert.deepEqual(question?.selection, [24, 24]);
  // The page said it was ready, and asked nothing. Its objects come from
  // another realm, so compare them as JSON.
  assert.deepEqual(JSON.parse(JSON.stringify(sent)), [{ type: "ready" }]);
});

test("the filters travel as arguments only when they name a value", () => {
  assert.deepEqual(filterArgs({ types: [], labels: [] }), {});
  assert.deepEqual(filterArgs({ types: ["doc"], labels: ["specs", "fw"] }), {
    type: ["doc"],
    label: ["specs", "fw"],
  });
  assert.equal(filtersLine({ types: ["doc"], labels: ["specs", "fw"] }), "type:doc label:specs label:fw");
  assert.equal(filtersLine({ types: [], labels: [] }), "");
});

test("a label to leave out travels, shows, and goes away as each other label", () => {
  const filters = { types: [], labels: ["board", "-old"] };
  assert.deepEqual(filterArgs(filters), { label: ["board", "-old"] });
  assert.equal(filtersLine(filters), "label:board label:-old");
  assert.equal(withoutValue(filters, "label", "-old"), "/label board");
});

test("the list tool gives each value a filter can take", () => {
  const reply = JSON.stringify({
    kind: "types",
    entries: [{ name: "code", chunks: 812 }, { name: "doc" }, { chunks: 3 }, "test"],
  });
  assert.deepEqual(parseListing(reply), [
    { name: "code", chunks: 812 },
    { name: "doc", chunks: 0 },
  ]);
  assert.deepEqual(parseListing("No index."), []);
  assert.deepEqual(parseListing('{"entries": 3}'), []);
  assert.deepEqual(parseListing("null"), []);
});

test("the window keeps its chats, and shows one of them again", () => {
  const book = new ChatBook();
  assert.equal(book.current, undefined);
  const first = book.start("/srv/fw", true, 1000);
  first.turns.push({ question: "why does it reset?", cited: [], searched: [] });
  book.leave();
  assert.equal(book.current, undefined);
  const second = book.start("/srv/fw", false, 2000);
  second.turns.push({ question: "and on the server?", cited: [], searched: [] });
  // Newest first, as a person looks for the chat of a moment ago.
  assert.deepEqual(book.list(), [second, first]);
  book.open(first);
  assert.equal(book.current, first);
});

test("a chat with no question is not in the list, and a stranger is not shown", () => {
  const book = new ChatBook();
  const empty = book.start("/srv/fw", true, 1000);
  assert.deepEqual(book.list(), []);
  book.open({ root: "/elsewhere", local: true, turns: [], started: 1 });
  assert.equal(book.current, empty);
});

test("the oldest chat goes past the bound of the server", () => {
  const book = new ChatBook();
  const all = Array.from({ length: MAX_KEPT + 1 }, (_unused, index) => {
    const chat = book.start("/srv/fw", true, index);
    chat.turns.push({ question: `question ${index}`, cited: [], searched: [] });
    return chat;
  });
  const kept = book.list();
  assert.equal(kept.length, MAX_KEPT);
  assert.ok(!kept.includes(all[0]));
  assert.equal(kept[0], all[MAX_KEPT]);
});

test("a chat is named by its first question, cut to a line", () => {
  const book = new ChatBook();
  const chat = book.start("/srv/fw", true, 1);
  assert.equal(titleOf(chat), "");
  chat.turns.push({ question: "why does\n  it reset?", cited: [], searched: [] });
  assert.equal(titleOf(chat), "why does it reset?");
  assert.equal(titleOf(chat, 8), "why doe…");
});

test("a server that forgot the chat, and one that asks for a sign-in, are told apart", () => {
  assert.equal(chatIsGone("No chat '4e77995ede6e' is open. Ask with no 'chat' to start one."), true);
  assert.equal(chatIsGone("No language model is set."), false);
  assert.equal(needsLogin("The server refused the token. Run: ish remote login"), true);
  assert.equal(needsLogin("no answer in 600000 ms"), false);
});

test("a note of a turn shows above its answer", () => {
  const turn: Turn = {
    question: "and then?",
    html: "<p>Short.</p>",
    cited: [],
    searched: [],
    note: "The server no longer holds this chat, so this question starts a new one.",
  };
  assert.ok(turnsHtml([turn]).includes("starts a new one.</div>"));
});

test("a reply of a server names the server that searched", () => {
  const reply = JSON.stringify({
    chat: "c1",
    text: "Short.",
    server: { host: "docs.example.com", version: "0.18.0" },
  });
  assert.equal(parseReply(reply).host, "docs.example.com");
  assert.equal(parseReply(REPLY).host, undefined);
  assert.equal(parseReply('{"chat": "c1", "text": "x", "server": {"host": 3}}').host, undefined);
});

test("the view says where the next question goes", () => {
  // The side a person chose showed nowhere until the first answer came.
  assert.equal(placeLine(undefined, "fw", "remote"), "the next question goes to the server");
  assert.equal(placeLine(undefined, "fw", "local"), "the next question goes to this machine");
  assert.equal(
    placeLine(undefined, "fw", "auto"),
    "the next question goes to this machine or the server",
  );
  // A side that the view found names one side, also under `auto`.
  assert.equal(placeLine(undefined, "fw", "auto", false), "the next question goes to the server");
  assert.equal(placeLine(undefined, "fw", "auto", true), "the next question goes to this machine");
  assert.equal(placeLine({ local: true }, "fw", "remote"), "this machine: fw");
  assert.equal(placeLine({ local: false }, "fw", "auto"), "the server");
  assert.equal(
    placeLine({ local: false, host: "docs.example.com" }, "fw", "auto"),
    "the server docs.example.com",
  );
});

test("a source keeps the lines that open it, beside a place with none too", () => {
  const [code] = parseReply(REPLY).cited;
  assert.deepEqual([code.line, code.end, code.lines], [12, 27, undefined]);
  const page = { n: 1, path: "a.pdf", location: { kind: "page", start: 3, end: 3 }, lines: [40, 52] };
  const [cited] = parseReply(JSON.stringify({ chat: "c1", text: "It [1].", cited: [page] })).cited;
  assert.deepEqual([cited.line, cited.end, cited.lines], [undefined, undefined, [40, 52]]);
});

test("the chats tool lists each kept chat, and drops what is no chat", () => {
  const reply = JSON.stringify({
    chats: [
      { chat: "abc", title: "How does it boot?", questions: 2, updated: 1700000000, pinned: true },
      { chat: "def", title: "Watchdog" },
      { title: "no id" },
      "not a chat",
    ],
  });
  assert.deepEqual(parseKept(reply), [
    { chat: "abc", title: "How does it boot?", questions: 2, updated: 1700000000, pinned: true },
    { chat: "def", title: "Watchdog", questions: 0, updated: 0, pinned: false },
  ]);
  assert.deepEqual(parseKept("not json"), []);
  assert.deepEqual(parseKept(JSON.stringify({ chats: "x" })), []);
});

test("a kept chat in full gives each question and its answer", () => {
  const reply = JSON.stringify({
    chat: "abc",
    turns: [
      { question: "How does it boot?", answer: "It arms the watchdog.", sources: [] },
      { question: "no answer" },
    ],
  });
  assert.deepEqual(parseKeptTurns(reply), [
    { question: "How does it boot?", answer: "It arms the watchdog." },
  ]);
  assert.deepEqual(parseKeptTurns("{"), []);
  assert.deepEqual(parseKeptTurns("{}"), []);
});

test("the reply of a change of a kept chat says what changed, and an older ish says nothing", () => {
  assert.deepEqual(parseChanged(JSON.stringify({ chat: "abc", pinned: true })), { pinned: true });
  assert.deepEqual(parseChanged(JSON.stringify({ chat: "abc", pinned: false })), { pinned: false });
  assert.deepEqual(parseChanged(JSON.stringify({ chat: "abc", deleted: true })), { deleted: true });
  // An older ish ignores the action, and lists the chats.
  assert.equal(parseChanged(JSON.stringify({ chats: [] })), undefined);
  assert.equal(parseChanged("null"), undefined);
  assert.equal(parseChanged("not json"), undefined);
  assert.match(chatActionAdvice(), new RegExp(`newer than ${CHAT_ACTIONS_AFTER.replace(/\./g, "\\.")}`));
});

test("a deleted chat goes from the book, and the view shows no chat when it was in view", () => {
  const book = new ChatBook();
  const first = { root: "/srv/fw", local: true, chat: "abc", turns: [], started: 0 };
  const second = { root: "/srv/fw", local: true, chat: "def", turns: [], started: 1 };
  book.adopt(first);
  book.adopt(second);
  assert.equal(book.forget("abc"), false);
  assert.equal(book.current, second);
  assert.equal(book.find("abc"), undefined);
  assert.equal(book.forget("def"), true);
  assert.equal(book.current, undefined);
  assert.equal(book.find("def"), undefined);
});

test("a kept chat read again is shown, and found by its id", () => {
  const book = new ChatBook();
  const chat = { root: "/srv/fw", local: true, chat: "abc", turns: [], started: 0 };
  book.adopt(chat);
  assert.equal(book.current, chat);
  assert.equal(book.find("abc"), chat);
  assert.equal(book.find("other"), undefined);
});

test("an empty chat says what it reads, and gives three questions to start with", () => {
  const html = turnsHtml([], false, "An answer reads <tree> on this machine.");
  assert.match(html, /^<div class="empty"><p class="reads">An answer reads &lt;tree&gt; on this machine\.<\/p>/);
  const questions = [...html.matchAll(/<button type="button" class="example" data-action="example">([^<]+)<\/button>/g)];
  assert.deepEqual(questions.map(([, text]) => text), [
    "What does this tree do?", "Where does the program start?", "How do I run the tests?",
  ]);
  assert.match(html, /Type \/ for the commands\./);
  // With no folder open, nothing says what the chat reads.
  assert.ok(!turnsHtml([]).includes('class="reads"'));
});

test("the words of what a new chat reads follow the side", () => {
  assert.equal(readsLine("app", "auto", true), "An answer reads app on this machine, and names its sources.");
  assert.equal(readsLine("app", "auto", false), "An answer reads the tree of the server, and names its sources.");
  assert.equal(readsLine("app", "remote", undefined), "An answer reads the tree of the server, and names its sources.");
  assert.equal(
    readsLine("app", "auto", undefined), "An answer reads app on this machine or the tree of the server, and names its sources.",
  );
});
