// The Chat view: a chat about the tree, in the secondary side bar.
//
// The view asks the `chat` tool of a server of its own, so an answer
// that takes a minute does not hold a search. It keeps the chats of the
// window in memory, so a person can go back to an earlier one.

import * as crypto from "node:crypto";
import * as path from "node:path";

import * as vscode from "vscode";

import {
  bodyOf,
  ChatBook,
  chatIsGone,
  type Conversation,
  filterArgs,
  type Filters,
  filtersLine,
  type Kept,
  type KeptTurn,
  lacksChat,
  needsLogin,
  page,
  parseKept,
  parseKeptTurns,
  parseListing,
  parseReply,
  placeLine,
  type Side,
  targetOf,
  type Turn,
  turnNote,
  turnsHtml,
  updateAdvice,
} from "./chat";

/** What the view asks of the extension. */
export interface ChatHost {
  /** The tree a new chat is about, or undefined when no folder is open. */
  root(): string | undefined;
  /**
   * The side a new chat of *root* reads: true for this machine, false
   * for the server, and undefined when there is nothing to ask.
   */
  side(root: string): Promise<boolean | undefined>;
  /** Call one tool of the chat server of *root*, and resolve its text. */
  call(root: string, local: boolean, tool: string, args: Record<string, unknown>): Promise<string>;
  /** Where the person chose that a new chat asks. */
  wanted(): Side;
  /** The filters the workspace keeps. */
  filters(): Filters;
  keepFilters(filters: Filters): Thenable<void>;
  /** Open a terminal that signs in to the server. */
  signIn(): void;
}

export class ChatView implements vscode.WebviewViewProvider {
  static readonly id = "ish.chat";

  private view: vscode.WebviewView | undefined;
  private readonly book = new ChatBook();
  private busy = false;
  /** A question to put in the field once the page is ready. */
  private pending: string | undefined;
  /** Whether the page of the view listens. A message before that is lost. */
  private ready = false;

  constructor(private readonly host: ChatHost) {}

  resolveWebviewView(view: vscode.WebviewView): void {
    this.view = view;
    this.ready = false;
    view.webview.options = { enableScripts: true };
    view.webview.html = page(crypto.randomBytes(16).toString("base64"));
    view.webview.onDidReceiveMessage((message: { type?: string; text?: string; turn?: number; n?: number }) => {
      if (message.type === "ask" && typeof message.text === "string") {
        void this.ask(message.text);
      } else if (message.type === "open") {
        void this.open(message.turn ?? 0, message.n ?? 0);
      } else if (message.type === "ready") {
        this.ready = true;
        this.show();
        this.sendDraft();
      }
    });
    view.onDidDispose(() => {
      this.view = undefined;
      this.ready = false;
    });
  }

  /** Leave the chat in view, so the next question starts a new one. */
  newChat(): void {
    if (this.waiting()) {
      return;
    }
    this.book.leave();
    this.show();
  }

