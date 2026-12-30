// Test what the Chat view sends to the server and shows, with a fake
// server and a fake VS Code: Stop, a turn it restores, a question asked
// again, the model sent again after a restart, and a command that steers.

import "./vscode_stub";

import { strict as assert } from "node:assert";
import { test } from "node:test";

import type { Conversation, Filters, Turn } from "../src/chat";
import type { Mode } from "../src/source";
import { type ChatHost, ChatView, DELETE_WARNING, STOPPED } from "../src/chatView";
import {
  browsed, clipboard, documents, FakeQuickPick, quickPicks, shown, ViewColumn, warningAnswers,
  window as fakeWindow,
} from "./fake_vscode";
import type { ChatCommand, ToolReply } from "../src/server";
import { LISTED } from "./fake_commands";

type Answer = (args: Record<string, unknown>) => ToolReply | Promise<ToolReply>;

/**
 * The server of the chat, as the view reaches it through its host. It
 * counts its starts as `IshServer` does: a call starts a process when
 * none runs, and the count is -1 while none runs.
 */
class Host implements ChatHost {
  readonly calls: Array<Record<string, unknown>> = [];
  readonly answers: Answer[] = [];
  started = 0;
  running = false;
  stops = 0;
  kept: Filters = { types: [], labels: [] };
  /** Reject the call in flight, as a stopped process fails it. */
  private failHeld: ((error: Error) => void) | undefined;

  /** The tree in view. */
  tree = "/tree";

  root(): string {
    return this.tree;
  }

  /** The side the person chooses, and how many times the view asked. */
  local = true;
  sides = 0;

  async side(): Promise<boolean> {
    this.sides++;
    return this.local;
  }

  /** The commands of a chat the server lists, or undefined as an older ish. */
  listed: ChatCommand[] | undefined;
  /** Fail the listing of the commands, as a server that cannot start. */
  listingFails = false;
  /** Throw before any promise, as `spawn` throws for an empty command. */
  listingThrowsAtOnce = false;

  commands(): Promise<ChatCommand[] | undefined> {
    if (this.listingThrowsAtOnce) {
      throw new Error("The argument 'file' cannot be empty");
    }
    if (this.listingFails) {
      return Promise.reject(new Error("cannot start ish-mcp"));
    }
    return Promise.resolve(this.listed);
  }

  /** The side of each call, as the view named it to the host. */
  callSides: boolean[] = [];

  async call(_root: string, local: boolean, tool: string, args: Record<string, unknown>): Promise<ToolReply> {
    this.calls.push({ tool, ...args });
    this.callSides.push(local);
    if (!this.running) {
      this.running = true;
      this.started++;
    }
    const answer = this.answers.shift();
    if (answer === undefined) {
      throw new Error("no answer is set");
    }
    return answer(args);
  }

  /** An answer that waits until a stop fails it. */
  held(): Answer {
    return () =>
      new Promise<ToolReply>((_resolve, reject) => {
        this.failHeld = reject;
      });
  }

  stop(): void {
    this.stops++;
    // No process runs until the next call starts one.
    this.running = false;
    this.failHeld?.(new Error("the server was stopped"));
  }

  starts(): number {
    return this.running ? this.started : -1;
  }

  /** The setting, and the side the view finds for a new chat: undefined when unknown. */
  setting: Mode = "auto";
  found: boolean | undefined = undefined;

  mode(): Mode {
    return this.setting;
  }

  async preview(): Promise<boolean | undefined> {
    return this.found;
  }

  /** What the server of each side finishes, and the sides that were asked. */
  completions: Array<{ local: boolean; text: string }> = [];
  completed: { text: string; candidates: string[] } | undefined;

  async complete(_root: string, local: boolean, text: string) {
    this.completions.push({ local, text });
    return this.completed;
  }

  /** Each mark the view asked for. */
  marked: Array<{ start: number; end: number; local: boolean }> = [];

  marks() {
    return {
      show: (_editor: unknown, start: number, end: number, local: boolean) =>
        this.marked.push({ start, end, local }),
    } as unknown as ReturnType<ChatHost["marks"]>;
  }

  /** Each source of the server that the view asked for, and the query with it. */
  wanted: unknown[] = [];

  copies: ChatHost["copies"] = {
    look: async () => assert.fail("a chat previews nothing"),
    want: async (root, source, query) => {
      this.wanted.push({ root, source, query });
      return { file: "/run/ish/a.py", first: 12, last: 30, note: "" };
    },
  };

  filters(): Filters {
    return this.kept;
  }

  async keepFilters(filters: Filters): Promise<void> {
    this.kept = filters;
  }

  signIn(): void {}
}

/** A turn of the chat tool, with the `_meta` of an ish with commands. */
function turnReply(text: string, standing = "new"): Answer {
  return () => ({
    text: JSON.stringify({ chat: "c1", text, cited: [], searched: [] }),
    meta: { chat: "c1", standing, steps: [{ done: "searched" }], sources: [] },
  });
}

/** The reply of a command that steers, with no chat when *chat* is empty. */
function saidReply(said: string, meta: Record<string, unknown>, chat = "c1"): Answer {
  return () => ({
    text: JSON.stringify(chat === "" ? { said } : { chat, said }),
    meta: chat === "" ? meta : { chat, ...meta },
  });
}

/** Let each promise the view started run to its end. */
async function settle(): Promise<void> {
  for (let round = 0; round < 10; round++) {
    await new Promise((resolve) => setImmediate(resolve));
  }
}

function open(host: Host) {
  const view = new ChatView(host);
  const posted: Array<Record<string, unknown>> = [];
  let send: (message: Record<string, unknown>) => void = () => undefined;
  const webviewView = {
    description: undefined as string | undefined,
    webview: {
      options: {},
      html: "",
      postMessage: async (message: Record<string, unknown>) => {
        posted.push(message);
        return true;
      },
      onDidReceiveMessage: (handler: (message: Record<string, unknown>) => void) => {
        send = handler;
      },
    },
    onDidDispose: () => undefined,
  };
  view.resolveWebviewView(webviewView as never);
  const chat = () => (view as unknown as { book: { current: Conversation | undefined } }).book.current;
  const ask = async (text: string) => {
    send({ type: "ask", text });
    await settle();
  };
  return { view, posted, send, chat, ask };
}

test("Stop stops the server of the chat, and the turn says so", async () => {
  const host = new Host();
  const { send, chat, ask, posted } = open(host);
  host.answers.push(host.held());
  await ask("why?");
  assert.equal(posted.at(-1)?.busy, true);
  send({ type: "stop" });
  await settle();
  assert.equal(host.stops, 1);
  const turn = chat()?.turns[0] as Turn;
  assert.equal(turn.stopped, true);
  assert.equal(turn.error, STOPPED);
  assert.equal(posted.at(-1)?.busy, false);
});

