// Show a source in the editors of VS Code.
//
// The picker, the Search view, and the Chat view preview and open a
// source through these functions, so it opens the same way from each. A
// source of this machine opens its file. A source of the server opens a
// private copy, because its path names no file here.

import * as path from "node:path";

import * as vscode from "vscode";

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
}

function placeOfCopy(copy: Copy): Place {
  return { uri: vscode.Uri.file(copy.file), lines: { first: copy.first, last: copy.last } };
}

/**
 * The file of a source of this machine. A page or a slide has no lines,
 * and the file opens with no selection.
 */
function placeHere({ root, source }: Listed): Place {
  const uri = vscode.Uri.file(path.resolve(root, source.path));
  return source.startLine === undefined
    ? { uri }
    : { uri, lines: { first: source.startLine, last: source.endLine ?? source.startLine } };
}

/** The place to preview, or undefined when a newer preview took its turn. */
async function placeToLook(listed: Listed, { copies }: OpenHost): Promise<Place | undefined> {
  if (!listed.onServer) {
    return placeHere(listed);
  }
  const copy = await copies.look(listed.root, listed.source, listed.query);
  if (copy === undefined) {
    return undefined;
  }
  if (copy.note !== "") {
    vscode.window.setStatusBarMessage(`ish: ${copy.note}`, 4000);
  }
  return placeOfCopy(copy);
}

/** The place to open. Say in the status bar that the server is asked. */
async function placeToOpen(listed: Listed, { copies }: OpenHost): Promise<Place> {
  if (!listed.onServer) {
    return placeHere(listed);
  }
  const asked = copies.want(listed.root, listed.source, listed.query);
  vscode.window.setStatusBarMessage(`ish: reading ${listed.source.path} from the server`, asked);
  const copy = await asked;
  if (copy.note !== "") {
    void vscode.window.showInformationMessage(`ish: ${copy.note}`);
  }
  return placeOfCopy(copy);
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
 * this machine with no lines shows nothing, and so does one that
 * *current* says is no longer the highlighted one. Say in the status bar
 * why a source does not show.
 */
export async function previewSource(
  listed: Listed,
  host: OpenHost,
  current: () => boolean,
  selected = false,
): Promise<boolean> {
  try {
    const place = await placeToLook(listed, host);
    if (place?.lines === undefined || !current()) {
      return false;
    }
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
 * Open a source for editing in *column*, with the cursor at its head.
 * Mark its lines until the next source opens or the file changes, and
 * leave no selection that a key would replace. Say in a warning why a
 * source does not open.
 */
export async function openSource(
  listed: Listed,
  host: OpenHost,
  column: vscode.ViewColumn = vscode.ViewColumn.Active,
): Promise<void> {
  const options = { preview: false, viewColumn: column };
  try {
    const { uri, lines } = await placeToOpen(listed, host);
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

/** Copy the place of *result*, or of none, and say so in the status bar. */
export function copyResult(result: Result | undefined): void {
  if (result === undefined) {
    vscode.window.setStatusBarMessage("ish: no result to copy", 2000);
    return;
  }
  void vscode.env.clipboard.writeText(locator(result)).then(() => {
    vscode.window.setStatusBarMessage(`ish: copied ${locator(result)}`, 2000);
  });
}
