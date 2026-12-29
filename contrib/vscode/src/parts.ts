// The parts that the pages of the Search view and the Chat view share:
// the key bar, the key card, the buttons and the menu of a row, and the
// short message of a copy.
//
// Each part is its HTML, its style, and the script that runs it. The
// words of the keys are in `keys.ts`.

import { escapeHtml } from "./html";
import { type BarKey, sentence } from "./keys";
import type { Hints } from "./vim";

/** How long a short message shows, in milliseconds. */
export const TOAST_MS = 2000;

/** The entries of a key bar. Each one is a button that presses its key. An entry with the key "" shows its label alone. */
export function barHtml(keys: readonly BarKey[]): string {
  return keys
    .map(([key, label, press, help]) => {
      const bare = key === "";
      return (
        `<button type="button" class="key${bare ? " bare" : ""}" data-press="${escapeHtml(press)}" ` +
        `title="${escapeHtml(sentence(help))}" aria-label="${escapeHtml(bare ? label : `${label} (${key})`)}">` +
        `${bare ? "" : `<b>${escapeHtml(key)}</b>`}${escapeHtml(label)}</button>`
      );
    })
    .join("");
}

/** The key bars of a page: the one of the keymap `standard`, and one for each mode of `vim`. */
export function barsHtml(
  standard: readonly BarKey[],
  vim: { insert: readonly BarKey[]; normal: readonly BarKey[] },
): string {
  return (
    `<div id="bars" role="toolbar" aria-label="Keys"><div class="bar" id="keys">${barHtml(standard)}</div>` +
    `<div class="bar vim-bar insert">${barHtml(vim.insert)}</div>` +
    `<div class="bar vim-bar normal">${barHtml(vim.normal)}</div></div>`
  );
}

/** One part of the key card: its heading, its keys, and the ones that each keymap adds. */
export interface KeyGroup {
  title: string;
  keys: Hints;
  standard?: Hints;
  vim?: Hints;
}

/**
 * The key card of a page, hidden. A group that has keys under `vim` alone
 * shows with that keymap alone.
 */
export function keyCard(groups: readonly KeyGroup[]): string {
  const rows = (keys: Hints, mark: string) =>
    keys
      .map(([key, does]) => `<dt${mark}>${escapeHtml(key)}</dt><dd${mark}>${escapeHtml(does)}</dd>`)
      .join("");
  const parts = groups.map(
    ({ title, keys, standard = [], vim = [] }) =>
      `<section${keys.length === 0 ? ' class="vim"' : ""}><h2>${escapeHtml(title)}</h2>` +
      `<dl>${rows(keys, "")}${rows(standard, ' class="standard"')}${rows(vim, ' class="vim"')}</dl></section>`,
  );
  return `<div id="help" role="region" aria-label="Keys" hidden>${parts.join("")}</div>`;
}

const icon = (path: string) =>
  `<svg class="act-icon" viewBox="0 0 16 16" aria-hidden="true"><path d="${path}"/></svg>`;

/** The buttons of a row: what each one says, its key or "", and its icon, drawn as the codicon of the picker. */
const ROW_BUTTONS = {
  openSide: { says: "Open to the side", key: "ctrl+Enter", icon: icon("M2.5 2.5h11v11h-11zM8 2.5v11") },
  copyPlace: { says: "Copy path:line", key: "ctrl+y", icon: icon("M5.5 5.5h8v8h-8zM10.5 5.5v-3h-8v8h3") },
  askAbout: { says: "Ask about this", key: "", icon: icon("M2.5 3h11v8H7.5l-3 2.5V11h-2z") },
};

/** The name of a button of a row, which is also the action it sends. */
export type RowButton = keyof typeof ROW_BUTTONS;

/**
 * The buttons *names* of a row. *data* holds the attributes that say which
 * row it is. *focus* names a row that gets the focus itself, such as
 * `source`: Tab then reaches the buttons, and their keys act on the row
 * with the focus, as the tooltip says. With *focus* "", Tab passes the
 * buttons by, for a list whose field keeps the focus and has the keys.
 */
