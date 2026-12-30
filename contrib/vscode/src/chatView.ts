// The Chat view: a chat about the tree, in the secondary side bar.
//
// The view asks the `chat` tool of a server of its own, so an answer
// that takes a minute does not hold a search. It keeps the chats of the
// window in memory, so a person can go back to an earlier one. Each
// command of the chat runs on the server, through the `command` argument
// of the tool, so the view runs it as every other chat of ish runs it.

import * as crypto from "node:crypto";
import * as path from "node:path";

import * as vscode from "vscode";

import {
  ABOUT,
  adopted,
  type Aside,
  bodyOf,
  copyOf,
  ChatBook,
  chatActionAdvice,
  chatIsGone,
  chipsHtml,
  commandAdvice,
  commandOf,
  type Conversation,
  filterArgs,
  type FilterWord,
  type Filters,
  type Kept,
  type KeptAction,
  type KeptTurn,
  lacksChat,
  lacksCommands,
  modelHeld,
  needsLogin,
  page,
  parseChanged,
  parseKept,
  parseKeptTurns,
  parseListing,
  parseReply,
  parseSaid,
  placeLine,
  refusesModel,
  type Said,
  sideWord,
  slashCommands,
  sourcesOf,
  titleOf,
  type Turn,
  turnNote,
  readsLine,
  turnsHtml,
  updateAdvice,
  withoutValue,
  withPlainCredits,
} from "./chat";
import { nextSideName } from "./side";
import type { ChatCommand, Completion, ToolReply } from "./server";
import type { Mode } from "./source";
import type { KeymapName } from "./keymap";
import { copied } from "./keys";
import { copyResult, type OpenHost, openSource } from "./opening";
import type { RowAct } from "./parts";

/** What the view asks of the extension. */
export interface ChatHost extends OpenHost {
  /** The tree a new chat is about, or undefined when no folder is open. */
  root(): string | undefined;
  /** Told when the folder that the view reads may have changed. */
  moved?(): void;
  /**
   * The side a new chat of *root* reads: true for this machine, false
   * for the server, and undefined when there is nothing to ask.
   */
  side(root: string): Promise<boolean | undefined>;
  /**
   * The commands of a chat that the chat server of *root* gives, or
   * undefined when it gives none. Each process of the server is asked once.
   */
  commands(root: string, local: boolean): Promise<ChatCommand[] | undefined>;
  /** Call one tool of the chat server of *root*, and resolve its text and its `_meta`. */
  call(root: string, local: boolean, tool: string, args: Record<string, unknown>): Promise<ToolReply>;
  /**
   * Stop the chat server of *root*, which stops the answer it writes.
   * The next call starts the server again.
   */
  stop(root: string, local: boolean): void;
  /** How many times the chat server of *root* started, as `IshServer.starts` counts. */
  starts(root: string, local: boolean): number;
  /**
   * The side a new chat of *root* would read right now, with no question
   * to the person: true for this machine, false for the server, and
   * undefined when it is not known. The view shows it before a question.
   */
  preview(root: string): Promise<boolean | undefined>;
  /** The setting `ish.source`, the one place of the side. */
  mode(): Mode;
  /**
   * Finish the filter word that *text* ends in, on the server of the
   * side *local* names. Resolve undefined when the server gives no answer.
   */
  complete(root: string, local: boolean, text: string): Promise<Completion | undefined>;
  /** The filters the workspace keeps. */
  filters(): Filters;
  keepFilters(filters: Filters): Thenable<void>;
  /** Open a terminal that signs in to the server. */
  signIn(): void;
}

/**
 * Where the page scrolls to: the end of the chat, a reply that arrived, or
 * what an `/about` said. `turn` is the last turn while an `/about` stands
 * below it, so the end of the chat does not show it. With none, the turns
 * stay where they are, or at their end.
 */
type Scroll = "end" | "reply" | "about" | "turn";

/** What a new chat can keep of the chat that it follows. */
type Carried = Pick<Conversation, "root" | "local" | "mode" | "model" | "models">;

/** What a turn says when a person stopped its answer. */
export const STOPPED = "Stopped. /retry asks it again.";

/** What the view says when /edit puts the last question in the box. */
const EDITING = "Change the question, then press Enter. Esc cancels.";

/** What the view says when an edit stops. */
const EDIT_CANCELLED = "The edit is cancelled. The last question stays.";

/** What the view says before it deletes a kept chat. */
export const DELETE_WARNING = "This deletes the chat from this machine. You cannot undo it.";

/** The button of the dialog that confirms a delete. */
const DELETE = "Delete";

/** A button of a row of the kept chats, and the change it makes. */
interface KeptButton extends vscode.QuickInputButton {
  action: KeptAction;
}

/** A row of the kept chats. */
interface KeptItem extends vscode.QuickPickItem {
  entry: Kept;
}

/** The rows of the kept chats: a pinned chat marked, each with its buttons. */
function keptItems(kept: Kept[]): KeptItem[] {
  return kept.map((entry) => {
    const pin: KeptButton = entry.pinned
      ? { iconPath: new vscode.ThemeIcon("pinned"), tooltip: "Unpin chat", action: "unpin" }
      : { iconPath: new vscode.ThemeIcon("pin"), tooltip: "Pin chat", action: "pin" };
    const remove: KeptButton = {
      iconPath: new vscode.ThemeIcon("trash"),
      tooltip: "Delete chat",
      action: "delete",
    };
    return {
      label: entry.pinned ? `$(pinned) ${entry.title}` : entry.title,
      description: `${entry.questions} ${entry.questions === 1 ? "question" : "questions"}`,
      detail: new Date(entry.updated * 1000).toLocaleString(),
      buttons: [pin, remove],
      entry,
    };
  });
}

