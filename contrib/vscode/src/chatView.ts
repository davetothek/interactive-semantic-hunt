// The Chat view: a chat about the tree, in the side bar.
//
// The view asks the `chat` tool of a server of its own, so an answer
// that takes a minute does not hold a search. That server answers one
// call at a time, as every ish-mcp does.

import * as crypto from "node:crypto";
import * as path from "node:path";

import * as vscode from "vscode";

import {
  bodyOf,
  type Cited,
  lacksChat,
  page,
  parseReply,
  type Turn,
  turnsHtml,
  updateAdvice,
} from "./chat";

/** What the view asks of the extension. */
export interface ChatHost {
  /** The tree a new chat is about, or undefined when no folder is open. */
  root(): string | undefined;
  /**
   * Ask the `chat` tool of the server for *root*. Resolve the text of
   * its reply, or undefined when there is nothing to ask: no index and
   * no server, and no wish to build one.
   */
  ask(root: string, args: Record<string, unknown>): Promise<string | undefined>;
  /** Whether the chat of *root* reads this machine, and so has files to open. */
  local(root: string): boolean;
}

export class ChatView implements vscode.WebviewViewProvider {
  static readonly id = "ish.chat";

  private view: vscode.WebviewView | undefined;
  private turns: Turn[] = [];
  /** The id of the chat on the server, once the first reply gave it. */
  private chat: string | undefined;
  /** The tree the chat is about. A chat stays with its tree. */
  private root: string | undefined;
  private busy = false;

  constructor(private readonly host: ChatHost) {}

  resolveWebviewView(view: vscode.WebviewView): void {
    this.view = view;
    view.webview.options = { enableScripts: true };
    view.webview.html = page(crypto.randomBytes(16).toString("base64"));
    view.webview.onDidReceiveMessage((message: { type?: string; text?: string; turn?: number; n?: number }) => {
      if (message.type === "ask" && typeof message.text === "string") {
        void this.ask(message.text);
      } else if (message.type === "open") {
        void this.open(message.turn ?? 0, message.n ?? 0);
      } else if (message.type === "ready") {
        this.show();
      }
    });
    view.onDidDispose(() => {
      this.view = undefined;
    });
  }

  /** Forget the chat, so the next question starts a new one. */
  newChat(): void {
    if (this.busy) {
      void vscode.window.showInformationMessage("ish: wait for the answer first.");
      return;
    }
    this.turns = [];
    this.chat = undefined;
    this.root = undefined;
    this.show();
  }

  private show(): void {
    void this.view?.webview.postMessage({
      type: "turns",
      html: turnsHtml(this.turns),
      busy: this.busy,
    });
  }

  private async ask(question: string): Promise<void> {
    if (this.busy) {
      return;
    }
    const root = this.root ?? this.host.root();
    if (root === undefined) {
      void vscode.window.showWarningMessage("ish: open a folder or a file first.");
      return;
    }
    const turn: Turn = { question, cited: [], searched: [] };
    this.turns.push(turn);
    this.busy = true;
    this.show();
    try {
      const args: Record<string, unknown> = { question };
      if (this.chat !== undefined) {
        args.chat = this.chat;
      }
      const reply = await this.host.ask(root, args);
      if (reply === undefined) {
        turn.error = "There is no index of this tree, and no server to ask.";
      } else {
        const read = parseReply(reply);
        this.chat = read.chat;
        this.root = root;
        turn.cited = read.cited;
        turn.searched = read.searched;
        turn.html = await rendered(bodyOf(read.text, question));
      }
    } catch (error) {
      const message = error instanceof Error ? error.message : String(error);
      turn.error = lacksChat(message) ? updateAdvice() : message;
    } finally {
      this.busy = false;
      this.show();
    }
  }

  /** Open source *n* of turn *index*: its file at its lines, or its page. */
  private async open(index: number, n: number): Promise<void> {
    const cited = this.turns[index]?.cited.find((entry) => entry.n === n);
    if (cited === undefined || this.root === undefined) {
      return;
    }
    if (!this.host.local(this.root)) {
      await openPage(cited);
      return;
    }
    const uri = vscode.Uri.file(path.resolve(this.root, cited.path));
    try {
      if (cited.line === undefined) {
        // A source with no lines, such as a slide, opens as the system opens it.
        await vscode.commands.executeCommand("vscode.open", uri);
        return;
      }
      const range = new vscode.Range(cited.line - 1, 0, cited.end ?? cited.line, 0);
      const editor = await vscode.window.showTextDocument(uri, {
        selection: range,
        preview: false,
        viewColumn: vscode.ViewColumn.One,
      });
      editor.revealRange(range, vscode.TextEditorRevealType.InCenter);
    } catch (error) {
      const message = error instanceof Error ? error.message : String(error);
      void vscode.window.showWarningMessage(`ish: cannot open ${cited.path}: ${message}`);
    }
  }
}

/** Open the page of a source of a server, when the server gives one. */
async function openPage(cited: Cited): Promise<void> {
  if (/^https?:\/\//.test(cited.url)) {
    await vscode.env.openExternal(vscode.Uri.parse(cited.url));
    return;
  }
  void vscode.window.showInformationMessage(
    `ish: ${cited.path} is on the server, which gives no page for it.`,
  );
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
