// The page of the Search view, and the rules of its rows, groups,
// facets, and keys.
//
// The rows and the words follow the picker of the terminal and the
// window of `ish gui`: a kind tag, a name, the lines, and a bar of the
// score, under a heading for each file. This module knows nothing of
// the editor, so it needs no window to test.

import { isFilterWord, KEYS, lastWord, offerPlace, takeCandidate } from "./completion";
import { escapeHtml } from "./html";
import { ASK_KEY, type BarKey, HELP_GROUPS, HELP_LABELS, keyBar, SEARCH_PLACEHOLDER } from "./keys";
import {
  barsHtml, contextAttribute, type KeyGroup, keyCard, PARTS_CSS, PARTS_SCRIPT, rowActions, TOAST_HTML,
} from "./parts";
import { linesOf } from "./pick";
import { creditLine, type Result } from "./results";
import { sentence, SIDE_CHOICES, THE_SERVER, THIS_MACHINE } from "./side";
import type { Mode } from "./source";
import { ACCENT_CSS } from "./style";
import { EDIT_KEYS, editingScript, MODE_HTML, PAGE_KEYS_SCRIPT, VIM_CSS } from "./vim";

/** The short tag of each kind, as `TEXT_TAGS` of `ish.interfaces.results` gives it. */
export const TEXT_TAGS: Record<string, string> = {
  function: "fn",
  async_function: "fn",
  method: "mth",
  async_method: "mth",
  class: "cls",
  struct: "cls",
  union: "cls",
  interface: "cls",
  enum: "enm",
  module: "mod",
  namespace: "mod",
  package: "mod",
  section: "sec",
  page: "sec",
  paragraph: "sec",
  table: "tbl",
  sheet: "tbl",
  slide: "sld",
  document: "doc",
  file: "doc",
  program: "prg",
  property: "prp",
  declaration: "dcl",
};

/** The tag of *kind*. A kind with no tag shows its first three letters. */
export function tagOf(kind: string): string {
  return TEXT_TAGS[kind] ?? kind.slice(0, 3);
}

/** The label of each built-in type in a facet, as `FACET_LABELS` of the window gives it. */
export const FACET_LABELS: Record<string, string> = {
  code: "Code",
  test: "Tests",
  doc: "Docs",
  config: "Config",
};

export function facetLabel(type: string): string {
  return FACET_LABELS[type] ?? type.charAt(0).toUpperCase() + type.slice(1);
}

/** One result of the list, and the side it came from. */
export interface Entry {
  result: Result;
  onServer: boolean;
}

/** Each type of *listing* with its count: the built-in ones first. */
export function facetsOf(listing: readonly Entry[]): Array<[string, number]> {
  const counts = new Map<string, number>();
  for (const { result } of listing) {
    if (result.type !== undefined) {
      counts.set(result.type, (counts.get(result.type) ?? 0) + 1);
    }
  }
  const builtIn = Object.keys(FACET_LABELS);
  const order = [...builtIn, ...[...counts.keys()].filter((name) => !builtIn.includes(name)).sort()];
  return order.filter((name) => counts.has(name)).map((name) => [name, counts.get(name) as number]);
}

/** The results of one file of one side, as indexes into the listing. */
export interface FileGroup {
  path: string;
  onServer: boolean;
  members: number[];
}

/**
 * The groups of *listing* that *facet* shows, "" for every type. A file
 * takes the place of its best result. Each side keeps its own groups,
 * because two indexes score on two scales.
 */
export function groupsOf(listing: readonly Entry[], facet = ""): FileGroup[] {
  const groups = new Map<string, FileGroup>();
  listing.forEach(({ result, onServer }, index) => {
    if (facet !== "" && result.type !== facet) {
      return;
    }
    const key = `${onServer}:${result.path}`;
    let group = groups.get(key);
    if (group === undefined) {
      group = { path: result.path, onServer, members: [] };
      groups.set(key, group);
    }
    group.members.push(index);
  });
  return [...groups.values()];
}

/** The indexes of the listing in the order the list shows them. */
export function orderOf(listing: readonly Entry[], facet = ""): number[] {
  return groupsOf(listing, facet).flatMap((group) => group.members);
}

/** The name of a row: the last heading of a section, or the symbol. */
export function shownName(result: Result): string {
  return result.symbol.split(" > ").at(-1) ?? result.symbol;
}

/** The bar of a score, from 0 to 1. The width is an attribute: the policy allows no inline style. */
function scoreHtml(score: number): string {
  const fill = Math.round(Math.max(0, Math.min(1, score)) * 100);
  return (
    `<svg class="score" viewBox="0 0 38 4" role="img" aria-label="Score ${score.toFixed(2)}">` +
    `<rect class="track" width="38" height="4" rx="2"/>` +
    `<rect class="fill" width="${(fill * 38) / 100}" height="4" rx="2"/></svg>`
  );
}

/** What the list needs beside its rows, for the buttons and the menu of a row. */
export interface ListState {
  /** The number of the list, which a command about a row of it names. */
  version: number;
  /** Whether the query of the list has a word to ask about. */
  asks: boolean;
}

