// The Search view: a search by meaning in the side bar, with the editor
// beside it as the preview.
//
// The view searches through the functions of `find.ts`, as the picker
// does, and draws what `searchPage.ts` builds. It keeps the focus while
// the highlight moves, and Enter opens the result and moves the focus
// to it.

import * as crypto from "node:crypto";

import * as vscode from "vscode";

import { asksAbout } from "./completion";
import { Latest, Pause, type Searcher, type Sides, searchSides } from "./find";
import { copyResult, type Listed, type OpenHost, openSource, previewSource } from "./opening";
import { copied } from "./keys";
import type { RowAct } from "./parts";
import { chatDraft, counted } from "./pick";
import {
  type Entry,
  facetsHtml,
  groupsOf,
  listHtml,
  noticesHtml,
  type Notice,
  orderOf,
  searchPage,
  switchHtml,
} from "./searchPage";
import type { Completion } from "./server";
import type { KeymapName } from "./keymap";
import type { Mode } from "./source";

/**
 * What a search of a tree reads: the sides, or why there is none.
 * *missing* says that ish is not on this machine.
 */
export type Reading = Sides & { refused?: string; unchosen?: boolean; missing?: boolean };

/** What the view asks of the extension. */
export interface SearchHost extends OpenHost {
  /**
   * The tree a search is about: the folder of the file in view, else
   * *previous*, else what the picker would take.
   */
  root(previous: string | undefined): string | undefined;
  /** Told when the folder that the view reads may have changed. */
  moved?(): void;
  limit(): number;
  debounceMs(): number;
  /** The setting `ish.preview`. */
  preview(): boolean;
  /**
   * Choose the sides of *root* as the picker does, with its questions.
   * A *quiet* choice asks nothing, and gives `unchosen` for no side.
   */
  choose(root: string, quiet: boolean): Promise<Reading>;
  /** The sides that a search of *root* reads, with no question to the person. */
  reads(root: string): Promise<{ local: boolean; remote: boolean }>;
  /** Whether a server is set for *root*. */
  serverSet(root: string): Promise<boolean>;
  /** Change the side, as the command of the side does. */
  setSide(mode: Mode): PromiseLike<void>;
  /** Take *query* to the Chat view as a question. */
  ask(query: string): void;
  /** Put *draft*, a question about a result, in the field of the Chat view. */
  askAbout(draft: string): void;
  /** Refresh the index of *root*, as the command of a refresh does. */
  refresh(root: string): void;
  /** Open the dialog that installs ish. */
  install(): void;
}

/** What the view says before the first query. */
export const PROMPT =
  "Type what the code does. Narrow with lang:cpp, type:doc, or under:/src/.";

export const NO_FOLDER = "Open a folder or a file first.";
export const UNCHOSEN = "No side is chosen. Press Enter to search.";

/** A message of the page of the view. */
interface PageMessage {
  type?: string;
  text?: string;
  index?: number;
  version?: number;
  how?: string;
  name?: string;
  mode?: string;
  step?: number;
}

export class SearchView implements vscode.WebviewViewProvider {
  static readonly id = "ish.search";

  private view: vscode.WebviewView | undefined;
  /** Whether the page of the view listens. A message before that is lost. */
  private ready = false;
  /** The text of the query field. */
  private typed = "";
  /** The query of the last search sent, and of the results in view. */
  private asked = "";
  private shown = "";
  private root: string | undefined;
  /** The folder of the results in view. Each action on a result uses it. */
  private listed: string | undefined;
  /** The choice of the sides of a tree, kept until the side or the servers change. */
  private chosen: { root: string; quiet: boolean; reading: Promise<Reading> } | undefined;
  /** Whether a quiet choice found no side, so the next Enter searches and asks. */
  private unchosen = false;
  private listing: Entry[] = [];
  private notices: Notice[] = [];
  private facet = "";
  private selected = -1;
  /** A count of the result lists, so a message about an old list does nothing. */
  private version = 0;
  private took: number | undefined;
  private busy = false;
  private refreshing: string | undefined;
  private reads = { local: false, remote: false };
  private serverSet = false;
  private readonly latest = new Latest();
  private readonly previews = new Latest();
  private readonly looks = new Latest();
  /** A count of the searches that set the sides, which an older look must not replace. */
  private searches = 0;
  private readonly pause: Pause;
  /** The keys of the query field. */
  private keymap: KeymapName = "standard";

