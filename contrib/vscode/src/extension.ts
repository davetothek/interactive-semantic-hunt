// The VS Code client of ish.
//
// It is a client of the resident `ish-mcp` server, the same shape as
// the Neovim client. Nothing here searches: the extension asks the server
// and draws the answer, so a query costs a round trip and no process
// start. Filters typed into the query, such as `lang:cpp type:doc
// under:/src/`, travel in the query text and are read by the server,
// exactly as they are from the command line, the picker, and Neovim.
//
// A question is the one thing that does not go to the server. It runs
// `ish ask`, which answers from the tree on this machine with the
// language model of the settings. The answer opens as a Markdown
// document beside the editor.

import * as fs from "node:fs";
import * as os from "node:os";
import * as path from "node:path";

import * as vscode from "vscode";

import {
  answerName,
  answerOf,
  askArgs,
  NOT_COVERED,
  remoteAskArgs,
  run as runAsk,
} from "./ask";
import { BuildAnswers, type Choice, choose, type Mode } from "./source";
import { isFilterWord, takeCandidate } from "./completion";
import { DONE, render as renderProgress } from "./progress";
import { iconFor, noteOnce, parseResults, type Result } from "./results";
import { type Filters, type Side as ChatSide } from "./chat";
import { ChatView } from "./chatView";
import { IshServer } from "./server";
import { find, installer, installLine, INSTALL_GUIDE, type Machine, setupLine } from "./setup";

/** How often to ask what the index is doing, while it is doing it. */
const WATCH_MS = 700;
/** Give up watching after this long. A refresh of hours reports on
 * its own the next time a picker opens. */
const WATCH_LIMIT_MS = 10 * 60 * 1000;
/** How long to leave the finished mark up before clearing it. */
const DONE_MS = 1500;
/** How long after a save to wait for the next one before refreshing.
 * A format-on-save writes a file twice within a moment. */
const SAVE_DEBOUNCE_MS = 1000;
/** The scheme of a document that holds an answer. */
const ANSWER_SCHEME = "ish-answer";

/** One list entry. A result opens a file. A candidate finishes a word. */
interface Item extends vscode.QuickPickItem {
  result?: Result;
  candidate?: string;
}

/** The picker in view, for the Tab command to reach. */
interface Picker {
  pick: vscode.QuickPick<Item>;
  complete: () => Promise<void>;
}
let active: Picker | undefined;

/** Tell the keybinding whether Tab means completion right now. */
function setPickerOpen(open: boolean): void {
  void vscode.commands.executeCommand("setContext", "ish.pickerOpen", open);
}

interface Settings {
  command: string;
  args: string[];
  limit: number;
  debounceMs: number;
  preview: boolean;
  refreshOnSave: boolean;
  askCommand: string;
  source: Mode;
}

/** This machine, as the search for a command sees it. */
function machine(): Machine {
  return {
    platform: process.platform,
    home: os.homedir(),
    env: process.env,
    isFile: (file) => {
      try {
        return fs.statSync(file).isFile();
      } catch {
        return false;
      }
    },
  };
}

/**
 * The file that *command* runs. VS Code started from a menu has no PATH
 * of a shell, so a command of uv or pipx is looked for in its folder
 * too. A command that is nowhere stays as it is, and its start fails
 * with its name.
 */
function located(command: string): string {
  return find(command, machine()) ?? command;
}

/**
 * Return true when the server command is on this machine. When it is
 * not, offer to install ish, and return false.
 */
function installed(): boolean {
  const command = vscode.workspace.getConfiguration("ish").get<string>("command", "ish-mcp");
  if (find(command, machine()) !== undefined) {
    return true;
  }
  void offerInstall(command);
  return false;
}

/**
 * Say that ish is missing, and offer the tool that installs it. The
 * install runs in a terminal, where the person sees each line of it.
 * The next search finds the command, with no reload of the window.
 */
