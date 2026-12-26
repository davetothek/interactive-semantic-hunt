// The keys of Vim in the text fields of the views.
//
// The rules are `editing.js` and `editing_field.js` of ish, which the
// build copies from the Python package. Each page runs them as they are.
// This module adds what both pages draw: the mode, the prompt, the block
// cursor, and the keys of each mode.

import * as fs from "node:fs";
import * as path from "node:path";

export const RULE_FILES = ["editing.js", "editing_field.js"];

/** The script that defines `ishEditing` and `ishField` on a page. */
export function editingScript(): string {
  return RULE_FILES.map((name) =>
    fs.readFileSync(path.join(__dirname, "..", "assets", name), "utf8"),
  ).join("\n");
}

/**
 * What both pages do with a key beside the field. `fieldEvent` passes a
 * key of the page on to the field. `isFree` says that no control and no
 * selection takes it. `helpKey` gives the list of keys the keys that
 * scroll it, and keeps it open under the other keys of the normal mode.
 */
export const PAGE_KEYS_SCRIPT = `
// The place *index* of a list of *count* entries, round each end.
function wrapped(index, count) { return ((index % count) + count) % count; }
var MODIFIERS = ["Control", "Shift", "Alt", "Meta", "AltGraph", "CapsLock"];
function isFree(event) {
  if (event.isComposing || event.key === "Tab" || MODIFIERS.includes(event.key)) { return false; }
  const at = event.target;
  if (at.closest("input, textarea, select, [contenteditable]")) { return false; }
  if ((event.key === "Enter" || event.key === " ")
    && at.closest("button, a, summary, [tabindex], [role=button]")) { return false; }
  return String(window.getSelection()) === "";
}
function fieldEvent(event, field) {
  return {
    key: event.key, ctrlKey: event.ctrlKey, altKey: event.altKey, metaKey: event.metaKey,
    shiftKey: event.shiftKey, code: event.code, keyCode: event.keyCode,
    isComposing: event.isComposing, target: field, defaultPrevented: false,
    getModifierState: (name) => event.getModifierState(name),
    preventDefault() { this.defaultPrevented = true; event.preventDefault(); },
    stopPropagation() { event.stopPropagation(); },
  };
}
function helpKey(event, normal, box) {
  const key = event.key;
  if (event.isComposing || event.altKey || event.metaKey) { return false; }
  let step = 0;
  if (event.ctrlKey) {
    if (event.shiftKey || (key !== "d" && key !== "u")) { return false; }
    step = (key === "d" ? 1 : -1) * box.clientHeight / 2;
  } else if (key === "ArrowDown" || (normal && key === "j")) {
    step = 40;
  } else if (key === "ArrowUp" || (normal && key === "k")) {
    step = -40;
  } else if (key === "PageDown" || key === "PageUp") {
    step = (key === "PageDown" ? 1 : -1) * box.clientHeight;
  } else if (!normal || key === "?" || !(key.length === 1 || ["Enter", "Backspace", "Delete"].includes(key))) {
    return false;
  }
  event.preventDefault();
  event.stopPropagation();
  box.scrollBy(0, step);
  return true;
}`;

/** The keys that a key bar names, each with what it does. */
export type Hints = ReadonlyArray<[string, string]>;

/** The mode as Vim names it. The style shows the one of the field. */
export const MODE_HTML =
  '<div id="mode" role="status"><span class="insert">-- INSERT --</span>' +
  '<span class="normal">-- NORMAL --</span></div>';

/** The key bar of each mode. The texts are of this module, so none is escaped. */
export function vimBars(insert: Hints, normal: Hints): string {
  const bar = (mode: string, keys: Hints) =>
    `<div class="vim-bar ${mode}">${keys.map(([key, does]) => `<span><b>${key}</b>${does}</span>`).join("")}</div>`;
  return bar("insert", insert) + bar("normal", normal);
}

/** The keys that edit the text of a field, as the list of F1 gives them. */
export const EDIT_KEYS: Hints = [
  ["Esc", "the normal mode, from the field"],
  ["i a I A", "type at the cursor, after it, at the start or end"],
  ["h l 0 ^ $", "move by character, or to an end of the line"],
  ["w b e ge", "move by word"],
  ["W B E gE", "move by word between blanks"],
  ["f F t T ; ,", "to a character of the line, and to the next"],
  ["d c y", "delete, change, or yank up to a motion"],
  ["iw aw iW aW", "after d, c, or y: the word at the cursor"],
  ["i( i[ i{ i< ib iB", "after d, c, or y: the text in brackets"],
  ["i\" i' i`", "after d, c, or y: the text in quotes"],
  ["a( a\"", "the same, with the brackets or the quotes"],
  ["dd cc S Y", "delete, change, or yank the line"],
  ["D C x X s", "delete or change the rest, or a character"],
  ["r ~", "write over a character, or swap its case"],
  ["p P", "put the text of the last d, c, or y"],
  [". u", "repeat the last change, or undo it"],
  ["3w 2dd d2w 3.", "a count does it that many times"],
];

/**
 * The style of the normal mode. The body of a page with the keymap
 * `vim` has the class `ish-vim`, and `editing_field.js` marks it with
 * the mode. The selection of one character is the block cursor, and an
 * empty field draws the block at its start.
 */
export const VIM_CSS = `
  #mode, .vim-bar { display: none; }
  body:not(.ish-vim) .vim { display: none !important; }
  body.ish-vim #mode { display: flex; justify-content: flex-end; font-size: 11px;
    font-family: var(--vscode-editor-font-family); }
  #mode .insert { color: var(--vscode-descriptionForeground); }
  #mode .normal { color: var(--vscode-editorWarning-foreground, var(--vscode-foreground)); font-weight: 700; }
  body.ish-vim:not([data-ish-mode="normal"]) #mode .normal,
  body.ish-vim[data-ish-mode="normal"] #mode .insert { display: none; }
  body.ish-vim #keys { display: none; }
  body.ish-vim .vim-bar { flex-wrap: wrap; gap: 4px 14px; font-size: 12px;
    color: var(--vscode-descriptionForeground); }
  body.ish-vim:not([data-ish-mode="normal"]) .vim-bar.insert,
  body.ish-vim[data-ish-mode="normal"] .vim-bar.normal { display: flex; }
  body.ish-vim[data-ish-mode="normal"] #help .vim { order: -1; }
  .vim-bar b { font-family: var(--vscode-editor-font-family); color: var(--ish-accent); margin-right: 5px; }
  body.ish-vim[data-ish-mode="normal"] .prompt { font-size: 0; }
  body.ish-vim[data-ish-mode="normal"] .prompt::before { content: "❮"; font-size: 15px; }
  body.ish-vim[data-ish-mode="normal"] :is(textarea, input)::selection {
    background: var(--ish-accent); color: var(--ish-on); }
  body.ish-vim[data-ish-mode="normal"] :is(textarea, input):placeholder-shown { caret-color: transparent; }
  body.ish-vim[data-ish-mode="normal"] :is(textarea, input):placeholder-shown:focus {
    background-image: linear-gradient(color-mix(in srgb, var(--ish-accent) 55%, transparent),
      color-mix(in srgb, var(--ish-accent) 55%, transparent));
    background-repeat: no-repeat; background-size: 0.55em 1.2em; background-position: 0 center; }
  body.ish-vim[data-ish-mode="normal"] textarea:placeholder-shown:focus { background-position: 0 5px; }`;