/** What a command about the last answer says before the first answer. */
const NO_ANSWER = "There is no answer yet. Ask a question first.";

/** The commands that set a filter, by the word of the filter. */
const FILTER_COMMANDS: Record<string, FilterWord> = {
  "/type": "type",
  "/label": "label",
  "/under": "under",
};

/** A message of the page of the view. */
interface PageMessage {
  type?: string;
  text?: string;
  editing?: boolean;
  turn?: number;
  n?: number;
  source?: number;
  filter?: string;
  value?: string;
}

export class ChatView implements vscode.WebviewViewProvider {
  static readonly id = "ish.chat";

  private view: vscode.WebviewView | undefined;
  private readonly book = new ChatBook();
  private busy = false;
  /** Whether the page of the view listens. A message before that is lost. */
  private ready = false;
  /** Whether a person stopped the answer under way. */
  private stopping = false;
  /**
   * The commands of a chat that the server of the last chat started or
   * opened gives, or undefined for a server that gives none.
   */
  private listed: ChatCommand[] | undefined;
  /**
   * The side and the model that `/new` keeps for the next chat, until
   * that chat starts. `carriedHere` says whether they still count.
   */
  private carried: Carried | undefined;
  /** The line under the turns: what a command set, or why it failed. */
  private notice: string | undefined;
  /** The text the box takes once the page is ready. */
  private pendingFill: { text: string; editing: boolean; focus: boolean } | undefined;
  /** The keys of the box. */
  private keymap: KeymapName = "standard";
  /** Whether the box is large. It holds for the life of the window. */
  private large = false;
  /** Whether the box takes the focus once the page is ready. */
  private focusWanted = false;
  /**
   * The side the next new chat reads, as `preview` last found it for
   * *root* under the setting *mode*. The view shows it above the box.
   */
  private upcoming: { root: string; mode: Mode; local: boolean | undefined } | undefined;
  private looking = false;
  /** Whether the last `conversation()` held a question until the side shows. */
  private holding = false;

  constructor(private readonly host: ChatHost) {}

  dispose(): void {}

  resolveWebviewView(view: vscode.WebviewView): void {
    this.view = view;
    this.ready = false;
    view.webview.options = { enableScripts: true };
    view.webview.html = page(crypto.randomBytes(16).toString("base64"));
    view.webview.onDidReceiveMessage((message: PageMessage) => this.received(message));
    view.onDidDispose(() => {
      this.view = undefined;
      this.ready = false;
    });
  }

  private received(message: PageMessage): void {
    switch (message.type) {
      case "ask":
        if (typeof message.text === "string") {
          void this.submit(message.text, message.editing === true);
        }
        return;
      case "stop":
        this.stop();
        return;
      case "open":
        void this.open(message.turn ?? 0, message.n, message.source);
        return;
      case "openSide":
      case "copyPlace":
        this.runRow(message.type, message);
        return;
      case "openCited":
        void this.openCited(message.turn ?? 0);
        return;
      case "copy":
        void this.copy(message.turn ?? 0);
        return;
      case "retry":
        void this.submit("/retry", false);
        return;
      case "remove":
        void this.remove(message.filter ?? "", message.value ?? "");
        return;
      case "large":
        this.toggleLarge();
        return;
      case "side":
        void vscode.commands.executeCommand("ish.chatSide");
        return;
      case "complete":
        if (typeof message.text === "string") {
          void this.complete(message.text);
        }
        return;
      case "cancelEdit":
        this.say(EDIT_CANCELLED);
        return;
      case "ready":
        this.ready = true;
        this.sendKeymap();
        // A new page starts small.
        if (this.large) {
          this.sendSize();
        }
        this.show("end");
        this.sendFill();
        this.sendFocus();
        return;
    }
  }

  /**
   * Leave the chat in view, so the next question starts a new one. With
   * *keep*, the new chat keeps the side and the model of the chat it
   * follows, as `/new` of `ish chat` keeps them. `carriedHere` lets go
   * of both when that chat `strays`, so the new chat asks where the
   * person chose.
   */
  newChat(keep = true): void {
    if (this.waiting()) {
      return;
    }
    const left = this.book.current;
    // A second /new before a question keeps what the first one kept.
    this.carried = keep
      ? left !== undefined
        ? { root: left.root, local: left.local, mode: left.mode, model: left.model, models: left.models }
        : this.carried
      : undefined;
    this.book.leave();
    this.notice = undefined;
    this.upcoming = undefined;
    this.show();
  }

  /**
   * Whether *chat* asks a side that the setting does not name now. The
   * automatic side names neither side, so it takes only a chat that it
   * chose the side of. This is the one place of that rule.
   */
  private strays(chat: Pick<Conversation, "local" | "mode">): boolean {
    const mode = this.host.mode();
    return mode === "auto" ? chat.mode !== "auto" : chat.local !== (mode === "local");
  }

  /**
   * Make the view ready for a text from outside it, which must not reach
   * a side that the person left: leave a chat that `strays`. Return false
   * while an answer runs in such a chat, because the view cannot leave it.
   */
  private takesOutside(): boolean {
    const chat = this.book.current;
    if (chat === undefined || !this.strays(chat)) {
      return true;
    }
    if (this.waiting()) {
      return false;
    }
    this.newChat();
    return true;
  }

  /**
   * Put *text* from outside the view in the box, for the person to finish
   * and send: a quoted selection of "Ask ish about this", or a question
   * about a result of the picker.
   */
  draft(text: string): void {
    if (this.takesOutside()) {
      this.fill(text);
    }
  }