function rowHtml(entry: Entry, index: number, selected: number, { version, asks }: ListState): string {
  const { result, onServer } = entry;
  const tag = tagOf(result.kind);
  const chosen = index === selected;
  const prose = tag === "sec" || tag === "sld" || tag === "doc" ? " prose" : "";
  // The whole name and what the chunk holds, for a row that is cut.
  const held = result.summary === undefined ? result.symbol : `${result.symbol} — ${result.summary}`;
  const about = [
    held,
    ...(result.credit === undefined ? [] : [creditLine(result.credit)]),
    ...(result.page === undefined ? [] : ["Enter opens the web page"]),
  ].join("\n");
  // The field keeps the focus and has a key for each button, so Tab passes them by.
  const actions = rowActions(
    asks ? ["openSide", "copyPlace", "askAbout"] : ["openSide", "copyPlace"], ` data-index="${index}"`, "",
  );
  const menu = contextAttribute({ ishView: "search", ishAsk: asks, index, version });
  return (
    `<div class="row${onServer ? " server" : ""}${chosen ? " selected" : ""}" id="r${index}" ` +
    `role="option" data-index="${index}" aria-selected="${chosen}" title="${escapeHtml(about)}"${menu}>` +
    `<span class="kind">${escapeHtml(tag)}</span>` +
    `<span class="name${prose}">${escapeHtml(shownName(result))}</span>` +
    `<span class="end">${actions}<span class="lines">${escapeHtml(linesOf(result))}</span></span>` +
    `${scoreHtml(result.score)}</div>`
  );
}

function headingHtml(group: FileGroup, id: string, mixed: boolean): string {
  const cut = Math.max(group.path.lastIndexOf("/"), group.path.lastIndexOf("\\")) + 1;
  const side = mixed && group.onServer ? '<span class="from">server</span>' : "";
  return (
    `<div class="group" id="${id}" title="${escapeHtml(group.path)}">` +
    `<span class="folder"><bdi>${escapeHtml(group.path.slice(0, cut))}</bdi></span>` +
    `<span class="file">${escapeHtml(group.path.slice(cut))}</span>${side}` +
    `<span class="count">${group.members.length}</span></div>`
  );
}

/** The list: a group for each file, with its rows. */
export function listHtml(
  listing: readonly Entry[],
  facet: string,
  selected: number,
  state: ListState = { version: 0, asks: false },
): string {
  const mixed = listing.some((entry) => entry.onServer) && listing.some((entry) => !entry.onServer);
  return groupsOf(listing, facet)
    .map((group, at) => {
      const rows = group.members.map((index) => rowHtml(listing[index], index, selected, state)).join("");
      return `<div role="group" aria-labelledby="g${at}">${headingHtml(group, `g${at}`, mixed)}${rows}</div>`;
    })
    .join("");
}

/**
 * The facets of the types with their counts, and at the end *note*: the
 * time a search took, or that one runs. A listing with no type, as of
 * an older server, has the note alone.
 */
export function facetsHtml(listing: readonly Entry[], facet: string, note: string): string {
  const types = facetsOf(listing);
  const chip = (name: string, label: string, count: number) =>
    `<button type="button" class="facet" data-facet="${escapeHtml(name)}" ` +
    `aria-pressed="${name === facet}">${escapeHtml(label)} ${count}</button>`;
  const chips =
    types.length === 0
      ? ""
      : chip("", "All", listing.length) +
        types.map(([name, count]) => chip(name, facetLabel(name), count)).join("");
  return chips === "" && note === ""
    ? ""
    : `${chips}<span class="time">${escapeHtml(note)}</span>`;
}

/** One line above the list: a state, a note of a partial answer, or a failure. */
export interface Notice {
  text: string;
  level: "info" | "warn" | "error";
  /** What helps, on a line of its own. */
  step?: string;
  /** The button that helps. */
  action?: NoticeAction;
}

/** The label of each button that opens the dialog of the install. */
export const INSTALL = "Install ish";

/** What a button of a notice does, with its label. */
export const NOTICE_ACTIONS = { install: INSTALL, build: "Build the index", retry: "Try again" } as const;

export type NoticeAction = keyof typeof NOTICE_ACTIONS;

export function noticesHtml(notices: readonly Notice[]): string {
  return notices
    .map(({ text, level, step, action }) => {
      const below = step ? `<div class="step">${escapeHtml(step)}</div>` : "";
      const button = action === undefined
        ? ""
        : `<button type="button" class="act" data-action="${action}">${NOTICE_ACTIONS[action]}</button>`;
      return `<div class="notice ${level}">${escapeHtml(text)}${below}${button}</div>`;
    })
    .join("");
}

/** The searches of *queries* as buttons, each with a button that removes it. */
export function recentHtml(queries: readonly string[]): string {
  if (queries.length === 0) {
    return "";
  }
  const rows = queries.map(escapeHtml).map(
    (query) =>
      `<li><button type="button" class="again" data-again="${query}" title="${query}">${query}</button>` +
      `<button type="button" class="forget" data-forget="${query}" title="Remove from the list" ` +
      `aria-label="Remove ${query} from the list">×</button></li>`,
  );
  return `<h2 id="recent-title">Recent searches</h2><ul aria-labelledby="recent-title">${rows.join("")}</ul>`;
}

/**
 * The switch of the side, with the part that a search reads pressed: one
 * side, or both. It shows only when a server is set, so *serverSet* false
 * gives nothing.
 */