export function rowActions(names: readonly RowButton[], data: string, focus: string): string {
  const buttons = names.map((name) => {
    const { says, key, icon } = ROW_BUTTONS[name];
    const where = focus === "" ? "" : ` on the ${focus} with the focus`;
    const title = key === "" ? says : `${says} (${key}${where})`;
    return (
      `<button type="button" class="row-action" data-action="${name}"${data}${focus === "" ? ' tabindex="-1"' : ""} ` +
      `title="${title}" aria-label="${title}">${icon}</button>`
    );
  });
  return `<span class="row-actions">${buttons.join("")}</span>`;
}

/** The view that a row is in. */
export type RowView = "search" | "chat";

/**
 * A row, as the menu of a right click names it to its command. The
 * manifest shows the menu for the section `ish.row`, and the entry that
 * asks for a row with *ishAsk*.
 */
export interface RowContext {
  ishView: RowView;
  ishAsk?: boolean;
  index?: number;
  version?: number;
  turn?: number;
  source?: number;
}

/** What an entry of the menu of a row does. */
export type RowAct = "open" | RowButton;

/** The attribute that gives *row* the menu of a right click. */
export function contextAttribute(row: RowContext): string {
  const context = { webviewSection: "ish.row", preventDefaultContextMenuItems: true, ...row };
  return ` data-vscode-context="${escapeHtml(JSON.stringify(context))}"`;
}

/** The place of the short message. The style lays it over the part above it. */
export const TOAST_HTML = '<div id="toast" role="status"></div>';

/**
 * The style of the parts. The card lies over the stage, which is all of a
 * page but its key bar, so the button that opens the card stays in view.
 */
export const PARTS_CSS = `
  #stage { flex: 1; min-height: 0; display: flex; flex-direction: column; position: relative; }
  #bars { flex: none; }
  .bar { display: flex; flex-wrap: wrap; gap: 2px; padding: 5px 8px; font-size: 12px;
    color: var(--vscode-descriptionForeground); }
  .key { display: inline-flex; align-items: center; gap: 5px; padding: 2px 6px; border-radius: 5px; font: inherit;
    font-size: 12px; line-height: 16px; white-space: nowrap; color: inherit; cursor: pointer; background: transparent;
    border: 1px solid transparent; }
  .key b { font-family: var(--vscode-editor-font-family); color: var(--ish-accent); }
  .key:hover { background: var(--vscode-toolbar-hoverBackground); color: var(--vscode-foreground);
    border-color: var(--vscode-contrastActiveBorder, transparent); }
  .key:active { background: var(--vscode-toolbar-activeBackground, var(--vscode-toolbar-hoverBackground)); }
  .key:focus-visible { outline: 1px solid var(--vscode-focusBorder); outline-offset: -1px; }
  #help { position: absolute; left: 8px; right: 8px; bottom: 8px; z-index: 4; max-height: calc(100% - 16px);
    box-sizing: border-box; overflow-y: auto; padding: 4px 14px 12px; border-radius: 8px; font-size: 12px;
    line-height: 1.45; background: var(--vscode-editorHoverWidget-background);
    color: var(--vscode-editorHoverWidget-foreground, var(--vscode-foreground));
    border: 1px solid var(--vscode-editorHoverWidget-border);
    box-shadow: 0 6px 18px var(--vscode-widget-shadow); }
  #help h2 { margin: 10px 0 4px; font-size: 11px; font-weight: 600; letter-spacing: 0.04em; text-transform: uppercase;
    color: var(--vscode-descriptionForeground); }
  #help dl { display: grid; grid-template-columns: minmax(0, 92px) minmax(0, 1fr); gap: 5px 12px; margin: 0; }
  #help dt { font-family: var(--vscode-editor-font-family); font-weight: 700; color: var(--ish-accent);
    overflow-wrap: anywhere; }
  #help dd { margin: 0; }
  .row-actions { display: none; flex: none; align-items: center; gap: 2px; }
  .row-action { display: inline-flex; align-items: center; justify-content: center; width: 20px; height: 20px;
    padding: 0; border: 1px solid transparent; border-radius: 5px; background: transparent;
    color: var(--vscode-icon-foreground, var(--vscode-foreground)); cursor: pointer; }
  .row-action:hover { background: var(--vscode-toolbar-hoverBackground);
    border-color: var(--vscode-contrastActiveBorder, transparent); }
  .row-action:focus-visible { outline: 1px solid var(--vscode-focusBorder); outline-offset: -1px; }
  .act-icon { width: 14px; height: 14px; fill: none; stroke: currentColor; stroke-width: 1.2;
    stroke-linejoin: round; }
  /* The message lies over the page, so it moves nothing. */
  #toast { position: absolute; right: 12px; bottom: 100%; margin-bottom: 8px; padding: 3px 10px; z-index: 5;
    max-width: calc(100% - 24px); box-sizing: border-box; overflow-wrap: anywhere;
    border-radius: 6px; font-size: 12px; pointer-events: none;
    background: var(--vscode-editorHoverWidget-background);
    color: var(--vscode-editorHoverWidget-foreground, var(--vscode-foreground));
    border: 1px solid var(--vscode-editorHoverWidget-border);
    box-shadow: 0 6px 18px var(--vscode-widget-shadow); }
  #toast:empty { visibility: hidden; }`;

