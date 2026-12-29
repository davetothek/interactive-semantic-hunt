// Run the whole extension, from the command of the picker to the editor,
// with a stand-in for VS Code and one for `ish remote mcp`.

import "./vscode_stub";
import { strict as assert } from "node:assert";
import * as fs from "node:fs";
import * as os from "node:os";
import * as path from "node:path";
import { after, before, beforeEach, test } from "node:test";
import * as fake from "./fake_vscode";

type Listener = (event: never) => unknown;

/** A quick pick with the parts that the picker uses and the Chat view does not. */
class Picker extends fake.FakeQuickPick<Record<string, unknown>> {
  value = "";
  busy = false;
  activeItems: Array<Record<string, unknown>> = [];
  private readonly typed: Array<(value: string) => void> = [];
  private readonly moved: Array<(items: unknown[]) => void> = [];

  onDidChangeValue(listener: (value: string) => void): void {
    this.typed.push(listener);
  }

  onDidChangeActive(listener: (items: unknown[]) => void): void {
    this.moved.push(listener);
  }

  type(value: string): void {
    this.value = value;
    this.typed.forEach((listener) => listener(value));
  }

  highlight(item: Record<string, unknown>): void {
    this.activeItems = [item];
    this.moved.forEach((listener) => listener([item]));
  }
}

const folder = fs.mkdtempSync(path.join(os.tmpdir(), "ish-extension-"));
const log = path.join(folder, "calls.log");
const program = path.join(folder, "ish");
const values: Record<string, unknown> = { source: "remote", askCommand: program, command: program, debounceMs: 0 };
const commands = new Map<string, (...args: unknown[]) => unknown>();
const configured: Listener[] = [];
const views = new Map<string, { resolveWebviewView(view: unknown): void }>();
const context = {
  subscriptions: [] as Array<{ dispose(): unknown }>,
  workspaceState: { get: (_key: string, other: unknown) => other, update: async () => undefined },
};
const pickers: Picker[] = [];
const nothing = () => ({ dispose: () => undefined });

/** Give the stand-in what the extension asks of VS Code when it starts. */
function dress(): void {
  const module = fake as unknown as Record<string, unknown>;
  module.workspace = {
    workspaceFolders: [{ uri: { fsPath: folder, scheme: "file" }, name: "tree" }],
    getWorkspaceFolder: () => undefined,
    getConfiguration: () => ({ get: (key: string, other: unknown) => values[key] ?? other, update: async () => undefined }),
    registerTextDocumentContentProvider: nothing,
    onDidSaveTextDocument: nothing,
    onDidCloseTextDocument: nothing,
    onDidChangeTextDocument: nothing,
    onDidChangeConfiguration: (listener: Listener) => (configured.push(listener), nothing()),
  };
  module.StatusBarAlignment = { Left: 1, Right: 2 };
  module.ConfigurationTarget = { Global: 1, Workspace: 2 };
  Object.assign(fake.OverviewRulerLane, { Center: 2 });
  Object.assign(fake.commands, {
    registerCommand: (name: string, run: () => unknown) => (commands.set(name, run), nothing()),
  });
  Object.assign(fake.window, {
    state: { focused: false },
    visibleTextEditors: [],
    createOutputChannel: () => ({ appendLine: () => undefined, dispose: () => undefined }),
    createStatusBarItem: () => ({ show: () => undefined, hide: () => undefined, dispose: () => undefined }),
    onDidChangeWindowState: nothing,
    onDidChangeVisibleTextEditors: nothing,
    onDidChangeActiveTextEditor: nothing,
    registerWebviewViewProvider: (id: string, view: never) => (views.set(id, view), nothing()),
    createQuickPick: () => {
      const made = new Picker();
      pickers.push(made);
      return made;
    },
  });
}

/** Wait until *ready* gives a value. Fail after ten seconds. */
async function until<T>(what: string, ready: () => T | undefined | false): Promise<T> {
  for (const end = Date.now() + 10_000; Date.now() < end; ) {
    const found = ready();
    if (found !== undefined && found !== false) {
      return found;
    }
    await new Promise((resolve) => setTimeout(resolve, 5));
  }
  return assert.fail(`no ${what}`);
}

/** Each call of *name* that reached a server, with the process that took it. */
function calls(name: string): Array<{ pid: number; args: Record<string, unknown> }> {
  const lines = fs.existsSync(log) ? fs.readFileSync(log, "utf8").split("\n") : [];
  return lines.filter((line) => line !== "").map((line) => JSON.parse(line)).filter((call) => call.name === name);
}