  constructor(private readonly host: SearchHost) {
    this.pause = new Pause(() => host.debounceMs());
  }

  dispose(): void {
    this.pause.cancel();
    this.latest.drop();
  }

  resolveWebviewView(view: vscode.WebviewView): void {
    this.view = view;
    this.ready = false;
    view.webview.options = { enableScripts: true };
    view.webview.html = searchPage(crypto.randomBytes(16).toString("base64"));
    view.webview.onDidReceiveMessage((message: PageMessage) => this.received(message));
    view.onDidDispose(() => {
      this.view = undefined;
      this.ready = false;
    });
  }

  /** Show the step of a refresh of the index, or none. */
  setRefreshing(step: string | undefined): void {
    if (step !== this.refreshing) {
      this.refreshing = step;
      this.post();
    }
  }

  /** The folder that the view reads: that of its results, else of a new search. */
  folder(): string | undefined {
    return this.root ?? this.host.root(undefined);
  }

  /** Give the query field the keys of *name*, now and when a page starts. */
  setKeymap(name: KeymapName): void {
    this.keymap = name;
    this.sendKeymap();
  }

  /** Take a change of the setting `ish.preview`. */
  previewChanged(): void {
    this.post();
  }

  private sendKeymap(): void {
    if (this.ready) {
      void this.view?.webview.postMessage({ type: "keymap", keymap: this.keymap });
    }
  }

  /** Choose the sides again and search again, as after a change of the side. */
  async sideChanged(): Promise<void> {
    const again = this.asked !== "" || this.unchosen || this.pause.waiting;
    this.forget();
    if (this.view === undefined) {
      return;
    }
    const looked = this.look();
    if (again) {
      await this.run(this.typed, true);
    }
    await looked;
  }

  /**
   * Forget the choice of the sides, as a refresh or a restart of the
   * servers needs. A search that this stops, or that waits in the pause,
   * runs again with no question.
   */
  reset(): void {
    const again = this.busy || this.pause.waiting;
    this.forget();
    if (again) {
      void this.run(this.typed, true);
    } else {
      this.post();
    }
  }

  /** Refresh the index of the folder of the view, not of the editor in view. */
  refreshIndex(): void {
    const root = this.root ?? this.host.root(undefined);
    if (root === undefined) {
      void vscode.window.showWarningMessage(`ish: ${NO_FOLDER}`);
      return;
    }
    this.host.refresh(root);
  }

  private forget(): void {
    this.chosen = undefined;
    this.pause.cancel();
    this.latest.drop();
    this.busy = false;
    this.asked = "";
  }

  private received(message: PageMessage): void {
    const index = message.index ?? -1;
    switch (message.type) {
      case "ready":
        this.ready = true;
        this.sendKeymap();
        void this.view?.webview.postMessage({ type: "fill", text: this.typed });
        this.post();
        void this.look();
        return;
      case "query":
        this.typed = message.text ?? "";
        this.pause.then(() => void this.run(this.typed));
        return;
      case "preview":
        this.preview(index, message.version);
        return;
      case "open":
        this.open(index, message.version, message.how === "side", message.text);
        return;
      case "copy":
        this.runRow("copyPlace", message);
        return;
      case "askAbout":
        this.runRow("askAbout", message);
        return;
      case "ask":
        this.ask(message.text ?? "");
        return;
      case "scroll":
        scrollPreview(message.step === -1 ? -1 : 1);
        return;
      case "complete":
        void this.complete(message.text ?? "");
        return;
      case "install":
        this.host.install();
        return;
      case "facet":
        this.facet = message.name ?? "";
        this.selected = orderOf(this.listing, this.facet)[0] ?? -1;
        this.version++;
        this.post();
        return;
      case "switch":
        if (message.mode === "local" || message.mode === "remote") {
          void this.host.setSide(message.mode);
        }
        return;
    }
  }

