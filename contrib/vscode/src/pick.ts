// The rows of the search picker, as data.
//
// Nothing here touches the editor, so each rule of a row is tested
// alone: the folder groups, the left cut of a long place, the parts of
// an item, the title, and the text a selection or a chat starts from.

import { iconFor, type Result } from "./results";

/** The characters of the description of a row, `file:line`, before it is cut. */
export const DESCRIPTION_CHARS = 40;

/** The characters of the folder of a separator, before it is cut. */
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

/** The parts of a path, with either separator the server writes. */
function partsOf(path: string): string[] {
  return path.split(/[\\/]/);
}

/** The folder of *path*, with forward slashes. A file at the top has the folder "". */
export function folderOf(path: string): string {
  return partsOf(path).slice(0, -1).join("/");
}

/** The name of the file of *path*. */
export function fileOf(path: string): string {
  return partsOf(path).at(-1) ?? path;
}

/** The results of one folder, in the order of their rank. */
export interface Group {
  folder: string;
  results: Result[];
}

/**
 * Group *results* by their folder.
 *
 * A folder takes the place of its best result, and the results inside
 * it keep their rank, so the first row is still the best match.
 */
export function groupByFolder(results: readonly Result[]): Group[] {
  const groups = new Map<string, Group>();
  for (const result of results) {
    const folder = folderOf(result.path);
    let group = groups.get(folder);
    if (group === undefined) {
      group = { folder, results: [] };
      groups.set(folder, group);
    }
    group.results.push(result);
  }
  return [...groups.values()];
}

/**
 * The label of the separator of *folder*. A file at the top of the tree
 * shows under the name of the tree, *tree*. With *onServer*, the label
 * says that the folder is on the server. A long folder is cut from the
 * left, so its last folders stay in view.
 */
export function folderLabel(folder: string, tree: string, onServer = false): string {
  const shown = cutLeft(folder === "" ? tree : folder, SEPARATOR_CHARS);
  return onServer ? `${shown} · server` : shown;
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
 * The label is the symbol, after the codicon of its kind. A section
 * names the path of its headings, so its label is the last heading,
 * and its detail is the whole path. Any other result shows the line
 * the server gives of what it holds, else its kind.
 */
export function rowOf(result: Result): Row {
  const headings = result.symbol.split(" > ");
  const label = headings.at(-1) ?? result.symbol;
  const detail =
    headings.length > 1 ? headings.join(HEADING_MARK) : (result.summary ?? result.kind);
  return {
    label: `$(${iconFor(result.kind)}) ${label}`,
    description: cutLeft(`${fileOf(result.path)}:${result.startLine}`, DESCRIPTION_CHARS),
    detail,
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

/** `path:line`, the way an editor and a terminal open a place. */
export function locator(result: Result): string {
  return `${result.path}:${result.startLine}`;
}

/**
 * The start of a question about *result*, for the Chat view to hold
 * until the person finishes it. A chat searches the tree for itself, so
 * the question names the place and the symbol in words.
 */
export function chatDraft(result: Result): string {
  const name = result.symbol.split(" > ").at(-1) ?? result.symbol;
  return `About ${name} in ${result.path}:${result.startLine}-${result.endLine}: `;
}
