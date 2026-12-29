// Check the extension manifest against what the code provides.
//
// VS Code reads `package.json` and the code separately, so a command
// declared in one and missing from the other fails only when a person
// clicks it. Keep the two in step here.

import * as assert from "node:assert/strict";
import { readFileSync, existsSync } from "node:fs";
import { join } from "node:path";
import { test } from "node:test";

import { STATUS_COMMAND } from "../src/status";

const root = join(__dirname, "..", "..");
const manifest = JSON.parse(readFileSync(join(root, "package.json"), "utf8"));
const source = readFileSync(join(root, "src", "extension.ts"), "utf8");

test("the entry point the manifest names is built", () => {
  assert.ok(existsSync(join(root, manifest.main)), manifest.main);
});

test("every declared command is registered by the extension", () => {
  for (const command of manifest.contributes.commands) {
    assert.match(source, new RegExp(`"${command.command}"`), command.command);
  }
});

test("every command sits under the ish category", () => {
  for (const command of manifest.contributes.commands) {
    assert.equal(command.category, "ish", command.command);
  }
});

test("the extension declares no activation event of its own", () => {
  // A declared command activates the extension on its own since
  // VS Code 1.74, so an explicit list would only fall out of step.
  assert.deepEqual(manifest.activationEvents, []);
});

test("every keybinding names a declared command", () => {
  const declared = new Set(
    manifest.contributes.commands.map((c: { command: string }) => c.command),
  );
  for (const binding of manifest.contributes.keybindings ?? []) {
    assert.ok(declared.has(binding.command), binding.command);
  }
});

test("every setting the manifest declares is read by the extension", () => {
  const properties = manifest.contributes.configuration?.properties ?? {};
  for (const name of Object.keys(properties)) {
    const key = name.replace(/^ish\./, "");
    assert.match(source, new RegExp(`\\.get<[^>]+>\\("${key}"`), name);
  }
});

test("a binding on a plain key is scoped to the open picker", () => {
  // Tab means completion only while the picker is open. Bound without
  // a clause it would take Tab from every editor.
  for (const binding of manifest.contributes.keybindings ?? []) {
    if (!/[+]/.test(binding.key)) {
      assert.match(binding.when ?? "", /ish\.pickerOpen/, binding.key);
    }
  }
});

test("the chat view is in the secondary side bar, with the id the extension registers", () => {
  // The chat sits where the other chats of VS Code sit, and the
  // activity bar gets no icon for it.
  const [container] = manifest.contributes.viewsContainers.secondarySidebar;
  assert.ok(existsSync(join(root, container.icon)), container.icon);
  const [view] = manifest.contributes.views[container.id];
  assert.equal(view.type, "webview");
  const provider = readFileSync(join(root, "src", "chatView.ts"), "utf8");
  assert.match(provider, new RegExp(`static readonly id = "${view.id}"`));
});

test("the search view is in the activity bar, with the id the extension registers", () => {
  const [container] = manifest.contributes.viewsContainers.activitybar;
  assert.ok(existsSync(join(root, container.icon)), container.icon);
  const [view] = manifest.contributes.views[container.id];
  assert.equal(view.type, "webview");
  const provider = readFileSync(join(root, "src", "searchView.ts"), "utf8");
  assert.match(provider, new RegExp(`static readonly id = "${view.id}"`));
  const titled = manifest.contributes.menus["view/title"].filter(
    (entry: { when: string }) => entry.when === `view == ${view.id}`,
  );
  // A command of its own, so the Refresh of the view acts on the folder of the view.
  assert.deepEqual(titled.map((entry: { command: string }) => entry.command), ["ish.refreshView"]);
});

test("a button of a view title names a declared command", () => {
  const declared = new Set(
    manifest.contributes.commands.map((c: { command: string }) => c.command),
  );
  for (const entry of manifest.contributes.menus["view/title"]) {
    assert.ok(declared.has(entry.command), entry.command);
    assert.match(entry.when, /^view == ish\./);
  }
});

test("the menu of the editor searches a selection, and only when there is one", () => {
  const declared = new Set(
    manifest.contributes.commands.map((c: { command: string }) => c.command),
  );
  for (const entry of manifest.contributes.menus["editor/context"]) {
    assert.ok(declared.has(entry.command), entry.command);
    assert.equal(entry.when, "editorHasSelection");
  }
});

test("the status bar item opens a declared command", () => {
  const declared = manifest.contributes.commands.map((c: { command: string }) => c.command);
  assert.ok(declared.includes(STATUS_COMMAND), STATUS_COMMAND);
});

test("open to the side takes the key of Quick Open, only in the picker", () => {
  const bindings = (manifest.contributes.keybindings ?? []).filter(
    (binding: { command: string }) => binding.command === "ish.openToSide",
  );
  assert.deepEqual(
    bindings.map((b: { key: string; mac: string; when: string }) => [b.key, b.mac, b.when]),
    [["ctrl+enter", "cmd+enter", "inQuickOpen && ish.pickerOpen"]],
  );
});