  /**
   * Run *act* for the row that a button, a key, or the menu of a right
   * click names, by its *index* in the list *version*.
   */
  runRow(act: RowAct, { index = -1, version }: { index?: number; version?: number }): void {
    if (act === "open" || act === "openSide") {
      this.open(index, version, act === "openSide");
      return;
    }
    const result = this.at(index, version)?.result;
    if (act === "copyPlace") {
      copyResult(result, (place) => {
        void this.view?.webview.postMessage({ type: "toast", text: copied(place) });
      });
    } else if (result !== undefined && asksAbout(this.shown)) {
      // The query is the question, and the place says what it is about.
      this.host.askAbout(chatDraft(result) + this.shown.trim());
    }
  }

  /** The result *index* of the list *version*, or undefined when another list shows. */
  private at(index: number, version: number | undefined): Entry | undefined {
    return version === this.version ? this.listing[index] : undefined;
  }

  /** Read whether a server is set and which sides a search reads, for the switch. */
  private async look(): Promise<void> {
    const root = this.host.root(this.root);
    if (root === undefined) {
      return;
    }
    this.root ??= root;
    this.host.moved?.();
    const current = this.looks.next();
    const searches = this.searches;
    const [serverSet, reads] = await Promise.all([
      this.host.serverSet(root).catch(() => false),
      this.host.reads(root).catch(() => ({ local: false, remote: false })),
    ]);
    if (!current()) {
      return;
    }
    this.serverSet = serverSet;
    if (searches === this.searches) {
      this.reads = reads;
    }
    this.post();
  }

  /** The sides of *root*. A search of the person never takes a quiet choice. */
  private sidesOf(root: string, quiet: boolean): Promise<Reading> {
    if (this.chosen?.root !== root || (this.chosen.quiet && !quiet)) {
      const reading = this.host.choose(root, quiet).catch((error) => ({ refused: reason(error) }));
      this.chosen = { root, quiet, reading };
    }
    return this.chosen.reading;
  }

  /**
   * Search for *text*, and show what it finds unless a newer search
   * started. A *quiet* search asks the person nothing.
   */
  private async run(text: string, quiet = false): Promise<void> {
    this.pause.cancel();
    const current = this.latest.next();
    const query = text.trim();
    this.asked = text;
    this.unchosen = false;
    this.root = this.host.root(this.root);
    const root = this.root;
    this.host.moved?.();
    if (query === "" || root === undefined) {
      this.busy = false;
      this.fill(text, root, [], root === undefined ? [{ text: NO_FOLDER, level: "warn" }] : []);
      return;
    }
    this.busy = true;
    this.post();
    const reading = await this.sidesOf(root, quiet);
    if (!current()) {
      return;
    }
    if (reading.unchosen) {
      this.chosen = undefined;
      this.busy = false;
      this.unchosen = true;
      this.fill(text, root, [], [{ text: UNCHOSEN, level: "warn" }]);
      return;
    }
    if (reading.refused !== undefined) {
      // Ask again at the next search: the person may set up a side since.
      this.chosen = undefined;
      this.busy = false;
      this.fill(text, root, [], [{ text: reading.refused, level: "error", install: reading.missing }]);
      return;
    }
    this.reads = { local: reading.local !== undefined, remote: reading.remote !== undefined };
    this.searches++;
    const began = Date.now();
    const sides = await searchSides(reading, query, root, this.host.limit());
    if (!current()) {
      return;
    }
    const listing = sides.flatMap((side) =>
      side.results.map((result) => ({ result, onServer: side.onServer })),
    );
    const notices: Notice[] = [];
    for (const side of sides) {
      if (side.failed !== undefined) {
        notices.push({ text: side.failed, level: "error" });
      }
      if (side.note !== undefined) {
        notices.push({ text: side.note, level: "warn" });
      }
    }
    if (listing.length === 0 && sides.every((side) => side.failed === undefined)) {
      notices.push({ text: `No results for ${query}`, level: "info" });
    }
    this.busy = false;
    this.took = Date.now() - began;
    this.fill(text, root, listing, notices);
  }

  /** Show *listing* and *notices* as the answer to *text*. */
  private fill(text: string, root: string | undefined, listing: Entry[], notices: Notice[]): void {
    this.shown = text;
    this.listed = root;
    this.listing = listing;
    this.notices = notices;
    if (listing.length === 0) {
      this.took = undefined;
    }
    if (!listing.some((entry) => entry.result.type === this.facet)) {
      this.facet = "";
    }
    this.selected = orderOf(listing, this.facet)[0] ?? -1;
    this.version++;
    this.previews.drop();
    this.post();
  }

