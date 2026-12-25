// The style that the pages of the Chat view and the Search view share.
//
// The accent of this machine is orange and the accent of a server is
// teal, the accents of the palettes Paper and Ink of ish. Every other
// color of a page is a color of the theme of VS Code.

import { RULER_COLORS } from "./mark";

function accents(kind: "light" | "dark"): string {
  return `--ish-local: ${RULER_COLORS.local[kind]}; --ish-server: ${RULER_COLORS.remote[kind]}; ` +
    `--ish-on: ${kind === "light" ? "#ffffff" : "#1a1a19"};`;
}

/**
 * The accent variables of a page: `--ish-accent` is the accent of this
 * machine, or of the server on a body of class `remote`.
 */
export const ACCENT_CSS = `
  body { ${accents("dark")} --ish-accent: var(--ish-local); }
  body.vscode-light, body.vscode-high-contrast-light { ${accents("light")} }
  body.remote { --ish-accent: var(--ish-server); }`;