test("a stopped new turn is asked again as a question, never as /retry", async () => {
  const host = new Host();
  const { send, chat, ask } = open(host);
  host.answers.push(turnReply("It resets."), host.held());
  await ask("why?");
  await ask("and then?");
  send({ type: "stop" });
  await settle();
  host.answers.push(turnReply("Then it waits."));
  await ask("/retry");
  // The server never saw the stopped question, so it gets the question.
  assert.deepEqual(host.calls.at(-1), { tool: "chat", question: "and then?", chat: "c1" });
  assert.deepEqual(chat()?.turns.map((turn) => turn.question), ["why?", "and then?"]);
  assert.equal(chat()?.turns[1].error, undefined);
});

test("a stopped /retry brings the last answer back, marked, and the next one follows it", async () => {
  const host = new Host();
  const { send, chat, ask, posted } = open(host);
  host.answers.push(turnReply("It resets."), host.held());
  await ask("why?");
  const first = chat()?.turns[0];
  await ask("/retry");
  send({ type: "stop" });
  await settle();
  assert.equal(chat()?.turns[0], first);
  assert.equal(first?.stopped, true);
  assert.equal(posted.at(-1)?.notice, "Stopped. The last answer stays.");
  // The turn has its answer on the server, so /retry goes there. The
  // server started again, and answers as a new turn after the kept one.
  host.answers.push(turnReply("It resets, again.", "again"));
  await ask("/retry");
  assert.equal(host.calls.at(-1)?.command, "/retry");
  assert.deepEqual(chat()?.turns.map((turn) => turn.markdown), ["It resets.", "It resets, again."]);
});

test("the view asks a turn again as a question only when the server cannot answer a command", () => {
  assert.equal(ChatView.asksAgain({ chat: "c1" }, { stopped: true }), true);
  assert.equal(ChatView.asksAgain({ chat: "c1" }, { stopped: true, html: "<p>a</p>" }), false);
  assert.equal(ChatView.asksAgain({ chat: undefined }, {}), true);
  assert.equal(ChatView.asksAgain({ chat: "c1" }, {}), false);
});

test("a model is chosen again after a restart of the server, and its chip waits", async () => {
  const host = new Host();
  const { view, chat, ask, posted } = open(host);
  host.answers.push(turnReply("It resets."));
  await ask("why?");
  host.answers.push(
    saidReply("Model: haiku. Choices: sonnet, haiku.", { model: "haiku", models: ["sonnet", "haiku"] }),
  );
  await ask("/model haiku");
  assert.equal(chat()?.model, "haiku");
  assert.match(String(posted.at(-1)?.chips), /model:haiku/);
  // Another chat of the tree stopped the shared server.
  host.running = false;
  view.refresh();
  assert.doesNotMatch(String(posted.at(-1)?.chips), /model:haiku/);
  host.answers.push(
    saidReply("Model: haiku. Choices: sonnet, haiku.", { model: "haiku", models: ["sonnet", "haiku"] }),
    turnReply("It waits."),
  );
  await ask("and then?");
  assert.deepEqual(host.calls.slice(-2).map((call) => call.command ?? call.question), [
    "/model haiku",
    "and then?",
  ]);
  assert.match(String(posted.at(-1)?.chips), /model:haiku/);
});

test("the first question after a Stop chooses the model again first", async () => {
  // The count of starts moved only when the next process started, so the
  // first question after a Stop went out with no /model, and the chip
  // named a model the server did not use.
  const host = new Host();
  const { send, chat, ask, posted } = open(host);
  host.answers.push(
    turnReply("It resets."),
    saidReply("Model: haiku. Choices: sonnet, haiku.", { model: "haiku", models: ["sonnet", "haiku"] }),
    host.held(),
  );
  await ask("why?");
  await ask("/model haiku");
  await ask("and then?");
  send({ type: "stop" });
  await settle();
  assert.doesNotMatch(String(posted.at(-1)?.chips), /model:haiku/);
  host.answers.push(
    saidReply("Model: haiku. Choices: sonnet, haiku.", { model: "haiku", models: ["sonnet", "haiku"] }),
    turnReply("Then it waits."),
  );
  await ask("/retry");
  assert.deepEqual(host.calls.slice(-2).map((call) => call.command ?? call.question), [
    "/model haiku",
    "and then?",
  ]);
  assert.equal(chat()?.modelStarts, host.starts());
  assert.match(String(posted.at(-1)?.chips), /model:haiku/);
});

test("an empty chat says what the first question reads", async () => {
  const host = new Host();
  host.found = false;
  host.local = false;
  const { posted, ask, send } = open(host);
  send({ type: "ready" });
  await settle();
  const html = () => String(posted.filter((message) => message.type === "turns").at(-1)?.html);
  assert.match(html(), /An answer reads the tree of the server, and names its sources\./);
  host.answers.push(turnReply("It resets."));
  await ask("why?");
  assert.doesNotMatch(html(), /An answer reads|class="example"/);
});

test("a filled text waits until the page listens, and comes once", () => {
  const host = new Host();
  const view = new ChatView(host);
  // Asked before the view is drawn, as "Chat about this" of the picker does.
  view.fill("About fuse in a.py:1-9: ");
  const posted: Array<Record<string, unknown>> = [];
  let send: (message: Record<string, unknown>) => void = () => undefined;
  let dispose: () => void = () => undefined;
  const webviewView = {
    description: undefined as string | undefined,
    webview: {
      options: {},
      html: "",
      postMessage: async (message: Record<string, unknown>) => {
        posted.push(message);
        return true;
      },
      onDidReceiveMessage: (handler: (message: Record<string, unknown>) => void) => {
        send = handler;
      },
    },
    onDidDispose: (handler: () => void) => {
      dispose = handler;
    },
  };
  const fills = () => posted.filter((message) => message.type === "fill").map((message) => message.text);
  view.resolveWebviewView(webviewView as never);
  assert.deepEqual(fills(), []);
  send({ type: "ready" });
  assert.deepEqual(fills(), ["About fuse in a.py:1-9: "]);
  send({ type: "ready" });
  assert.deepEqual(fills(), ["About fuse in a.py:1-9: "]);
  // A page that listens takes a text at once.
  view.fill("About this: ", false, false);
  assert.deepEqual(posted.at(-1), { type: "fill", text: "About this: ", editing: false, focus: false });
  // A view that went keeps the text for the next page.
  dispose();
  view.fill("Later: ");
  view.resolveWebviewView(webviewView as never);
  assert.deepEqual(fills(), ["About fuse in a.py:1-9: ", "About this: "]);
  send({ type: "ready" });
  assert.deepEqual(fills(), ["About fuse in a.py:1-9: ", "About this: ", "Later: "]);
});

test("a command with no chat keeps none, and the first question carries the model", async () => {
  const host = new Host();
  const { chat, ask } = open(host);
  host.answers.push(saidReply("Filters: type:doc", { filters: { type: ["doc"], label: [], under: "" } }, ""));
  await ask("/type doc");
  assert.equal(chat()?.chat, undefined);
  assert.deepEqual(host.kept.types, ["doc"]);
  host.answers.push(
    saidReply("Model: haiku. Choices: sonnet, haiku.", { model: "haiku", models: ["sonnet", "haiku"] }, ""),
    turnReply("It resets."),
  );
  await ask("/model haiku");
  await ask("why?");
  assert.deepEqual(host.calls.at(-1), {
    tool: "chat",
    type: ["doc"],
    question: "why?",
    command: "/model haiku",
  });
  assert.equal(chat()?.chat, "c1");
  assert.equal(chat()?.modelStarts, host.started);
});

