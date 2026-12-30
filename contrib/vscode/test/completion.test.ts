import * as assert from "node:assert/strict";
import { test } from "node:test";

import { asksAbout, isFilterWord, lastWord, offerPlace, takeCandidate } from "../src/completion";

test("a query asks about something when it holds a word that is no filter", () => {
  assert.equal(asksAbout("how does the gate work"), true);
  assert.equal(asksAbout("type:doc how does the gate work"), true);
  assert.equal(asksAbout(""), false);
  assert.equal(asksAbout("   "), false);
  assert.equal(asksAbout("type:code"), false);
  assert.equal(asksAbout("type:code under:/src/ lang:"), false);
  assert.equal(asksAbout("type:"), false);
});

test("the last word follows the last space", () => {
  assert.equal(lastWord("state machine ty"), "ty");
  assert.equal(lastWord("ty"), "ty");
  assert.equal(lastWord("state machine "), "");
});

test("any white space starts a word, and stays before a candidate", () => {
  for (const space of ["\n", "\t", "\n\n", "\u00a0", " \n "]) {
    assert.equal(lastWord(`why${space}type:co`), "type:co");
    assert.equal(lastWord(`why${space}`), "");
    assert.equal(isFilterWord(`why${space}type:co`), true);
    assert.equal(takeCandidate(`why${space}type:co`, "code"), `why${space}type:code `);
  }
});

test("a prefix of a key is a filter word", () => {
  assert.equal(isFilterWord("t"), true);
  assert.equal(isFilterWord("state machine un"), true);
});

test("a key with a value under way is a filter word", () => {
  assert.equal(isFilterWord("lang:cp"), true);
  assert.equal(isFilterWord("type:"), true);
});

test("an ordinary word is not", () => {
  assert.equal(isFilterWord("exposure"), false);
  assert.equal(isFilterWord("state machine "), false);
  assert.equal(isFilterWord(""), false);
});

test("a value candidate is written after its key with a space", () => {
  assert.equal(takeCandidate("state lang:cp", "cpp"), "state lang:cpp ");
  assert.equal(takeCandidate("under:/s", "/src/"), "under:/src/ ");
});

test("a key candidate replaces the word and takes no space", () => {
  assert.equal(takeCandidate("state ty", "type:"), "state type:");
  assert.equal(takeCandidate("ty", "type:"), "type:");
});

test("label: is a filter word, as the server reads it", () => {
  assert.equal(isFilterWord("watchdog la"), true);
  assert.equal(isFilterWord("label:hw"), true);
  assert.equal(takeCandidate("watchdog label:hw", "hwe"), "watchdog label:hwe ");
  assert.equal(takeCandidate("watchdog la", "label:"), "watchdog label:");
});

test("a label to leave out completes as a whole value, also after a comma", () => {
  assert.equal(isFilterWord("label:-"), true);
  assert.equal(takeCandidate("watchdog label:-o", "-old"), "watchdog label:-old ");
  assert.equal(takeCandidate("label:board,-", "board,-old"), "label:board,-old ");
});

test("the filter words go after the word at the cursor, with a space where one is missing", () => {
  assert.deepEqual(offerPlace("", 0), { text: "", gap: "" });
  assert.deepEqual(offerPlace("refresh start", 3), { text: "refresh", gap: " " });
  assert.deepEqual(offerPlace("refresh start", 7), { text: "refresh", gap: " " });
  assert.deepEqual(offerPlace("refresh start", 8), { text: "refresh start", gap: " " });
  assert.deepEqual(offerPlace("refresh ", 8), { text: "refresh ", gap: "" });
  assert.deepEqual(offerPlace("why\nnot", 2), { text: "why", gap: " " });
});
