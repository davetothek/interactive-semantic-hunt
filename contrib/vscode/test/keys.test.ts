// The words of the keys: each copy of `vocabulary.py`, and the entries
// of a key bar that a view builds from them.

import { strict as assert } from "node:assert";
import { test } from "node:test";

import {
  ASK_KEY, BAR_LABELS, barKey, CHAT_ACTIONS, CHAT_HELP, copied, HELP_GROUPS, HELP_LABELS, keyBar, LARGE_KEY,
  SEARCH_PLACEHOLDER,
} from "../src/keys";
import { CHAT_BAR, CHAT_KEYS } from "../src/chat";
import { KEY_BAR, KEY_HELP } from "../src/searchPage";
import { pythonDict, pythonSource, pythonText } from "./python_words";

/** Whether *words* have the texts and the order of *name* of `vocabulary.py`. */
function same(words: Record<string, string>, name: string): void {
  // The order counts, which a comparison of two objects does not see.
  assert.deepEqual(Object.entries(words), Object.entries(pythonDict("vocabulary.py", name)), name);
}

test("the shared keys have the labels and the order of every front end", () => {
  same(BAR_LABELS, "BAR_LABELS");
  same(HELP_LABELS, "HELP_LABELS");
  assert.deepEqual(Object.keys(BAR_LABELS), Object.keys(pythonDict("vocabulary.py", "Shared")));
});

test("the actions of a chat have the labels and the order of every front end", () => {
  same(CHAT_ACTIONS, "ChatAction");
  same(CHAT_HELP, "CHAT_HELP");
});

test("the headings of the key card, the keys, and the texts are those of every front end", () => {
  same(HELP_GROUPS, "HelpGroup");
  assert.equal(ASK_KEY, pythonText("vocabulary.py", "ASK_KEYS_WINDOW"));
  assert.equal(LARGE_KEY, pythonText("vocabulary.py", "LARGE_KEY"));
  assert.equal(SEARCH_PLACEHOLDER, pythonText("vocabulary.py", "SEARCH_PLACEHOLDER"));
  assert.match(pythonSource("vocabulary.py"), /def copied\([^]*?return f"Copied \{what\}"/);
  assert.equal(copied("rows.py:68"), "Copied rows.py:68");
});

test("a key bar writes ctrl as a caret, and Enter as its sign", () => {
  assert.deepEqual(["ctrl+y", "alt+Enter", "Enter", "Tab", "F1", "/"].map(barKey), ["^y", "alt+↵", "↵", "tab", "f1", "/"]);
});

test("a key bar follows the shared order, whatever order a view names its keys in", () => {
  const bar = keyBar({ KEYS: "F1", OPEN: "Enter" }, { LARGE: "ctrl+g", STOP: "Enter" });
  assert.deepEqual(bar.map(([key, label]) => [key, label]), [
    ["↵", "open"], ["f1", "keys"], ["↵", "stop"], ["^g", "large"],
  ]);
});

test("the bars of the two views name their keys", () => {
  assert.deepEqual(KEY_BAR.map(([key, label]) => `${key} ${label}`), [
    "↵ open", "^y copy", "alt+↵ ask", "tab complete", "f1 keys",
  ]);
  assert.deepEqual(CHAT_BAR.map(([key, label]) => `${key} ${label}`), [
    "↵ ask", "tab complete", "f1 keys", "↵ stop", "/ commands", "^g large",
  ]);
});

test("the key card of each view has the shared headings in their order", () => {
  const order = Object.values(HELP_GROUPS);
  for (const groups of [KEY_HELP, CHAT_KEYS]) {
    const titles = groups.map((group) => group.title);
    assert.deepEqual(titles, order.filter((title) => titles.includes(title)));
    assert.equal(new Set(titles).size, titles.length);
  }
  assert.deepEqual(KEY_HELP.map((group) => group.title), ["Query", "Results", "Preview", "View"]);
  assert.deepEqual(CHAT_KEYS.map((group) => group.title), ["Question", "Sources", "Chats", "View"]);
});