export function switchHtml(reads: { local: boolean; remote: boolean }, serverSet: boolean): string {
  if (!serverSet) {
    return "";
  }
  const both = reads.local && reads.remote;
  const part = (mode: Mode, label: string, title: string, on: boolean) =>
    `<button type="button" class="seg ${mode}" data-mode="${mode}" aria-pressed="${on}" ` +
    `title="${escapeHtml(title)}">${label}</button>`;
  const side = (mode: Mode, words: string, on: boolean) => part(mode, sentence(words), `Search ${words}`, on);
  const automatic = SIDE_CHOICES.find((choice) => choice.mode === "auto")?.detail ?? "";
  return (
    side("local", THIS_MACHINE, reads.local && !both) +
    side("remote", THE_SERVER, reads.remote && !both) +
    part("auto", "Both", automatic, both)
  );
}

/** The key bar, in the order of the shared keys of every screen of ish. */
export const KEY_BAR: readonly BarKey[] = keyBar({
  OPEN: "Enter", COPY: "ctrl+y", ASK: ASK_KEY, COMPLETE: "Tab", KEYS: "F1",
});

/** The key bar of each mode of the keymap `vim`. */
export const VIM_BAR: { insert: readonly BarKey[]; normal: readonly BarKey[] } = {
  insert: [["esc", "normal", "Escape", "go to the normal mode"], ...KEY_BAR],
  normal: [
    ["j k", "move", "j", "move the highlight down, and preview the result"],
    ["i", "insert", "i", "type at the cursor"],
    ["↵ o", "open", "o", HELP_LABELS.OPEN],
    ["yy", "copy", "y y", HELP_LABELS.COPY],
    ["?", "keys", "?", HELP_LABELS.KEYS],
  ],
};

/** Every key of the view, as the key card lists them. */
export const KEY_HELP: readonly KeyGroup[] = [
  {
    title: HELP_GROUPS.QUERY,
    keys: [
      [ASK_KEY, HELP_LABELS.ASK],
      ["Tab", HELP_LABELS.COMPLETE],
      ["Esc", "close a list"],
    ],
    standard: [["Esc", "clear the query"]],
    vim: EDIT_KEYS,
  },
  {
    title: HELP_GROUPS.RESULTS,
    keys: [
      ["Enter", HELP_LABELS.OPEN],
      ["ctrl+Enter, cmd+Enter", "open the result to the side"],
      ["ctrl+y", HELP_LABELS.COPY],
      ["↑ ↓, ctrl+p ctrl+n", "move the highlight, and preview the result"],
      ["click, double click", "preview the result, or open it"],
      ["right click", "show the menu of the result"],
    ],
    vim: [
      ["j k", "move the highlight, and preview the result"],
      ["gg G", "the first or the last result"],
      ["ctrl+d ctrl+u", "move half a page"],
      ["]f [f", "the first result of the next or the previous file"],
      ["o", "open the highlighted result"],
      ["yy", "copy its place, as path:line"],
    ],
  },
  { title: HELP_GROUPS.PREVIEW, keys: [], vim: [["J K", "scroll the preview half its height"]] },
  { title: HELP_GROUPS.VIEW, keys: [["F1", HELP_LABELS.KEYS]], vim: [["?", HELP_LABELS.KEYS]] },
];

/** What a key of the view does. */
export type SearchAction =
  | "down"
  | "up"
  | "open"
  | "side"
  | "copy"
  | "ask"
  | "complete"
  | "take"
  | "next"
  | "previous"
  | "closeList"
  | "clear"
  | "keys"
  | "closeKeys";

export interface KeyPress {
  key: string;
  ctrlKey?: boolean;
  metaKey?: boolean;
  altKey?: boolean;
  shiftKey?: boolean;
  isComposing?: boolean;
  repeat?: boolean;
}

/**
 * What *event* does, or undefined to leave the key to the page.
 * *listed* says that the candidates of a filter word show, and *help*
 * that the list of keys shows. *clears* says that Esc may clear the
 * query. A press that closed one of the two clears nothing while it stays down.
 */
export function searchKey(
  event: KeyPress,
  listed: boolean,
  help: boolean,
  clears = false,
): SearchAction | undefined {
  if (event.isComposing) {
    return undefined;
  }
  const plain = !event.ctrlKey && !event.metaKey && !event.altKey && !event.shiftKey;
  const control = event.ctrlKey && !event.metaKey && !event.altKey && !event.shiftKey;
  const key = event.key;
  if (key === "F1" && plain) {
    return help ? "closeKeys" : "keys";
  }
  if (key === "Escape") {
    if (help || listed) {
      return help ? "closeKeys" : "closeList";
    }
    return clears && plain && !event.repeat ? "clear" : undefined;
  }
  if ((key === "ArrowDown" && plain) || (key.toLowerCase() === "n" && control)) {
    return listed ? "next" : "down";
  }
  if ((key === "ArrowUp" && plain) || (key.toLowerCase() === "p" && control)) {
    return listed ? "previous" : "up";
  }
  if (key === "Enter") {
    if (event.altKey) {
      return "ask";
    }
    if (event.ctrlKey || event.metaKey) {
      return "side";
    }
    return event.shiftKey ? undefined : listed ? "take" : "open";
  }
  if (key.toLowerCase() === "y" && control) {
    return "copy";
  }
  if (key === "Tab" && plain) {
    return listed ? "take" : "complete";
  }
  return undefined;
}

/**
 * The candidates of a filter word, with the one at *selected* marked. A
 * label comes from a tree, so *escape* reads each one. The page runs this
 * function through its text, so it calls only what it gets.
 */
