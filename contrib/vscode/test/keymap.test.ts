// Which keymap the views use: the setting, else what ish says.

import { strict as assert } from "node:assert";
import { test } from "node:test";

import { Keymap, type KeymapName, type KeymapSetting } from "../src/keymap";

/** A view that reads one folder, and records each keymap it gets. */
function view(folder: string | undefined) {
  const got: KeymapName[] = [];
  const made = { at: folder, got, folder: () => made.at, setKeymap: (name: KeymapName) => void got.push(name) };
  return made;
}

function started(set: KeymapSetting, ...views: Array<ReturnType<typeof view>>) {
  const setting = { value: set };
  const keymap = new Keymap(() => setting.value, views);
  keymap.check();
  return { keymap, setting };
}

test("auto follows the server of the folder, and a server that says nothing changes nothing", () => {
  const shown = view("/a");
  const { keymap } = started("auto", shown);
  keymap.tell("/a", "vim");
  keymap.tell("/a", "vim");
  keymap.tell("/a", undefined);
  assert.deepEqual(shown.got, ["vim"]);
  keymap.tell("/a", "standard");
  assert.deepEqual(shown.got, ["vim", "standard"]);
});

test("the server of another folder changes no view, and each view reads its own", () => {
  const first = view("/a");
  const second = view("/b");
  const { keymap } = started("auto", first, second);
  keymap.tell("/a", "vim");
  keymap.tell("/b", "standard");
  assert.deepEqual(first.got, ["vim"]);
  assert.deepEqual(second.got, []);
  // A view that reads another folder takes the value of that folder.
  second.at = "/a";
  keymap.check();
  assert.deepEqual(second.got, ["vim"]);
  // A folder that no server told of keeps what the view has.
  first.at = "/c";
  keymap.check();
  assert.deepEqual(first.got, ["vim"]);
});

test("the setting wins over the config, and a change of it applies at once", () => {
  const shown = view("/a");
  const { keymap, setting } = started("standard", shown);
  keymap.tell("/a", "vim");
  assert.deepEqual(shown.got, []);
  setting.value = "vim";
  keymap.check();
  setting.value = "standard";
  keymap.check();
  setting.value = "auto";
  keymap.check();
  assert.deepEqual(shown.got, ["vim", "standard", "vim"]);
});

test("a setting of vim holds before any server starts, and auto drops it again", () => {
  const shown = view(undefined);
  const { keymap, setting } = started("vim", shown);
  setting.value = "auto";
  keymap.check();
  assert.deepEqual(shown.got, ["vim", "standard"]);
});

test("a view knows its keymap once the setting or a server of its folder gives one", () => {
  const known: boolean[] = [];
  const shown = { ...view("/a"), at: "/a", folder: () => shown.at, setKnown: (value: boolean) => void known.push(value) };
  const { keymap, setting } = started("auto", shown);
  keymap.tell("/b", "standard");
  keymap.tell("/a", undefined);
  assert.deepEqual(known, []);
  keymap.tell("/a", "standard");
  keymap.tell("/a", "standard");
  assert.deepEqual(known, [true]);
  // The view keeps the keymap in a folder with no server, and that folder can want the other one.
  shown.at = "/c";
  keymap.check();
  assert.deepEqual(known, [true, false]);
  setting.value = "standard";
  keymap.check();
  assert.deepEqual(known, [true, false, true]);
});