test("a command an older ish refuses says to update", async () => {
  const host = new Host();
  const { ask, posted } = open(host);
  host.answers.push(() => {
    throw new Error("The 'question' argument is required.");
  });
  await ask("/type doc");
  assert.match(String(posted.at(-1)?.notice), /newer than 0\.20\.0/);
});


/** The reply of the `chats` tool that lists *chats*. */
function keptReply(...chats: Array<{ chat: string; title: string; pinned?: boolean }>): Answer {
  return () => ({
    text: JSON.stringify({
      chats: chats.map((c) => ({ questions: 1, updated: 1700000000, pinned: false, ...c })),
    }),
  });
}

/** A row of the list of kept chats, as the view made it. */
interface Row {
  label: string;
  entry: { chat: string };
  buttons: Array<{ tooltip: string }>;
}

/** Open the history, and return its list once it shows. */
async function history(view: ChatView): Promise<FakeQuickPick<Row>> {
  const before = quickPicks.length;
  void view.history();
  await settle();
  assert.equal(quickPicks.length, before + 1);
  return quickPicks.at(-1) as FakeQuickPick<Row>;
}

test("the history pins a chat through the chats tool, and lists the chats again", async () => {
  const host = new Host();
  const { view } = open(host);
  host.answers.push(keptReply({ chat: "a", title: "Boot" }, { chat: "b", title: "Reset" }));
  const pick = await history(view);
  assert.deepEqual(pick.items.map((row) => row.buttons.map((b) => b.tooltip)), [
    ["Pin chat", "Delete chat"],
    ["Pin chat", "Delete chat"],
  ]);
  host.answers.push(
    () => ({ text: JSON.stringify({ chat: "b", pinned: true }) }),
    keptReply({ chat: "b", title: "Reset", pinned: true }, { chat: "a", title: "Boot" }),
  );
  await pick.press(pick.items[1], 0);
  assert.deepEqual(host.calls.at(-2), { tool: "chats", chat: "b", action: "pin" });
  assert.deepEqual(pick.items.map((row) => row.label), ["$(pinned) Reset", "Boot"]);
  assert.equal(pick.items[0].buttons[0].tooltip, "Unpin chat");
  pick.hide();
  assert.equal(pick.disposed, true);
});

test("a delete asks first, and a delete of the chat in view starts a new chat", async () => {
  const host = new Host();
  const { view, chat, ask } = open(host);
  host.answers.push(turnReply("It resets."));
  await ask("why?");
  assert.equal(chat()?.chat, "c1");
  host.answers.push(keptReply({ chat: "c1", title: "why?" }, { chat: "d", title: "Other" }));
  const pick = await history(view);
  // A person who cancels the dialog deletes nothing.
  warningAnswers.push(undefined);
  await pick.press(pick.items[0], 1);
  assert.equal(host.calls.at(-1)?.tool, "chats");
  assert.equal(host.calls.at(-1)?.action, undefined);
  assert.equal(chat()?.chat, "c1");
  warningAnswers.push("Delete");
  host.answers.push(
    () => ({ text: JSON.stringify({ chat: "c1", deleted: true }) }),
    keptReply({ chat: "d", title: "Other" }),
  );
  await pick.press(pick.items[0], 1);
  assert.deepEqual(host.calls.at(-2), { tool: "chats", chat: "c1", action: "delete" });
  assert.equal(chat(), undefined);
  assert.deepEqual(pick.items.map((row) => row.entry.chat), ["d"]);
  assert.ok(shown.includes('Delete the chat "why?"?'));
  // The last chat goes, and the list closes.
  warningAnswers.push("Delete");
  host.answers.push(() => ({ text: JSON.stringify({ chat: "d", deleted: true }) }), keptReply());
  await pick.press(pick.items[0], 1);
  assert.equal(pick.shown, false);
  assert.ok(DELETE_WARNING.includes("cannot undo"));
});

test("an older ish that ignores the action says to update, and the list stays", async () => {
  const host = new Host();
  const { view } = open(host);
  host.answers.push(keptReply({ chat: "a", title: "Boot" }));
  const pick = await history(view);
  host.answers.push(keptReply({ chat: "a", title: "Boot" }));
  await pick.press(pick.items[0], 0);
  assert.match(shown.at(-1) ?? "", /To pin or delete a chat, the view needs an ish newer than/);
  host.answers.push(() => {
    throw new Error("the server stopped");
  });
  await pick.press(pick.items[0], 0);
  assert.equal(shown.at(-1), "ish: the server stopped");
  assert.equal(pick.shown, true);
  pick.hide();
});

test("Enter on a kept chat shows it again, and a history with no chat says so", async () => {
  const host = new Host();
  const { view, chat } = open(host);
  host.answers.push(keptReply());
  await view.history();
  assert.equal(shown.at(-1), "ish: no chat of this tree is kept yet.");
  host.answers.push(keptReply({ chat: "a", title: "Boot" }));
  const pick = await history(view);
  host.answers.push(() => ({
    text: JSON.stringify({ chat: "a", turns: [{ question: "Boot?", answer: "It arms." }] }),
  }));
  pick.accept(pick.items[0]);
  await settle();
  assert.equal(pick.shown, false);
  assert.equal(chat()?.chat, "a");
  assert.deepEqual(chat()?.turns.map((turn) => turn.question), ["Boot?"]);
});

test("a kept chat gives the renderer its credit escaped, and Copy the text as it is", async () => {
  const host = new Host();
  const { view, chat } = open(host);
  host.answers.push(keptReply({ chat: "a", title: "Boot" }));
  const pick = await history(view);
  const answer = "It arms.\n\n## Sources\n\n1. a.md\n\nCredit: *Wiki*";
  host.answers.push(() => ({
    text: JSON.stringify({ chat: "a", turns: [{ question: "Boot?", answer }] }),
  }));
  pick.accept(pick.items[0]);
  await settle();
  assert.ok(chat()?.turns[0].html?.includes("Credit\\: \\*Wiki\\*"));
  assert.equal(chat()?.turns[0].markdown, answer);
});

/** The commands the view runs, in its own order, as it lists them with no list of the server. */
const OWN = ["/retry", "/edit", "/model", "/type", "/label", "/under", "/more", "/new"];

/** The names of the commands that the completion lists last. */
function listedNames(posted: Array<Record<string, unknown>>): string[] {
  return (posted.at(-1)?.commands as Array<{ cmd: string }>).map((entry) => entry.cmd);
}

test("the view lists the commands that the server gives, in its order and its words", async () => {
  const host = new Host();
  host.listed = LISTED;
  const { send, ask, posted } = open(host);
  send({ type: "ready" });
  // No chat asked the server yet, so the view lists its own.
  assert.deepEqual(listedNames(posted), OWN);
  host.answers.push(turnReply("It resets."));
  await ask("why?");
  // The view runs no /quit, so it lists none.
  assert.deepEqual(posted.at(-1)?.commands, [
    { cmd: "/more", what: "the full answer of the last question" },
    { cmd: "/model", what: "answer with model NAME", argument: "NAME" },
  ]);
  await ask("/zap");
  assert.equal(posted.at(-1)?.notice, "/zap is no command. Use /more, /model.");
});