  /**
   * Put *text* in the box of the view, for the chat in view: a draft, a
   * question that comes back, or the last question for `/edit`. With
   * *editing*, the text is the last question, which `/edit` changes.
   * With *focus*, the box takes the focus. A view whose page does not
   * listen yet takes the text when the page is ready.
   */
  fill(text: string, editing = false, focus = true): void {
    this.pendingFill = { text, editing, focus };
    this.sendFill();
  }

  /** Give the box the keys of *name*, now and when a page starts. */
  setKeymap(name: KeymapName): void {
    this.keymap = name;
    this.sendKeymap();
  }

  private sendKeymap(): void {
    if (this.view === undefined || !this.ready) {
      return;
    }
    void this.view.webview.postMessage({ type: "keymap", keymap: this.keymap });
  }

  /** Make the box large, or small again, now and when a page starts. */
  toggleLarge(): void {
    this.large = !this.large;
    this.sendSize();
  }

  private sendSize(): void {
    if (this.view === undefined || !this.ready) {
      return;
    }
    void this.view.webview.postMessage({ type: "large", large: this.large });
  }

  /** Put the cursor in the box of the view, now or when its page is ready. */
  focus(): void {
    this.focusWanted = true;
    this.sendFocus();
  }

  private sendFocus(): void {
    if (this.view === undefined || !this.ready || !this.focusWanted) {
      return;
    }
    void this.view.webview.postMessage({ type: "focus" });
    this.focusWanted = false;
  }

  private sendFill(): void {
    if (this.view === undefined || !this.ready || this.pendingFill === undefined) {
      return;
    }
    void this.view.webview.postMessage({ type: "fill", ...this.pendingFill });
    this.pendingFill = undefined;
  }

  /**
   * List the chats ish kept of this tree, the pinned ones first. The
   * side is that of the chat in view, or of a new chat when the chat in
   * view `strays`, so the list follows the choice of the person. Enter
   * shows the chosen chat again to go on with it. The buttons of a row
   * pin the chat or unpin it, and delete it after the person confirms.
   */
  async history(): Promise<void> {
    if (this.waiting()) {
      return;
    }
    const current = this.book.current;
    const chat = current === undefined || this.strays(current) ? undefined : current;
    const root = chat?.root ?? this.host.root();
    if (root === undefined) {
      void vscode.window.showWarningMessage("ish: open a folder or a file first.");
      return;
    }
    const mode = this.host.mode();
    const local = chat?.local ?? (await this.host.side(root));
    if (local === undefined) {
      return;
    }
    const kept = await this.listKept(root, local);
    if (kept === undefined) {
      return;
    }
    if (kept.length === 0) {
      void vscode.window.showInformationMessage("ish: no chat of this tree is kept yet.");
      return;
    }
    const pick = vscode.window.createQuickPick<KeptItem>();
    pick.placeholder = "A chat ish kept of this tree. The buttons pin a chat or delete it.";
    // The dialog that confirms a delete takes the focus. The list stays.
    pick.ignoreFocusOut = true;
    pick.items = keptItems(kept);
    const hidden = new Promise<void>((resolve) => {
      pick.onDidHide(() => {
        pick.dispose();
        resolve();
      });
    });
    pick.onDidAccept(() => {
      const chosen = pick.selectedItems[0];
      pick.hide();
      if (chosen !== undefined) {
        void this.openKept({ root, local, mode }, chosen.entry);
      }
    });
    pick.onDidTriggerItemButton(async (event) => {
      const action = (event.button as KeptButton).action;
      if (!(await this.changeKept(root, local, event.item.entry, action))) {
        return;
      }
      const listed = await this.listKept(root, local);
      if (listed === undefined || listed.length === 0) {
        pick.hide();
        return;
      }
      pick.items = keptItems(listed);
    });
    pick.show();
    await hidden;
  }

  /** Read the chats ish kept of *root*, or undefined after a warning. */
  private async listKept(root: string, local: boolean): Promise<Kept[] | undefined> {
    try {
      return parseKept((await this.host.call(root, local, "chats", {})).text);
    } catch (error) {
      void vscode.window.showWarningMessage(`ish: ${reason(error)}`);
      return undefined;
    }
  }

  /**
   * Pin the kept chat *entry*, unpin it, or delete it, as *action* says.
   * Ask before a delete, because nothing brings the chat back. A deleted
   * chat that the view shows goes, so the next question starts a new
   * chat. Return true when the chat changed.
   */
  async changeKept(root: string, local: boolean, entry: Kept, action: KeptAction): Promise<boolean> {
    if (this.waiting()) {
      return false;
    }
    if (action === "delete") {
      const answer = await vscode.window.showWarningMessage(
        `Delete the chat "${entry.title}"?`,
        { modal: true, detail: DELETE_WARNING },
        DELETE,
      );
      if (answer !== DELETE) {
        return false;
      }
    }
    let changed: ReturnType<typeof parseChanged>;
    try {
      changed = parseChanged(
        (await this.host.call(root, local, "chats", { chat: entry.chat, action })).text,
      );
    } catch (error) {
      void vscode.window.showWarningMessage(`ish: ${reason(error)}`);
      return false;
    }
    if (changed === undefined) {
      void vscode.window.showWarningMessage(`ish: ${chatActionAdvice()}`);
      return false;
    }
    if (changed.deleted === true && this.book.forget(entry.chat)) {
      this.notice = undefined;
      this.show();
    }
    return true;
  }

