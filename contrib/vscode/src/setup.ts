// Find the commands of ish on this machine, and name the way to install them.
//
// VS Code started from a menu often has no PATH of a shell. A command
// that uv or pipx put in the folder of the user is then on the machine
// and still not found, so look in that folder too. When ish is not
// installed, name the tool that installs it. Each question goes through
// *machine*, so this module needs no editor and no disk to test.

import * as path from "node:path";

/** The name of ish on PyPI. */
export const PACKAGE = "interactive-semantic-hunt";

/** Where the README says how to install ish and a backend. */
export const INSTALL_GUIDE =
  "https://github.com/davetothek/interactive-semantic-hunt#install";

/** What this module asks of the machine it runs on. */
export interface Machine {
  platform: NodeJS.Platform;
  home: string;
  env: Record<string, string | undefined>;
  /** Whether *file* is a file. */
  isFile(file: string): boolean;
}

/** A tool that installs ish, and the arguments that do it. */
export interface Installer {
  tool: "uv" | "pipx";
  args: string[];
}

/** The path rules of the system of *machine*, which a test may set. */
function rules(machine: Machine): path.PlatformPath {
  return machine.platform === "win32" ? path.win32 : path.posix;
}

/**
 * The folders where the tools of a user are, which the PATH of a menu
 * leaves out. uv and pipx put a command in `~/.local/bin` on every
 * system. The others are where a tool manager or an installer puts uv
 * and pipx themselves.
 */
export function toolFolders(machine: Machine): string[] {
  const lib = rules(machine);
  const folders = [lib.join(machine.home, ".local", "bin")];
  if (machine.platform === "win32") {
    return folders;
  }
  return [
    ...folders,
    lib.join(machine.home, ".local", "share", "mise", "shims"),
    lib.join(machine.home, ".cargo", "bin"),
    "/opt/homebrew/bin",
    "/usr/local/bin",
  ];
}

/** The file names *command* can have: on Windows, with each extension that runs. */
function names(command: string, machine: Machine): string[] {
  if (machine.platform !== "win32" || rules(machine).extname(command) !== "") {
    return [command];
  }
  const extensions = (machine.env.PATHEXT ?? ".EXE;.CMD;.BAT").split(";");
  return extensions.filter((ext) => ext !== "").map((ext) => command + ext.toLowerCase());
}

/**
 * Return the file that *command* runs, or undefined when the machine has
 * none. A command with a folder in it names one file. A bare name is
 * looked for on the PATH, then in the folders of uv and pipx.
 */
export function find(command: string, machine: Machine): string | undefined {
  const lib = rules(machine);
  if (command.includes("/") || command.includes("\\")) {
    return names(command, machine).find((file) => machine.isFile(file));
  }
  const listed = machine.env.PATH ?? machine.env.Path ?? "";
  const folders = [
    ...listed.split(lib.delimiter).filter((folder) => folder !== ""),
    ...toolFolders(machine),
  ];
  for (const folder of folders) {
    for (const name of names(command, machine)) {
      const file = lib.join(folder, name);
      if (machine.isFile(file)) {
        return file;
      }
    }
  }
  return undefined;
}

/** Return the tool that can install ish here: uv first, then pipx. */
export function installer(machine: Machine): Installer | undefined {
  if (find("uv", machine) !== undefined) {
    return { tool: "uv", args: ["tool", "install", PACKAGE] };
  }
  if (find("pipx", machine) !== undefined) {
    return { tool: "pipx", args: ["install", PACKAGE] };
  }
  return undefined;
}

/** The command line of *found*, as a person types it in a terminal. */
export function installLine(found: Installer): string {
  return [found.tool, ...found.args].join(" ");
}

/**
 * Return the line that sets ish up, as a terminal runs it. With *url*,
 * the line also names the server of the team and signs in to it. Return
 * undefined for a URL that is no URL of a server.
 */
export function setupLine(url: string): string | undefined {
  const given = url.trim();
  if (given === "") {
    return "ish setup";
  }
  if (!/^https?:\/\/[^\s'"]+$/.test(given)) {
    return undefined;
  }
  return `ish setup --url '${given}'`;
}