async function offerInstall(command: string): Promise<void> {
  const found = installer(machine());
  const guide = "How to install";
  const install = found === undefined ? undefined : `Install with ${found.tool}`;
  const detail =
    found === undefined
      ? "The extension needs the ish command line. Install it with uv or pipx, " +
        "or name the command in the ish.command setting."
      : "The extension needs the ish command line. This runs in a terminal:\n" +
        installLine(found);
  const answer = await vscode.window.showWarningMessage(
    `ish is not installed, or VS Code cannot find ${command}.`,
    { modal: true, detail },
    ...(install === undefined ? [guide] : [install, guide]),
  );
  if (answer === guide) {
    void vscode.env.openExternal(vscode.Uri.parse(INSTALL_GUIDE));
  } else if (answer !== undefined && found !== undefined) {
    const terminal = vscode.window.createTerminal("ish install");
    terminal.show();
    terminal.sendText(installLine(found));
  }
}

/**
 * Set ish up in a terminal: search, answers, and the server of the team
 * when the person names one. The terminal shows each line, and asks for
 * the password of the server.
 */
async function runSetup(): Promise<void> {
  const url = await vscode.window.showInputBox({
    title: "ish setup",
    prompt: "The server of your team, if it has one. Leave it empty for none.",
    placeHolder: "https://ish.example.com/mcp",
    validateInput: (value) =>
      setupLine(value) === undefined ? "A server URL starts with https://" : undefined,
  });
  if (url === undefined) {
    return;
  }
  const line = setupLine(url);
  if (line === undefined) {
    return;
  }
  const terminal = vscode.window.createTerminal("ish setup");
  terminal.show();
  terminal.sendText(line);
}

/**
 * Show the Chat view, or hide it. The view reads the setting, so it
 * stays hidden in the next window too, with no code of the extension
 * run. Hidden, it leaves no tab in the side bar.
 */
async function showChat(show: boolean): Promise<void> {
  await vscode.workspace
    .getConfiguration("ish")
    .update("chat.show", show, vscode.ConfigurationTarget.Global);
  if (show) {
    await vscode.commands.executeCommand(`${ChatView.id}.focus`);
  }
}

function settings(): Settings {
  const read = vscode.workspace.getConfiguration("ish");
  return {
    command: located(read.get<string>("command", "ish-mcp")),
    args: read.get<string[]>("args", []),
    limit: read.get<number>("limit", 40),
    debounceMs: read.get<number>("debounceMs", 120),
    preview: read.get<boolean>("preview", true),
    refreshOnSave: read.get<boolean>("refreshOnSave", true),
    askCommand: located(read.get<string>("askCommand", "ish")),
    source: read.get<Mode>("source", "auto"),
  };
}

/** The keys of what the workspace keeps for the chat. */
const CHAT_SIDE = "ish.chat.side";
const CHAT_FILTERS = "ish.chat.filters";

/** How long one turn of a chat may take. A full answer takes about a minute. */
const CHAT_TIMEOUT_MS = 10 * 60 * 1000;

/** One server per workspace folder, and one for a server, started on first use. */
class Servers implements vscode.Disposable {
  private readonly byRoot = new Map<string, IshServer>();
  /** The servers that answer a chat, by the tree and the side they read. */
  private readonly chats = new Map<string, IshServer>();
  private server: IshServer | undefined;
  /** Whether a server answered, asked once until the servers restart. */
  private serverUp: boolean | undefined;
  /** Where each folder was chosen to search, so a save refreshes only a tree chosen here. */
  readonly chosen = new Map<string, Choice>();
  /** Whether to build the index of each folder, asked once a session. */
  readonly builds = new BuildAnswers(async (root) => {
    const build = "Build the index";
    const answer = await vscode.window.showWarningMessage(
      `ish has no index of ${path.basename(root)}. Build one now?`,
      {
        modal: true,
        detail:
          "It embeds about one chunk a second, so a large tree takes hours. " +
          "ish asks once for each folder until the window reloads.",
      },
      build,
    );
    return answer === build;
  });

  constructor(private readonly output: vscode.OutputChannel) {}

  /**
   * The client of the server that `ISH_REMOTE` or the user config names,
   * through `ish remote mcp`. It stops at once when no server is set.
   */
  remote(root: string): IshServer {
    if (this.server === undefined) {
      const wanted = settings();
      this.server = new IshServer({
        command: wanted.askCommand,
        args: ["remote", "mcp"],
        cwd: root,
        paths: false,
        log: (line) => this.output.appendLine(`[server] ${line}`),
        onStopped: (reason) => this.output.appendLine(`[server] ${reason}`),
      });
    }
    return this.server;
  }