  /** Show the kept chat *entry* again, to go on with it on the side *from* names. */
  private async openKept(
    from: Pick<Conversation, "root" | "local" | "mode">,
    entry: Kept,
  ): Promise<void> {
    // A chat shown again replaces the chat that /new left.
    this.carried = undefined;
    const open = this.book.find(entry.chat);
    if (open !== undefined) {
      this.book.open(open);
      this.show("end");
      void this.learn(open);
      return;
    }
    let turns: KeptTurn[];
    try {
      turns = parseKeptTurns(
        (await this.host.call(from.root, from.local, "chats", { chat: entry.chat })).text,
      );
    } catch (error) {
      void vscode.window.showWarningMessage(`ish: ${reason(error)}`);
      return;
    }
    const chat: Conversation = {
      ...from,
      chat: entry.chat,
      started: entry.updated * 1000,
      turns: [],
    };
    for (const turn of turns) {
      chat.turns.push({
        question: turn.question,
        html: await rendered(withPlainCredits(turn.answer)),
        markdown: turn.answer,
        cited: [],
        searched: [],
      });
    }
    this.book.adopt(chat);
    this.show("end");
    void this.learn(chat);
  }

  /** Choose the types and labels that narrow each question from now on. */
  async chooseFilters(): Promise<void> {
    const root = this.book.current?.root ?? this.host.root();
    if (root === undefined) {
      void vscode.window.showWarningMessage("ish: open a folder or a file first.");
      return;
    }
    const local = this.book.current?.local ?? (await this.host.side(root));
    if (local === undefined) {
      return;
    }
    const chosen = this.host.filters();
    const items: Array<vscode.QuickPickItem & { filter?: "types" | "labels"; name?: string }> = [];
    try {
      for (const kind of ["types", "labels"] as const) {
        const listed = parseListing((await this.host.call(root, local, "list", { kind })).text);
        // A value that the tree does not list, such as the label `-old`, that
        // leaves files out, still narrows. Show it, so a person can take it away.
        const others = chosen[kind].filter((name) => !listed.some((entry) => entry.name === name));
        if (listed.length + others.length === 0) {
          continue;
        }
        items.push({
          label: kind === "types" ? "Type" : "Label",
          kind: vscode.QuickPickItemKind.Separator,
        });
        for (const entry of listed) {
          items.push({
            label: entry.name,
            description: `${entry.chunks} chunks`,
            picked: chosen[kind].includes(entry.name),
            filter: kind,
            name: entry.name,
          });
        }
        for (const name of others) {
          items.push({ label: name, picked: true, filter: kind, name });
        }
      }
    } catch (error) {
      void vscode.window.showWarningMessage(`ish: cannot list the filters: ${reason(error)}`);
      return;
    }
    const picked = await vscode.window.showQuickPick(items, {
      canPickMany: true,
      placeHolder: "Narrow each question to these types and labels",
    });
    if (picked === undefined) {
      return;
    }
    const names = (kind: "types" | "labels") =>
      picked.filter((item) => item.filter === kind).map((item) => item.name ?? "");
    const next = { ...chosen, types: names("types"), labels: names("labels") };
    await this.host.keepFilters(next);
    // A chat on the server holds the filters its commands set, and they
    // win over those of a call. Set both there too, so the two agree.
    if (this.book.current?.chat !== undefined && !this.busy) {
      await this.steer(`/type ${next.types.join(" ")}`.trim(), true);
      await this.steer(`/label ${next.labels.join(" ")}`.trim(), true);
    }
    this.show();
  }

  /** Show the chat in view again, as after another file or folder comes to the front. */
  update(): void {
    this.show();
  }

  /** Show the chat in view again, and find the side of the next one again. */
  refresh(): void {
    this.upcoming = undefined;
    this.show();
  }

  /**
   * Take a change of the side. A chat that has turns stays in view and
   * asks its own side, which the chip above the box names. The next new
   * chat asks the side that the person chose.
   */
  sideChanged(): void {
    const chat = this.book.current;
    if (chat === undefined || chat.turns.length === 0) {
      this.newChat(false);
    } else {
      const mode = this.host.mode();
      this.notice = this.strays(chat)
        ? `This chat goes on with ${nextSideName(mode, chat.local)}. ` +
          `A new chat asks ${nextSideName(mode, undefined)}.`
        : undefined;
    }
    this.refresh();
  }

  /**
   * Ask *text* as a question, in the chat in view or a new one. The text
   * never reads as a command, so a query that starts with a slash is
   * asked as it is. The text comes from a search, so it never goes to a
   * chat that `strays`.
   */
  async ask(text: string): Promise<void> {
    const line = text.trim();
    if (line === "" || this.waiting() || !this.takesOutside()) {
      return;
    }
    this.notice = undefined;
    await this.question(line);
  }

  /**
   * Finish the filter word at the end of *text*, and tell the page. The
   * server is the one the chat reads: the chat in view names its own,
   * and with no chat it is the side the view shows.
   */
  private async complete(text: string): Promise<void> {
    const chat = this.book.current;
    const root = chat?.root ?? this.host.root();
    if (root === undefined) {
      return;
    }
    const local =
      chat?.local ?? this.upcoming?.local ?? (this.host.mode() !== "remote");
    let completion: Completion | undefined;
    try {
      completion = await this.host.complete(root, local, text);
    } catch {
      completion = undefined;
    }
    void this.view?.webview.postMessage({ type: "completed", text, completion });
  }

  /** Find the side a new chat reads, and show it. A question waits for none of this. */
  private look(root: string, mode: Mode): void {
    if (this.looking) {
      return;
    }
    this.looking = true;
    void this.host
      .preview(root)
      .catch(() => undefined)
      .then((local) => {
        this.upcoming = { root, mode, local };
        this.looking = false;
        this.show();
      });
  }

  private waiting(): boolean {
    if (this.busy) {
      void vscode.window.showInformationMessage("ish: wait for the answer first, or stop it.");
    }
    return this.busy;
  }

