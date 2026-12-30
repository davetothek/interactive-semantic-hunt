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

/** Each address the view gave to the browser, and whether the browser opens. */
export const browsed: string[] = [];
export const browser = { opens: true };

/** Each command the view ran, with its arguments. */
export const executed: Array<{ command: string; args: unknown[] }> = [];

/** The answer of each next warning with buttons, as a person picks one. */
export const warningAnswers: Array<string | undefined> = [];

export class ThemeIcon {
  constructor(readonly id: string) {}
}

/** A quick pick that a test drives: it fires each event as a person would. */
export class FakeQuickPick<T> {
  items: T[] = [];
  selectedItems: T[] = [];
  placeholder = "";
  ignoreFocusOut = false;
  shown = false;
  disposed = false;
  private accepted: Array<() => void> = [];
  private hidden: Array<() => void> = [];
  private pressed: Array<(event: { item: T; button: unknown }) => unknown> = [];

  onDidAccept(listener: () => void): void {
    this.accepted.push(listener);
  }

  onDidHide(listener: () => void): void {
    this.hidden.push(listener);
  }

  onDidTriggerItemButton(listener: (event: { item: T; button: unknown }) => unknown): void {
    this.pressed.push(listener);
  }

  show(): void {
    this.shown = true;
  }

  hide(): void {
    if (!this.shown) {
      return;
    }
    this.shown = false;
    for (const listener of this.hidden) {
      listener();
    }
  }

  dispose(): void {
    this.disposed = true;
  }

  /** Choose *item* with Enter. */
  accept(item: T): void {
    this.selectedItems = [item];
    for (const listener of this.accepted) {
      listener();
    }
  }

  /** Press the button *index* of *item*. */
  async press(item: T, index: number): Promise<void> {
    const button = (item as { buttons?: unknown[] }).buttons?.[index];
    for (const listener of this.pressed) {
      await listener({ item, button });
    }
  }
}

/** Each document a view showed, with its options. */
export const documents: Array<{ uri: unknown; options: unknown }> = [];

/** Each quick pick the view made, the last one last. */
export const quickPicks: Array<FakeQuickPick<unknown>> = [];

export class ThemeColor {
  constructor(readonly id: string) {}
}

export enum OverviewRulerLane {
  Left = 1,
}

export enum ViewColumn {
  Active = -1,
  Beside = -2,
  One = 1,
}

export enum TextEditorRevealType {
  InCenter = 2,
  AtTop = 3,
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
  parse: (address: string) => ({ toString: () => address }),
};

export const window = {
  createTextEditorDecorationType: () => ({ dispose: () => undefined }),
  showWarningMessage: async (message: string, ...rest: unknown[]) => {
    shown.push(message);
    // A warning with buttons waits for the answer of a person.
    return rest.some((item) => typeof item === "string") ? warningAnswers.shift() : undefined;
  },
  showInformationMessage: async (message: string) => {
    shown.push(message);
    return undefined;
  },
  showQuickPick: async () => undefined,
  createQuickPick: () => {
    const pick = new FakeQuickPick<unknown>();
    quickPicks.push(pick);
    return pick;
  },
  showTextDocument: async (uri: unknown, options: unknown) => {
    documents.push({ uri, options });
    return { setDecorations: () => undefined, revealRange: () => undefined };
  },
  setStatusBarMessage: (message: string) => {
    shown.push(message);
  },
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
  openExternal: async (uri: unknown) => {
    browsed.push(String(uri));
    return browser.opens;
  },
};