  /**
   * Whether a server is set and answers, asked once. With no server set,
   * `ish remote mcp` stops at once, and asking at each search would start
   * that process each time.
   */
  async remoteUp(root: string): Promise<boolean> {
    if (this.serverUp === undefined) {
      this.serverUp = await this.remote(root).available();
    }
    return this.serverUp;
  }

  /** Whether a server has been started for *root*. */
  has(root: string): boolean {
    return this.byRoot.has(root);
  }

  for(root: string): IshServer {
    let server = this.byRoot.get(root);
    if (server === undefined) {
      const wanted = settings();
      server = new IshServer({
        command: wanted.command,
        args: wanted.args,
        cwd: root,
        log: (line) => this.output.appendLine(`[${path.basename(root)}] ${line}`),
        onStopped: (reason) => this.output.appendLine(`[${path.basename(root)}] ${reason}`),
      });
      this.byRoot.set(root, server);
    }
    return server;
  }

  /**
   * The server that answers the chat of *root*. It is a process of its
   * own, because a server answers one call at a time, and an answer
   * that takes a minute must not hold a search.
   */
  chat(root: string, local: boolean): IshServer {
    const key = `${local ? "local" : "remote"}:${root}`;
    let server = this.chats.get(key);
    if (server === undefined) {
      const wanted = settings();
      const log = (line: string) => this.output.appendLine(`[chat] ${line}`);
      server = new IshServer({
        command: local ? wanted.command : wanted.askCommand,
        args: local ? wanted.args : ["remote", "mcp"],
        cwd: root,
        paths: local,
        timeoutMs: CHAT_TIMEOUT_MS,
        log,
        onStopped: log,
      });
      this.chats.set(key, server);
    }
    return server;
  }

  /** Stop every server. The next question starts a new one. */
  dispose(): void {
    for (const server of [...this.byRoot.values(), ...this.chats.values()]) {
      server.stop();
    }
    this.byRoot.clear();
    this.chats.clear();
    this.server?.stop();
    this.server = undefined;
    this.serverUp = undefined;
    this.chosen.clear();
    this.builds.clear();
  }
}

/**
 * Follow a refresh until it finishes, drawing what it is doing.
 *
 * The index is brought up to date when the picker opens, not on every
 * keystroke, and the results improve while it runs. Say so in the
 * status bar: a picker that quietly answers from yesterday's index is
 * worse than a slow one. One item serves every tree, and a new watch
 * replaces the one before it.
 */
class IndexWatch implements vscode.Disposable {
  private readonly item: vscode.StatusBarItem;
  private generation = 0;
  private timer: NodeJS.Timeout | undefined;

  constructor() {
    this.item = vscode.window.createStatusBarItem(
      "ish.index",
      vscode.StatusBarAlignment.Left,
      10,
    );
    this.item.name = "ish index";
  }

  /** Ask *server* to refresh *root*, and watch it until it is done. */
  start(server: IshServer, root: string): void {
    const mine = ++this.generation;
    clearTimeout(this.timer);
    let waited = 0;
    let told = false;

    const show = (text: string): void => {
      this.item.text = renderProgress(text);
      this.item.tooltip = text === DONE ? "ish: the index is up to date" : `ish: ${text}`;
      this.item.show();
    };
    const finish = (sayDone: boolean): void => {
      if (!sayDone) {
        this.item.hide();
        return;
      }
      // Leave a mark for a moment, so a refresh that finished can be
      // told from one that never ran.
      show(DONE);
      this.timer = setTimeout(() => {
        if (mine === this.generation) {
          this.item.hide();
        }
      }, DONE_MS);
    };
    const tick = async (): Promise<void> => {
      if (mine !== this.generation) {
        return;
      }
      waited += WATCH_MS;
      if (waited > WATCH_LIMIT_MS) {
        finish(false);
        return;
      }
      // The server answers one call at a time, and a status call on a
      // large index takes longer than the poll interval. While the
      // picker is open, leave the connection to the searches.
      if (active !== undefined) {
        this.timer = setTimeout(() => void tick(), WATCH_MS);
        return;
      }
      let state;
      try {
        state = await server.status(root);
      } catch {
        finish(false); // the server stopped answering
        return;
      }
      if (mine !== this.generation) {
        return;
      }
      if (state.refreshing !== undefined) {
        told = true;
        show(state.refreshing);
        this.timer = setTimeout(() => void tick(), WATCH_MS);
      } else {
        finish(told);
      }
    };

    void server.refresh(root).then(
      () => void tick(),
      () => finish(false), // the picker reports a server that is down
    );
  }