/** Open the picker, search for *query*, and return it with its results. */
async function searched(query: string): Promise<{ picker: Picker; far: Record<string, unknown>; slow: Record<string, unknown> }> {
  const count = pickers.length;
  commands.get("ish.search")?.();
  const picker = await until("picker", () => pickers.length > count && pickers.at(-1));
  await until("shown picker", () => picker.shown);
  picker.type(query);
  const rows = await until("results", () => {
    const found = picker.items.filter((item) => item.result !== undefined);
    return found.length === 2 && found;
  });
  return { picker, far: rows[0], slow: rows[1] };
}

/** Each file that an editor showed. */
function opened(): string[] {
  return fake.documents.map(({ uri }) => (uri as { fsPath: string }).fsPath);
}

before(() => {
  process.env.FAKE_REMOTE_LOG = log;
  const server = path.join(__dirname, "fake_remote.js");
  fs.writeFileSync(program, `#!/bin/sh\nexec "${process.execPath}" "${server}"\n`, { mode: 0o755 });
  dress();
  (require("../src/extension") as { activate(given: unknown): void }).activate(context);
});

beforeEach(() => {
  fake.documents.length = 0;
  fs.rmSync(log, { force: true });
  fs.rmSync(`${log}.go`, { force: true });
  delete values.preview;
});

after(() => {
  context.subscriptions.forEach((item) => item.dispose());
  fs.rmSync(folder, { recursive: true, force: true });
});

test("the picker previews and opens a result of the server that the folder does not hold", async () => {
  const { picker, far } = await searched("reset cause");
  picker.highlight(far);
  await until("preview", () => fake.documents.length === 1);
  const [preview] = fake.documents as Array<{ uri: unknown; options: Record<string, unknown> }>;
  assert.deepEqual(opened(), ["/run/ish/src/far.py"]);
  assert.equal(preview.options.preserveFocus, true);
  picker.accept(far);
  await until("open", () => fake.documents.length === 2);
  assert.deepEqual(opened(), ["/run/ish/src/far.py", "/run/ish/src/far.py"]);
  const asked = { file: "src/far.py", line: 12, last: 14, symbol: "reset", query: "reset cause" };
  assert.deepEqual(calls("open_source").map(({ args }) => args), [asked, asked]);
  // A slow file must not hold a search, so another process reads it.
  assert.notEqual(calls("open_source")[0].pid, calls("search_code")[0].pid);
});

test("the picker keeps its rows while a filter word is half typed, then says why there are none", async () => {
  const { picker } = await searched("reset");
  const rows = picker.items;
  picker.type("reset type:c");
  await until("search", () => calls("search_code").some(({ args }) => args.query === "reset type:c"));
  await until("answer", () => !picker.busy);
  assert.deepEqual(picker.items, rows);
  picker.type("reset type:c ");
  await until("reason", () => picker.items.length === 1);
  const [{ label, detail }] = picker.items;
  assert.deepEqual([label, detail], ["$(info) No type has the name c.", "Press Tab after type: to see the names."]);
});

test("a preview that arrives after the picker closed shows nothing", async () => {
  const { picker, slow } = await searched("slow");
  picker.highlight(slow);
  await until("question", () => calls("open_source").length === 1);
  picker.hide();
  fs.writeFileSync(`${log}.go`, "");
  // The next open goes through the same process, so the late copy came first.
  const next = await searched("slow");
  next.picker.accept(next.far);
  await until("open", () => fake.documents.length > 0);
  assert.deepEqual(opened(), ["/run/ish/src/far.py"]);
});

test("the Search view hears that the preview is off", async () => {
  const posted: Array<Record<string, unknown>> = [];
  let send: (message: Record<string, unknown>) => void = () => undefined;
  views.get("ish.search")?.resolveWebviewView({
    visible: true,
    webview: {
      options: {},
      html: "",
      postMessage: async (message: Record<string, unknown>) => posted.push(message),
      onDidReceiveMessage: (listener: typeof send) => (send = listener),
    },
    onDidDispose: nothing,
    onDidChangeVisibility: nothing,
  });
  send({ type: "ready" });
  assert.equal(posted.at(-1)?.clickOpens, false);
  values.preview = false;
  const changed = { affectsConfiguration: (key: string) => key === "ish.preview" };
  configured.forEach((listener) => listener(changed as never));
  assert.equal(posted.at(-1)?.clickOpens, true);
});

