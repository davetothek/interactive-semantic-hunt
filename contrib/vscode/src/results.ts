// Read a result line the server prints in the plain shape.
//
// `[0.71] src/app.py:14-31  function  parse_config` carries the score,
// the path, the line range, the kind, and the symbol. The path is
// relative to the tree the server was started in when it can be, and
// absolute when the file lies outside it.

export interface Result {
  score: number;
  /** The path as printed, relative to the server's tree or absolute. */
  path: string;
  /** The first and last line, 1-based. A page, a slide, a section, or a block of cells has none. */
  startLine?: number;
  endLine?: number;
  /** Where a result without lines sits, as the server gives it: `page 3`, `slide 2`. */
  place?: string;
  /**
   * The lines that name a result without lines to the server. They are no
   * lines of its file. A server of ish 0.30.0 or older sends none.
   */
  lines?: [number, number];
  kind: string;
  symbol: string;
  /** One line that says what the chunk holds. Only an entry of `_meta` has it. */
  summary?: string;
  /** The type of the file, such as `code` or `doc`. Only an entry of `_meta` has it. */
  type?: string;
  /** Whom the text comes from and its license, when its source asks for a credit. */
  credit?: string;
  /** The address of the web page that is the original, which opens in the browser. */
  page?: string;
}

/**
 * The address in *value*, or undefined for one that no browser gets. ish sends
 * the address of a web page alone. An ish that sends none gives undefined.
 */
export function pageOf(value: unknown): string | undefined {
  return typeof value === "string" && /^https?:\/\/[^\s/]\S*$/i.test(value) ? value : undefined;
}

/** The line of *credit*, as every front end of ish writes it. */
export function creditLine(credit: string): string {
  return `Credit: ${credit}`;
}

// The path is greedy and may hold colons, so the range that follows
// it is anchored by the two spaces the format puts after it.
const LINE = /^\[(\d+(?:\.\d+)?)\] (.+):(\d+)-(\d+) {2}(\S+) {2}(.*)$/;

/** Read one line, or return undefined for a line that is not a result. */
export function parseResult(line: string): Result | undefined {
  const match = LINE.exec(line);
  if (match === null) {
    return undefined;
  }
  return {
    score: Number(match[1]),
    path: match[2],
    startLine: Number(match[3]),
    endLine: Number(match[4]),
    kind: match[5],
    symbol: match[6],
  };
}

/** Read every result line and drop the rest. */
export function parseResults(lines: readonly string[]): Result[] {
  const results: Result[] = [];
  for (const line of lines) {
    const result = parseResult(line);
    if (result !== undefined) {
      results.push(result);
    }
  }
  return results;
}

/** The text of a number or a range of numbers: `3`, or `3–5`. */
function span(start: unknown, end: unknown): string {
  return start === end || typeof end !== "number" ? String(start) : `${start}–${end}`;
}

/**
 * The place of a result that has no lines, as the server gives it, or
 * undefined for a location that holds nothing to show. The client
 * invents no line for a page or a slide.
 */
export function placeOf(location: Record<string, unknown>): string | undefined {
  switch (location.kind) {
    case "page":
    case "slide":
      return typeof location.start === "number"
        ? `${location.kind}${location.end === location.start ? "" : "s"} ${span(location.start, location.end)}`
        : undefined;
    case "section":
      return typeof location.number === "string" && location.number !== ""
        ? `section ${location.number}`
        : undefined;
    case "cells":
      return typeof location.sheet === "string" && typeof location.cells === "string"
        ? `${location.sheet}!${location.cells}`
        : undefined;
    default:
      return undefined;
  }
}

/** Where a source sits, as the lines that `open_source` finds it by. */
export type Where = Pick<Result, "startLine" | "endLine" | "lines">;

/**
 * The lines of *entry*, a result or a source of an answer: its own, or
 * those beside a place that has none.
 */
export function whereOf(entry: Record<string, unknown>): Where {
  const location = entry.location as Record<string, unknown> | null | undefined;
  if (location?.kind === "lines") {
    return typeof location.start === "number" && typeof location.end === "number"
      ? { startLine: location.start, endLine: location.end }
      : {};
  }
  const lines = entry.lines;
  return Array.isArray(lines) && typeof lines[0] === "number" && typeof lines[1] === "number"
    ? { lines: [lines[0], lines[1]] }
    : {};
}

/**
 * Read one entry of `_meta.entries`, or return undefined for an entry
 * that is not a result. A result of lines has its lines. A page, a
 * slide, a section, or a block of cells has the place the server gives.
 */
export function parseEntry(entry: unknown): Result | undefined {
  if (typeof entry !== "object" || entry === null) {
    return undefined;
  }
  const read = entry as Record<string, unknown>;
  const location = read.location as Record<string, unknown> | undefined;
  if (
    typeof read.path !== "string" ||
    typeof read.kind !== "string" ||
    typeof read.symbol !== "string" ||
    typeof location !== "object" ||
    location === null
  ) {
    return undefined;
  }
  const result: Result = {
    score: typeof read.score === "number" ? read.score : 0,
    path: read.path,
    kind: read.kind,
    symbol: read.symbol,
    ...whereOf(read),
  };
  if (location.kind === "lines") {
    if (result.startLine === undefined) {
      return undefined;
    }
  } else {
    const place = placeOf(location);
    if (place === undefined) {
      return undefined;
    }
    result.place = place;
  }
  if (typeof read.type === "string" && read.type !== "") {
    result.type = read.type;
  }
  if (typeof read.summary === "string" && read.summary !== "") {
    result.summary = read.summary;
  }
  if (typeof read.credit === "string" && read.credit !== "") {
    result.credit = read.credit;
  }
  const page = pageOf(read.page);
  if (page !== undefined) {
    result.page = page;
  }
  return result;
}

/**
 * The results of one reply of `search_code`. Read the entries when the
 * server sends them, and the result lines otherwise: an older server,
 * or `ish remote mcp`, sends no entries.
 */
export function resultsOf(found: {
  lines: readonly string[];
  entries?: readonly unknown[];
}): Result[] {
  if (found.entries === undefined) {
    return parseResults(found.lines);
  }
  return found.entries
    .map(parseEntry)
    .filter((result): result is Result => result !== undefined);
}

/**
 * The lines of a place as a person reads them: `41–118`, or `41` for
 * one line. The picker and the Chat view both use it.
 */
export function lineSpan(start: number, end?: number): string {
  return end === undefined || end === start ? `${start}` : `${start}–${end}`;
}

/** The codicon that stands for a chunk kind in the list. */
export function iconFor(kind: string): string {
  switch (kind) {
    case "class":
      return "symbol-class";
    case "function":
    case "async_function":
    case "method":
    case "async_method":
      return "symbol-method";
    case "section":
    case "document":
      return "book";
    default:
      return "symbol-misc";
  }
}

/**
 * Make the function that keeps each note of one picker session once.
 *
 * A search runs at each keystroke, and each gives the note again. The
 * function returns only the notes it has not seen, so the picker shows
 * a note one time.
 */
export function noteOnce(): (notes: readonly string[]) => string[] {
  const told = new Set<string>();
  return (notes) => {
    const fresh = notes.filter((note) => !told.has(note));
    for (const note of fresh) {
      told.add(note);
    }
    return fresh;
  };
}
