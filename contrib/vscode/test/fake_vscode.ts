// A stand-in for the `vscode` module, for the tests of the Chat view.
//
// The view runs in the extension host, where VS Code gives it the
// `vscode` module. A test runs in plain Node, so `vscode_stub` points
// each `require("vscode")` here. It holds only what the view calls, and
// records what the view shows.

/** Each message the view showed to the person. */
export const shown: string[] = [];

/** Each text the view put on the clipboard. */
export const clipboard: string[] = [];

/** Each command the view ran, with its arguments. */
export const executed: Array<{ command: string; args: unknown[] }> = [];

export class ThemeColor {
  constructor(readonly id: string) {}
}

export enum OverviewRulerLane {
  Left = 1,
}

export enum ViewColumn {
  One = 1,
}

export enum TextEditorRevealType {
  InCenter = 2,
}

export enum QuickPickItemKind {
  Separator = -1,
}

export class Position {
  constructor(
    readonly line: number,
    readonly character: number,
  ) {}
}

export class Range {
  readonly start: Position;
  readonly end: Position;

  constructor(startOrLine: Position | number, startCharacter: Position | number, endLine?: number, endCharacter?: number) {
    if (startOrLine instanceof Position && startCharacter instanceof Position) {
      this.start = startOrLine;
      this.end = startCharacter;
    } else {
      this.start = new Position(Number(startOrLine), Number(startCharacter));
      this.end = new Position(endLine ?? 0, endCharacter ?? 0);
    }
  }
}

export const Uri = {
  file: (fsPath: string) => ({ fsPath }),
};

export const window = {
  createTextEditorDecorationType: () => ({ dispose: () => undefined }),
  showWarningMessage: async (message: string) => {
    shown.push(message);
    return undefined;
  },
  showInformationMessage: async (message: string) => {
    shown.push(message);
    return undefined;
  },
  showQuickPick: async () => undefined,
  showTextDocument: async () => ({
    setDecorations: () => undefined,
    revealRange: () => undefined,
  }),
};

export const commands = {
  executeCommand: async (command: string, ...args: unknown[]) => {
    executed.push({ command, args });
    // The Markdown renderer of VS Code, as plain as a test needs it.
    return command === "markdown.api.render" ? `<p>${String(args[0])}</p>` : undefined;
  },
};

export const env = {
  clipboard: {
    writeText: async (text: string) => {
      clipboard.push(text);
    },
  },
};