test("/about shows what the tree holds as Markdown, and is no turn", async () => {
  const host = new Host();
  host.kept = { types: [], labels: ["board"] };
  const { chat, ask, posted } = open(host);
  host.answers.push(turnReply("It resets."), saidReply("# Docs\n\nThe words.", {}));
  await ask("why?");
  await ask("/about docs");
  assert.deepEqual(host.calls.at(-1), {
    tool: "chat",
    command: "/about docs",
    chat: "c1",
    label: ["board"],
  });
  const html = String(posted.at(-1)?.html);
  assert.match(html, /<div class="aside">\/about docs<\/div><div class="answer"><p># Docs/);
  assert.equal(posted.at(-1)?.notice, "");
  assert.equal(posted.at(-1)?.busy, false);
  // The page finds the line of what was asked last, and shows from there.
  assert.equal(posted.at(-1)?.scroll, "about");
  // A command about the last answer still means that answer.
  assert.deepEqual(chat()?.turns.map((turn) => turn.question), ["why?"]);
  host.answers.push(turnReply("It resets at once.", "same"));
  await ask("/more");
  assert.deepEqual(host.calls.at(-1)?.command, "/more");
  assert.deepEqual(chat()?.turns.map((turn) => turn.question), ["why?"]);
  assert.match(String(posted.at(-1)?.html), /\/about docs/);
  // The answer stands above what /about said, so the end does not show it.
  assert.equal(posted.filter((message) => message.busy === true).at(-1)?.scroll, "turn");
  assert.equal(posted.at(-1)?.scroll, "reply");
  // The next question stands below it.
  host.answers.push(turnReply("It boots."));
  await ask("and then?");
  assert.equal(posted.filter((message) => message.busy === true).at(-1)?.scroll, "end");
});

test("/about shows what its counts leave out, and no control of the page", async () => {
  // The owner of a tree writes the text, and the page acts on a data- attribute.
  const host = new Host();
  const { ask, posted } = open(host);
  const said = '<a href="#" data-action="retry" data-cite="1">x</a> [1]';
  host.answers.push(() => ({
    text: JSON.stringify({ said, markdown: true, note: "No <index> yet." }),
    meta: {},
  }));
  await ask("/about");
  const html = String(posted.at(-1)?.html);
  assert.doesNotMatch(html, /data-/);
  assert.match(html, /x<\/a> \[1\]/);
  assert.match(html, /<div class="searched">No &lt;index&gt; yet\.<\/div><div class="answer">/);
});

test("/about before a question shows with no turn, and the wait says what it does", async () => {
  const host = new Host();
  const { send, chat, ask, posted } = open(host);
  host.answers.push(host.held());
  await ask("/about");
  assert.match(String(posted.at(-1)?.html), /Counting what the tree holds/);
  assert.equal(posted.at(-1)?.busy, true);
  send({ type: "stop" });
  await settle();
  assert.match(String(posted.at(-1)?.html), /<div class="error">the server was stopped<\/div>/);
  assert.deepEqual(chat()?.turns, []);
  assert.equal(chat()?.chat, undefined);
});

test("/about says why it shows nothing, in the words of the server", async () => {
  const host = new Host();
  const { ask, posted } = open(host);
  const failed = (message: string) => () => {
    throw new Error(message);
  };
  host.answers.push(
    failed("There is no part `dcos` here."),
    failed("The 'question' argument is required."),
    failed("Unknown tool: chat"),
  );
  await ask("/about dcos");
  assert.match(String(posted.at(-1)?.html), /<div class="error">There is no part `dcos` here\.<\/div>/);
  await ask("/about");
  assert.match(String(posted.at(-1)?.html), /newer than 0\.20\.0/);
  await ask("/about");
  assert.match(String(posted.at(-1)?.html), /or later\. Update it/);
});

test("the view lists /about for a server that lists it, and not in its own list", async () => {
  const host = new Host();
  const about = { name: "/about", argument: "", description: "what this tree holds" };
  host.listed = [about, ...LISTED];
  const { ask, posted } = open(host);
  host.answers.push(turnReply("It resets."));
  await ask("why?");
  assert.deepEqual(listedNames(posted), ["/about", "/more", "/model"]);
  assert.ok(!OWN.includes("/about"));
});

test("the view keeps its own list for a server that gives none, or cannot list", async () => {
  const host = new Host();
  const first = open(host);
  host.answers.push(turnReply("It resets."));
  await first.ask("why?");
  assert.deepEqual(listedNames(first.posted), OWN);
  host.listed = LISTED;
  host.listingFails = true;
  const second = open(host);
  host.answers.push(turnReply("It waits."));
  await second.ask("and then?");
  assert.deepEqual(listedNames(second.posted), OWN);
});

test("a listing that throws before it starts leaves no unhandled rejection", async () => {
  const unhandled: unknown[] = [];
  const record = (error: unknown) => unhandled.push(error);
  process.on("unhandledRejection", record);
  try {
    const host = new Host();
    host.listingThrowsAtOnce = true;
    const { ask, posted } = open(host);
    host.answers.push(turnReply("It resets."));
    await ask("why?");
    await settle();
    assert.deepEqual(listedNames(posted), OWN);
    assert.deepEqual(unhandled, []);
  } finally {
    process.off("unhandledRejection", record);
  }
});

test("/new keeps the side and the model of the last chat, as ish chat does", async () => {
  const host = new Host();
  host.local = false;
  host.found = false;
  const { chat, ask, posted, send } = open(host);
  // The line above the box names the server before the first question.
  send({ type: "ready" });
  await settle();
  host.answers.push(
    turnReply("It resets."),
    saidReply("Model: haiku. Choices: sonnet, haiku.", { model: "haiku", models: ["sonnet", "haiku"] }),
  );
  await ask("why?");
  await ask("/model haiku");
  const left = chat();
  assert.equal(host.sides, 1);
  await ask("/new");
  assert.equal(chat(), undefined);
  // The chip names the kept model before the next chat starts.
  assert.match(String(posted.at(-1)?.chips), /model:haiku/);
  host.answers.push(turnReply("It waits."));
  await ask("and then?");
  const next = chat();
  assert.notEqual(next, left);
  assert.equal(next?.local, false);
  assert.equal(next?.model, "haiku");
  // The view asked no side again, and the new chat took the model.
  assert.equal(host.sides, 1);
  assert.deepEqual(host.calls.at(-1), { tool: "chat", question: "and then?", command: "/model haiku" });
});

test("a change of the side starts a new chat that keeps no side and no model", async () => {
  const host = new Host();
  const { view, chat, ask } = open(host);
  host.answers.push(
    turnReply("It resets."),
    saidReply("Model: haiku. Choices: sonnet, haiku.", { model: "haiku", models: ["sonnet", "haiku"] }),
  );
  await ask("why?");
  await ask("/model haiku");
  host.local = false;
  host.found = false;
  view.newChat(false);
  await settle();
  host.answers.push(turnReply("It waits."));
  await ask("and then?");
  assert.equal(host.sides, 2);
  assert.equal(chat()?.local, false);
  assert.equal(chat()?.model, undefined);
  assert.deepEqual(host.calls.at(-1), { tool: "chat", question: "and then?" });
});

/** Ask a first question, then choose haiku, as a person does before /new. */
async function chooseHaiku(host: Host, ask: (text: string) => Promise<void>): Promise<void> {
  host.answers.push(
    turnReply("It resets."),
    saidReply("Model: haiku. Choices: sonnet, haiku.", { model: "haiku", models: ["sonnet", "haiku"] }),
  );
  await ask("why?");
  await ask("/model haiku");
}

test("the cross of the model chip after /new clears the kept model", async () => {
  const host = new Host();
  const { send, ask, posted } = open(host);
  await chooseHaiku(host, ask);
  await ask("/new");
  assert.match(String(posted.at(-1)?.chips), /model:haiku/);
  send({ type: "remove", filter: "model", value: "haiku" });
  await settle();
  assert.doesNotMatch(String(posted.at(-1)?.chips), /model:haiku/);
  host.answers.push(turnReply("It waits."));
  await ask("and then?");
  assert.deepEqual(host.calls.at(-1), { tool: "chat", question: "and then?" });
  // The side stays kept.
  assert.equal(host.sides, 1);
});

test("a second /new before a question keeps what the first one kept", async () => {
  const host = new Host();
  const { view, chat, ask } = open(host);
  await chooseHaiku(host, ask);
  await ask("/new");
  view.newChat();
  host.answers.push(turnReply("It waits."));
  await ask("and then?");
  assert.equal(chat()?.model, "haiku");
  assert.equal(host.sides, 1);
  assert.deepEqual(host.calls.at(-1), { tool: "chat", question: "and then?", command: "/model haiku" });
});

test("the kept model shows only while the tree in view is the tree of the chat", async () => {
  const host = new Host();
  const { view, ask, posted } = open(host);
  await chooseHaiku(host, ask);
  await ask("/new");
  host.tree = "/other";
  view.refresh();
  assert.doesNotMatch(String(posted.at(-1)?.chips), /model:haiku/);
  host.tree = "/tree";
  view.refresh();
  assert.match(String(posted.at(-1)?.chips), /model:haiku/);
});

test("a kept model that the server refuses fails one question, and the next goes without it", async () => {
  const host = new Host();
  const { chat, ask } = open(host);
  await chooseHaiku(host, ask);
  await ask("/new");
  const refusal = "haiku is no model of this chat. Choose one of: sonnet.";
  host.answers.push(() => {
    throw new Error(refusal);
  });
  await ask("and then?");
  assert.equal(chat()?.turns.at(-1)?.error, refusal);
  assert.equal(chat()?.model, undefined);
  host.answers.push(turnReply("It waits."));
  await ask("/retry");
  assert.deepEqual(host.calls.at(-1), { tool: "chat", question: "and then?" });
  assert.equal(chat()?.turns.at(-1)?.error, undefined);
});

test("a kept chat shown again lists the commands of its server", async () => {
  const host = new Host();
  host.listed = LISTED;
  const { view, posted } = open(host);
  host.answers.push(keptReply({ chat: "a", title: "Boot" }));
  const pick = await history(view);
  host.answers.push(() => ({
    text: JSON.stringify({ chat: "a", turns: [{ question: "Boot?", answer: "It arms." }] }),
  }));
  pick.accept(pick.items[0]);
  await settle();
  assert.deepEqual(listedNames(posted), ["/more", "/model"]);
});

/** The line above the box and the chip that name the side of the next question. */
function sideLine(posted: Array<Record<string, unknown>>): string {
  const chips = String(posted.filter((message) => message.type === "turns").at(-1)?.chips);
  return chips;
}

test("the view names the side of the next question before it is sent", async () => {
  const host = new Host();
  host.setting = "auto";
  host.found = false;
  const { send, posted } = open(host);
  send({ type: "ready" });
  await settle();
  // Under `auto` the view found the server, and the screen says so.
  assert.ok(sideLine(posted).includes('title="the next question goes to the server"'));
  assert.ok(sideLine(posted).includes(">asks the server</a>"));
});

test("a question never goes to a server the screen did not name", async () => {
  const host = new Host();
  host.local = false;
  host.found = undefined;
  const { send, posted, chat } = open(host);
  send({ type: "ready" });
  await settle();
  host.answers.push(turnReply("It resets."));
  send({ type: "ask", text: "why?" });
  await settle();
  // The side was not named as the server, so the question waits.
  assert.equal(host.calls.length, 0);
  assert.equal(chat(), undefined);
  assert.ok(String(posted.filter((m) => m.type === "turns").at(-1)?.notice).includes("the server"));
  // The held text is back in the box.
  assert.equal(fills(posted).at(-1)?.text, "why?");
  assert.ok(sideLine(posted).includes(">asks the server</a>"));
  // The line names the server now, so the next send goes.
  send({ type: "ask", text: "why?" });
  await settle();
  assert.equal(host.calls.length, 1);
  assert.equal(chat()?.local, false);
});

test("a question to this machine waits for no line", async () => {
  const host = new Host();
  host.local = true;
  const { send, chat } = open(host);
  host.answers.push(turnReply("It resets."));
  send({ type: "ask", text: "why?" });
  await settle();
  assert.equal(host.calls.length, 1);
  assert.equal(chat()?.local, true);
});

test("a change of the setting shows the new side and leaves the chat to its own", async () => {
  const host = new Host();
  host.setting = "local";
  host.found = true;
  const { view, send, posted } = open(host);
  send({ type: "ready" });
  await settle();
  assert.ok(sideLine(posted).includes(">asks this machine</a>"));
  host.setting = "remote";
  host.found = false;
  view.refresh();
  await settle();
  assert.ok(sideLine(posted).includes(">asks the server</a>"));
});

test("Tab finishes a filter word on the server the chat reads", async () => {
  const host = new Host();
  host.local = false;
  const { send, posted, ask } = open(host);
  host.answers.push(turnReply("It resets."));
  await ask("why?");
  host.completed = { text: "type:", candidates: ["type:"] };
  send({ type: "complete", text: "ty" });
  await settle();
  assert.deepEqual(host.completions, [{ local: false, text: "ty" }]);
  assert.deepEqual(posted.at(-1), {
    type: "completed",
    text: "ty",
    completion: { text: "type:", candidates: ["type:"] },
  });
});

test("a failed completion tells the page nothing to take", async () => {
  const host = new Host();
  const { send, posted } = open(host);
  host.completed = undefined;
  send({ type: "complete", text: "ty" });
  await settle();
  assert.equal(posted.at(-1)?.completion, undefined);
});

test("the query of the picker is asked as a question, also when it starts with a slash", async () => {
  const host = new Host();
  const { view, chat } = open(host);
  host.answers.push(turnReply("It resets."));
  await view.ask("/etc/passwd parser");
  assert.deepEqual(host.calls.at(-1), { tool: "chat", question: "/etc/passwd parser" });
  assert.equal(chat()?.turns[0].question, "/etc/passwd parser");
  await view.ask("  ");
  assert.equal(host.calls.length, 1);
});

test("a source of the chat opens through the one mark of the window", async () => {
  const host = new Host();
  const { send, ask } = open(host);
  host.answers.push(() => ({
    text: JSON.stringify({ chat: "c1", text: "It resets [^1].", cited: [], searched: [] }),
    meta: {
      chat: "c1",
      standing: "new",
      steps: [],
      sources: [
        {
          n: 1,
          cited: true,
          path: "src/a.py",
          symbol: "f",
          type: "code",
          url: "",
          location: { kind: "lines", start: 12, end: 30 },
        },
      ],
    },
  }));
  await ask("why?");
  send({ type: "open", turn: 0, n: 1 });
  await settle();
  assert.deepEqual(host.marked, [{ start: 12, end: 30, local: true }]);
  assert.deepEqual(host.wanted, []);
});

test("a source opens to the side, and a copy says its place on the page", async () => {
  const host = new Host();
  const { view, send, ask, posted } = open(host);
  const source = (n: number, path: string, cited: boolean) => ({
    n, cited, path, symbol: "f", type: "code", url: "", location: { kind: "lines", start: 12, end: 30 },
  });
  host.answers.push(() => ({
    text: JSON.stringify({ chat: "c1", text: "It resets [^1].", cited: [], searched: [] }),
    meta: { chat: "c1", standing: "new", steps: [], sources: [source(1, "src/a.py", true), source(2, "src/b.py", false)] },
  }));
  await ask("why?");
  documents.length = 0;
  send({ type: "openSide", turn: 0, source: 1 });
  await settle();
  view.runRow("open", { turn: 0, source: 0 });
  await settle();
  const columns = documents.map((shown) => (shown.options as { viewColumn: number }).viewColumn);
  assert.deepEqual(columns, [ViewColumn.Beside, ViewColumn.One]);
  shown.length = 0;
  send({ type: "copyPlace", turn: 0, source: 1 });
  await settle();
  assert.equal(clipboard.at(-1), "src/b.py:12");
  assert.deepEqual(posted.at(-1), { type: "toast", text: "Copied src/b.py:12" });
  assert.deepEqual(shown, []);
  // A menu of a turn that is gone copies nothing.
  const before = clipboard.length;
  view.runRow("copyPlace", { turn: 7, source: 0 });
  view.runRow("copyPlace", {});
  await settle();
  assert.equal(clipboard.length, before);
});

test("a source of the server opens as a result of a search does, and never its page", async () => {
  // The page of the server asks a browser for a token that it does not hold.
  const host = new Host();
  host.local = false;
  host.found = false;
  const { ask, send } = open(host);
  send({ type: "ready" });
  await settle();
  const source = { path: "docs/a.md", symbol: "Reset", type: "doc", url: "https://ish.example.com/a" };
  host.answers.push(() => ({
    text: JSON.stringify({
      chat: "c1",
      text: "It resets [1].",
      cited: [{ ...source, n: 1, location: { kind: "lines", start: 12, end: 30 }, copy: "/run/part.md" }],
      searched: ["reset cause"],
    }),
  }));
  await ask("why?");
  documents.length = 0;
  send({ type: "open", turn: 0, n: 1 });
  await settle();
  const [{ root, source: asked, query }] = host.wanted as Array<Record<string, unknown>>;
  assert.equal(root, "/tree");
  assert.equal(query, "reset cause");
  assert.deepEqual(asked, {
    path: "docs/a.md", symbol: "Reset", startLine: 12, endLine: 30, lines: undefined,
  });
  assert.deepEqual(documents.map(({ uri }) => uri), [{ fsPath: "/run/ish/a.py" }]);
  assert.deepEqual(host.marked, [{ start: 12, end: 30, local: false }]);
});

test("the cited sources of one web page open the page once", async () => {
  const host = new Host();
  const { ask, send } = open(host);
  const page = "https://wiki.example.com/pages/viewpage.action?pageId=12345";
  const cited = (n: number, start: number) => ({
    n, path: "hw/Start (12345).md", symbol: "Start", type: "doc", url: page, page,
    location: { kind: "lines", start, end: start + 3 },
  });
  host.answers.push(() => ({
    text: JSON.stringify({ chat: "c1", text: "It resets [1] [2].", cited: [cited(1, 1), cited(2, 9)], searched: [] }),
  }));
  await ask("why?");
  documents.length = 0;
  browsed.length = 0;
  send({ type: "openCited", turn: 0 });
  await settle();
  assert.deepEqual(browsed, [page]);
  assert.deepEqual(documents, []);
  // Each source still opens when a person asks for it.
  send({ type: "open", turn: 0, n: 2 });
  await settle();
  assert.deepEqual(browsed, [page, page]);
});

/** The box fills the page was told to make. */
function fills(posted: Array<Record<string, unknown>>) {
  return posted.filter((message) => message.type === "fill");
}

test("after /new on the server the line names the server, and the question goes there", async () => {
  const host = new Host();
  host.local = false;
  host.found = false;
  const { send, posted, ask } = open(host);
  send({ type: "ready" });
  await settle();
  host.answers.push(turnReply("It resets."));
  await ask("why?");
  await ask("/new");
  // The preview now finds this machine. The chat that /new left asks the server.
  host.found = true;
  host.setting = "auto";
  send({ type: "ready" });
  await settle();
  const turns = posted.filter((message) => message.type === "turns").at(-1);
  assert.ok(String(turns?.chips).includes(">asks the server</a>"));
  assert.ok(String(turns?.chips).includes('title="the next question goes to the server"'));
  host.answers.push(turnReply("It waits."));
  const before = host.calls.length;
  await ask("and then?");
  assert.equal(host.calls.length, before + 1);
  assert.equal(host.callSides.at(-1), false);
});

test("a held question comes back to the box, typed or from the picker", async () => {
  for (const how of ["typed", "picker"]) {
    const host = new Host();
    host.local = false;
    host.found = undefined;
    const { view, send, posted, chat } = open(host);
    send({ type: "ready" });
    await settle();
    host.answers.push(turnReply("It resets."));
    if (how === "typed") {
      send({ type: "ask", text: "why?" });
    } else {
      void view.ask("why?");
    }
    await settle();
    assert.equal(host.calls.length, 0, how);
    assert.equal(fills(posted).length, 1, how);
    assert.equal(fills(posted)[0].text, "why?", how);
    assert.equal(fills(posted)[0].editing, false, how);
    // The second send asks the server.
    send({ type: "ask", text: "why?" });
    await settle();
    assert.equal(host.callSides.at(-1), false, how);
    assert.equal(chat()?.local, false, how);
    assert.equal(fills(posted).length, 1, how);
  }
});

test("the view names the chat and its side above the turns", async () => {
  const host = new Host();
  host.local = false;
  host.found = false;
  const { send, posted, ask } = open(host);
  send({ type: "ready" });
  await settle();
  const last = () => posted.filter((message) => message.type === "turns").at(-1);
  assert.equal(last()?.title, "");
  assert.equal(last()?.server, true);
  host.answers.push(turnReply("It resets."));
  await ask("why does it reset?");
  assert.equal(last()?.title, "why does it reset?");
  assert.equal(last()?.side, "The server");
});

test("the focus of a command reaches the page once it listens", () => {
  const view = new ChatView(new Host());
  const posted: Array<Record<string, unknown>> = [];
  let send: (message: Record<string, unknown>) => void = () => undefined;
  view.focus();
  view.resolveWebviewView({
    webview: {
      options: {},
      html: "",
      postMessage: async (message: Record<string, unknown>) => posted.push(message),
      onDidReceiveMessage: (handler: (message: Record<string, unknown>) => void) => {
        send = handler;
      },
    },
    onDidDispose: () => undefined,
  } as never);
  const focused = () => posted.filter((message) => message.type === "focus").length;
  assert.equal(focused(), 0);
  send({ type: "ready" });
  assert.equal(focused(), 1);
  view.focus();
  assert.equal(focused(), 2);
});

test("the keymap reaches the page once it listens, and each change after", () => {
  const { view, posted, send } = open(new Host());
  const keymaps = () => posted.filter((message) => message.type === "keymap").map((m) => m.keymap);
  view.setKeymap("vim");
  assert.deepEqual(keymaps(), []);
  send({ type: "ready" });
  view.setKeymap("standard");
  assert.deepEqual(keymaps(), ["vim", "standard"]);
});

test("the view reads the folder of the workspace before a chat, and says when it may move", () => {
  let moves = 0;
  const host = new Host();
  Object.assign(host, { moved: () => (moves += 1) });
  const view = new ChatView(host);
  assert.equal(view.folder(), host.root());
  view.update();
  assert.equal(moves, 1);
});

test("the size of the field stays over a question and a new page, until a person changes it", async () => {
  const host = new Host();
  const view = new ChatView(host);
  // The command can run before the view is drawn.
  view.toggleLarge();
  const posted: Array<Record<string, unknown>> = [];
  let send: (message: Record<string, unknown>) => void = () => undefined;
  const webviewView = {
    description: undefined as string | undefined,
    webview: {
      options: {},
      html: "",
      postMessage: async (message: Record<string, unknown>) => {
        posted.push(message);
        return true;
      },
      onDidReceiveMessage: (handler: (message: Record<string, unknown>) => void) => {
        send = handler;
      },
    },
    onDidDispose: () => undefined,
  };
  const sizes = () => posted.filter((message) => message.type === "large").map((message) => message.large);
  view.resolveWebviewView(webviewView as never);
  assert.deepEqual(sizes(), []);
  send({ type: "ready" });
  assert.deepEqual(sizes(), [true]);
  host.answers.push(turnReply("done"));
  send({ type: "ask", text: "why?" });
  await settle();
  view.newChat();
  assert.deepEqual(sizes(), [true]);
  // A page that is built again takes the size.
  view.resolveWebviewView(webviewView as never);
  send({ type: "ready" });
  assert.deepEqual(sizes(), [true, true]);
  // The button of the page and the command change the same size, once each.
  send({ type: "large" });
  view.toggleLarge();
  assert.deepEqual(sizes(), [true, true, false, true]);
});

test("a question shows the end of the chat, and its reply shows from the question", async () => {
  const host = new Host();
  const { ask, posted } = open(host);
  host.answers.push(turnReply("It resets."));
  await ask("why?");
  const turns = posted.filter((message) => message.type === "turns");
  assert.equal(turns.filter((message) => message.busy === true).at(-1)?.scroll, "end");
  assert.equal(turns.at(-1)?.scroll, "reply");
});

test("a copy says so in a short message, and sets no notice", async () => {
  const host = new Host();
  const { ask, send, posted } = open(host);
  host.answers.push(turnReply("It resets."));
  await ask("why?");
  send({ type: "copy", turn: 0 });
  await settle();
  assert.match(String(clipboard.at(-1)), /It resets\./);
  assert.deepEqual(posted.at(-1), { type: "toast", text: "Copied the answer" });
  assert.equal(posted.filter((message) => message.type === "turns").at(-1)?.notice, "");
});

/** A chat on this machine with one answer, after the person chose the server. */
async function chatThenServer() {
  const host = new Host();
  const opened = open(host);
  host.answers.push(turnReply("It resets."));
  await opened.ask("why?");
  host.setting = "remote";
  host.local = false;
  host.found = false;
  opened.view.sideChanged();
  await settle();
  return { host, ...opened };
}

test("a change of the side keeps a chat that has turns, on the side the view names", async () => {
  const { host, chat, ask, posted } = await chatThenServer();
  assert.equal(chat()?.turns.length, 1);
  assert.equal(posted.at(-1)?.notice, "This chat goes on with this machine. A new chat asks the server.");
  assert.ok(sideLine(posted).includes(">asks this machine</a>"));
  host.answers.push(turnReply("It waits."));
  await ask("and then?");
  assert.equal(host.callSides.at(-1), true);
  assert.equal(chat()?.turns.length, 2);
});

test("a new chat after a change of the side asks the side that the person chose", async () => {
  const { host, view, chat, ask, posted } = await chatThenServer();
  view.newChat();
  await settle();
  assert.equal(chat(), undefined);
  assert.ok(sideLine(posted).includes(">asks the server</a>"));
  host.answers.push(turnReply("It waits."));
  await ask("and then?");
  assert.equal(host.callSides.at(-1), false);
});

test("a query asked from a search after a change of the side never goes to the side left", async () => {
  const host = new Host();
  host.setting = "remote";
  host.local = false;
  host.found = false;
  const { view, chat, ask, send } = open(host);
  send({ type: "ready" });
  await settle();
  host.answers.push(turnReply("It resets."));
  await ask("why?");
  assert.equal(host.callSides.at(-1), false);
  host.setting = "local";
  host.local = true;
  host.found = true;
  view.sideChanged();
  await settle();
  host.answers.push(turnReply("Here."));
  await view.ask("where?");
  assert.equal(host.callSides.at(-1), true);
  assert.deepEqual(chat()?.turns.map((turn) => turn.question), ["where?"]);
});

test("a change of the side back to that of the chat takes the line away, and /new keeps the side", async () => {
  const { host, view, ask, posted } = await chatThenServer();
  host.setting = "local";
  view.sideChanged();
  await settle();
  assert.equal(posted.at(-1)?.notice, "");
  await ask("/new");
  assert.ok(sideLine(posted).includes(">asks this machine</a>"));
});

test("a change of the side with no chat in view shows the new side", async () => {
  const host = new Host();
  const { view, chat, send, posted } = open(host);
  send({ type: "ready" });
  await settle();
  host.setting = "remote";
  host.found = false;
  view.sideChanged();
  await settle();
  assert.equal(chat(), undefined);
  assert.equal(posted.at(-1)?.notice, "");
  assert.ok(sideLine(posted).includes(">asks the server</a>"));
});

/** The setting names this machine, and a new chat reads it. */
function chooseHere(host: Host): void {
  host.setting = "local";
  host.local = true;
  host.found = true;
}

/** A chat on the server with one answer. The setting names the server. */
async function chatOnServer() {
  const host = new Host();
  host.setting = "remote";
  host.local = false;
  host.found = false;
  const opened = open(host);
  opened.send({ type: "ready" });
  await settle();
  host.answers.push(turnReply("It resets."));
  await opened.ask("why?");
  assert.deepEqual(host.callSides, [false]);
  return { host, ...opened };
}

test("a query from a search never goes to a kept chat of the side that the person left", async () => {
  const { host, view, chat, ask } = await chatOnServer();
  host.answers.push(keptReply({ chat: "a", title: "Boot" }));
  const pick = await history(view);
  chooseHere(host);
  view.sideChanged();
  await settle();
  // The list was open before the change, so it still holds a chat of the server.
  host.answers.push(() => ({
    text: JSON.stringify({ chat: "a", turns: [{ question: "Boot?", answer: "It arms." }] }),
  }));
  pick.accept(pick.items[0]);
  await settle();
  assert.equal(chat()?.chat, "a");
  assert.equal(chat()?.local, false);
  // A follow-up that the person types in that chat stays in it.
  host.answers.push(turnReply("It waits."));
  await ask("and then?");
  assert.equal(host.callSides.at(-1), false);
  host.answers.push(turnReply("Here."));
  await view.ask("where?");
  assert.equal(host.callSides.at(-1), true);
  assert.deepEqual(chat()?.turns.map((turn) => turn.question), ["where?"]);
});

test("a query from a search follows the setting before the view hears of the change", async () => {
  for (const first of ["a chat in view", "a chat that /new left"]) {
    const { host, view, chat, ask } = await chatOnServer();
    if (first !== "a chat in view") {
      await ask("/new");
    }
    chooseHere(host);
    host.answers.push(turnReply("Here."));
    await view.ask("where?");
    assert.equal(host.callSides.at(-1), true, first);
    assert.equal(chat()?.local, true, first);
  }
});

test("a draft from outside the view starts a new chat after a change of the side", async () => {
  const { host, view, chat, posted, ask } = await chatOnServer();
  // While the setting names the side of the chat, a draft is a follow-up.
  view.draft("About fuse: ");
  assert.equal(chat()?.turns.length, 1);
  chooseHere(host);
  view.sideChanged();
  await settle();
  assert.equal(chat()?.turns.length, 1);
  view.draft("About reset: ");
  await settle();
  assert.equal(chat(), undefined);
  assert.equal(fills(posted).at(-1)?.text, "About reset: ");
  assert.ok(sideLine(posted).includes(">asks this machine</a>"));
  host.answers.push(turnReply("Here."));
  await ask("About reset: why?");
  assert.equal(host.callSides.at(-1), true);
});

test("/edit after a change of the side stays in its chat", async () => {
  const { host, view, chat, posted, ask, send } = await chatOnServer();
  chooseHere(host);
  view.sideChanged();
  await settle();
  const before = chat();
  await ask("/edit");
  assert.equal(chat(), before);
  assert.deepEqual(fills(posted).at(-1), { type: "fill", text: "why?", editing: true, focus: true });
  host.answers.push(turnReply("It waits."));
  send({ type: "ask", text: "why now?", editing: true });
  await settle();
  assert.equal(host.callSides.at(-1), false);
  assert.deepEqual(chat()?.turns.map((turn) => turn.question), ["why now?"]);
});

test("a draft fills no field of a chat of the other side while its answer runs", async () => {
  const { host, view, posted, ask, send } = await chatOnServer();
  host.answers.push(host.held());
  await ask("and then?");
  // The setting names the side of the chat, so the draft is the next question.
  view.draft("About fuse: ");
  assert.equal(fills(posted).length, 1);
  chooseHere(host);
  view.sideChanged();
  view.draft("About reset: ");
  assert.equal(fills(posted).length, 1);
  assert.equal(shown.at(-1), "ish: wait for the answer first, or stop it.");
  send({ type: "stop" });
  await settle();
});

test("after a change of the side the history lists the chats of the side that a new chat asks", async () => {
  const { host, view, chat } = await chatOnServer();
  host.answers.push(keptReply({ chat: "a", title: "Boot" }));
  (await history(view)).hide();
  assert.equal(host.callSides.at(-1), false);
  chooseHere(host);
  view.sideChanged();
  await settle();
  host.answers.push(keptReply({ chat: "b", title: "Reset" }));
  const pick = await history(view);
  assert.equal(host.callSides.at(-1), true);
  // The list takes no chat out of view.
  assert.equal(chat()?.chat, "c1");
  pick.hide();
});

test("a chat of a named side gives way to the automatic side, and a chat that began there stays", async () => {
  const { host, view, chat } = await chatOnServer();
  host.setting = "auto";
  host.local = true;
  host.found = true;
  view.sideChanged();
  await settle();
  host.answers.push(turnReply("Here."), turnReply("Here too."));
  await view.ask("where?");
  assert.equal(host.callSides.at(-1), true);
  await view.ask("and when?");
  assert.deepEqual(chat()?.turns.map((turn) => turn.question), ["where?", "and when?"]);
});

type FilterRow = { label: string; description?: string; picked?: boolean; filter?: string };

/** Open the list of the filters, take the rows that *choose* returns, and give each row. */
async function pickFilters(
  view: ChatView, choose: (rows: FilterRow[]) => FilterRow[] | undefined,
): Promise<FilterRow[]> {
  const usual = fakeWindow.showQuickPick;
  let rows: FilterRow[] = [];
  fakeWindow.showQuickPick = (async (items: FilterRow[]) => {
    rows = items;
    return choose(items);
  }) as unknown as typeof usual;
  try {
    await view.chooseFilters();
  } finally {
    fakeWindow.showQuickPick = usual;
  }
  return rows;
}

const listing = (...names: string[]): Answer => () => ({
  text: JSON.stringify({ entries: names.map((name) => ({ name, chunks: 3 })) }), meta: {},
});

test("the list of the filters shows a label that is left out, and a person takes it away", async () => {
  const host = new Host();
  const view = open(host).view;
  host.kept = { types: ["doc"], labels: ["-old", "board"] };
  host.answers.push(listing("code", "doc"), listing("board", "old"));
  const rows = await pickFilters(view, (items) => items.filter((row) => row.picked));
  assert.deepEqual(
    rows.map((row) => [row.label, row.picked ?? false]),
    [
      ["Type", false], ["code", false], ["doc", true],
      ["Label", false], ["board", true], ["old", false], ["-old", true],
    ],
  );
  // Enter with no other choice keeps each filter.
  assert.deepEqual(host.kept, { types: ["doc"], labels: ["board", "-old"] });
  host.answers.push(listing("code", "doc"), listing("board", "old"));
  await pickFilters(view, (items) => items.filter((row) => row.picked && row.label !== "-old"));
  assert.deepEqual(host.kept, { types: ["doc"], labels: ["board"] });
});

test("the list of the filters keeps a chosen label when the tree lists none", async () => {
  const host = new Host();
  const view = open(host).view;
  host.kept = { types: [], labels: ["-old"] };
  host.answers.push(listing(), listing());
  const rows = await pickFilters(view, () => []);
  assert.deepEqual(rows.map((row) => row.label), ["Label", "-old"]);
  assert.deepEqual(host.kept, { types: [], labels: [] });
});