/** Draw the view *id*. Return what it posts, and send it a message of its page. */
function drawn(id: string) {
  const posted: Array<Record<string, unknown>> = [];
  let send: (message: Record<string, unknown>) => void = () => undefined;
  views.get(id)?.resolveWebviewView({
    visible: true,
    webview: {
      options: {},
      html: "",
      postMessage: async (message: Record<string, unknown>) => posted.push(message),
      onDidReceiveMessage: (listener: typeof send) => (send = listener),
    },
    onDidDispose: nothing,
    onDidChangeVisibility: nothing,
  });
  send({ type: "ready" });
  const last = (type: string) => posted.filter((message) => message.type === type).at(-1);
  return { last, send: (message: Record<string, unknown>) => send(message) };
}

test("a change of the side in the settings keeps the chat in view", async () => {
  const { last, send } = drawn("ish.chat");
  await until("side", () => String(last("turns")?.chips).includes(">asks the server</a>"));
  send({ type: "ask", text: "why does it reset?" });
  await until("answer", () => last("turns")?.scroll === "reply");
  const changed = { affectsConfiguration: (key: string) => key === "ish.source" };
  try {
    values.source = "local";
    configured.forEach((listener) => listener(changed as never));
    await until("line of the side", () => String(last("turns")?.notice).startsWith("This chat goes on with the server."));
    assert.ok(String(last("turns")?.html).includes("why does it reset?"));
  } finally {
    values.source = "remote";
    configured.forEach((listener) => listener(changed as never));
  }
});

/** Change the side to *side*, as the settings do. */
function choose(side: string): void {
  values.source = side;
  const changed = { affectsConfiguration: (key: string) => key === "ish.source" };
  configured.forEach((listener) => listener(changed as never));
}

/** Ask the server in the Chat view, run *body*, and give the side back. */
async function afterServerChat(body: (chat: ReturnType<typeof drawn>) => Promise<void>): Promise<void> {
  const chat = drawn("ish.chat");
  commands.get("ish.newChat")?.();
  await until("side", () => String(chat.last("turns")?.chips).includes(">asks the server</a>"));
  const ask = () => chat.send({ type: "ask", text: "why does it reset?" });
  ask();
  let held: unknown;
  await until("answer", () => {
    // A change of the side that ends now can hold the question. Send it again, as a person does.
    const turns = chat.last("turns");
    if (String(turns?.notice).startsWith("This question would go to") && turns?.busy === false && turns !== held) {
      held = turns;
      ask();
    }
    return String(turns?.html).includes("It resets.");
  });
  try {
    await body(chat);
  } finally {
    choose("remote");
  }
}

/** Wait for the text in the field, and check that no chat of the server gets it. */
async function fillsNewChat(chat: ReturnType<typeof drawn>, text: string): Promise<void> {
  await until("text in the field", () => String(chat.last("fill")?.text).includes(text));
  assert.equal(chat.last("turns")?.title, "");
  await until("side of the new chat", () => String(chat.last("turns")?.chips).includes(">asks this machine</a>"));
}

test("the chat button of a result starts a new chat after a change of the side", async () => {
  await afterServerChat(async (chat) => {
    const { picker, far } = await searched("reset cause");
    choose("local");
    await until("line of the side", () => String(chat.last("turns")?.notice).startsWith("This chat goes on"));
    const about = (far.buttons as Array<{ tooltip: string }>).findIndex(({ tooltip }) => tooltip === "Chat about this");
    await picker.press(far, about);
    await fillsNewChat(chat, "src/far.py");
  });
});

test("Ask ish about this starts a new chat after a change of the side", async () => {
  const window = fake.window as unknown as { activeTextEditor: unknown };
  const at = { line: 0, character: 0 };
  window.activeTextEditor = {
    document: {
      uri: { scheme: "file", fsPath: path.join(folder, "near.py") },
      languageId: "python",
      getText: () => "fuse = 1",
    },
    selection: { isEmpty: false, isSingleLine: true, start: at, end: { line: 0, character: 8 } },
  };
  try {
    await afterServerChat(async (chat) => {
      choose("local");
      await until("line of the side", () => String(chat.last("turns")?.notice).startsWith("This chat goes on"));
      await commands.get("ish.askAboutSelection")?.();
      await fillsNewChat(chat, "fuse = 1");
    });
  } finally {
    window.activeTextEditor = undefined;
  }
});

