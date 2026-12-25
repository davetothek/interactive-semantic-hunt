// The script of a page, as a test runs it: each script of the page with
// the nonce, in their order.

import { strict as assert } from "node:assert";

export function pageScript(html: string, nonce: string): string {
  const found = [...html.matchAll(new RegExp(`<script nonce="${nonce}">([\\s\\S]*?)</script>`, "g"))];
  assert.ok(found.length > 0);
  return found.map((match) => match[1]).join("\n");
}