  dispose(): void {
    this.generation++;
    clearTimeout(this.timer);
    this.item.dispose();
  }
}

/**
 * The tree to search: the workspace folder of the active file, else
 * the first folder open. A file outside every folder searches its own
 * directory, which is what a picker opened from it would expect.
 */
function rootFor(editor: vscode.TextEditor | undefined): string | undefined {
  const document = editor?.document;
  if (document !== undefined && document.uri.scheme === "file") {
    const folder = vscode.workspace.getWorkspaceFolder(document.uri);
    if (folder !== undefined) {
      return folder.uri.fsPath;
    }
    return path.dirname(document.uri.fsPath);
  }
  return vscode.workspace.workspaceFolders?.[0]?.uri.fsPath;
}

function locate(root: string, result: Result): { uri: vscode.Uri; range: vscode.Range } {
  const uri = vscode.Uri.file(path.resolve(root, result.path));
  // Select the whole chunk: from the head of its first line to the head
  // of the line after its last. VS Code clamps a line past the end.
  const range = new vscode.Range(result.startLine - 1, 0, result.endLine, 0);
  return { uri, range };
}

function toItem(result: Result, onServer = false): Item {
  return {
    label: `$(${iconFor(result.kind)}) ${result.score.toFixed(2)}  ${result.symbol}`,
    // A result of the server opens the file of the same path in this
    // tree, which holds it when the server serves the same repository.
    description: onServer ? `${result.kind} · server` : result.kind,
    detail: `${result.path}:${result.startLine}-${result.endLine}`,
    // The list is ranked by the server, and the words typed are a
    // question rather than a label to match, so every entry stays.
    alwaysShow: true,
    result,
  };
}

function toNotice(text: string): Item {
  return { label: `$(info) ${text}`, alwaysShow: true };
}

/**
 * The choices a filter word could still become, as entries to take.
 *
 * A QuickPick has no hook for a keystroke inside its input, so the
 * candidates sit at the head of the list where Enter takes one, and
 * Tab, bound while the picker is open, grows the word the way a shell
 * does. Both finish the same word through the same server call.
 */
function toCandidates(candidates: readonly string[], value: string): Item[] {
  return candidates.map((candidate) => ({
    label: `$(filter) ${takeCandidate(value, candidate).trimEnd()}`,
    description: "finish the filter word",
    alwaysShow: true,
    candidate,
  }));
}

/**
 * Show the highlighted chunk without leaving the picker.
 *
 * The index stores where a chunk is, never what it says, so the file
 * is read fresh, as the TUI's preview pane reads it. A preview editor
 * is reused by the next one, and the focus stays in the query field.
 */
async function preview(root: string, result: Result): Promise<void> {
  const { uri, range } = locate(root, result);
  const editor = await vscode.window.showTextDocument(uri, {
    selection: range,
    preview: true,
    preserveFocus: true,
    viewColumn: vscode.ViewColumn.Active,
  });
  editor.revealRange(range, vscode.TextEditorRevealType.InCenter);
}

/** Where the person was before the picker opened, to go back to. */
interface Place {
  document: vscode.TextDocument;
  viewColumn: vscode.ViewColumn | undefined;
  selection: vscode.Selection;
}

function placeOf(editor: vscode.TextEditor | undefined): Place | undefined {
  if (editor === undefined) {
    return undefined;
  }
  return {
    document: editor.document,
    viewColumn: editor.viewColumn,
    selection: editor.selection,
  };
}

/**
 * Put the editor back the way the picker found it.
 *
 * A cancelled picker must not leave the last previewed file in view.
 * When nothing was open before, close the preview it opened instead.
 */