  /** Show *line* under the turns. */
  private say(line: string): void {
    this.notice = line;
    this.show();
  }

  /** The folder that the view reads: that of the chat in view, else of a new one. */
  folder(): string | undefined {
    return this.book.current?.root ?? this.host.root();
  }

  private show(scroll?: Scroll): void {
    this.host.moved?.();
    const chat = this.book.current;
    const folder = path.basename(chat?.root ?? this.host.root() ?? "");
    const mode = this.host.mode();
    const rootNow = chat?.root ?? this.host.root();
    if (
      chat === undefined &&
      rootNow !== undefined &&
      (this.upcoming?.root !== rootNow || this.upcoming.mode !== mode)
    ) {
      this.look(rootNow, mode);
    }
    const next = chat === undefined && rootNow !== undefined ? this.shownSide(rootNow) : undefined;
    if (this.view !== undefined) {
      this.view.description = chat === undefined ? undefined : titleOf(chat, 40);
    }
    // The chip names a model only while the server uses it, or will use
    // it for the first question of a chat it holds no id of.
    const held = chat !== undefined &&
      (chat.chat === undefined || modelHeld(chat, this.host.starts(chat.root, chat.local)));
    // Before the next chat starts, the chip names the model that /new
    // kept, while the tree in view is the tree of that chat.
    const carried = this.carriedHere();
    const chosen = chat === undefined ? carried?.model : held ? chat.model : undefined;
    const local = chat?.local ?? next ?? mode !== "remote";
    void this.view?.webview.postMessage({
      type: "turns",
      title: chat === undefined ? "" : titleOf(chat),
      side: local ? "This machine" : "The server",
      server: !local,
      html: turnsHtml(
        chat?.turns ?? [],
        this.busy,
        folder === "" ? "" : readsLine(folder, mode, next),
        chat?.asides,
      ),
      chips: chipsHtml(this.host.filters(), sideWord(chat, mode, next), placeLine(chat, folder, mode, next), chosen),
      notice: this.notice ?? "",
      commands: slashCommands((chat ?? carried)?.models, this.listed),
      busy: this.busy,
      scroll,
    });
  }

  /**
   * What /new kept, when the tree in view is the tree of the chat it left
   * and the side still holds.
   */
  private carriedHere(): Carried | undefined {
    return this.carried !== undefined &&
      this.carried.root === this.host.root() &&
      !this.strays(this.carried)
      ? this.carried
      : undefined;
  }

  /** Run the line a person sent: a command, the changed question of an edit, or a question. */
  private async submit(text: string, editing: boolean): Promise<void> {
    const line = text.trim();
    if (line === "" || this.waiting()) {
      return;
    }
    this.notice = undefined;
    const [word, value] = commandOf(line);
    if (editing && !line.startsWith("/")) {
      await this.edit(line);
      return;
    }
    if (word === "/new") {
      this.newChat();
    } else if (word === "/retry") {
      await this.retry();
    } else if (word === "/edit") {
      await (value === "" ? this.beginEdit() : this.edit(value));
    } else if (word === "/more") {
      await this.more();
    } else if (word === "/model" || Object.hasOwn(FILTER_COMMANDS, word)) {
      await this.steer(line);
    } else if (word === ABOUT) {
      await this.about(line);
    } else if (line.startsWith("/")) {
      const known = slashCommands([], this.listed).map((entry) => entry.cmd).join(", ");
      this.say(`${word} is no command. Use ${known}.`);
    } else {
      await this.question(line);
    }
  }

  /** The chat in view, or a new one about the tree in view, or undefined. */
  private async conversation(): Promise<Conversation | undefined> {
    const chat = this.book.current;
    if (chat !== undefined) {
      return chat;
    }
    const root = this.host.root();
    if (root === undefined) {
      void vscode.window.showWarningMessage("ish: open a folder or a file first.");
      return undefined;
    }
    const carried = this.carriedHere();
    let local: boolean | undefined;
    if (carried !== undefined) {
      // The chat that /new left was about this tree, so the new one asks
      // the same side, with the same model.
      local = carried.local;
    } else {
      this.carried = undefined;
      this.busy = true;
      this.show();
      local = await this.host.side(root).catch(() => undefined);
      this.busy = false;
      if (local === undefined) {
        this.show();
        return undefined;
      }
    }
    // The line above the box names the side of the next question. A side
    // that the line did not name, the server above all, holds the question
    // until the person sees it. This is the one place of that rule.
    const shown = this.shownSide(root);
    if (shown !== local && (shown !== undefined || !local)) {
      this.upcoming = { root, mode: this.host.mode(), local };
      this.notice = `This question would go to ${nextSideName(this.host.mode(), local)}. Send it again to ask there.`;
      this.holding = true;
      this.show();
      return undefined;
    }
    this.carried = undefined;
    const started = this.book.start(root, local, Date.now());
    started.mode = this.host.mode();
    if (carried !== undefined) {
      started.model = carried.model;
      started.models = carried.models;
    }
    void this.learn(started);
    return started;
  }

  /**
   * The side the line above the box names for a new chat of *root*: the
   * side that /new kept, else the side the view found.
   */
  private shownSide(root: string): boolean | undefined {
    const carried = this.carriedHere();
    if (carried !== undefined) {
      return carried.local;
    }
    return this.upcoming?.root === root && this.upcoming.mode === this.host.mode()
      ? this.upcoming.local
      : undefined;
  }

  /**
   * Put a held question back in the box. The page clears the box when it
   * sends, and a question of the picker was never in it. Return true
   * when a question was held.
   */
  private giveBack(text: string): boolean {
    if (!this.holding) {
      return false;
    }
    this.holding = false;
    this.fill(text);
    return true;
  }