/**
 * The script of the parts. `cardOf` opens and closes the key card, and a
 * press outside the card closes it. `listenToBars` gives a page the key
 * that a click on a bar stands for, with the list of the field closed, and
 * `pressKeys` types it in the field. `showToast` shows a short message.
 */
export const PARTS_SCRIPT = `
function cardOf(box, field) {
  let open = false;
  const card = {
    get open() { return open; },
    show(on) {
      const closes = open && !on;
      open = on;
      box.hidden = !on;
      if (on) {
        box.scrollTop = 0;
      } else if (closes && document.hasFocus() && document.activeElement === document.body) {
        // A press in the card took the focus from the field. A page with no
        // focus takes none, because the person types in the editor.
        field.focus();
      }
    },
  };
  document.addEventListener("mousedown", (event) => {
    // The buttons that open the card close it with their click.
    if (open && event.target.closest('#help, [data-press="F1"], [data-press="?"]') === null) { card.show(false); }
  });
  return card;
}
function listenToBars(field, card, closeList, run) {
  const bars = document.getElementById("bars");
  // A press keeps the focus in the field.
  bars.addEventListener("mousedown", (event) => event.preventDefault());
  bars.addEventListener("click", (event) => {
    const button = event.target.closest("[data-press]");
    if (button === null) { return; }
    const keys = button.dataset.press;
    // A key acts on an open list, but a label names one action. Only complete, on Tab, is for the list.
    if (keys !== "Tab") { closeList(); }
    if (keys !== "F1" && keys !== "?") {
      card.show(false);
      field.focus();
    } else if (!document.hasFocus() || document.activeElement !== button) {
      // The keys that close the card need the focus in the page. A button that
      // the keyboard pressed keeps it, so a second Enter closes the card.
      field.focus();
    }
    run(keys);
  });
}
// Press each key of *keys*, such as "ctrl+y" or "d d", in *field*.
function pressKeys(keys, field, onKey) {
  for (const name of keys.split(" ")) {
    const parts = name.split("+");
    onKey({
      key: parts.at(-1), ctrlKey: parts.includes("ctrl"), altKey: parts.includes("alt"), metaKey: false,
      shiftKey: false, isComposing: false, target: field, defaultPrevented: false,
      preventDefault() { this.defaultPrevented = true; }, stopPropagation() {}, getModifierState: () => false,
    });
  }
}
let toastTimer;
function showToast(text) {
  const toast = document.getElementById("toast");
  toast.textContent = text;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => { toast.textContent = ""; }, ${TOAST_MS});
}`;