async function restore(place: Place | undefined, shown: boolean): Promise<void> {
  if (!shown) {
    return;
  }
  if (place === undefined) {
    await vscode.commands.executeCommand("workbench.action.closeActiveEditor");
    return;
  }
  await vscode.window.showTextDocument(place.document, {
    viewColumn: place.viewColumn,
    selection: place.selection,
    preserveFocus: false,
  });
}

/** Open the chosen chunk for editing, with its lines selected. */
async function open(root: string, result: Result): Promise<void> {
  const { uri, range } = locate(root, result);
  const editor = await vscode.window.showTextDocument(uri, {
    selection: range,
    preview: false,
  });
  editor.revealRange(range, vscode.TextEditorRevealType.InCenter);
}

/** Run the picker over *root*, starting from *seed* in the query field. */
/**
 * Choose where *root* is searched: this tree, the server, or both.
 *
 * With no index and no server, or with `local` and no index, ask before
 * an index is built, because a large tree takes hours to embed.
 */
async function pickSource(servers: Servers, root: string): Promise<Choice | undefined> {
  const local = servers.for(root);
  const remote = servers.remote(root);
  const choice = await choose(settings().source, {
    hasIndex: () => local.exists(root).catch(() => false),
    serverUp: () => servers.remoteUp(root),
    agreeToBuild: () => servers.builds.agree(root),
  });
  if (choice === undefined && settings().source === "remote") {
    void vscode.window.showWarningMessage(
      `ish: ${remote.lastError || "no server answers"}`,
    );
  }
  if (choice !== undefined) {
    servers.chosen.set(root, choice);
  }
  return choice;
}