  /**
   * Show the commands that the server of *chat* gives, once it gives
   * them, while the chat stays in view. The call goes before the
   * question of the chat, which the server answers after it.
   */
  private async learn(chat: Conversation): Promise<void> {
    let listed: ChatCommand[] | undefined;
    try {
      listed = await this.host.commands(chat.root, chat.local);
    } catch {
      // A server that cannot list its commands gets the view's own list.
      listed = undefined;
    }
    if (this.book.current === chat) {
      this.listed = listed;
      this.show();
    }
  }

  private async question(text: string): Promise<void> {
    const chat = await this.conversation();
    if (chat === undefined) {
      this.giveBack(text);
      return;
    }
    const turn: Turn = { question: text, cited: [], searched: [] };
    chat.turns.push(turn);
    await this.run(chat, turn, { question: text });
  }

  /**
   * The last turn of the chat in view, for a command about it, or
   * undefined when there is none, which the view then says.
   */
  private last(): { chat: Conversation; turn: Turn } | undefined {
    const chat = this.book.current;
    const turn = chat?.turns.at(-1);
    if (chat === undefined || turn === undefined) {
      this.say(NO_ANSWER);
      return undefined;
    }
    return { chat, turn };
  }

  /**
   * Whether the view asks the last turn again as a question, and sends
   * no command about it. A new turn a person stopped never reached the
   * server, and a chat with no answer has no id there.
   */
  static asksAgain(chat: Pick<Conversation, "chat">, turn: Pick<Turn, "stopped" | "html">): boolean {
    return (turn.stopped === true && turn.html === undefined) || chat.chat === undefined;
  }

  private async retry(): Promise<void> {
    const found = this.last();
    if (found === undefined) {
      return;
    }
    const { chat, turn } = found;
    const fresh: Turn = { question: turn.question, cited: [], searched: [] };
    const args = ChatView.asksAgain(chat, turn) ? { question: turn.question } : { command: "/retry" };
    await this.replace(chat, turn, fresh, args);
  }

  private beginEdit(): void {
    const found = this.last();
    if (found === undefined) {
      return;
    }
    this.fill(found.turn.question, true);
    this.say(EDITING);
  }

  private async edit(text: string): Promise<void> {
    const found = this.last();
    if (found === undefined) {
      return;
    }
    const { chat, turn } = found;
    const fresh: Turn = { question: text, cited: [], searched: [] };
    const args = ChatView.asksAgain(chat, turn) ? { question: text } : { command: `/edit ${text}` };
    await this.replace(chat, turn, fresh, args);
  }

  private async more(): Promise<void> {
    const found = this.last();
    if (found === undefined) {
      return;
    }
    const { chat, turn } = found;
    if (turn.error !== undefined || chat.chat === undefined) {
      this.say(NO_ANSWER);
      return;
    }
    const fresh: Turn = { question: turn.question, cited: [], searched: [] };
    await this.replace(chat, turn, fresh, { command: "/more" });
  }

  /**
   * Answer in place of the last turn *previous*. When the answer fails
   * or stops, a turn that had an answer comes back, as it stays on the
   * server. A turn that failed gives way to the new one either way.
   */
  private async replace(
    chat: Conversation,
    previous: Turn,
    fresh: Turn,
    args: Record<string, unknown>,
  ): Promise<void> {
    chat.turns[chat.turns.length - 1] = fresh;
    const restore = previous.error === undefined ? previous : undefined;
    await this.run(chat, fresh, args, restore);
  }

  /** Answer *turn* with the call *args*, and show it as it goes. */
  private async run(
    chat: Conversation,
    turn: Turn,
    args: Record<string, unknown>,
    restore?: Turn,
  ): Promise<void> {
    this.busy = true;
    this.stopping = false;
    const below = chat.asides?.some((aside) => aside.after >= chat.turns.length);
    this.show(below ? "turn" : "end");
    try {
      const standing = await this.answer(chat, turn, args);
      if (restore !== undefined && standing === "again") {
        // The server answered as a new turn and kept the last one, so the
        // view shows both, as the kept chat holds them.
        chat.turns.splice(chat.turns.indexOf(turn), 0, restore);
      }
    } catch (error) {
      const message = reason(error);
      const shown = lacksChat(message)
        ? updateAdvice()
        : lacksCommands(message) && args.command !== undefined
          ? commandAdvice()
          : message;
      const stopped = this.stopping;
      if (restore !== undefined) {
        chat.turns[chat.turns.indexOf(turn)] = restore;
        if (stopped) {
          // The answer stays, and the mark says that a later one stopped.
          restore.stopped = true;
        }
        this.notice = stopped ? "Stopped. The last answer stays." : shown;
      } else if (stopped) {
        turn.stopped = true;
        turn.error = STOPPED;
      } else {
        turn.error = shown;
      }
      if (needsLogin(message)) {
        void this.offerSignIn();
      }
    } finally {
      this.busy = false;
      this.stopping = false;
      this.show("reply");
    }
  }

  /**
   * Stop the answer under way. ish reads no message while a call runs,
   * so it cannot hear a cancel of MCP. The view stops the server of the
   * chat instead, which ends the answer, and the next call starts the
   * server again. The server kept each answered turn, so the chat goes
   * on from there.
   */
  private stop(): void {
    const chat = this.book.current;
    if (!this.busy || chat === undefined) {
      return;
    }
    this.stopping = true;
    this.host.stop(chat.root, chat.local);
  }

