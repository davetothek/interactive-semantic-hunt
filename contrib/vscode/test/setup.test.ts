import { strict as assert } from "node:assert";
import { test } from "node:test";

import { find, installer, installLine, type Machine, setupLine, toolFolders } from "../src/setup";

/** A machine that holds *files*, with *folders* on its PATH. */
function machine(
  files: string[],
  folders: string[] = [],
  platform: NodeJS.Platform = "linux",
  env: Record<string, string | undefined> = {},
): Machine {
  const home = platform === "win32" ? "C:\\Users\\me" : "/home/me";
  const delimiter = platform === "win32" ? ";" : ":";
  return {
    platform,
    home,
    env: { PATH: folders.join(delimiter), ...env },
    isFile: (file) => files.includes(file),
  };
}

test("a command on the PATH is found there", () => {
  const here = machine(["/usr/bin/ish-mcp"], ["/usr/local/bin", "/usr/bin"]);
  assert.equal(find("ish-mcp", here), "/usr/bin/ish-mcp");
});

test("a command of uv or pipx is found with no PATH of a shell", () => {
  // VS Code started from a menu has the PATH of the desktop, not of the shell.
  const here = machine(["/home/me/.local/bin/ish-mcp"], ["/usr/bin"]);
  assert.equal(find("ish-mcp", here), "/home/me/.local/bin/ish-mcp");
  assert.equal(toolFolders(here)[0], "/home/me/.local/bin");
});

test("a tool that a manager or an installer placed is found too", () => {
  for (const file of [
    "/home/me/.local/share/mise/shims/uv",
    "/home/me/.cargo/bin/uv",
    "/opt/homebrew/bin/uv",
    "/usr/local/bin/uv",
  ]) {
    assert.equal(find("uv", machine([file], ["/usr/bin"])), file);
  }
  const windows = machine([], [], "win32");
  assert.deepEqual(toolFolders(windows), ["C:\\Users\\me\\.local\\bin"]);
});

test("the PATH comes before the folder of uv and pipx", () => {
  const files = ["/opt/ish/bin/ish-mcp", "/home/me/.local/bin/ish-mcp"];
  assert.equal(find("ish-mcp", machine(files, ["/opt/ish/bin"])), "/opt/ish/bin/ish-mcp");
});

test("a machine with no ish finds nothing", () => {
  assert.equal(find("ish-mcp", machine([], ["/usr/bin"])), undefined);
  assert.equal(find("ish-mcp", machine([], [], "linux", { PATH: undefined })), undefined);
});

test("a command with a folder names one file, and no other", () => {
  const here = machine(["/usr/bin/ish-mcp", "/srv/venv/bin/ish-mcp"], ["/usr/bin"]);
  assert.equal(find("/srv/venv/bin/ish-mcp", here), "/srv/venv/bin/ish-mcp");
  assert.equal(find("/srv/gone/bin/ish-mcp", here), undefined);
});

test("Windows finds a command by each extension that runs", () => {
  const file = "C:\\Users\\me\\.local\\bin\\ish-mcp.exe";
  const here = machine([file], ["C:\\Windows"], "win32");
  assert.equal(find("ish-mcp", here), file);
  assert.equal(find("ish-mcp.exe", here), file);
  assert.equal(find("C:\\Users\\me\\.local\\bin\\ish-mcp", here), file);
});

test("Windows reads its PATH under either spelling, and its own extensions", () => {
  const file = "C:\\Tools\\uv.cmd";
  const env = { PATH: undefined, Path: "C:\\Tools", PATHEXT: ".COM;.CMD;" };
  assert.equal(find("uv", machine([file], [], "win32", env)), file);
});

test("uv installs ish when the machine has it", () => {
  const here = machine(["/home/me/.local/bin/uv", "/usr/bin/pipx"], ["/usr/bin"]);
  const found = installer(here);
  assert.deepEqual(found, { tool: "uv", args: ["tool", "install", "interactive-semantic-hunt"] });
  assert.equal(installLine(found!), "uv tool install interactive-semantic-hunt");
});

test("pipx installs ish when the machine has no uv", () => {
  const found = installer(machine(["/usr/bin/pipx"], ["/usr/bin"]));
  assert.equal(installLine(found!), "pipx install interactive-semantic-hunt");
});

test("a machine with neither tool has no installer", () => {
  assert.equal(installer(machine(["/usr/bin/python3"], ["/usr/bin"])), undefined);
});


test("setup takes the defaults, or names the server of the team", () => {
  assert.equal(setupLine(""), "ish setup");
  assert.equal(setupLine("  "), "ish setup");
  assert.equal(
    setupLine(" https://ish.example.com/mcp "),
    "ish setup --url 'https://ish.example.com/mcp'",
  );
});

test("setup refuses a value a shell could read as more than a URL", () => {
  assert.equal(setupLine("ish.example.com"), undefined);
  assert.equal(setupLine("https://a.example.com/mcp; rm -rf ~"), undefined);
  assert.equal(setupLine("https://a.example.com/'x"), undefined);
});
