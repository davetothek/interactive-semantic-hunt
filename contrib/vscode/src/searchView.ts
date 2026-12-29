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
import { halfTyped, Latest, Pause, type Searcher, type SideResults, type Sides, searchSides, whyNothing } from "./find";
import { copyResult, type Listed, type OpenHost, openSource, previewSource } from "./opening";
import { copied } from "./keys";
import type { RowAct } from "./parts";
import { chatDraft, counted } from "./pick";
import { forgotten, remembered } from "./recent";
import {
  type Entry,
  facetsHtml,
  groupsOf,
  listHtml,
  noticesHtml,
  type Notice,
  orderOf,
  recentHtml,
  searchPage,
  switchHtml,
} from "./searchPage";
import type { Completion } from "./server";
import type { KeymapName } from "./keymap";
import { THE_SERVER, THIS_MACHINE } from "./side";
import type { Mode } from "./source";

/**
 * What a search of a tree reads: the sides, or why there is none.
 * *missing* says that ish is not on this machine, and *step* what helps
 * after a refusal.
 */
export type Reading = Sides & { refused?: string; step?: string; unchosen?: boolean; missing?: boolean };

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
  /** Whether a stored index reaches *root* on this machine. Asking starts none. */
  hasIndex(root: string): Promise<boolean>;
  /** Change the side, as the command of the side does. */
  setSide(mode: Mode): PromiseLike<unknown>;
  /** The last searches of this workspace, the newest first. */
  recent(): readonly string[];
  /** Keep *queries* as the last searches, on this machine alone. */
  keepRecent(queries: readonly string[]): void;
  /** Take *query* to the Chat view as a question. */
  ask(query: string): void;
  /** Put *draft*, a question about a result, in the field of the Chat view. */
  askAbout(draft: string): void;
  /** Refresh the index of *root*, as the command of a refresh does. */
  refresh(root: string): void;
  /** Open the dialog that installs ish. */
  install(): void;
  /** Forget that no server answered, so the next choice of the sides asks for one. */
  askAgain(): void;
}

/** What the view says before the first query. */
export const PROMPT =
  "Type what the code does. Narrow with lang:cpp, type:doc, or under:/src/.";

export const NO_FOLDER = "Open a folder or a file first.";
/** What the view says in place of a failure while a press on its button runs. */
export const TRYING = "Trying again…";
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

