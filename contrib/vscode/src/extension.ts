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
import { BuildAnswers, type Choice, choose, chooseQuietly, type Mode } from "./source";
import { asksAbout, isFilterWord, takeCandidate } from "./completion";
import { noteOnce, type Result, resultsOf } from "./results";
import {
  chatDraft,
  fileLabel,
  groupByFile,
  locator,
  pickerTitle,
  rowOf,
  selectionSeed,
  sideName,
} from "./pick";
import { STATUS_COMMAND, type StatusView } from "./status";
import { StatusPoller } from "./statusPoller";
import { type Filters, quoteSelection } from "./chat";
import { EditorMarks } from "./markEditors";
import { changeSide, dropOldChatSide, sideItems, SideWatch } from "./side";
import { ChatView } from "./chatView";
import { IshServer } from "./server";
import { find, installer, installLine, INSTALL_GUIDE, type Machine, setupLine } from "./setup";

/** How long after a save to wait for the next one before refreshing.
 * A format-on-save writes a file twice within a moment. */
const SAVE_DEBOUNCE_MS = 1000;
/** The scheme of a document that holds an answer. */
const ANSWER_SCHEME = "ish-answer";

/** One list entry. A result opens a file. A candidate finishes a word. */
interface Item extends vscode.QuickPickItem {
  result?: Result;
  /** Whether the result is of the server, and not of this machine. */
  remote?: boolean;
  candidate?: string;
}

/** The picker in view, for the Tab and Ctrl+Enter commands to reach. */
interface Picker {
  pick: vscode.QuickPick<Item>;
  complete: () => Promise<void>;
  openToSide: () => void;
  /** Copy the place of the active row. */
  copyPlace: () => void;
  /** Take the query to the Chat view as a question. */
  askQuery: () => void;
  /** Read the side again after the setting changed. */
  resync: () => Promise<void>;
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

/** The key of what the workspace keeps for the chat. */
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

