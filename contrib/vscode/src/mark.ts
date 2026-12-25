// The mark on the lines of a result that opened.
//
// One mark exists in the window. It stays until the next result opens,
// until its document changes, or until its document closes. A decoration
// belongs to an editor instance, so the mark is set again each time the
// visible editors change. This module holds the state and the rules,
// and it touches no editor: `MarkHost` is the part that does.

/** Which side a marked result came from. The bar of the mark has its color. */
export type MarkSide = "local" | "remote";

/** What the mark needs of an editor and of the decorations. */
export interface MarkHost<Editor> {
  /** The editors in view now. */
  visible(): readonly Editor[];
  /** The identity of the document of *editor*, equal for equal documents. */
  document(editor: Editor): string;
  /** How many lines the document of *editor* holds. */
  lineCount(editor: Editor): number;
  /**
   * Decorate lines *first* to *last* of *editor*, 0-based and inclusive,
   * with the mark of *side*. With no lines, remove the mark of *side*.
   */
  decorate(editor: Editor, side: MarkSide, lines: [number, number] | undefined): void;
}

/**
 * The 0-based lines that a result of lines *start* to *end*, 1-based
 * and inclusive, marks in a document of *lineCount* lines. A file that
 * is shorter than the index says stops the mark at its last line.
 */
export function markLines(start: number, end: number, lineCount: number): [number, number] {
  const last = Math.max(Math.min(Math.max(start, end) - 1, lineCount - 1), 0);
  return [Math.min(start - 1, last), last];
}

/**
 * The color of the bar in the gutter, by side and by kind of theme. An
 * image cannot read a theme color, so these are the accents of the
 * palettes Paper and Ink of ish: orange for this machine, teal for a
 * server.
 */
export const BAR_COLORS: Record<MarkSide, { light: string; dark: string }> = {
  local: { light: "#b4460a", dark: "#f0894a" },
  remote: { light: "#0b6e7f", dark: "#4fb8c9" },
};

/** The bar as an SVG image, as the address a decoration takes. */
export function barImage(color: string): string {
  const svg =
    "<svg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 4 16' preserveAspectRatio='none'>" +
    `<rect width='4' height='16' fill='${color}'/></svg>`;
  return `data:image/svg+xml;utf8,${encodeURIComponent(svg)}`;
}

/** The one mark of the window. */
export class Marker<Editor> {
  private current: { document: string; start: number; end: number; side: MarkSide } | undefined;

  constructor(private readonly host: MarkHost<Editor>) {}

  /** Whether a mark stands. */
  get shown(): boolean {
    return this.current !== undefined;
  }

  /**
   * Mark lines *start* to *end*, 1-based, of the document of *editor*,
   * and remove the mark of the result before.
   */
  show(editor: Editor, start: number, end: number, side: MarkSide): void {
    this.current = { document: this.host.document(editor), start, end, side };
    this.apply();
  }

  /** Set the mark again on each editor in view. Call it when the editors change. */
  apply(): void {
    const current = this.current;
    for (const editor of this.host.visible()) {
      const here = current !== undefined && this.host.document(editor) === current.document;
      for (const side of ["local", "remote"] as const) {
        const lines =
          here && current.side === side
            ? markLines(current.start, current.end, this.host.lineCount(editor))
            : undefined;
        this.host.decorate(editor, side, lines);
      }
    }
  }

  /** Remove the mark when *document* is the document it marks. */
  forget(document: string): void {
    if (this.current?.document === document) {
      this.current = undefined;
      this.apply();
    }
  }
}
