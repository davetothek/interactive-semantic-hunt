import * as assert from "node:assert/strict";
import { test } from "node:test";

import {
  changeSide,
  dropOldChatSide,
  nextSideName,
  OLD_CHAT_SIDE,
  SIDE_CHOICES,
  sideItems,
  SideWatch,
  tellEach,
} from "../src/side";
import type { Mode } from "../src/source";

test("each menu lists the same three choices in the same words", () => {
  assert.deepEqual(
    SIDE_CHOICES.map((choice) => [choice.mode, choice.label]),
    [
      ["auto", "$(arrow-swap) Automatic"],
      ["local", "$(vm) This machine"],
      ["remote", "$(cloud) The server"],
    ],
  );
  assert.deepEqual(
    sideItems("remote").map((item) => item.description),
    [undefined, undefined, "current"],
  );
});

test("one function changes the side, and writes only a change", async () => {
  const written: Mode[] = [];
  const write = async (mode: Mode) => {
    written.push(mode);
  };
  assert.equal(await changeSide("auto", "remote", write), true);
  assert.equal(await changeSide("remote", "remote", write), false);
  assert.equal(await changeSide("remote", undefined, write), false);
  assert.deepEqual(written, ["remote"]);
});

test("the words of the next side follow what is known, else the setting", () => {
  assert.equal(nextSideName("auto", true), "this machine");
  assert.equal(nextSideName("auto", false), "the server");
  assert.equal(nextSideName("local", undefined), "this machine");
  assert.equal(nextSideName("remote", undefined), "the server");
  assert.equal(nextSideName("auto", undefined), "this machine or the server");
});

test("the side that an older release kept for the chat is deleted, not copied", async () => {
  const kept = new Map<string, unknown>([[OLD_CHAT_SIDE, "remote"]]);
  const state = {
    get: <T>(key: string) => kept.get(key) as T | undefined,
    update: async (key: string, value: unknown) => {
      if (value === undefined) {
        kept.delete(key);
      } else {
        kept.set(key, value);
      }
    },
  };
  await dropOldChatSide(state);
  assert.equal(kept.has(OLD_CHAT_SIDE), false);
  assert.equal(kept.size, 0);
  assert.equal(dropOldChatSide(state), undefined);
});

test("an edit of the setting tells each place once, and another setting tells none", () => {
  let setting: Mode = "auto";
  const told: Mode[] = [];
  const watch = new SideWatch(
    () => setting,
    (mode) => told.push(mode),
  );
  watch.check();
  assert.deepEqual(told, []);
  setting = "remote";
  watch.check();
  watch.check();
  assert.deepEqual(told, ["remote"]);
  setting = "auto";
  watch.check();
  assert.deepEqual(told, ["remote", "auto"]);
});

test("a listener of the side waits for no other, and each error is caught", async () => {
  const told: string[] = [];
  const failed: unknown[] = [];
  void tellEach(
    [
      () => new Promise<void>(() => told.push("slow")),
      () => Promise.reject(new Error("gone")),
      () => undefined,
      async () => {
        told.push("quick");
      },
    ],
    (error) => failed.push(error),
  );
  await new Promise((resolve) => setImmediate(resolve));
  assert.deepEqual(told, ["slow", "quick"]);
  assert.equal(failed.length, 1);
});
