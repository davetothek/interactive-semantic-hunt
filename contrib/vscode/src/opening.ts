// Show a source in the editors of VS Code.
//
// The picker, the Search view, and the Chat view preview and open a
// source through these functions, so it opens the same way from each. A
// source of this machine opens its file. A source of the server opens a
// private copy, because its path names no file here. A source whose
// original is a web page opens that page in the browser, and its preview
// shows the text that ish read.

import * as path from "node:path";

import * as vscode from "vscode";

import { Latest } from "./find";
import type { EditorMarks } from "./markEditors";
import { locator } from "./pick";
import type { Result } from "./results";
import type { Copy, ServerSources, Source } from "./serverSource";

/** One source as a list shows it: its tree, its side, and the query that found it. */
export interface Listed {
  root: string;
  source: Source;
  onServer: boolean;
  query: string;
}

/** What a view opens a source with. */
export interface OpenHost {
  /** The one mark of the window. */
  marks(): EditorMarks | undefined;
  /** What gives the copy of a source of the server. */
  copies: Pick<ServerSources, "look" | "want">;
}

/** The file to show, and the lines of the source in it when it has any. */
interface Place {
  uri: vscode.Uri;
  lines?: { first: number; last: number };
  /** Why a copy holds the source alone, or an empty text. */
  note: string;
  /** The web page that opens in place of the file. */
  page?: string;
}

/** Which open is the newest one. The window has one, whatever view asks. */
const opens = new Latest();

/** The file that the last preview showed. */
let previewed: string | undefined;

/** The file of the active editor, or undefined when there is none. */
function activeFile(): string | undefined {
  return vscode.window.activeTextEditor?.document.uri.toString();
}

/**
 * Return what says whether the person went to another file since this
 * call. A preview changes the active editor too, and that does not count.
 */
function watchMove(): () => boolean {
  const before = activeFile();
  return () => {
    const now = activeFile();
    return now !== before && now !== previewed;
  };
}

function placeOfCopy(copy: Copy): Place {
  return {
    uri: vscode.Uri.file(copy.file),
    lines: { first: copy.first, last: copy.last },
    note: copy.note,
    page: copy.page,
  };
}

/**
 * The file of a source of this machine. A page or a slide has no lines,
 * and the file opens with no selection.
 */
function placeHere({ root, source }: Listed): Place {
  const uri = vscode.Uri.file(path.resolve(root, source.path));
  return source.startLine === undefined
    ? { uri, note: "" }
    : {
        uri,
        lines: { first: source.startLine, last: source.endLine ?? source.startLine },
        note: "",
      };
}

/** The place to preview, or undefined when a newer preview took its turn. */
async function placeToLook(listed: Listed, { copies }: OpenHost): Promise<Place | undefined> {
  if (!listed.onServer) {
    return placeHere(listed);
  }
  const copy = await copies.look(listed.root, listed.source, listed.query);
  return copy === undefined ? undefined : placeOfCopy(copy);
}

/** The place to open. Say in the status bar that the server is asked. */
async function placeToOpen(listed: Listed, { copies }: OpenHost): Promise<Place> {
  if (!listed.onServer) {
    return placeHere(listed);
  }
  const asked = copies.want(listed.root, listed.source, listed.query);
  vscode.window.setStatusBarMessage(`ish: reading ${listed.source.path} from the server`, asked);
  return placeOfCopy(await asked);
}

/**
 * Show *lines* of *uri* in the center of an editor, with the cursor at
 * the first one or, with *selected*, with the lines selected.
 */
async function showLines(
  uri: vscode.Uri,
  { first, last }: { first: number; last: number },
  options: vscode.TextDocumentShowOptions,
  selected = false,
): Promise<vscode.TextEditor> {
  // From the head of the first line to the head of the line after the
  // last. VS Code clamps a line past the end.
  const range = new vscode.Range(first - 1, 0, last, 0);
  const editor = await vscode.window.showTextDocument(uri, {
    ...options,
    selection: selected ? range : new vscode.Range(range.start, range.start),
  });
  editor.revealRange(range, vscode.TextEditorRevealType.InCenter);
  return editor;
}