test("with ish missing, the dialog of the install opens once by itself, then from a button alone", async () => {
  const warned: Array<{ modal: boolean; buttons: unknown[] }> = [];
  const real = fake.window.showWarningMessage;
  let answer: string | undefined;
  fake.window.showWarningMessage = async (_message: string, ...rest: unknown[]) => {
    const modal = typeof rest[0] === "object" && (rest[0] as { modal?: boolean }).modal === true;
    warned.push({ modal, buttons: modal ? rest.slice(1) : rest });
    return modal ? undefined : answer;
  };
  const dialogs = () => warned.filter(({ modal }) => modal).length;
  values.command = path.join(folder, "no-such-ish");
  try {
    const { last, send } = drawn("ish.search");
    for (const [count, text] of ["one", "one two", "one two three"].entries()) {
      const before = last("state")?.version as number;
      send({ type: "query", text });
      await until(`answer ${count}`, () => (last("state")?.version as number) > before);
      assert.ok(String(last("state")?.notices).includes('data-action="install"'));
      assert.equal(warned.length, 1);
      assert.equal(dialogs(), 1);
    }
    send({ type: "install" });
    await until("dialog of the button", () => dialogs() === 2);
    // A command has no pane, so it says so with a button that opens the dialog.
    commands.get("ish.search")?.();
    await until("message of the command", () => warned.length === 3);
    assert.deepEqual(warned[2], { modal: false, buttons: ["Install ish"] });
    assert.equal(dialogs(), 2);
    answer = "Install ish";
    commands.get("ish.search")?.();
    await until("dialog of the message", () => dialogs() === 3);
    commands.get("ish.install")?.();
    await until("dialog of the command", () => dialogs() === 4);
  } finally {
    values.command = program;
    fake.window.showWarningMessage = real;
  }
});

test("a build of the index that ish refuses says why in the Search view", async () => {
  choose("local");
  try {
    const { last, send } = drawn("ish.search");
    const notices = () => String(last("state")?.notices);
    send({ type: "query", text: "unread" });
    await until("button", () => notices().includes('data-action="build"'));
    assert.ok(notices().includes("ish has no index of the tree."));
    send({ type: "build" });
    await until("reason", () => notices().includes("ish cannot start its daemon."));
    assert.ok(notices().includes('data-action="build"'));
    assert.equal(calls("refresh_index").length, 1);
  } finally {
    choose("remote");
  }
});

test("a server that does not answer says how to ask again, and that works", async () => {
  const { last, send } = drawn("ish.search");
  const search = (text: string) => send({ type: "query", text });
  values.askCommand = path.join(folder, "no-such-ish");
  commands.get("ish.restart")?.();
  try {
    search("reset one");
    await until("step", () => String(last("state")?.notices).includes("run `ish: Restart the server`"));
    values.askCommand = program;
    commands.get("ish.restart")?.();
    search("reset two");
    await until("results", () => String(last("state")?.list).includes("far.py"));
    assert.equal(last("state")?.notices, "");
  } finally {
    values.askCommand = program;
    commands.get("ish.restart")?.();
  }
});

test("Try again asks a server that did not answer, and a second press starts nothing more", async () => {
  const { last, send } = drawn("ish.search");
  const notices = () => String(last("state")?.notices);
  // A server that stops at once until the file `up` exists. It counts its starts.
  const flaky = path.join(folder, "flaky-ish");
  const up = path.join(folder, "up");
  const starts = path.join(folder, "starts");
  const count = () => fs.readFileSync(starts, "utf8").length;
  fs.writeFileSync(
    flaky,
    `#!/bin/sh\nprintf x >> "${starts}"\n[ -e "${up}" ] || { echo "cannot reach the server" >&2; exit 1; }\nexec "${program}"\n`,
    { mode: 0o755 },
  );
  values.askCommand = flaky;
  commands.get("ish.restart")?.();
  const refused = () => notices().includes("cannot reach the server") && notices().includes('data-action="retry"');
  try {
    send({ type: "query", text: "reset three" });
    await until("button", refused);
    assert.equal(count(), 1);
    // The step says what to correct first, and names no other way as the needed one.
    assert.match(notices(), /<div class="step">Check the server, its address, and your sign-in, then try again\./);
    // The answer that no server is up is kept, so another query starts none.
    send({ type: "query", text: "reset four" });
    await new Promise((resolve) => setTimeout(resolve, 50));
    assert.equal(count(), 1);
    send({ type: "retry" });
    assert.match(notices(), /Trying again…/);
    await until("button again", refused);
    assert.equal(count(), 2);
    fs.writeFileSync(up, "");
    send({ type: "retry" });
    send({ type: "retry" });
    await until("results", () => String(last("state")?.list).includes("far.py"));
    await until("switch", () => String(last("state")?.switch).includes('data-mode="remote"'));
    assert.equal(notices(), "");
    assert.equal(count(), 3);
    assert.deepEqual(calls("search_code").map(({ args }) => args.query), ["reset four"]);
  } finally {
    values.askCommand = program;
    commands.get("ish.restart")?.();
  }
});