  /** The server of *root* while its process runs. Asking starts none. */
  running(root: string): IshServer | undefined {
    const server = this.byRoot.get(root);
    return server?.running ? server : undefined;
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
 * The status bar item of ish: how fresh the index of a tree is, and
 * which side a search of it reads. `StatusPoller` decides when to ask
 * and what to draw. This class gives it the editor, and draws.
 */
class IndexStatus implements vscode.Disposable {
  private readonly item: vscode.StatusBarItem;
  private readonly poller: StatusPoller;
  private readonly focus: vscode.Disposable;

  constructor(servers: Servers) {
    this.item = vscode.window.createStatusBarItem(
      "ish.index",
      vscode.StatusBarAlignment.Right,
      100,
    );
    this.item.name = "ish index";
    this.item.command = STATUS_COMMAND;
    this.poller = new StatusPoller({
      focused: () => vscode.window.state.focused,
      busy: () => active !== undefined,
      side: (root) => servers.chosen.get(root),
      server: (root) => servers.running(root),
      draw: (view) => this.draw(view),
      later: (run, ms) => setTimeout(run, ms),
      cancel: (handle) => clearTimeout(handle as NodeJS.Timeout | undefined),
    });
    this.focus = vscode.window.onDidChangeWindowState((state) => {
      if (state.focused) {
        void this.poller.poll();
      }
    });
  }

  /** Report *root* from now on, and ask for its state once. */
  follow(root: string): void {
    this.poller.follow(root);
  }

  /** Ask for the state of the tree in view again. */
  update(): void {
    void this.poller.poll();
  }

  /** Stop following a refresh. */
  stop(): void {
    this.poller.stop();
  }

  /** Ask *server* to refresh *root*, and follow the refresh until it is done. */
  start(server: IshServer, root: string): void {
    this.poller.start(server, root);
  }

  private draw(view: StatusView | undefined): void {
    if (view === undefined) {
      this.item.hide();
      return;
    }
    this.item.text = view.text;
    this.item.tooltip = view.tooltip;
    this.item.backgroundColor =
      view.level === "ok"
        ? undefined
        : new vscode.ThemeColor(
            view.level === "error"
              ? "statusBarItem.errorBackground"
              : "statusBarItem.warningBackground",
          );
    this.item.show();
  }

  dispose(): void {
    this.poller.dispose();
    this.focus.dispose();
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

/**
 * The file of *result*, and its lines when it has any. A page or a
 * slide has none, and the file opens with no selection.
 */
function locate(root: string, result: Result): { uri: vscode.Uri; range?: vscode.Range } {
  const uri = vscode.Uri.file(path.resolve(root, result.path));
  if (result.startLine === undefined) {
    return { uri };
  }
  // Select the whole chunk: from the head of its first line to the head
  // of the line after its last. VS Code clamps a line past the end.
  const range = new vscode.Range(result.startLine - 1, 0, result.endLine ?? result.startLine, 0);
  return { uri, range };
}

/** The buttons of a result row, in the order they show. */
const OPEN_TO_SIDE: vscode.QuickInputButton = {
  iconPath: new vscode.ThemeIcon("split-horizontal"),
  tooltip: "Open to the side (Ctrl+Enter)",
};
const COPY_PLACE: vscode.QuickInputButton = {
  iconPath: new vscode.ThemeIcon("copy"),
  tooltip: "Copy path:line (Ctrl+Y)",
};
const CHAT_ABOUT: vscode.QuickInputButton = {
  iconPath: new vscode.ThemeIcon("comment-discussion"),
  tooltip: "Chat about this",
};
const ROW_BUTTONS = [OPEN_TO_SIDE, COPY_PLACE, CHAT_ABOUT];

/**
 * The rows of the results of one side, under a separator for each
 * file. A result of the server opens the file of the same path in this
 * tree, which holds it when the server serves the same repository.
 * *onServer* marks the separators of the server, for a list that also
 * holds this tree. *remote* marks each row as a result of the server.
 */
function toItems(results: readonly Result[], onServer: boolean, remote: boolean): Item[] {
  const items: Item[] = [];
  for (const group of groupByFile(results)) {
    items.push({
      label: fileLabel(group.path, onServer),
      kind: vscode.QuickPickItemKind.Separator,
    });
    for (const result of group.results) {
      items.push({
        ...rowOf(result),
        buttons: ROW_BUTTONS,
        // The list is ranked by the server, and the words typed are a
        // question rather than a label to match, so every entry stays.
        alwaysShow: true,
        result,
        remote,
      });
    }
  }
  return items;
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
  if (range === undefined) {
    return;
  }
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

/** The one mark of the window, made when the extension starts. */
let marks: EditorMarks | undefined;

/**
 * Open the chosen chunk for editing in *column*, with the cursor at its
 * head and its lines in the center. Mark its lines until the next
 * result opens or the file changes, and leave no selection that a key
 * would replace. *remote* says that the result is of the server.
 */
async function open(
  root: string,
  result: Result,
  column: vscode.ViewColumn = vscode.ViewColumn.Active,
  remote = false,
): Promise<void> {
  const { uri, range } = locate(root, result);
  if (range === undefined || result.startLine === undefined) {
    // A page or a slide has no lines to mark. The system opens it.
    await vscode.commands.executeCommand("vscode.open", uri, {
      preview: false,
      viewColumn: column,
    });
    return;
  }
  const editor = await vscode.window.showTextDocument(uri, {
    selection: new vscode.Range(range.start, range.start),
    preview: false,
    viewColumn: column,
  });
  editor.revealRange(range, vscode.TextEditorRevealType.InCenter);
  marks?.show(editor, result.startLine, result.endLine ?? result.startLine, !remote);
}

/** Copy the place of *result*, for the button and for the key. */
function copyPlace(result: Result): void {
  void vscode.env.clipboard.writeText(locator(result)).then(() => {
    vscode.window.setStatusBarMessage(`ish: copied ${locator(result)}`, 2000);
  });
}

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

/**
 * Run the picker over *root*, starting from *seed* in the query field.
 * *chatAbout* opens the Chat view with the start of a question.
 */
async function search(
  servers: Servers,
  status: IndexStatus,
  root: string,
  chatAbout: (draft: string) => void,
  askAbout: (query: string) => void,
  seed = "",
): Promise<void> {
  const wanted = settings();
  const choice = await pickSource(servers, root);
  if (choice === undefined) {
    return;
  }
  // The sides this picker reads. A change of the setting reads them again.
  let local = choice.local ? servers.for(root) : undefined;
  let remote = choice.remote ? servers.remote(root) : undefined;
  // Finish a filter word against the tree that is searched: this one
  // when it is, else the server.
  let server = local ?? servers.remote(root);
  let sideShown = sideName(choice);
  const reads = (next: Choice): void => {
    local = next.local ? servers.for(root) : undefined;
    remote = next.remote ? servers.remote(root) : undefined;
    server = local ?? servers.remote(root);
    sideShown = sideName(next);
  };
  // Look for changes now, once, rather than on every keystroke. The
  // search runs against whatever is already stored and improves as the
  // refresh lands. Only this tree is refreshed: a server keeps its own.
  if (local !== undefined) {
    status.start(local, root);
  } else {
    status.follow(root);
  }
  const tree = path.basename(root);
  const before = placeOf(vscode.window.activeTextEditor);
  const pick = vscode.window.createQuickPick<Item>();
  pick.title = pickerTitle(tree, sideShown);
  pick.placeholder =
    "Search by meaning, or narrow with lang:cpp type:doc under:/src/. Alt+Enter asks the chat.";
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
  ): Promise<{ items: Item[]; count: number; note?: string }> => {
    if (from === undefined) {
      return { items: [], count: 0 };
    }
    try {
      const found = await from.search(query, root, wanted.limit);
      const read = resultsOf(found);
      // The title names a list of the server alone, so its separators need not.
      const marked = onServer && local !== undefined;
      return { items: toItems(read, marked, onServer), count: read.length, note: found.note };
    } catch (error) {
      return {
        items: [toNotice(error instanceof Error ? error.message : String(error))],
        count: 0,
      };
    }
  };

  // The note of a partial answer shows once for each picker session.
  const fresh = noteOnce();

  // This tree first, then the server. Two indexes score on two scales,
  // so the lists stay apart rather than merged into one order.
  const results = async (query: string): Promise<{ items: Item[]; count: number }> => {
    const [here, there] = await Promise.all([
      side(local, query, false),
      side(remote, query, true),
    ]);
    const notes = [here.note, there.note].filter((note): note is string => note !== undefined);
    for (const note of fresh(notes)) {
      void vscode.window.showInformationMessage(`ish: ${note}`);
    }
    const items = [...here.items, ...there.items];
    return {
      items: items.length > 0 ? items : [toNotice(`No results for ${query}`)],
      count: here.count + there.count,
    };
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
      pick.title = pickerTitle(tree, sideShown);
      return;
    }
    pick.busy = true;
    const began = Date.now();
    const [offered, found] = await Promise.all([candidates(value), results(query)]);
    if (mine !== generation) {
      return;
    }
    pick.busy = false;
    pick.title = pickerTitle(tree, sideShown, { count: found.count, ms: Date.now() - began });
    pick.items = [...offered, ...found.items];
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
  // What runs once the picker has put the editor back, for a button
  // that leaves the picker but opens no chunk in place.
  let then: (() => unknown) | undefined;

  // Leave the picker, put the editor back as it was, and run *next*.
  const leave = (next: () => unknown): void => {
    then = next;
    pick.hide();
  };

  const openToSide = (result: Item | undefined): void => {
    const chosen = result?.result;
    if (chosen !== undefined) {
      leave(() => open(root, chosen, vscode.ViewColumn.Beside, result?.remote === true));
    }
  };

  pick.onDidTriggerItemButton(({ button, item }) => {
    const result = item.result;
    if (result === undefined) {
      return;
    }
    if (button === OPEN_TO_SIDE) {
      openToSide(item);
    } else if (button === COPY_PLACE) {
      copyPlace(result);
    } else if (button === CHAT_ABOUT) {
      leave(() => chatAbout(chatDraft(result)));
    }
  });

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
    void open(root, chosen.result, vscode.ViewColumn.Active, chosen.remote === true);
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
      void restore(before, shown).then(() => then?.());
    }
  });

  const copyActive = (): void => {
    const result = pick.activeItems[0]?.result;
    if (result === undefined) {
      vscode.window.setStatusBarMessage("ish: no result to copy", 2000);
      return;
    }
    copyPlace(result);
  };

  // The query goes to the Chat view as a question, as alt+Enter does in
  // the window. A query of filters alone asks nothing.
  const askQuery = (): void => {
    const query = pick.value.trim();
    if (!asksAbout(query)) {
      void vscode.window.showInformationMessage(
        "ish: add words to the query first. Alt+Enter asks about them.",
      );
      return;
    }
    leave(() => askAbout(query));
  };

  const resync = async (): Promise<void> => {
    const next = await pickSource(servers, root);
    if (next === undefined) {
      return;
    }
    reads(next);
    pick.title = pickerTitle(tree, sideShown);
    clearTimeout(timer);
    await run(pick.value);
  };

  active = {
    pick,
    complete,
    openToSide: () => openToSide(pick.activeItems[0]),
    copyPlace: copyActive,
    askQuery,
    resync,
  };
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

/**
 * The one function that changes the side, which Search and Chat share.
 * It writes the setting `ish.source`. Everything that follows a change
 * runs when the setting changes, so a person who edits it in the
 * settings gets the same result.
 */
async function setSide(wanted: Mode | undefined): Promise<void> {
  const target =
    vscode.workspace.workspaceFolders === undefined
      ? vscode.ConfigurationTarget.Global
      : vscode.ConfigurationTarget.Workspace;
  await changeSide(settings().source, wanted, (mode) =>
    vscode.workspace.getConfiguration("ish").update("source", mode, target),
  );
}

/** Ask where Search and Chat read, and change the side to the answer. */
async function chooseSide(): Promise<void> {
  const picked = await vscode.window.showQuickPick(sideItems(settings().source), {
    placeHolder: "Where a search and a chat read",
  });
  await setSide(picked?.mode);
}

/**
 * The menu of the status bar item: refresh the index of *root*, restart
 * a server that stopped, or choose where Search and Chat read.
 */
async function indexMenu(root: string): Promise<void> {
  const rows: Array<vscode.QuickPickItem & { mode?: Mode; command?: string }> = [
    {
      label: "$(sync) Refresh the index",
      detail: "Bring the index of this tree up to date. It builds one when there is none.",
      command: "ish.refresh",
    },
    {
      label: "$(debug-restart) Restart the server",
      detail: "Stop every ish server of this window. The next search starts one.",
      command: "ish.restart",
    },
    { label: "Where a search and a chat read", kind: vscode.QuickPickItemKind.Separator },
    ...sideItems(settings().source),
  ];
  const picked = await vscode.window.showQuickPick(rows, {
    title: `ish: ${path.basename(root)}`,
    placeHolder: "Refresh, or choose the side",
  });
  if (picked === undefined) {
    return;
  }
  if (picked.command !== undefined) {
    await vscode.commands.executeCommand(picked.command);
    return;
  }
  await setSide(picked.mode);
}

export function activate(context: vscode.ExtensionContext): void {
  const output = vscode.window.createOutputChannel("ish");
  const servers = new Servers(output);
  const status = new IndexStatus(servers);
  const answers = new Answers();
  marks = new EditorMarks();
  context.subscriptions.push(
    output,
    servers,
    status,
    marks,
    vscode.workspace.registerTextDocumentContentProvider(ANSWER_SCHEME, answers),
  );
  let saveTimer: NodeJS.Timeout | undefined;
  context.subscriptions.push({ dispose: () => clearTimeout(saveTimer) });

  // The side the chat reads and its filters stay with the workspace.
  const state = context.workspaceState;
  // The setting is the one place of the side, so a leftover side value
  // in the state of the workspace is deleted and not copied.
  void dropOldChatSide(state);
  const chatView = new ChatView({
    root: () => rootFor(vscode.window.activeTextEditor),
    // The chat reads the side through the path of the search. It reads one side.
    side: async (root) => {
      if (!installed()) {
        return undefined;
      }
      return (await pickSource(servers, root))?.local;
    },
    mode: () => settings().source,
    // The same choice with no question and no message, for the line above the box.
    preview: async (root) => {
      if (find(vscode.workspace.getConfiguration("ish").get<string>("command", "ish-mcp"), machine()) === undefined) {
        return undefined;
      }
      const choice = await choose(settings().source, {
        hasIndex: () => servers.for(root).exists(root).catch(() => false),
        serverUp: () => servers.remoteUp(root),
        agreeToBuild: async () => true,
      });
      return choice?.local;
    },
    complete: async (root, local, text) => {
      try {
        return await (local ? servers.for(root) : servers.remote(root)).complete(text, root);
      } catch {
        return undefined;
      }
    },
    mark: (editor, start, end, local) => marks?.show(editor, start, end, local),
    commands: (root, local) => servers.chat(root, local).chatCommands(root),
    call: (root, local, tool, args) =>
      servers.chat(root, local).callToolReply(tool, local ? { ...args, path: root } : args),
    stop: (root, local) => servers.chat(root, local).stop(),
    starts: (root, local) => servers.chat(root, local).starts,
    filters: () => state.get<Filters>(CHAT_FILTERS, { types: [], labels: [] }),
    keepFilters: (filters) => state.update(CHAT_FILTERS, filters),
    signIn: () => {
      const terminal = vscode.window.createTerminal("ish sign-in");
      terminal.show();
      terminal.sendText("ish remote login");
    },
  });
  context.subscriptions.push(
    chatView,
    vscode.window.registerWebviewViewProvider(ChatView.id, chatView, {
      webviewOptions: { retainContextWhenHidden: true },
    }),
    vscode.commands.registerCommand("ish.chat", () => showChat(true)),
    vscode.commands.registerCommand("ish.askAboutSelection", async () => {
      const editor = vscode.window.activeTextEditor;
      if (editor === undefined || editor.selection.isEmpty) {
        void vscode.window.showInformationMessage("ish: select the text to ask about first.");
        return;
      }
      const { document, selection } = editor;
      const root = rootFor(editor);
      const where = root === undefined
        ? document.uri.fsPath
        : path.relative(root, document.uri.fsPath).split(path.sep).join("/");
      chatView.fill(
        quoteSelection(
          where,
          selection.start.line + 1,
          selection.end.line + (selection.end.character === 0 && !selection.isSingleLine ? 0 : 1),
          document.getText(selection),
          document.languageId,
        ),
      );
      await showChat(true);
    }),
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
    vscode.commands.registerCommand("ish.chatSide", () => chooseSide()),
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

  // Open the Chat view with the start of a question about a result.
  const chatAbout = (draft: string): void => {
    void showChat(true).then(() => chatView.fill(draft));
  };

  // Open the Chat view and ask the query of the picker as a question.
  const askAbout = (query: string): void => {
    void showChat(true).then(() => chatView.ask(query));
  };

  // The side is one setting. When it changes, by a menu, a command, or the
  // settings, each place that shows it reads it again: the status bar item,
  // the Chat view, and the picker. A chat stays with its side, so the next
  // question starts a new chat.
  const sideWatch = new SideWatch(
    () => settings().source,
    () => {
      void (async () => {
        const roots = [...servers.chosen.keys()];
        servers.chosen.clear();
        for (const root of roots) {
          // The person changed a setting. Ask no question and show no
          // warning: the next search asks them.
          const choice = await chooseQuietly(settings().source, {
            hasIndex: () => servers.for(root).exists(root).catch(() => false),
            serverUp: () => servers.remoteUp(root),
          });
          if (choice !== undefined) {
            servers.chosen.set(root, choice);
          }
          status.follow(root);
        }
        chatView.newChat(false);
        chatView.refresh();
        status.update();
        await active?.resync();
      })();
    },
  );
  context.subscriptions.push(
    vscode.workspace.onDidChangeConfiguration((event) => {
      if (event.affectsConfiguration("ish.source")) {
        sideWatch.check();
      }
    }),
    vscode.window.onDidChangeActiveTextEditor(() => chatView.update()),
  );

  // Search from the selected text of *editor*, or from an empty query.
  const searchSelection = (root: string, editor: vscode.TextEditor | undefined): void => {
    const selected = editor === undefined ? "" : editor.document.getText(editor.selection);
    void search(servers, status, root, chatAbout, askAbout, selectionSeed(selected));
  };

  context.subscriptions.push(
    vscode.commands.registerCommand("ish.search", withRoot(searchSelection)),
    vscode.commands.registerCommand("ish.searchSelection", withRoot(searchSelection)),
    vscode.commands.registerCommand("ish.openToSide", () => {
      active?.openToSide();
    }),
    vscode.commands.registerCommand("ish.copyPlace", () => {
      active?.copyPlace();
    }),
    vscode.commands.registerCommand("ish.askQuery", () => {
      active?.askQuery();
    }),
    vscode.commands.registerCommand(
      "ish.indexMenu",
      withRoot((root) => void indexMenu(root)),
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
        void search(servers, status, root, chatAbout, askAbout, seed);
      }),
    ),
    vscode.commands.registerCommand(
      "ish.refresh",
      withRoot((root) => {
        // A refresh asked for by name builds the index, so the tree counts
        // as chosen here, and a save refreshes it after.
        servers.chosen.set(root, { local: true, remote: servers.chosen.get(root)?.remote ?? false });
        status.start(servers.for(root), root);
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
      saveTimer = setTimeout(() => status.start(servers.for(root), root), SAVE_DEBOUNCE_MS);
    }),
    vscode.commands.registerCommand("ish.restart", () => {
      // End a watch first: a call to a stopped server starts its process again.
      status.stop();
      servers.dispose();
      output.appendLine("Stopped every server. The next search starts one.");
      // No side is chosen now, so the item hides until the next search.
      status.update();
    }),
  );
}

export function deactivate(): void {
  // Every server is a subscription, so the context disposes it.
}