/**
 * Preview a source without taking the focus. Return whether an editor
 * shows it.
 *
 * The index stores where a chunk is, never what it says, so the file is
 * read fresh, and the next preview takes the same editor. Mark the lines
 * in the overview ruler or, with *selected*, select them. A source of
 * this machine with no lines shows nothing. So does one that *current*
 * says is no longer the highlighted one, and one that arrives after the
 * person went to another file. Say in the status bar why a source does
 * not show.
 */
export async function previewSource(
  listed: Listed,
  host: OpenHost,
  current: () => boolean,
  selected = false,
): Promise<boolean> {
  const moved = watchMove();
  try {
    const place = await placeToLook(listed, host);
    if (place?.lines === undefined || !current() || moved()) {
      return false;
    }
    if (place.note !== "") {
      vscode.window.setStatusBarMessage(`ish: ${place.note}`, 4000);
    }
    previewed = place.uri.toString();
    const options = { preview: true, preserveFocus: true, viewColumn: vscode.ViewColumn.Active };
    const editor = await showLines(place.uri, place.lines, options, selected);
    if (!selected && current()) {
      host.marks()?.show(editor, place.lines.first, place.lines.last, !listed.onServer);
    }
    return true;
  } catch (error) {
    if (current()) {
      vscode.window.setStatusBarMessage(`ish: cannot show ${listed.source.path}: ${reason(error)}`, 4000);
    }
    return false;
  }
}

/**
 * Open the web page *address* in the browser of the person. VS Code asks the
 * person first for a site that it does not trust. Show the address when no
 * page opens, so that the person can use it.
 */
async function openPage(address: string): Promise<void> {
  if (!(await vscode.env.openExternal(vscode.Uri.parse(address)))) {
    void vscode.window.showInformationMessage(`ish: the page did not open. Its address is ${address}`);
  }
}

/**
 * Open a source for editing in *column*, with the cursor at its head.
 * Mark its lines until the next source opens or the file changes, and
 * leave no selection that a key would replace. Say in a warning why a
 * source does not open. A source whose original is a web page opens in the
 * browser, and no server is asked for its text.
 *
 * A source of the server takes a moment to arrive. It opens nothing when
 * a newer open started, or when the person went to another file.
 */
export async function openSource(
  listed: Listed,
  host: OpenHost,
  column: vscode.ViewColumn = vscode.ViewColumn.Active,
): Promise<void> {
  const options = { preview: false, viewColumn: column };
  const current = opens.next();
  const moved = watchMove();
  try {
    if (listed.source.page !== undefined) {
      await openPage(listed.source.page);
      return;
    }
    const { uri, lines, note, page } = await placeToOpen(listed, host);
    if (!current()) {
      return;
    }
    if (moved()) {
      const why = "you went to another file before it arrived";
      vscode.window.setStatusBarMessage(`ish: did not open ${listed.source.path}: ${why}`, 4000);
      return;
    }
    if (page !== undefined) {
      await openPage(page);
      return;
    }
    if (note !== "") {
      void vscode.window.showInformationMessage(`ish: ${note}`);
    }
    if (lines === undefined) {
      // A page or a slide has no lines to mark. The system opens it.
      await vscode.commands.executeCommand("vscode.open", uri, options);
      return;
    }
    const editor = await showLines(uri, lines, options);
    host.marks()?.show(editor, lines.first, lines.last, !listed.onServer);
  } catch (error) {
    void vscode.window.showWarningMessage(`ish: cannot open ${listed.source.path}: ${reason(error)}`);
  }
}

function reason(error: unknown): string {
  return error instanceof Error ? error.message : String(error);
}

/** Say in the status bar that *place* is copied. */
function sayInStatusBar(place: string): void {
  vscode.window.setStatusBarMessage(`ish: copied ${place}`, 2000);
}

/**
 * Copy the place of *source*, a result or a source of an answer, or of
 * none. Tell *say* the place. The picker has no page, so its message is
 * in the status bar.
 */
export function copyResult(
  source: Pick<Result, "path" | "startLine"> | undefined,
  say: (place: string) => void = sayInStatusBar,
): void {
  if (source === undefined) {
    vscode.window.setStatusBarMessage("ish: no result to copy", 2000);
    return;
  }
  const place = locator(source);
  void vscode.env.clipboard.writeText(place).then(() => say(place));
}
