// The rows of the search picker, as data.
//
// Nothing here touches the editor, so each rule of a row is tested
// alone: the file groups, the left cut of a long place, the parts of
// an item, the title, and the text a selection or a chat starts from.

import { iconFor, lineSpan, type Result } from "./results";

/** The characters of the path of a separator, before it is cut. */
export const SEPARATOR_CHARS = 60;

/** The characters of a selection that start a search. A query is a phrase, not a file. */
export const SEED_CHARS = 200;

/** The separator between the levels of a heading path, as an answer writes it. */
const HEADING_MARK = " › ";

/**
 * Return *text* in at most *width* characters, cut from the left with `…`.
 *
 * A place keeps its file name and line, the part a reader looks for.
 * Cut at a folder where one falls inside the kept part: `…/deep/mod.py:1`.
 * This is the rule of `cut_left` in `ish.interfaces.format`, which
 * counts the cells of a terminal. A row of VS Code counts characters.
 */
export function cutLeft(text: string, width: number): string {
  const chars = Array.from(text);
  if (chars.length <= width) {
    return text;
  }
  if (width <= 1) {
    return "…".slice(0, Math.max(0, width));
  }
  let kept = chars.slice(chars.length - (width - 1)).join("");
  const slash = kept.indexOf("/");
  if (slash > 0 && slash < kept.length - 1) {
    kept = kept.slice(slash);
  }
  return `…${kept}`;
}

/** The name of the file of *path*, with either separator the server writes. */
export function fileOf(path: string): string {
  return path.split(/[\\/]/).at(-1) ?? path;
}

/** The results of one file, in the order of their rank. */
export interface Group {
  path: string;
  results: Result[];
}

/**
 * Group *results* by their file.
 *
 * A file takes the place of its best result, and the results inside
 * it keep their rank, so the first row is still the best match.
 */
export function groupByFile(results: readonly Result[]): Group[] {
  const groups = new Map<string, Group>();
  for (const result of results) {
    let group = groups.get(result.path);
    if (group === undefined) {
      group = { path: result.path, results: [] };
      groups.set(result.path, group);
    }
    group.results.push(result);
  }
  return [...groups.values()];
}

/**
 * The label of the separator of the file *path*. A long path is cut
 * from the left, so its file name stays in view. With *onServer*, the
 * label says that the file is on the server.
 */
export function fileLabel(path: string, onServer = false): string {
  const shown = cutLeft(path, SEPARATOR_CHARS);
  return onServer ? `${shown} · server` : shown;
}

/**
 * The lines of *result* as a row shows them: `41–118`, or `41` for one
 * line. A result with no lines shows the place the server gives, such
 * as `page 3`. Return "" when it has neither.
 */
export function linesOf(result: Result): string {
  if (result.startLine === undefined) {
    return result.place ?? "";
  }
  return lineSpan(result.startLine, result.endLine);
}

/** What one row shows. The score stays out: the order says it. */
export interface Row {
  label: string;
  description: string;
  detail: string;
}

/**
 * The parts of the row of *result*.
 *
 * The label is the symbol, after the codicon of its kind. The
 * description is its lines, because the separator above the row names
 * the file. The detail is the kind as a word. A section adds the path
 * of its headings, and any other result adds the line the server gives
 * of what it holds.
 */
export function rowOf(result: Result): Row {
  const headings = result.symbol.split(" > ");
  const label = headings.at(-1) ?? result.symbol;
  const more = headings.length > 1 ? headings.join(HEADING_MARK) : result.summary;
  return {
    label: `$(${iconFor(result.kind)}) ${label}`,
    description: linesOf(result),
    detail: more === undefined || more === "" ? result.kind : `${result.kind} · ${more}`,
  };
}

/** *count* with the separators of thousands, and *noun* in the plural it needs. */
export function counted(count: number, noun: string): string {
  return `${count.toLocaleString("en-US")} ${noun}${count === 1 ? "" : "s"}`;
}

/** The name of the side a search reads. */
export function sideName(side: { local: boolean; remote: boolean }): string {
  if (side.local && side.remote) {
    return "this machine and the server";
  }
  return side.remote ? "the server" : "this machine";
}

/**
 * The title of the picker: the tree, the side, and after a search the
 * count of the results and the time it took.
 */
export function pickerTitle(
  tree: string,
  side: string,
  found?: { count: number; ms: number },
): string {
  const parts = [`ish: ${tree}`, side];
  if (found !== undefined) {
    parts.push(counted(found.count, "result"), `${Math.round(found.ms)} ms`);
  }
  return parts.join(" · ");
}

/**
 * The query a selection starts: its words on one line, at most
 * `SEED_CHARS` long, cut at a word. An empty selection starts none.
 */
export function selectionSeed(text: string): string {
  const words = text.replace(/\s+/g, " ").trim();
  if (words.length <= SEED_CHARS) {
    return words;
  }
  const cut = words.slice(0, SEED_CHARS);
  const space = cut.lastIndexOf(" ");
  return space > 0 ? cut.slice(0, space) : cut;
}

/**
 * `path:line`, the way an editor and a terminal open a place. A result
 * with no lines has its path alone.
 */
export function locator(result: Pick<Result, "path" | "startLine">): string {
  return result.startLine === undefined ? result.path : `${result.path}:${result.startLine}`;
}

/**
 * The start of a question about *result*, for the Chat view to hold
 * until the person finishes it. A chat searches the tree for itself, so
 * the question names the place and the symbol in words.
 */
export function chatDraft(result: Result): string {
  const name = result.symbol.split(" > ").at(-1) ?? result.symbol;
  if (result.startLine === undefined) {
    return `About ${name} in ${result.path}${result.place ? ` (${result.place})` : ""}: `;
  }
  return `About ${name} in ${result.path}:${result.startLine}-${result.endLine ?? result.startLine}: `;
}
