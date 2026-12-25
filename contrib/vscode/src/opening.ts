// Show a result of a search in the editors of VS Code.
//
// The picker and the Search view open, preview, and copy a result
// through these functions, so a result opens the same way from each.

import * as path from "node:path";

import * as vscode from "vscode";

import type { EditorMarks } from "./markEditors";
import { locator } from "./pick";
import type { Result } from "./results";

/**
 * The file of *result*, and its lines when it has any. A page or a
 * slide has none, and the file opens with no selection.
 */
function locate(root: string, result: Result): { uri: vscode.Uri; range?: vscode.Range } {
  const uri = vscode.Uri.file(path.resolve(root, result.path));
  if (result.startLine === undefined) {
    return { uri };
  }
  // The whole chunk: from the head of its first line to the head of the
  // line after its last. VS Code clamps a line past the end.
  const range = new vscode.Range(result.startLine - 1, 0, result.endLine ?? result.startLine, 0);
  return { uri, range };
}

/**
 * Show the highlighted chunk without taking the focus, and with its
 * lines selected.
 *
 * The index stores where a chunk is, never what it says, so the file
 * is read fresh, as the TUI's preview pane reads it. A preview editor
 * is reused by the next one. A result with no lines shows nothing.
 */
export async function previewResult(root: string, result: Result): Promise<void> {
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

/**
 * Show a result beside a view that keeps the focus: the cursor at its
 * first line, and its lines marked in the overview ruler alone. Mark
 * nothing when *current* says that a newer preview started.
 */
export async function peekResult(
  root: string,
  result: Result,
  marks: EditorMarks | undefined,
  remote: boolean,
  current: () => boolean,
): Promise<void> {
  const { uri, range } = locate(root, result);
  if (range === undefined || result.startLine === undefined) {
    return;
  }
  const editor = await vscode.window.showTextDocument(uri, {
    selection: new vscode.Range(range.start, range.start),
    preview: true,
    preserveFocus: true,
    viewColumn: vscode.ViewColumn.Active,
  });
  if (current()) {
    editor.revealRange(range, vscode.TextEditorRevealType.InCenter);
    marks?.show(editor, result.startLine, result.endLine ?? result.startLine, !remote);
  }
}

/**
 * Open the chosen chunk for editing in *column*, with the cursor at its
 * head and its lines in the center. Mark its lines until the next
 * result opens or the file changes, and leave no selection that a key
 * would replace. *remote* says that the result is of the server.
 */
export async function openResult(
  root: string,
  result: Result,
  marks: EditorMarks | undefined,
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