test("the Search view learns that the keymap is known, from a setting that names it", () => {
  const { last, send } = drawn("ish.search");
  const change = (keymap: string | undefined) => {
    values.keymap = keymap;
    for (const listener of configured) {
      listener({ affectsConfiguration: (key: string) => key === "ish.keymap" } as never);
    }
  };
  send({ type: "ready" });
  assert.deepEqual(last("keymap"), { type: "keymap", keymap: "standard", known: false });
  try {
    change("standard");
    assert.deepEqual(last("keymap"), { type: "keymap", keymap: "standard", known: true });
  } finally {
    change(undefined);
  }
  assert.deepEqual(last("keymap"), { type: "keymap", keymap: "standard", known: false });
});

test("Try again stops the process that ran and answered nothing", async () => {
  const { last, send } = drawn("ish.search");
  const refused = () => String(last("state")?.notices).includes('data-action="retry"');
  // A server that keeps running and refuses the handshake.
  const stuck = path.join(folder, "stuck-ish");
  const pids = path.join(folder, "pids");
  const ran = () => (fs.existsSync(pids) ? fs.readFileSync(pids, "utf8").trim().split("\n").map(Number) : []);
  const runs = (pid: number) => {
    try {
      return process.kill(pid, 0);
    } catch {
      return false;
    }
  };
  fs.writeFileSync(
    stuck,
    `#!${process.execPath}
require("node:fs").appendFileSync(${JSON.stringify(pids)}, process.pid + "\\n");
require("node:readline").createInterface({ input: process.stdin }).on("line", (line) => {
  const { id } = JSON.parse(line);
  if (id !== undefined) console.log(JSON.stringify({ jsonrpc: "2.0", id, error: { code: 1, message: "not now" } }));
});
`,
    { mode: 0o755 },
  );
  values.askCommand = stuck;
  commands.get("ish.restart")?.();
  try {
    send({ type: "query", text: "reset five" });
    await until("first process", () => ran().length === 1);
    await until("button", refused);
    const [first] = ran();
    assert.ok(runs(first), "the process still runs");
    send({ type: "retry" });
    await until("end of the first process", () => !runs(first));
    await until("second process", () => ran().length === 2);
    await until("button again", refused);
  } finally {
    values.askCommand = program;
    commands.get("ish.restart")?.();
    // A process that the extension forgot would hold the test run open.
    ran().filter(runs).forEach((pid) => process.kill(pid));
  }
});

test("the end of the extension stops the process that reads the sources", async () => {
  const { picker, far } = await searched("reset");
  picker.accept(far);
  await until("open", () => fake.documents.length === 1);
  const { pid } = calls("open_source")[0];
  context.subscriptions.forEach((item) => item.dispose());
  const runs = (): boolean => {
    try {
      return process.kill(pid, 0);
    } catch {
      return false;
    }
  };
  try {
    await until("end of the process", () => !runs());
  } finally {
    if (runs()) {
      // A process that stays would hold this run open for ever.
      process.kill(pid, "SIGKILL");
    }
  }
});

test("the menu of a row reaches the view that the row is in", async () => {
  const { last, send } = drawn("ish.search");
  const before = last("state")?.version as number;
  send({ type: "query", text: "reset cause" });
  await until("results", () => (last("state")?.version as number) > before && String(last("state")?.list).includes("far.py"));
  const { list, version } = last("state") as { list: string; version: number };
  const rows = [...list.matchAll(/data-vscode-context="([^"]*)"/g)].map(([, text]) => JSON.parse(text.replaceAll("&quot;", '"')));
  assert.ok(rows.length > 0 && rows.every((row) => row.ishView === "search" && row.version === version));
  commands.get("ish.row.copyPlace")?.(rows[0]);
  await until("message", () => String(last("toast")?.text).startsWith("Copied "));
  const chat = drawn("ish.chat");
  commands.get("ish.row.ask")?.(rows[0]);
  await until("text in the field", () => String(chat.last("fill")?.text).endsWith("reset cause"));
  // A command with no row, as a keybinding of a person gives it, does nothing.
  commands.get("ish.row.open")?.();
});