  /**
   * The arguments of a call about *chat*: its id, and the filters of the
   * view. A question of a chat with no id on the server carries the
   * model the chat chose, as `/model`, so its answer uses it.
   */
  private withChat(chat: Conversation, args: Record<string, unknown>): Record<string, unknown> {
    const named = { ...filterArgs(this.host.filters()), ...args };
    if (chat.chat !== undefined) {
      return { ...named, chat: chat.chat };
    }
    const asks = args.question !== undefined && args.command === undefined;
    return asks && chat.model !== undefined ? { ...named, command: `/model ${chat.model}` } : named;
  }

  /**
   * Choose the model of *chat* again on its server, when the server
   * started since it took the model. A server holds the model of a chat
   * in memory alone, and the server of a chat serves each chat of its
   * tree, so a restart for one loses the model of each.
   */
  private async chooseAgain(chat: Conversation): Promise<void> {
    if (chat.model === undefined || chat.chat === undefined) {
      return;
    }
    if (modelHeld(chat, this.host.starts(chat.root, chat.local))) {
      return;
    }
    try {
      await this.host.call(chat.root, chat.local, "chat", {
        chat: chat.chat,
        command: `/model ${chat.model}`,
      });
      chat.modelStarts = this.host.starts(chat.root, chat.local);
    } catch (error) {
      if (chatIsGone(reason(error))) {
        // The next question starts the chat again, with the model.
        chat.chat = undefined;
        return;
      }
      // The server took no model, so the chat names none.
      chat.model = undefined;
      chat.modelStarts = undefined;
    }
  }

  /**
   * Ask the server for the answer of *turn*, and fill the turn with it.
   * Return how the turn stands to the last one, as the server says.
   */
  private async answer(
    chat: Conversation,
    turn: Turn,
    args: Record<string, unknown>,
  ): Promise<string | undefined> {
    await this.chooseAgain(chat);
    let reply: ToolReply;
    try {
      reply = await this.host.call(chat.root, chat.local, "chat", this.withChat(chat, args));
    } catch (error) {
      if (chat.chat === undefined && chat.model !== undefined && refusesModel(reason(error))) {
        // The question carried a model that the server no longer offers.
        // The turn shows the refusal once, and the next question goes
        // with the model of the settings.
        chat.model = undefined;
        chat.modelStarts = undefined;
        throw error;
      }
      if (chat.chat === undefined || args.question === undefined || !chatIsGone(reason(error))) {
        throw error;
      }
      // The server keeps a bounded count of chats, and none past a
      // restart. The turns stay in view, and the question starts again.
      chat.chat = undefined;
      turn.note = "The server no longer holds this chat, so this question starts a new one.";
      reply = await this.host.call(chat.root, chat.local, "chat", this.withChat(chat, args));
    }
    const read = parseReply(reply.text, reply.meta);
    if (chat.model !== undefined && chat.chat === undefined) {
      // The question carried the model, and a new chat holds it now.
      chat.modelStarts = this.host.starts(chat.root, chat.local);
    }
    chat.chat = read.chat;
    chat.host = read.host;
    turn.cited = read.cited;
    turn.searched = read.searched;
    turn.note = turnNote(turn.note, read.note);
    turn.markdown = bodyOf(read.text, turn.question);
    turn.html = await rendered(turn.markdown);
    turn.steps = read.meta?.steps;
    turn.footer = read.meta?.footer;
    turn.sources = read.meta === undefined ? undefined : read.meta.sources;
    return read.meta?.standing;
  }

  /**
   * Run the command *line*, which gives no answer, on the server of
   * *chat*. A chat that the server no longer holds goes on with no id.
   */
  private async command(chat: Conversation, line: string): Promise<Said> {
    const call = () =>
      this.host.call(chat.root, chat.local, "chat", this.withChat(chat, { command: line }));
    await this.chooseAgain(chat);
    let reply: ToolReply;
    try {
      reply = await call();
    } catch (error) {
      if (chat.chat === undefined || !chatIsGone(reason(error))) {
        throw error;
      }
      chat.chat = undefined;
      reply = await call();
    }
    const said = parseSaid(reply.text, reply.meta);
    // A command with no chat keeps none on the server, so the chat has
    // no id until its first question.
    chat.chat = said.chat ?? chat.chat;
    chat.host = said.host ?? chat.host;
    return said;
  }

  /**
   * Show what the tree holds below the last turn, as `/about` of *line*
   * says. It is no turn, so `/more` and `/retry` still mean the last
   * answer.
   */
  private async about(line: string): Promise<void> {
    const chat = await this.conversation();
    if (chat === undefined) {
      this.giveBack(line);
      return;
    }
    const aside: Aside = { line, after: chat.turns.length };
    chat.asides = [...(chat.asides ?? []), aside];
    this.busy = true;
    this.show("end");
    try {
      const said = await this.command(chat, line);
      aside.html = await rendered(said.said ?? "");
      aside.note = said.note;
    } catch (error) {
      const message = reason(error);
      aside.error = lacksChat(message)
        ? updateAdvice()
        : lacksCommands(message) ? commandAdvice() : message;
      if (needsLogin(message)) {
        void this.offerSignIn();
      }
    } finally {
      this.busy = false;
      this.show("about");
    }
  }