/** How a search runs. */
interface RunOptions {
  /** Ask the person nothing. */
  quiet?: boolean;
  /** The search follows the typing, so a filter word half typed keeps the list. */
  typing?: boolean;
  /** The person asked to try a search again that failed. */
  again?: boolean;
  /** A build of the index ended, with the reason when it failed. */
  built?: { failed: string | undefined };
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
  /** Whether the search that runs follows the typing. Enter makes it one that the person asked for. */
  private following = false;
  /** Whether the search that runs tries a failed one again. */
  private again = false;
  /** Whether the person moved the highlight since the last letter, so Enter means that row. */
  private moved = false;
  /** The tree whose index a button of the view builds. */
  private building: string | undefined;
  /** Whether the search after a build runs. */
  private rebuilt = false;
  private refreshing: string | undefined;
  private reads = { local: false, remote: false };
  private serverSet = false;
  private readonly latest = new Latest();
  private readonly previews = new Latest();
  private readonly looks = new Latest();
  private readonly switches = new Latest();
  /** A count of the searches that set the sides, which an older look must not replace. */
  private searches = 0;
  private readonly pause: Pause;
  /** The keys of the query field. */
  private keymap: KeymapName = "standard";
  private known = false;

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
    if (step === this.refreshing) {
      return;
    }
    this.refreshing = step;
    if (step === undefined && !this.rebuilt && this.notices.some((notice) => notice.action === "build")) {
      // The refresh can have built the index that the last search missed.
      this.building = undefined;
      this.forget();
      void this.run(this.typed, { quiet: true });
      return;
    }
    this.post();
  }

  /**
   * Take the end of a refresh of *root*, with the reason when it *failed*.
   * After a build that a button of the view asked for, search again. A
   * build can end before its first step shows, so the steps cannot tell.
   */
  refreshEnded(root: string, failed: string | undefined): void {
    if (root !== this.building) {
      return;
    }
    this.building = undefined;
    this.forget();
    this.rebuilt = true;
    void this.run(this.typed, { quiet: true, built: { failed } }).finally(() => {
      this.rebuilt = false;
    });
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

  /** Take whether the setting or a server gave the keymap. Until then Esc clears no query. */
  setKnown(known: boolean): void {
    this.known = known;
    this.sendKeymap();
  }

  /** Take a change of the setting `ish.preview`. */
  previewChanged(): void {
    this.post();
  }

  private sendKeymap(): void {
    if (this.ready) {
      void this.view?.webview.postMessage({ type: "keymap", keymap: this.keymap, known: this.known });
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
      await this.run(this.typed, { quiet: true });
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
      void this.run(this.typed, { quiet: true });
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
        this.moved = false;
        this.pause.then(() => void this.run(this.typed, { typing: true }));
        return;
      case "clear":
        if (this.listing.length > 0 && !this.busy && !this.pause.waiting) {
          // The list in view answers the query that goes, so an Esc by mistake loses nothing.
          this.remember();
        }
        this.typed = "";
        void this.run("");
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
      case "build":
        this.building = this.folder();
        this.refreshIndex();
        return;
      case "retry":
        this.retry();
        return;
      case "again":
        this.typed = message.text ?? "";
        void this.run(this.typed);
        return;
      case "forget":
        this.host.keepRecent(forgotten(this.host.recent(), message.text ?? ""));
        this.post();
        return;
      case "facet":
        // A second press on a facet shows every type again.
        this.facet = message.name === this.facet ? "" : message.name ?? "";
        this.selected = orderOf(this.listing, this.facet)[0] ?? -1;
        this.moved = false;
        this.version++;
        this.post();
        return;
      case "switch":
        void this.switchTo(message.mode);
        return;
    }
  }

  /**
   * Change the side to *mode*. With both sides set, the switch can show
   * one side alone, because the tree has no other. Say so then, or the
   * click on "Both" looks like one that did nothing.
   */
  private async switchTo(mode: string | undefined): Promise<void> {
    if (mode !== "auto" && mode !== "local" && mode !== "remote") {
      return;
    }
    const current = this.switches.next();
    await this.host.setSide(mode);
    const root = this.host.root(this.root);
    if (mode !== "auto" || root === undefined) {
      return;
    }
    // The setting is new, so the sides that the view holds can be of the old one.
    const reads = await this.host.reads(root).catch(() => ({ local: false, remote: false }));
    if (current() && reads.local !== reads.remote) {
      const side = reads.local ? THIS_MACHINE : THE_SERVER;
      this.toast(`Both is set, and only ${side} answers for this tree`);
    }
  }

  private toast(text: string): void {
    void this.view?.webview.postMessage({ type: "toast", text });
  }

  /** Keep the query of the results in view, because the person uses one of them. */
  private remember(query = this.shown): void {
    const kept = this.host.recent();
    if (kept[0] !== query.trim()) {
      this.host.keepRecent(remembered(kept, query));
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
    if (result !== undefined) {
      this.remember();
    }
    if (act === "copyPlace") {
      copyResult(result, (place) => this.toast(copied(place)));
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
   * Run the query of the field again after a failure. After a refusal no
   * side is chosen, so ask for a server again too, and then draw the switch,
   * which shows once one answers. A second press waits for the first.
   */
  private retry(): void {
    if (this.busy && this.again) {
      return;
    }
    if (this.chosen !== undefined) {
      void this.run(this.typed, { again: true });
      return;
    }
    this.host.askAgain();
    void this.run(this.typed, { again: true }).then(() => this.look());
  }

  /**
   * Search for *text*, and show what it finds unless a newer search
   * started. After a build that left no index, keep the pane, with the
   * reason of the build.
   */
  private async run(text: string, { quiet = false, typing = false, again = false, built }: RunOptions = {}): Promise<void> {
    this.pause.cancel();
    this.again = again || (this.busy && this.again);
    const current = this.latest.next();
    const query = text.trim();
    this.asked = text;
    this.following = typing;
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
      if (built !== undefined) {
        this.fill(text, root, this.listing, afterBuild(this.notices, built.failed));
        return;
      }
      this.unchosen = true;
      this.fill(text, root, [], [{ text: UNCHOSEN, level: "warn" }]);
      return;
    }
    if (reading.refused !== undefined) {
      // Ask again at the next search: the person may set up a side since.
      this.chosen = undefined;
      this.busy = false;
      const action = reading.missing ? "install" : "retry";
      this.fill(text, root, [], [{ text: reading.refused, level: "error", step: reading.step, action }]);
      return;
    }
    this.reads = { local: reading.local !== undefined, remote: reading.remote !== undefined };
    this.searches++;
    const began = Date.now();
    // The space at the end tells the server that the last filter word is whole.
    const sides = await searchSides(reading, text.trimStart(), root, this.host.limit());
    if (!current()) {
      return;
    }
    if (this.following && halfTyped(sides)) {
      this.busy = false;
      this.post();
      return;
    }
    const listing = sides.flatMap((side) =>
      side.results.map((result) => ({ result, onServer: side.onServer })),
    );
    const notices = noticesOf(sides);
    notices.push(...whyNothing(sides, query).map((nothing): Notice => ({ ...nothing, level: "info" })));
    this.busy = false;
    this.took = Date.now() - began;
    this.fill(text, root, listing, notices);
    if (sides.some((side) => !side.onServer && side.failed !== undefined)) {
      void this.offerBuild(notices, root);
    }
  }

  /**
   * Offer to build the index in *notices*, those of a search that failed on
   * this machine, when *root* has none. A server that hangs answers late
   * or never, so the failure is in view before this asks.
   */
  private async offerBuild(notices: Notice[], root: string): Promise<void> {
    // A server that cannot tell gives no reason to build an index.
    const indexed = await this.host.hasIndex(root).catch(() => true);
    if (indexed || this.notices !== notices) {
      return;
    }
    this.notices = notices.map((each) => (each.action === "retry" ? { ...each, action: "build" } : each));
    this.post();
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
    this.moved = false;
    this.version++;
    this.previews.drop();
    this.post();
  }

  private post(): void {
    if (!this.ready) {
      return;
    }
    let notices = this.notices.map((each): Notice =>
      each.action === "retry" && this.busy && this.again ? { text: TRYING, level: "info" } : each,
    );
    if (this.refreshing !== undefined) {
      // The build runs already, so its button has nothing to do.
      notices = notices.map((each) => (each.action === "build" ? { ...each, action: undefined } : each));
      notices.unshift({ text: `Refreshing the index: ${this.refreshing}`, level: "info" });
    }
    const start = this.notices.length === 0 && this.shown.trim() === "" && !this.busy;
    if (start && notices.length === 0) {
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
      recent: start ? recentHtml(this.host.recent()) : "",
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
    this.moved = true;
    this.remember();
    if (!this.host.preview()) {
      return;
    }
    void previewSource(this.listedOf(this.listed, entry), this.host, this.previews.next());
  }

  private listedOf(root: string, entry: Entry): Listed {
    return { root, source: entry.result, onServer: entry.onServer, query: this.shown };
  }

  /**
   * Open a result. Enter sends the *text* of the field, and searches it
   * when the list is of an older query: no search read it yet, or its
   * search kept the list for a filter word half typed. After the person
   * moved the highlight in that list, Enter opens the row. A call with no
   * text names its row.
   */
  private open(index: number, version: number | undefined, beside: boolean, text?: string): void {
    if (text !== undefined && !this.moved && (text !== this.shown || text !== this.asked || this.unchosen)) {
      if (this.busy && text === this.asked) {
        // The search of this text runs. Show its answer, whatever the last word is.
        this.following = false;
        return;
      }
      this.typed = text;
      void this.run(text);
      return;
    }
    const entry = this.at(index, version);
    if (entry === undefined || this.listed === undefined) {
      return;
    }
    this.selected = index;
    this.remember();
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
    this.remember(query);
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

/** The failures and the notes of *sides*. The last failure has the button that searches again. */
function noticesOf(sides: readonly SideResults[]): Notice[] {
  const notices: Notice[] = [];
  for (const { failed, note } of sides) {
    if (failed !== undefined) {
      notices.push({ text: failed, level: "error" });
    }
    if (note !== undefined) {
      notices.push({ text: note, level: "warn" });
    }
  }
  const last = notices.filter((notice) => notice.level === "error").at(-1);
  if (last !== undefined) {
    last.action = "retry";
  }
  return notices;
}

/** *notices* after a build that left no index. The reason it *failed* takes the place of the one before. */
function afterBuild(notices: readonly Notice[], failed: string | undefined): Notice[] {
  return notices.map((each) =>
    each.action === "build" && failed !== undefined ? { ...each, text: failed } : each,
  );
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
