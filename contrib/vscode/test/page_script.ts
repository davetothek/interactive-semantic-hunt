// The script of a page, as a test runs it: each script of the page with
// the nonce, in their order.

import { strict as assert } from "node:assert";

export function pageScript(html: string, nonce: string): string {
  const found = [...html.matchAll(new RegExp(`<script nonce="${nonce}">([\\s\\S]*?)</script>`, "g"))];
  assert.ok(found.length > 0);
  return found.map((match) => match[1]).join("\n");
}

/** A canvas that measures one for each character of a text. */
export const canvas = () => ({ getContext: () => ({ font: "", measureText: (text: string) => ({ width: text.length }) }) });

/** What a page needs to watch the width of a field. *watch* gets the function that a new width runs. */
export function measuring(watch: (run: () => void) => void) {
  return {
    getComputedStyle: () => ({ font: "" }),
    ResizeObserver: class {
      constructor(run: () => void) {
        watch(run);
      }
      observe(): void {}
    },
  };
}

/**
 * The `execCommand` of a document that types in *field*, as far as a page
 * uses it: "delete" takes the selection out, and tells of the input. *ran*
 * gets each command, because a page that writes the value itself ends the undo.
 */
export function deleting(field: () => { value: string; listeners: Map<string, (event: never) => void> }, ran: string[] = []) {
  return (command: string): boolean => {
    assert.equal(command, "delete");
    ran.push(command);
    const made = field() as ReturnType<typeof field> & { selectionStart: number; selectionEnd?: number };
    const { selectionStart: start, selectionEnd: end = made.value.length } = made;
    made.value = made.value.slice(0, start) + made.value.slice(end);
    made.listeners.get("input")?.({ type: "input" } as never);
    return true;
  };
}