async function search(servers: Servers, watch: IndexWatch, root: string, seed = ""): Promise<void> {
  const wanted = settings();
  const choice = await pickSource(servers, root);
  if (choice === undefined) {
    return;
  }
  const local = choice.local ? servers.for(root) : undefined;
  const remote = choice.remote ? servers.remote(root) : undefined;
  // Finish a filter word against the tree that is searched: this one
  // when it is, else the server.
  const server = local ?? servers.remote(root);
  // Look for changes now, once, rather than on every keystroke. The
  // search runs against whatever is already stored and improves as the
  // refresh lands. Only this tree is refreshed: a server keeps its own.
  if (local !== undefined) {
    watch.start(local, root);
  }
  const before = placeOf(vscode.window.activeTextEditor);
  const pick = vscode.window.createQuickPick<Item>();
  pick.title = `ish: ${path.basename(root)}`;
  pick.placeholder = "Search by meaning, or narrow with lang:cpp type:doc under:/src/";
  pick.matchOnDescription = false;
  pick.matchOnDetail = false;

  // Which search is the current one. A reply for an older query is
  // dropped, so typing fast never shows results for a word gone by.
  let generation = 0;
  let timer: NodeJS.Timeout | undefined;

  // The results of one side, or a notice of why there are none. A
  // tree that reaches no index fails the call, and the notice holds the
  // text of the server.
  const side = async (
    from: IshServer | undefined,
    query: string,
    onServer: boolean,
  ): Promise<{ items: Item[]; note?: string }> => {
    if (from === undefined) {
      return { items: [] };
    }
    try {
      const found = await from.search(query, root, wanted.limit);
      return {
        items: parseResults(found.lines).map((result) => toItem(result, onServer)),
        note: found.note,
      };
    } catch (error) {
      return { items: [toNotice(error instanceof Error ? error.message : String(error))] };
    }
  };

  // The note of a partial answer shows once for each picker session.
  const fresh = noteOnce();

  // This tree first, then the server. Two indexes score on two scales,
  // so the lists stay apart rather than merged into one order.
  const results = async (query: string): Promise<Item[]> => {
    const [here, there] = await Promise.all([
      side(local, query, false),
      side(remote, query, true),
    ]);
    const notes = [here.note, there.note].filter((note): note is string => note !== undefined);
    for (const note of fresh(notes)) {
      void vscode.window.showInformationMessage(`ish: ${note}`);
    }
    const items = [...here.items, ...there.items];
    return items.length > 0 ? items : [toNotice(`No results for ${query}`)];
  };

  // Offer the choices while a filter word is under way. An ordinary
  // word costs no extra call, because the keys are known here.
  const candidates = async (value: string): Promise<Item[]> => {
    if (!isFilterWord(value)) {
      return [];
    }
    try {
      const answer = await server.complete(value, root);
      return toCandidates(answer.candidates, value);
    } catch {
      return [];
    }
  };

  const run = async (value: string): Promise<void> => {
    const mine = ++generation;
    const query = value.trim();
    if (query === "") {
      pick.items = [];
      return;
    }
    pick.busy = true;
    const [offered, found] = await Promise.all([candidates(value), results(query)]);
    if (mine !== generation) {
      return;
    }
    pick.busy = false;
    pick.items = [...offered, ...found];
  };

  // Tab. Grow the word as far as the choices agree, and search again
  // from the grown query. The candidates then appear at the head.
  const complete = async (): Promise<void> => {
    const value = pick.value;
    let answer;
    try {
      answer = await server.complete(value, root);
    } catch {
      return;
    }
    if (pick.value !== value) {
      return; // typing went on, so the answer is for a word gone by
    }
    if (answer.text !== value) {
      pick.value = answer.text;
    }
    clearTimeout(timer);
    await run(answer.text);
  };

  pick.onDidChangeValue((value) => {
    // Wait for the typing to pause. Every keystroke would otherwise
    // embed a query nobody wants an answer to.
    clearTimeout(timer);
    timer = setTimeout(() => void run(value), wanted.debounceMs);
  });

  // Follow the highlight with a preview. Each move supersedes the one
  // before, so a stale preview never lands on top of a newer one.
  let previewed = 0;
  let shown = false;
  pick.onDidChangeActive((active) => {
    const result = active[0]?.result;
    if (!wanted.preview || result === undefined) {
      return;
    }
    const mine = ++previewed;
    void preview(root, result).then(
      () => {
        if (mine === previewed) {
          shown = true;
        }
      },
      () => undefined,
    );
  });

  let accepted = false;
  pick.onDidAccept(() => {
    const chosen = pick.selectedItems[0];
    if (chosen?.candidate !== undefined) {
      // Take the word and stay open. The query is not done yet.
      pick.value = takeCandidate(pick.value, chosen.candidate);
      clearTimeout(timer);
      void run(pick.value);
      return;
    }
    if (chosen?.result === undefined) {
      return;
    }
    accepted = true;
    pick.hide();
    void open(root, chosen.result);
  });

  pick.onDidHide(() => {
    clearTimeout(timer);
    generation++;
    previewed++;
    if (active?.pick === pick) {
      active = undefined;
      setPickerOpen(false);
    }
    pick.dispose();
    if (!accepted) {
      void restore(before, shown);
    }
  });

  active = { pick, complete };
  setPickerOpen(true);
  pick.show();
  if (seed !== "") {
    pick.value = seed;
    void run(seed);
  }
}

/**
 * The answers of this window, each a read-only Markdown document.
 *
 * An answer is nobody's file. A document of its own scheme closes with
 * no question about saving, and the Markdown preview reads it like any
 * other document.
 */
class Answers implements vscode.TextDocumentContentProvider {
  private readonly texts = new Map<string, string>();

  /** Keep *markdown*, and return the address that shows it. */
  add(question: string, markdown: string): vscode.Uri {
    const uri = vscode.Uri.from({
      scheme: ANSWER_SCHEME,
      path: `/${this.texts.size + 1}/${answerName(question)}`,
    });
    this.texts.set(uri.toString(), markdown);
    return uri;
  }

  provideTextDocumentContent(uri: vscode.Uri): string {
    return this.texts.get(uri.toString()) ?? "";
  }
}

/**
 * Ask a question about *root*, and show the answer beside the editor.
 *
 * An answer takes seconds, so a notification says the question is out,
 * and its Cancel button stops the command. What ish writes on stderr,
 * the time and the tokens of the answer, goes to the output channel.
 */
