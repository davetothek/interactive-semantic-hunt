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
  startLine: number;
  endLine: number;
  kind: string;
  symbol: string;
  /** One line that says what the chunk holds. Only an entry of `_meta` has it. */
  summary?: string;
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

/**
 * Read one entry of `_meta.entries`, or return undefined for an entry
 * that is not a result of lines. A chunk of a slide or a page has no
 * line to open, and the lines of the text leave it out too.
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
    location?.kind !== "lines" ||
    typeof location.start !== "number" ||
    typeof location.end !== "number"
  ) {
    return undefined;
  }
  const result: Result = {
    score: typeof read.score === "number" ? read.score : 0,
    path: read.path,
    startLine: location.start,
    endLine: location.end,
    kind: read.kind,
    symbol: read.symbol,
  };
  if (typeof read.summary === "string" && read.summary !== "") {
    result.summary = read.summary;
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