  /**
   * Run the command *line* that steers the chat, on the server. A
   * filter the server set becomes the filter of the view, so the chips
   * show it. With *quiet*, show no line of what it set.
   */
  private async steer(line: string, quiet = false): Promise<void> {
    const chat = await this.conversation();
    if (chat === undefined) {
      this.giveBack(line);
      return;
    }
    const [word, value] = commandOf(line);
    this.busy = true;
    this.show();
    try {
      const said = await this.command(chat, line);
      const filter = Object.hasOwn(FILTER_COMMANDS, word) ? FILTER_COMMANDS[word] : undefined;
      if (filter !== undefined && said.filters !== undefined) {
        await this.host.keepFilters(adopted(this.host.filters(), filter, said.filters));
      }
      if (word === "/model" && said.models !== undefined) {
        chat.models = said.models;
      }
      if (word === "/model" && value !== "" && said.models !== undefined) {
        chat.model = said.model === said.models[0] ? undefined : said.model;
        chat.modelStarts = chat.chat === undefined || chat.model === undefined
          ? undefined
          : this.host.starts(chat.root, chat.local);
      }
      if (!quiet) {
        this.notice = said.said;
      }
    } catch (error) {
      const message = reason(error);
      this.notice = lacksCommands(message) ? commandAdvice() : message;
    } finally {
      this.busy = false;
      this.show();
    }
  }

  /** Clear one value of a filter, or the model, from its chip. */
  private async remove(filter: string, value: string): Promise<void> {
    if (this.waiting()) {
      return;
    }
    const chat = this.book.current;
    if (filter === "model" && chat === undefined && this.carried !== undefined) {
      // No chat holds the model yet, so the next chat goes without it.
      this.carried = { ...this.carried, model: undefined };
      this.show();
      return;
    }
    if (filter === "model") {
      const first = chat?.models?.[0];
      if (first !== undefined) {
        await this.steer(`/model ${first}`, true);
      }
      return;
    }
    if (filter !== "type" && filter !== "label" && filter !== "under") {
      return;
    }
    const filters = this.host.filters();
    const command = withoutValue(filters, filter, value);
    if (chat?.chat !== undefined) {
      // The chat on the server may hold the filter, so clear it there.
      await this.steer(command, true);
      return;
    }
    const left = commandOf(command)[1].split(/\s+/).filter((part) => part !== "");
    await this.host.keepFilters(
      filter === "type"
        ? { ...filters, types: left }
        : filter === "label"
          ? { ...filters, labels: left }
          : { ...filters, under: "" },
    );
    this.show();
  }

  private async offerSignIn(): Promise<void> {
    const signIn = "Sign in";
    const answer = await vscode.window.showWarningMessage(
      "ish: the server asks for a sign-in.",
      signIn,
    );
    if (answer === signIn) {
      this.host.signIn();
    }
  }

  /** Put the reply of turn *index* on the clipboard, as Markdown. */
  private async copy(index: number): Promise<void> {
    const turn = this.book.current?.turns[index];
    if (turn?.markdown === undefined) {
      return;
    }
    await vscode.env.clipboard.writeText(copyOf(turn.markdown, turn.cited));
    this.toast(copied("the answer"));
  }

  /** Show *text* over the turns for a short time. */
  private toast(text: string): void {
    void this.view?.webview.postMessage({ type: "toast", text });
  }

  /**
   * Run *act* for the source that a button, a key, or the menu of a right
   * click names, by its turn and its place in every source of the turn.
   */
  runRow(act: RowAct, { turn: index = 0, source: at }: { turn?: number; source?: number }): void {
    if (at === undefined) {
      return;
    }
    if (act === "open" || act === "openSide") {
      void this.open(index, undefined, at, act === "openSide");
    } else if (act === "copyPlace") {
      const turn = this.book.current?.turns[index];
      const source = turn === undefined ? undefined : sourcesOf(turn)[at];
      if (source !== undefined) {
        copyResult({ path: source.path, startLine: source.line }, (place) => this.toast(copied(place)));
      }
    }
  }

  /** Open every cited source of turn *index*, and each web page once. */
  private async openCited(index: number): Promise<void> {
    const turn = this.book.current?.turns[index];
    if (turn === undefined) {
      return;
    }
    const pages = new Set<string>();
    for (const source of sourcesOf(turn).filter((entry) => entry.cited)) {
      if (source.page === undefined || !pages.has(source.page)) {
        await this.open(index, source.n);
      }
      if (source.page !== undefined) {
        pages.add(source.page);
      }
    }
  }

  /**
   * Open a source of turn *index*: cited source *n*, or entry *at* of
   * every source, as each result of a search opens. With *beside*, open
   * it to the side.
   */
  private async open(index: number, n?: number, at?: number, beside = false): Promise<void> {
    const chat = this.book.current;
    const turn = chat?.turns[index];
    if (chat === undefined || turn === undefined) {
      return;
    }
    const all = sourcesOf(turn);
    const cited = at !== undefined ? all[at] : all.find((entry) => entry.cited && entry.n === n);
    if (cited === undefined) {
      return;
    }
    const { path, symbol, line, end, lines, page } = cited;
    await openSource(
      {
        root: chat.root,
        source: {
          path, symbol, startLine: line, endLine: end, lines, ...(page === undefined ? {} : { page }),
        },
        onServer: !chat.local,
        query: turn.searched[0] ?? turn.question,
      },
      this.host,
      beside ? vscode.ViewColumn.Beside : vscode.ViewColumn.One,
    );
  }
}

function reason(error: unknown): string {
  return error instanceof Error ? error.message : String(error);
}

/**
 * Render Markdown with the renderer of VS Code, so an answer reads as a
 * Markdown preview does. Show the text as it is when the renderer is
 * not there.
 */
async function rendered(markdown: string): Promise<string> {
  try {
    const html = await vscode.commands.executeCommand<string>("markdown.api.render", markdown);
    if (typeof html === "string" && html !== "") {
      return html;
    }
  } catch {
    // The Markdown extension of VS Code is off. Fall through.
  }
  const safe = markdown.replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;");
  return `<pre>${safe}</pre>`;
}
