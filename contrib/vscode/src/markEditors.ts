// The mark of an opened result, drawn in the editors of VS Code.
//
// `Marker` of `mark.ts` decides what is marked and when. This module
// gives it the editors and the decorations, and listens for the events
// that move or end the mark.

import * as vscode from "vscode";

import { BAR_COLORS, barImage, type MarkHost, Marker, type MarkSide } from "./mark";

/** The decoration of one side: a tint of the theme, and a bar in the gutter. */
function typeOf(side: MarkSide): vscode.TextEditorDecorationType {
  return vscode.window.createTextEditorDecorationType({
    isWholeLine: true,
    backgroundColor: new vscode.ThemeColor("editor.rangeHighlightBackground"),
    overviewRulerColor: new vscode.ThemeColor("editorOverviewRuler.rangeHighlightForeground"),
    overviewRulerLane: vscode.OverviewRulerLane.Center,
    gutterIconSize: "contain",
    light: { gutterIconPath: vscode.Uri.parse(barImage(BAR_COLORS[side].light)) },
    dark: { gutterIconPath: vscode.Uri.parse(barImage(BAR_COLORS[side].dark)) },
  });
}

/** The one mark of the window, and what ends it. Dispose it with the extension. */
export class EditorMarks implements vscode.Disposable {
  private readonly types: Record<MarkSide, vscode.TextEditorDecorationType> = {
    local: typeOf("local"),
    remote: typeOf("remote"),
  };
  private readonly marker: Marker<vscode.TextEditor>;
  private readonly listeners: vscode.Disposable[];

  constructor() {
    const host: MarkHost<vscode.TextEditor> = {
      visible: () => vscode.window.visibleTextEditors,
      document: (editor) => editor.document.uri.toString(),
      lineCount: (editor) => editor.document.lineCount,
      decorate: (editor, side, lines) =>
        editor.setDecorations(
          this.types[side],
          lines === undefined ? [] : [new vscode.Range(lines[0], 0, lines[1], 0)],
        ),
    };
    this.marker = new Marker(host);
    this.listeners = [
      // A decoration belongs to an editor instance, so a tab that comes
      // back gets the mark again.
      vscode.window.onDidChangeVisibleTextEditors(() => this.marker.apply()),
      vscode.workspace.onDidChangeTextDocument((event) => {
        if (event.contentChanges.length > 0) {
          this.marker.forget(event.document.uri.toString());
        }
      }),
      vscode.workspace.onDidCloseTextDocument((document) =>
        this.marker.forget(document.uri.toString()),
      ),
    ];
  }

  /** Mark lines *start* to *end*, 1-based, of *editor*, and unmark the result before. */
  show(editor: vscode.TextEditor, start: number, end: number, local: boolean): void {
    this.marker.show(editor, start, end, local ? "local" : "remote");
  }

  dispose(): void {
    for (const listener of this.listeners) {
      listener.dispose();
    }
    this.types.local.dispose();
    this.types.remote.dispose();
  }
}
