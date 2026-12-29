// The HTML that a page writes too. A page runs each function through its
// text, so a function uses its arguments and the functions of this module
// alone.

import type { SlashCommand } from "./chat";

export function escapeHtml(value: string): string {
  return value
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
}

/**
 * The list of the completion, with the entry *selected* marked. A row
 * shows the name with what it takes, such as `/model NAME`, and a pick
 * puts the name alone in the text box.
 */
export function slashHtml(matches: readonly SlashCommand[], selected: number): string {
  return matches
    .map((entry, index) => {
      const chosen = index === selected ? " selected" : "";
      return (
        `<div class="slash-row${chosen}" role="option" data-cmd="${escapeHtml(entry.cmd)}">` +
        `<span class="slash-cmd">${escapeHtml(entry.argument ? `${entry.cmd} ${entry.argument}` : entry.cmd)}</span>` +
        `<span class="slash-what">${escapeHtml(entry.what)}</span></div>`
      );
    })
    .join("");
}

/**
 * The list of the candidates of a filter word, with the entry
 * *selected* marked. A label comes from a tree, so each one is escaped.
 */
export function candidateHtml(candidates: readonly string[], selected: number): string {
  return candidates
    .map((candidate, index) => {
      const chosen = index === selected ? " selected" : "";
      return (
        `<div class="slash-row${chosen}" role="option" data-candidate="${escapeHtml(candidate)}">` +
        `<span class="slash-cmd">${escapeHtml(candidate)}</span></div>`
      );
    })
    .join("");
}