test("ctrl+y copies the place and alt+enter asks the chat, only in the picker", () => {
  const keys = (command: string) =>
    (manifest.contributes.keybindings ?? [])
      .filter((binding: { command: string }) => binding.command === command)
      .map((b: { key: string; when: string }) => [b.key, b.when]);
  assert.deepEqual(keys("ish.copyPlace"), [["ctrl+y", "inQuickOpen && ish.pickerOpen"]]);
  assert.deepEqual(keys("ish.askQuery"), [["alt+enter", "inQuickOpen && ish.pickerOpen"]]);
});

test("the keys of the picker are declared, and the palette hides them", () => {
  const declared = manifest.contributes.commands.map((c: { command: string }) => c.command);
  const hidden = manifest.contributes.menus.commandPalette
    .filter((entry: { when: string }) => entry.when === "false")
    .map((entry: { command: string }) => entry.command);
  for (const command of ["ish.copyPlace", "ish.askQuery", "ish.openToSide", "ish.complete"]) {
    assert.ok(declared.includes(command), command);
    assert.ok(hidden.includes(command), command);
  }
});

test("the extension asks for a VS Code that has the secondary side bar", () => {
  // An extension can put a view there from VS Code 1.106.
  const [, minor] = /^\^1\.(\d+)\./.exec(manifest.engines.vscode) ?? [];
  assert.ok(Number(minor) >= 106, manifest.engines.vscode);
});

test("no key opens the chat until a person binds one", () => {
  for (const binding of manifest.contributes.keybindings ?? []) {
    assert.doesNotMatch(binding.command, /^ish\.(chat|newChat)/, binding.command);
  }
});

test("the chat view shows by a setting, so a hidden view stays hidden", () => {
  // A context key is set by code, which runs only once the extension
  // starts. A setting holds in a window where it has not started.
  const [container] = manifest.contributes.viewsContainers.secondarySidebar;
  const [view] = manifest.contributes.views[container.id];
  assert.equal(view.when, "config.ish.chat.show");
  const setting = manifest.contributes.configuration.properties["ish.chat.show"];
  assert.equal(setting.type, "boolean");
  assert.equal(setting.default, true);
});


test("each step of the walkthrough names a declared command and a page that ships", () => {
  const declared = new Set(manifest.contributes.commands.map((c: { command: string }) => c.command));
  const [walkthrough] = manifest.contributes.walkthroughs;
  const ignored = readFileSync(join(root, ".vscodeignore"), "utf8");
  for (const step of walkthrough.steps) {
    const named = /\(command:([\w.]+)\)/.exec(step.description);
    assert.ok(named !== null && declared.has(named[1]), step.id);
    assert.ok(existsSync(join(root, step.media.markdown)), step.media.markdown);
    assert.ok(!ignored.includes(step.media.markdown.split("/")[0]), step.media.markdown);
  }
});

test("a command that shows the chat puts the cursor in its box", () => {
  assert.match(source, /registerCommand\("ish\.chat", \(\) => openChat\(true\)\)/);
  assert.match(source, /await showChat\(show\);\s+if \(show\) \{\s+chatView\.focus\(\);/);
});

test("the page of the chat alone takes ctrl+g, and a command changes the size too", () => {
  // A binding beside the key of the page would change the size twice.
  const bindings = manifest.contributes.keybindings.filter(
    (binding: { command: string; key: string }) => binding.command === "ish.largeQuestion" || binding.key === "ctrl+g",
  );
  assert.deepEqual(bindings, []);
  assert.match(source, /registerCommand\("ish\.largeQuestion", \(\) => chatView\.toggleLarge\(\)\)/);
});

test("the menu of a row has its four actions, on a row alone", () => {
  const titles = new Map(
    manifest.contributes.commands.map((c: { command: string; title: string }) => [c.command, c.title]),
  );
  const menu: Array<{ command: string; when: string }> = manifest.contributes.menus["webview/context"];
  assert.deepEqual(menu.map((entry) => [titles.get(entry.command), entry.when]), [
    ["Open", "webviewSection == 'ish.row'"],
    ["Open to the Side", "webviewSection == 'ish.row'"],
    ["Copy Path and Line", "webviewSection == 'ish.row'"],
    ["Ask About This", "webviewSection == 'ish.row' && ishAsk"],
  ]);
  // The command palette has no row to name, so it shows none of the four.
  const hidden = manifest.contributes.menus.commandPalette
    .filter((entry: { when: string }) => entry.when === "false")
    .map((entry: { command: string }) => entry.command);
  for (const { command } of menu) {
    assert.ok(hidden.includes(command), command);
  }
});