  /** Pick one of the chats ish kept of this tree, and show it again to go on with it. */
  async history(): Promise<void> {
    if (this.waiting()) {
      return;
    }
    const root = this.book.current?.root ?? this.host.root();
    if (root === undefined) {
      void vscode.window.showWarningMessage("ish: open a folder or a file first.");
      return;
    }
    const local = this.book.current?.local ?? (await this.host.side(root));
    if (local === undefined) {
      return;
    }
    let kept: Kept[];
    try {
      kept = parseKept(await this.host.call(root, local, "chats", {}));
    } catch (error) {
      void vscode.window.showWarningMessage(`ish: ${reason(error)}`);
      return;
    }
    if (kept.length === 0) {
      void vscode.window.showInformationMessage("ish: no chat of this tree is kept yet.");
      return;
    }
    const picked = await vscode.window.showQuickPick(
      kept.map((entry) => ({
        label: entry.title,
        description: `${entry.questions} ${entry.questions === 1 ? "question" : "questions"}`,
        detail: new Date(entry.updated * 1000).toLocaleString(),
        entry,
      })),
      { placeHolder: "A chat ish kept of this tree" },
    );
    if (picked === undefined) {
      return;
    }
    const open = this.book.find(picked.entry.chat);
    if (open !== undefined) {
      this.book.open(open);
      this.show();
      return;
    }
    let turns: KeptTurn[];
    try {
      turns = parseKeptTurns(
        await this.host.call(root, local, "chats", { chat: picked.entry.chat }),
      );
    } catch (error) {
      void vscode.window.showWarningMessage(`ish: ${reason(error)}`);
      return;
    }
    const chat: Conversation = {
      root,
      local,
      chat: picked.entry.chat,
      started: picked.entry.updated * 1000,
      turns: [],
    };
    for (const turn of turns) {
      chat.turns.push({
        question: turn.question,
        html: await rendered(turn.answer),
        cited: [],
        searched: [],
      });
    }
    this.book.adopt(chat);
    this.show();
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
        const listed = parseListing(await this.host.call(root, local, "list", { kind }));
        if (listed.length === 0) {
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
    await this.host.keepFilters({ types: names("types"), labels: names("labels") });
    this.show();
  }

  /**
   * Put *text* in the question field, for the person to finish and send.
   * A view that is not drawn yet takes it when its page is ready.
   */
  draft(text: string): void {
    this.pending = text;
    this.sendDraft();
  }

  private sendDraft(): void {
    if (this.view === undefined || !this.ready || this.pending === undefined) {
      return;
    }
    void this.view.webview.postMessage({ type: "draft", text: this.pending });
    this.pending = undefined;
  }

  /** Show the chat in view again, as after a change of the side. */
  refresh(): void {
    this.show();
  }

  private waiting(): boolean {
    if (this.busy) {
      void vscode.window.showInformationMessage("ish: wait for the answer first.");
    }
    return this.busy;
  }

  private show(): void {
    const chat = this.book.current;
    const folder = path.basename(chat?.root ?? this.host.root() ?? "");
    const scope = [
      filtersLine(this.host.filters()),
      placeLine(chat, folder, this.host.wanted()),
    ].filter((part) => part !== "");
    void this.view?.webview.postMessage({
      type: "turns",
      html: turnsHtml(chat?.turns ?? []),
      scope: scope.join(" · "),
      busy: this.busy,
    });
  }

  private async ask(question: string): Promise<void> {
    if (this.busy) {
      return;
    }
    let chat = this.book.current;
    if (chat === undefined) {
      const root = this.host.root();
      if (root === undefined) {
        void vscode.window.showWarningMessage("ish: open a folder or a file first.");
        return;
      }
      this.busy = true;
      this.show();
      const local = await this.host.side(root).catch(() => undefined);
      this.busy = false;
      if (local === undefined) {
        this.show();
        return;
      }
      chat = this.book.start(root, local, Date.now());
    }
    const turn: Turn = { question, cited: [], searched: [] };
    chat.turns.push(turn);
    this.busy = true;
    this.show();
    try {
      await this.answer(chat, turn);
    } catch (error) {
      const message = reason(error);
      turn.error = lacksChat(message) ? updateAdvice() : message;
      if (needsLogin(message)) {
        void this.offerSignIn();
      }
    } finally {
      this.busy = false;
      this.show();
    }
  }

  /** Ask the server for the answer of *turn*, and fill the turn with it. */
  private async answer(chat: Conversation, turn: Turn): Promise<void> {
    const args: Record<string, unknown> = {
      question: turn.question,
      ...filterArgs(this.host.filters()),
    };
    let reply: string;
    try {
      reply = await this.call(chat, args);
    } catch (error) {
      if (chat.chat === undefined || !chatIsGone(reason(error))) {
        throw error;
      }
      // The server keeps a bounded count of chats, and none past a
      // restart. The turns stay in view, and the question starts again.
      chat.chat = undefined;
      turn.note = "The server no longer holds this chat, so this question starts a new one.";
      reply = await this.call(chat, args);
    }
    const read = parseReply(reply);
    chat.chat = read.chat;
    chat.host = read.host;
    turn.cited = read.cited;
    turn.searched = read.searched;
    turn.note = turnNote(turn.note, read.note);
    turn.html = await rendered(bodyOf(read.text, turn.question));
  }

  private call(chat: Conversation, args: Record<string, unknown>): Promise<string> {
    const named = chat.chat === undefined ? args : { ...args, chat: chat.chat };
    return this.host.call(chat.root, chat.local, "chat", named);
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

  /** Open source *n* of turn *index*, where `targetOf` says it opens. */
  private async open(index: number, n: number): Promise<void> {
    const chat = this.book.current;
    const cited = chat?.turns[index]?.cited.find((entry) => entry.n === n);
    if (chat === undefined || cited === undefined) {
      return;
    }
    const target = targetOf(cited, chat.local, (relative) => path.resolve(chat.root, relative));
    if (target.kind === "none") {
      void vscode.window.showInformationMessage(`ish: ${target.reason}`);
      return;
    }
    const uri = vscode.Uri.file(target.file);
    try {
      if (target.line === undefined) {
        // A copy of a server holds the source alone, and a source with no
        // lines, such as a slide, opens as the system opens it.
        await vscode.commands.executeCommand("vscode.open", uri, {
          preview: false,
          viewColumn: vscode.ViewColumn.One,
        });
        return;
      }
      const range = new vscode.Range(target.line - 1, 0, target.end ?? target.line, 0);
      const editor = await vscode.window.showTextDocument(uri, {
        selection: range,
        preview: false,
        viewColumn: vscode.ViewColumn.One,
      });
      editor.revealRange(range, vscode.TextEditorRevealType.InCenter);
    } catch (error) {
      void vscode.window.showWarningMessage(`ish: cannot open ${cited.path}: ${reason(error)}`);
    }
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