async function ask(
  servers: Servers,
  answers: Answers,
  output: vscode.OutputChannel,
  root: string,
): Promise<void> {
  const choice = await pickSource(servers, root);
  if (choice === undefined) {
    return;
  }
  const typed = await vscode.window.showInputBox({
    title: "ish: ask a question",
    prompt: "ish answers from the indexed documents and code, with a link to each source.",
    placeHolder: "how is the watchdog configured",
  });
  const question = typed?.trim() ?? "";
  if (question === "") {
    return;
  }
  const code = await answer(
    answers,
    output,
    root,
    question,
    choice.local ? askArgs(question, root) : remoteAskArgs(question),
  );
  // This tree does not cover it. The server may, so offer it.
  if (choice.local && choice.remote && code === NOT_COVERED) {
    const again = "Ask the server";
    const picked = await vscode.window.showInformationMessage(
      "ish: this tree does not cover it.",
      again,
    );
    if (picked === again) {
      await answer(answers, output, root, question, remoteAskArgs(question));
    }
  }
}

/** Run one question with *args*, show the answer, and return its exit code. */
async function answer(
  answers: Answers,
  output: vscode.OutputChannel,
  root: string,
  question: string,
  args: string[],
): Promise<number | null | undefined> {
  const outcome = await vscode.window.withProgress(
    {
      location: vscode.ProgressLocation.Notification,
      title: `ish: ${question}`,
      cancellable: true,
    },
    (_progress, token) => {
      const stop = new AbortController();
      token.onCancellationRequested(() => stop.abort());
      return runAsk(settings().askCommand, args, root, stop.signal);
    },
  );
  if (outcome.cancelled) {
    return undefined;
  }
  if (outcome.stderr.trim() !== "") {
    output.appendLine(outcome.stderr.trimEnd());
  }
  const read = answerOf(outcome, args[0] === "remote");
  if ("reason" in read) {
    void vscode.window.showErrorMessage(`ish gave no answer: ${read.reason}`);
    return outcome.code;
  }
  const document = await vscode.workspace.openTextDocument(
    answers.add(question, read.markdown),
  );
  await vscode.window.showTextDocument(document, {
    viewColumn: vscode.ViewColumn.Beside,
    preview: false,
  });
  if (read.note !== undefined) {
    void vscode.window.showWarningMessage(`ish: ${read.note}`);
  }
  return outcome.code;
}