export function optionsHtml(
  candidates: readonly string[],
  selected: number,
  escape: (text: string) => string,
): string {
  return candidates
    .map(
      (candidate, index) =>
        `<div class="option${index === selected ? " selected" : ""}" id="c${index}" role="option" ` +
        `aria-selected="${index === selected}" data-candidate="${index}">${escape(candidate)}</div>`,
    )
    .join("");
}

/**
 * *text*, or as many of its first words as *width* holds, with an ellipsis.
 * *measure* gives the width of a text. A browser cuts a placeholder in the
 * middle of a letter while its field has the focus.
 */
export function fitted(text: string, width: number, measure: (text: string) => number): string {
  let shown = text;
  for (let end = text.length; end > 0 && measure(shown) > width; ) {
    end = text.lastIndexOf(" ", end - 1);
    shown = end > 0 ? `${text.slice(0, end)}…` : "…";
  }
  return shown;
}

/**
 * The page of the view. Its script holds no search: it shows the HTML
 * the extension sends, moves the highlight, and reports a query and a
 * key. The policy allows the one script and the one style of *nonce*
 * and nothing from the network. Every color but the two accents is a
 * color of the theme of VS Code.
 */
export function searchPage(nonce: string): string {
  return `<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8">
<meta http-equiv="Content-Security-Policy"
      content="default-src 'none'; style-src 'nonce-${nonce}'; script-src 'nonce-${nonce}';">
<style nonce="${nonce}">
  ${ACCENT_CSS}
  body { --ish-mono: var(--vscode-editor-font-family);
    --ish-muted: var(--vscode-descriptionForeground);
    --ish-line: var(--vscode-sideBarSectionHeader-border, var(--vscode-panel-border, rgba(128,128,128,.3)));
    --ish-chip: color-mix(in srgb, var(--vscode-foreground) 10%, transparent);
    padding: 0; margin: 0; height: 100vh; display: flex; flex-direction: column; overflow: hidden;
    color: var(--vscode-foreground); font-family: var(--vscode-font-family); font-size: var(--vscode-font-size); }
  [hidden] { display: none !important; }
  button { font: inherit; font-size: 12px; color: inherit; cursor: pointer; }
  button:focus-visible { outline: 1px solid var(--vscode-focusBorder); outline-offset: 1px; }
  #top { flex: none; display: flex; flex-direction: column; gap: 10px; padding: 6px 12px 10px;
    border-bottom: 1px solid var(--ish-line); position: relative; }
  #switch { display: flex; gap: 2px; padding: 3px; border-radius: 8px; background: var(--ish-chip); }
  #switch:empty { display: none; }
  .seg { flex: 1; min-width: 0; height: 26px; border: 1px solid transparent; border-radius: 6px;
    background: transparent; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
  .seg[aria-pressed="true"] { background: var(--vscode-sideBar-background); font-weight: 600;
    color: var(--ish-local); border-color: var(--vscode-contrastBorder, transparent); }
  .seg.remote[aria-pressed="true"] { color: var(--ish-server); }
  .seg.auto[aria-pressed="true"] { color: var(--vscode-foreground); }
  #box { display: flex; align-items: center; gap: 8px; height: 34px; padding: 0 10px; border-radius: 8px;
    background: var(--vscode-input-background); border: 1px solid var(--ish-accent);
    box-shadow: 0 0 0 3px color-mix(in srgb, var(--ish-accent) 18%, transparent); }
  #box:focus-within { border-width: 2px; padding: 0 9px; }
  .prompt { color: var(--ish-accent); font-family: var(--ish-mono); font-weight: 700; font-size: 15px; }
  #query { flex: 1; min-width: 0; border: none; outline: none; background: transparent; font: inherit;
    color: var(--vscode-input-foreground); }
  #query::placeholder { color: var(--vscode-input-placeholderForeground); }
  #options { position: absolute; left: 12px; right: 12px; top: calc(100% - 8px); z-index: 2; padding: 4px;
    border-radius: 6px; background: var(--vscode-editorSuggestWidget-background);
    border: 1px solid var(--vscode-editorSuggestWidget-border);
    box-shadow: 0 6px 18px var(--vscode-widget-shadow); }
  .option { padding: 3px 8px; border-radius: 4px; cursor: pointer; font-family: var(--ish-mono);
    color: var(--vscode-editorSuggestWidget-foreground); }
  .option.selected { background: var(--vscode-editorSuggestWidget-selectedBackground);
    color: var(--vscode-editorSuggestWidget-selectedForeground, inherit);
    outline: 1px solid var(--vscode-contrastActiveBorder, transparent); }
  #facets { display: flex; flex-wrap: wrap; align-items: center; gap: 6px; }
  #facets:empty { display: none; }
  .facet { height: 24px; padding: 0 10px; border-radius: 999px; background: transparent; font-weight: 500;
    border: 1px solid var(--vscode-contrastBorder, var(--vscode-widget-border, var(--ish-line))); }
  .facet[aria-pressed="true"] { background: var(--vscode-foreground); border-color: var(--vscode-foreground);
    color: var(--vscode-sideBar-background); }
  .time { margin-left: auto; font-size: 12px; color: var(--ish-muted); white-space: nowrap; }
  #main { flex: 1; min-height: 0; overflow-y: auto; padding: 2px 0 6px; }
  .notice { margin: 8px 16px; line-height: 1.5; color: var(--ish-muted); white-space: pre-wrap;
    overflow-wrap: anywhere; }
  .notice.warn { color: var(--vscode-editorWarning-foreground, var(--vscode-foreground)); }
  .notice.error { color: var(--vscode-errorForeground); }
  .step { margin-top: 2px; color: var(--ish-muted); }
  .act { display: block; margin-top: 8px; padding: 4px 12px; border-radius: 7px; cursor: pointer;
    font: inherit; font-weight: 500; color: var(--ish-on); background: var(--ish-accent);
    border: 1px solid var(--vscode-contrastBorder, transparent); }
  .act:hover { filter: brightness(1.1); }
  .act:focus-visible { outline: 1px solid var(--vscode-focusBorder); outline-offset: 2px; }
  #recent { padding: 4px 8px; }
  #recent:empty { display: none; }
  #recent h2 { margin: 6px 8px 4px; font-size: 11px; font-weight: 600; letter-spacing: 0.04em;
    text-transform: uppercase; color: var(--ish-muted); }
  #recent ul { list-style: none; margin: 0; padding: 0; }
  #recent li { display: flex; align-items: center; border-radius: 7px; }
  #recent li:hover, #recent li:focus-within { background: var(--vscode-list-hoverBackground); }
  .again { flex: 1; min-width: 0; padding: 5px 8px; border: none; background: transparent; text-align: left;
    font-size: var(--vscode-font-size); overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
  .forget { flex: none; width: 24px; height: 24px; margin-right: 4px; padding: 0; border: none; border-radius: 5px;
    background: transparent; color: var(--ish-muted); font-size: 15px; line-height: 1; opacity: 0; }
  #recent li:hover .forget, #recent li:focus-within .forget { opacity: 1; }
  .forget:hover { background: var(--vscode-toolbar-hoverBackground); color: var(--vscode-foreground); }
  .again:focus-visible, .forget:focus-visible { outline-offset: -1px; }
  .group { display: flex; align-items: baseline; padding: 10px 16px 3px; font-family: var(--ish-mono);
    font-size: 12px; white-space: nowrap; min-width: 0; }
  .folder { color: var(--ish-muted); overflow: hidden; text-overflow: ellipsis; min-width: 0;
    flex: 0 1000 auto; direction: rtl; }
  .folder bdi { direction: ltr; unicode-bidi: isolate; }
  .file { font-weight: 700; overflow: hidden; text-overflow: ellipsis; min-width: 0; }
  .from { margin-left: 8px; font-family: var(--vscode-font-family); font-size: 11px; color: var(--ish-server); }
  .count { margin-left: auto; padding-left: 8px; flex: none; font-size: 11px; color: var(--ish-muted); }
  .row { --row-accent: var(--ish-local); display: grid; grid-template-columns: 34px minmax(0, 1fr) auto 38px;
    align-items: center; gap: 10px; height: 28px; margin: 1px 8px; padding: 0 10px 0 12px;
    border: 1px solid transparent; border-radius: 7px; cursor: pointer; }
  .row.server { --row-accent: var(--ish-server); }
  .row:hover { background: var(--vscode-list-hoverBackground); }
  .row.selected { background: color-mix(in srgb, var(--row-accent) 16%, transparent);
    border-color: color-mix(in srgb, var(--row-accent) 50%, transparent); }
  .kind { justify-self: stretch; text-align: center; border-radius: 5px; padding: 1px 0; font-size: 10.5px;
    font-family: var(--ish-mono); background: var(--ish-chip); color: var(--ish-muted); }
  .row.selected .kind { background: var(--vscode-sideBar-background); color: var(--row-accent); }
  .name { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; font-weight: 500;
    font-family: var(--ish-mono); }
  .name.prose { font-family: var(--vscode-font-family); }
  .lines { font-family: var(--ish-mono); font-size: 11.5px; color: var(--ish-muted); white-space: nowrap; }
  .score { width: 38px; height: 4px; }
  .score .track { fill: color-mix(in srgb, var(--vscode-foreground) 18%, transparent); }
  .score .fill { fill: var(--ish-muted); }
  .row.selected .score .fill { fill: var(--row-accent); }
  @media (max-width: 300px) {
    .row { grid-template-columns: 34px minmax(0, 1fr) auto; }
    .score { display: none; }
  }
  body.vscode-high-contrast .row.selected, body.vscode-high-contrast-light .row.selected {
    background: transparent; border: 2px solid var(--vscode-contrastActiveBorder); }
  body.vscode-high-contrast .row:hover, body.vscode-high-contrast-light .row:hover {
    border-style: dashed; border-color: var(--vscode-contrastActiveBorder); }
  body.vscode-high-contrast .kind, body.vscode-high-contrast-light .kind {
    border: 1px solid var(--vscode-contrastBorder); }
  .end { display: flex; align-items: center; gap: 8px; }
  /* The query field has the focus of the keyboard, and the highlighted row shows it. */
  .row:hover .row-actions, #top:focus-within ~ #main .row.selected .row-actions { display: flex; }
  /* In a narrow view the buttons take the place of the lines, so the name keeps its width. */
  @media (max-width: 379px) {
    .row:hover .lines, #top:focus-within ~ #main .row.selected .lines { display: none; }
  }
  #foot { flex: none; position: relative; }
  #bars { border-top: 1px solid var(--ish-line); }
  ${PARTS_CSS}
  ${VIM_CSS}
  body.ish-vim #mode { margin-bottom: -6px; }
</style>
</head>
<body>
<div id="stage">
<div id="top">
  <div id="switch" role="group" aria-label="Where to search"></div>
  ${MODE_HTML}
  <div id="box">
    <span class="prompt" aria-hidden="true">❯</span>
    <input id="query" type="text" role="combobox" aria-label="Search by meaning" aria-controls="list"
      aria-expanded="false" aria-autocomplete="list" autocomplete="off" spellcheck="false"
      placeholder="${SEARCH_PLACEHOLDER}">
  </div>
  <div id="options" role="listbox" aria-label="Filter words" hidden></div>
  <div id="facets" role="group" aria-label="Types"></div>
</div>
<div id="main">
  <div id="notices" role="status"></div>
  <div id="recent"></div>
  <div id="list" role="listbox" aria-label="Results"></div>
</div>
<div id="foot">${TOAST_HTML}</div>
${keyCard(KEY_HELP)}
</div>
${barsHtml(KEY_BAR, VIM_BAR)}
<script nonce="${nonce}">
${editingScript()}
${PAGE_KEYS_SCRIPT}
${PARTS_SCRIPT}
</script>
<script nonce="${nonce}">
  ${escapeHtml.toString()}
  ${optionsHtml.toString()}
  ${fitted.toString()}
  ${searchKey.toString()}
  const WORDS = ${JSON.stringify(KEYS)};
  ${lastWord.toString()}
  ${isFilterWord.toString()}
  ${takeCandidate.toString()}
  ${offerPlace.toString()}
  const vscode = acquireVsCodeApi();
  const byId = (id) => document.getElementById(id);
  const query = byId("query");
  const list = byId("list");
  const options = byId("options");
  const help = byId("help");
  const card = cardOf(help, query);
  const facets = byId("facets");
  // The rows in the order they show, the highlighted one, and which results they are of.
  let order = [];
  let selected = -1;
  let version = 0;
  // The candidates of the filter word before the cursor, the text they are
  // for, and the space that goes between the two.
  let offered = null;
  let chosen = 0;
  // The first row of each file, and whether the query field has the keys of Vim.
  let files = [];
  let vim = false;
  // Whether the keymap is known. A person with the keymap vim presses Esc to leave the insert mode, not to clear.
  let known = false;
  // Whether a click opens a result, because the preview is off.
  let clickOpens = false;
  // Whether the page itself empties the query, which it reports apart.
  let clearing = false;
  // The query that Esc cleared last, and the place of its cursor.
  let cleared = null;
  // The query at the last input event.
  let last = "";
  const inNormal = () => vim && document.body.dataset.ishMode === "normal";
  // Draw the cursor of the normal mode again, after the page wrote the query.
  function redraw() {
    if (vim) { ishField.refresh(query); }
  }

  function mark(index, on) {
    const row = byId("r" + index);
    if (row === null) { return null; }
    row.classList.toggle("selected", on);
    row.setAttribute("aria-selected", String(on));
    return row;
  }
  function select(index) {
    mark(selected, false);
    selected = index;
    const row = mark(index, true);
    if (row !== null) { row.scrollIntoView({ block: "nearest" }); }
    query.setAttribute("aria-activedescendant", row === null ? "" : "r" + index);
  }
  function go(index) {
    if (index === undefined) { return; }
    select(index);
    vscode.postMessage({ type: "preview", index, version });
  }
  function move(step) {
    const at = order.indexOf(selected);
    go(order[Math.max(0, Math.min(order.length - 1, at + step))]);
  }
  // Highlight the first result of the next file, or of the previous one.
  function moveFile(step) {
    const at = order.indexOf(selected);
    const here = files.filter((index) => order.indexOf(index) <= at).length - 1;
    go(files[Math.max(0, Math.min(files.length - 1, here + step))]);
  }
  function showOptions() {
    options.hidden = offered === null;
    options.innerHTML = offered === null ? "" : optionsHtml(offered.candidates, chosen, escapeHtml);
    query.setAttribute("aria-expanded", String(offered !== null || order.length > 0));
    if (offered !== null) { query.setAttribute("aria-activedescendant", "c" + chosen); }
  }
  function closeOptions() {
    offered = null;
    chosen = 0;
    showOptions();
  }
  function send() {
    vscode.postMessage({ type: "query", text: query.value });
  }
  // The browser deletes the text, so its undo gives the query back. A new value of the field would end the undo.
  function clear() {
    clearing = true;
    cleared = { text: query.value, at: query.selectionStart };
    query.setSelectionRange(0, query.value.length);
    document.execCommand("delete");
    clearing = false;
    vscode.postMessage({ type: "clear" });
  }
  function take(index) {
    const text = offered.text;
    const rest = query.value.slice(text.length);
    const next = takeCandidate(text + (offered.gap ?? ""), offered.candidates[index]);
    query.value = next + rest;
    closeOptions();
    query.focus();
    query.setSelectionRange(next.length, next.length);
    redraw();
    send();
  }
  function before() {
    // The block cursor of the normal mode stands on the last character.
    const at = inNormal() ? query.selectionEnd : query.selectionStart;
    return typeof at === "number" ? query.value.slice(0, at) : query.value;
  }
  function open(how) {
    vscode.postMessage({ type: "open", how, index: selected, version, text: query.value });
  }
  function act(action) {
    // A copy says what it did over the card. Each other action needs the page behind it.
    if (action !== "keys" && action !== "copy") { card.show(false); }
    if (action === "down" || action === "up") {
      move(action === "down" ? 1 : -1);
    } else if (action === "next" || action === "previous") {
      const count = offered.candidates.length;
      chosen = (chosen + (action === "next" ? 1 : count - 1)) % count;
      showOptions();
    } else if (action === "take") {
      take(chosen);
    } else if (action === "open") {
      open("here");
    } else if (action === "side") {
      open("side");
    } else if (action === "copy") {
      vscode.postMessage({ type: "copy", index: selected, version });
    } else if (action === "ask") {
      vscode.postMessage({ type: "ask", text: query.value });
    } else if (action === "closeList") {
      closeOptions();
    } else if (action === "clear") {
      clear();
    } else if (action === "keys") {
      card.show(true);
    }
  }
  // A key the view takes stops here, so VS Code runs no command of its own for it.
  function claim(event) {
    event.preventDefault();
    event.stopPropagation();
  }
  // The actions of the normal mode, as the picker of the terminal has them.
  function normalAct(action) {
    const step = action.includes("(") ? ishField.stepOf(action) : 0;
    if (action.startsWith("move(")) {
      if (offered !== null) {
        chosen = wrapped(chosen + step, offered.candidates.length);
        showOptions();
      } else {
        move(step);
      }
    } else if (action.startsWith("page(")) {
      // Half the rows in view. A row takes 30 pixels.
      move(step * Math.max(1, Math.floor(byId("main").clientHeight / 60)));
    } else if (action === "top" || action === "bottom") {
      go(order[action === "top" ? 0 : order.length - 1]);
    } else if (action.startsWith("file(")) {
      moveFile(step);
    } else if (action.startsWith("aside(")) {
      vscode.postMessage({ type: "scroll", step });
    } else if (action === "open" || action === "copy") {
      act(action);
    } else if (action === "keys") {
      act(card.open ? "closeKeys" : "keys");
    }
  }
  // Give a key to the normal mode first. Return true when it used the key,
  // or changed the mode with it.
  function vimKey(event) {
    if (card.open && helpKey(event, inNormal(), help)) { return true; }
    const was = inNormal();
    const used = ishField.key(event, offered !== null || card.open, normalAct);
    if (!used && was === inNormal()) { return false; }
    claim(event);
    if (used && event.key !== "?") { card.show(false); }
    return true;
  }
  function onKey(event) {
    // The rules get a composed key too, because a dead key can be a motion.
    if (vim && event.target === query && vimKey(event)) { return; }
    if (card.open && helpKey(event, false, help)) { return; }
    const action = searchKey(event, offered !== null, card.open, known && !vim && query.value !== "");
    if (action === undefined) { return; }
    const inQuery = event.target === query;
    if (action !== "keys" && action !== "closeKeys" && !inQuery) { return; }
    if (action === "complete") {
      // A word that is no filter word leaves Tab to the browser, so a
      // keyboard user can move on.
      const text = before();
      if (!isFilterWord(text)) { return; }
      claim(event);
      card.show(false);
      vscode.postMessage({ type: "complete", text });
      return;
    }
    claim(event);
    act(action);
  }
  document.addEventListener("keydown", (event) => {
    // A click on an empty place leaves the focus on the page. The keys of
    // the normal mode still act there, and go to the query.
    if (event.target !== query && inNormal() && isFree(event)) {
      const passed = fieldEvent(event, query);
      onKey(passed);
      if (passed.defaultPrevented) { query.focus(); }
      return;
    }
    onKey(event);
  });
  query.addEventListener("input", (event) => {
    const history = String(event.inputType).startsWith("history");
    if (event.inputType === "historyUndo" && cleared !== null && query.value === cleared.text) {
      // The undo selects the text it gives back, and the next letter would write over it.
      query.setSelectionRange(cleared.at, cleared.at);
    } else if (!history && !clearing && last === cleared?.text) {
      // An edit of the text that came back drops the Esc from the undo history of the browser.
      cleared = null;
    }
    last = query.value;
    card.show(false);
    closeOptions();
    if (!clearing) { send(); }
  });
  // Fit the placeholder to the field, at the start and at each new width.
  const PLACEHOLDER = ${JSON.stringify(SEARCH_PLACEHOLDER)};
  const pen = document.createElement("canvas").getContext("2d");
  new ResizeObserver(() => {
    pen.font = getComputedStyle(query).font;
    query.placeholder = fitted(PLACEHOLDER, query.clientWidth, (text) => pen.measureText(text).width);
  }).observe(query);
  // List the filter words, for a cursor that ends no filter word. The query changes only with a choice.
  function offerWords() {
    offered = { ...offerPlace(query.value, before().length), candidates: WORDS };
    chosen = 0;
    showOptions();
  }
  listenToBars(query, card, closeOptions, (keys) => {
    if (keys === "Tab" && offered === null && !isFilterWord(before())) {
      offerWords();
    } else {
      pressKeys(keys, query, onKey);
    }
  });
  // Run the button *action* of the row *index*.
  function runRow(action, index) {
    if (action === "openSide") {
      select(index);
      vscode.postMessage({ type: "open", how: "side", index, version });
    } else {
      vscode.postMessage({ type: action === "copyPlace" ? "copy" : "askAbout", index, version });
    }
  }
  // A press keeps the focus in the query field.
  list.addEventListener("mousedown", (event) => event.preventDefault());
  list.addEventListener("click", (event) => {
    const row = event.target.closest("[data-index]");
    if (row === null) { return; }
    if (row.dataset.action !== undefined) {
      runRow(row.dataset.action, Number(row.dataset.index));
      return;
    }
    select(Number(row.dataset.index));
    query.focus();
    // The second click of a double click opens nothing more.
    if (clickOpens && event.detail > 1) { return; }
    // With no preview, a click that only moved the highlight would show nothing.
    vscode.postMessage(
      clickOpens
        ? { type: "open", how: "here", index: selected, version }
        : { type: "preview", index: selected, version },
    );
  });
  list.addEventListener("dblclick", (event) => {
    const row = event.target.closest("[data-index]");
    if (!clickOpens && row !== null && row.dataset.action === undefined) {
      // No text goes along: the row that the person points at opens, whatever the field says.
      vscode.postMessage({ type: "open", how: "here", index: selected, version });
    }
  });
  options.addEventListener("mousedown", (event) => {
    const row = event.target.closest("[data-candidate]");
    if (row === null || offered === null) { return; }
    event.preventDefault();
    take(Number(row.dataset.candidate));
  });
  facets.addEventListener("click", (event) => {
    const button = event.target.closest("[data-facet]");
    if (button === null) { return; }
    vscode.postMessage({ type: "facet", name: button.dataset.facet });
    // Enter and Space on a button give a click with no detail, and keep the focus there.
    if (event.detail !== 0) { query.focus(); }
  });
  byId("notices").addEventListener("click", (event) => {
    const button = event.target.closest("[data-action]");
    if (button === null) { return; }
    const { action } = button.dataset;
    vscode.postMessage({ type: action });
    // The button goes with the next state, so the field takes the focus. A dialog takes it itself.
    if (action !== "install") { query.focus(); }
  });
  byId("recent").addEventListener("click", (event) => {
    const button = event.target.closest("[data-again], [data-forget]");
    if (button === null) { return; }
    const { again, forget } = button.dataset;
    if (again !== undefined) {
      query.value = again;
      query.setSelectionRange(again.length, again.length);
      redraw();
      vscode.postMessage({ type: "again", text: again });
    } else {
      vscode.postMessage({ type: "forget", text: forget });
    }
    // The button goes with the next state, so the field takes the focus.
    query.focus();
  });
  byId("switch").addEventListener("click", (event) => {
    const button = event.target.closest("[data-mode]");
    if (button !== null) { vscode.postMessage({ type: "switch", mode: button.dataset.mode }); }
  });
  window.addEventListener("focus", () => query.focus());
  window.addEventListener("message", (event) => {
    const data = event.data;
    if (data.type === "keymap") {
      vim = data.keymap === "vim";
      known = data.known !== false;
      document.body.classList.toggle("ish-known", known);
      document.body.classList.toggle("ish-vim", vim);
      if (vim) { ishField.refresh(query); } else { ishField.reset(query); }
      return;
    }
    if (data.type === "toast") {
      showToast(data.text);
      return;
    }
    if (data.type === "fill") {
      query.value = data.text;
      redraw();
      return;
    }
    if (data.type === "completed") {
      // Drop a reply for a text that changed since.
      const answer = data.completion;
      if (before() !== data.text || !answer) { return; }
      const rest = query.value.slice(data.text.length);
      const text = typeof answer.text === "string" ? answer.text : data.text;
      const candidates = Array.isArray(answer.candidates) ? answer.candidates.map(String) : [];
      if (text !== data.text) {
        query.value = text + rest;
        query.setSelectionRange(text.length, text.length);
        redraw();
        closeOptions();
        send();
        if (candidates.length > 1) { vscode.postMessage({ type: "complete", text }); }
      } else if (candidates.length > 1) {
        offered = { text, candidates };
        chosen = 0;
        showOptions();
      }
      return;
    }
    if (data.type !== "state") { return; }
    const fresh = data.version !== version;
    version = data.version;
    order = data.order;
    files = data.files ?? [];
    selected = data.selected;
    clickOpens = data.clickOpens === true;
    document.body.classList.toggle("remote", data.server === true);
    byId("switch").innerHTML = data.switch;
    const focused = document.activeElement && document.activeElement.dataset
      ? document.activeElement.dataset.facet : undefined;
    facets.innerHTML = data.facets;
    if (focused !== undefined) {
      const again = facets.querySelector('[data-facet="' + CSS.escape(focused) + '"]');
      if (again !== null) { again.focus(); }
    }
    byId("notices").innerHTML = data.notices;
    byId("recent").innerHTML = data.recent ?? "";
    list.innerHTML = data.list;
    if (fresh) { byId("main").scrollTop = 0; }
    query.setAttribute("aria-expanded", String(offered !== null || order.length > 0));
    query.setAttribute("aria-activedescendant", selected < 0 ? "" : "r" + selected);
  });
  // Beside an editor that has the focus, the page waits for the event above.
  if (document.hasFocus()) { query.focus(); }
  vscode.postMessage({ type: "ready" });
</script>
</body>
</html>`;
}