  private post(): void {
    if (!this.ready) {
      return;
    }
    const notices = [...this.notices];
    if (this.refreshing !== undefined) {
      notices.unshift({ text: `Refreshing the index: ${this.refreshing}`, level: "info" });
    }
    if (notices.length === 0 && this.shown.trim() === "" && !this.busy) {
      notices.push({ text: PROMPT, level: "info" });
    }
    const time = this.busy
      ? "searching…"
      : this.took === undefined
        ? ""
        : `${Math.round(this.took)} ms`;
    void this.view?.webview.postMessage({
      type: "state",
      version: this.version,
      server: this.reads.remote && !this.reads.local,
      switch: switchHtml(this.reads, this.serverSet),
      facets: facetsHtml(this.listing, this.facet, time),
      notices: noticesHtml(notices),
      list: listHtml(this.listing, this.facet, this.selected, {
        version: this.version,
        asks: asksAbout(this.shown),
      }),
      order: orderOf(this.listing, this.facet),
      // The first row of each file, for the keys `]f` and `[f`.
      files: groupsOf(this.listing, this.facet).map((group) => group.members[0]),
      selected: this.selected,
      clickOpens: !this.host.preview(),
    });
    if (this.view !== undefined) {
      this.view.description =
        this.listing.length === 0 ? undefined : counted(this.listing.length, "result");
    }
  }

  private preview(index: number, version: number | undefined): void {
    const entry = this.at(index, version);
    if (entry === undefined || this.listed === undefined) {
      return;
    }
    this.selected = index;
    if (!this.host.preview()) {
      return;
    }
    void previewSource(this.listedOf(this.listed, entry), this.host, this.previews.next());
  }

  private listedOf(root: string, entry: Entry): Listed {
    return { root, source: entry.result, onServer: entry.onServer, query: this.shown };
  }

  /**
   * Open a result. A text that no search has read yet starts its search
   * at once, so Enter never opens a result of an older query.
   */
  private open(index: number, version: number | undefined, beside: boolean, text?: string): void {
    if (text !== undefined && (text !== this.asked || this.unchosen)) {
      this.typed = text;
      void this.run(text);
      return;
    }
    const entry = this.at(index, version);
    if (entry === undefined || this.listed === undefined || (text !== undefined && text !== this.shown)) {
      return;
    }
    this.selected = index;
    this.previews.drop();
    void openSource(
      this.listedOf(this.listed, entry),
      this.host,
      beside ? vscode.ViewColumn.Beside : vscode.ViewColumn.Active,
    );
  }

  private ask(text: string): void {
    const query = text.trim();
    if (!asksAbout(query)) {
      void vscode.window.showInformationMessage(
        "ish: add words to the query first. Alt+Enter asks about them.",
      );
      return;
    }
    this.host.ask(query);
  }

  /** Finish the filter word at the end of *text*, on the side a search reads. */
  private async complete(text: string): Promise<void> {
    const root = this.host.root(this.root);
    if (root === undefined) {
      return;
    }
    const reading = await this.sidesOf(root, true);
    if (reading.unchosen) {
      this.chosen = undefined;
    }
    const from: Searcher | undefined = reading.local ?? reading.remote;
    let completion: Completion | undefined;
    try {
      completion = await from?.complete(text, root);
    } catch {
      completion = undefined;
    }
    void this.view?.webview.postMessage({ type: "completed", text, completion });
  }
}

/** Scroll the editor in view, the preview, half its height, as `J` and `K` ask. */
function scrollPreview(step: 1 | -1): void {
  const editor = vscode.window.activeTextEditor;
  const seen = editor?.visibleRanges[0];
  if (editor === undefined || seen === undefined) {
    return;
  }
  const half = Math.max(1, Math.floor((seen.end.line - seen.start.line) / 2));
  const last = editor.document.lineCount - 1;
  const line = Math.max(0, Math.min(last, seen.start.line + step * half));
  editor.revealRange(new vscode.Range(line, 0, line, 0), vscode.TextEditorRevealType.AtTop);
}

function reason(error: unknown): string {
  return error instanceof Error ? error.message : String(error);
}