export function activate(context: vscode.ExtensionContext): void {
  const output = vscode.window.createOutputChannel("ish");
  const servers = new Servers(output);
  const watch = new IndexWatch();
  const answers = new Answers();
  context.subscriptions.push(
    output,
    servers,
    watch,
    vscode.workspace.registerTextDocumentContentProvider(ANSWER_SCHEME, answers),
  );
  let saveTimer: NodeJS.Timeout | undefined;
  context.subscriptions.push({ dispose: () => clearTimeout(saveTimer) });

  // The side the chat reads and its filters stay with the workspace.
  const state = context.workspaceState;
  const chatView = new ChatView({
    root: () => rootFor(vscode.window.activeTextEditor),
    side: async (root) => {
      if (!installed()) {
        return undefined;
      }
      const wanted = state.get<ChatSide>(CHAT_SIDE, "auto");
      if (wanted === "remote") {
        if (await servers.remoteUp(root)) {
          return false;
        }
        void vscode.window.showWarningMessage(
          `ish: ${servers.remote(root).lastError || "no server answers"}`,
        );
        return undefined;
      }
      if (wanted === "local") {
        const indexed = await servers.for(root).exists(root).catch(() => false);
        return indexed || (await servers.builds.agree(root)) ? true : undefined;
      }
      return (await pickSource(servers, root))?.local;
    },
    call: (root, local, tool, args) =>
      servers.chat(root, local).callTool(tool, local ? { ...args, path: root } : args),
    wanted: () => state.get<ChatSide>(CHAT_SIDE, "auto"),
    filters: () => state.get<Filters>(CHAT_FILTERS, { types: [], labels: [] }),
    keepFilters: (filters) => state.update(CHAT_FILTERS, filters),
    signIn: () => {
      const terminal = vscode.window.createTerminal("ish sign-in");
      terminal.show();
      terminal.sendText("ish remote login");
    },
  });
  context.subscriptions.push(
    vscode.window.registerWebviewViewProvider(ChatView.id, chatView, {
      webviewOptions: { retainContextWhenHidden: true },
    }),
    vscode.commands.registerCommand("ish.chat", () => showChat(true)),
    vscode.commands.registerCommand("ish.setup", () => runSetup()),
    vscode.commands.registerCommand("ish.install", () => {
      if (installed()) {
        void vscode.window.showInformationMessage("ish: the ish command line is installed.");
      }
    }),
    vscode.commands.registerCommand("ish.toggleChat", () => {
      const shown = vscode.workspace.getConfiguration("ish").get<boolean>("chat.show", true);
      return showChat(!shown);
    }),
    vscode.commands.registerCommand("ish.newChat", () => chatView.newChat()),
    vscode.commands.registerCommand("ish.chatHistory", () => chatView.history()),
    vscode.commands.registerCommand("ish.chatFilters", () => chatView.chooseFilters()),
    vscode.commands.registerCommand("ish.chatSide", async () => {
      const sides: Array<vscode.QuickPickItem & { side: ChatSide }> = [
        {
          label: "Automatic",
          detail: "This tree when it has an index, else the server",
          side: "auto",
        },
        { label: "This tree", detail: "The index on this machine", side: "local" },
        { label: "The server", detail: "The server that remote names", side: "remote" },
      ];
      const now = state.get<ChatSide>(CHAT_SIDE, "auto");
      const picked = await vscode.window.showQuickPick(
        sides.map((item) => ({ ...item, picked: item.side === now })),
        { placeHolder: "Where a new chat asks" },
      );
      if (picked !== undefined && picked.side !== now) {
        await state.update(CHAT_SIDE, picked.side);
        // A chat stays with its side, so the next question starts a new
        // one. The line above the question says where it goes.
        chatView.newChat();
      }
    }),
  );

  const withRoot = (body: (root: string, editor: vscode.TextEditor | undefined) => void) => {
    return () => {
      const editor = vscode.window.activeTextEditor;
      const root = rootFor(editor);
      if (root === undefined) {
        void vscode.window.showWarningMessage("ish: open a folder or a file first.");
        return;
      }
      if (!installed()) {
        return;
      }
      body(root, editor);
    };
  };

  context.subscriptions.push(
    vscode.commands.registerCommand(
      "ish.search",
      withRoot((root) => void search(servers, watch, root)),
    ),
    vscode.commands.registerCommand(
      "ish.searchHere",
      withRoot((root, editor) => {
        // Narrow to the directory of the file in view, written as the
        // `under:` word the other interfaces take, so the query shows
        // how it was narrowed and the word can be edited away.
        const file = editor?.document.uri.fsPath;
        const here = file === undefined ? "" : path.relative(root, path.dirname(file));
        const seed = here === "" ? "" : `under:/${here.split(path.sep).join("/")}/ `;
        void search(servers, watch, root, seed);
      }),
    ),
    vscode.commands.registerCommand(
      "ish.refresh",
      withRoot((root) => {
        // A refresh asked for by name builds the index, so the tree counts
        // as chosen here, and a save refreshes it after.
        servers.chosen.set(root, { local: true, remote: servers.chosen.get(root)?.remote ?? false });
        watch.start(servers.for(root), root);
      }),
    ),
    vscode.commands.registerCommand(
      "ish.ask",
      withRoot((root) => void ask(servers, answers, output, root)),
    ),
    vscode.commands.registerCommand("ish.complete", () => {
      void active?.complete();
    }),
    // The editor is the one place that knows a file was saved, so tell
    // the server then, rather than have it find out on its next poll,
    // up to `refresh_seconds` later. Only a tree chosen to search here
    // is refreshed, so a save never starts an index nobody asked for.
    vscode.workspace.onDidSaveTextDocument((document) => {
      if (!settings().refreshOnSave || document.uri.scheme !== "file") {
        return;
      }
      const root = vscode.workspace.getWorkspaceFolder(document.uri)?.uri.fsPath;
      if (root === undefined || !servers.has(root) || !servers.chosen.get(root)?.local) {
        return;
      }
      clearTimeout(saveTimer);
      saveTimer = setTimeout(() => watch.start(servers.for(root), root), SAVE_DEBOUNCE_MS);
    }),
    vscode.commands.registerCommand("ish.restart", () => {
      servers.dispose();
      output.appendLine("Stopped every server. The next search starts one.");
    }),
  );
}

export function deactivate(): void {
  // Every server is a subscription, so the context disposes it.
}
