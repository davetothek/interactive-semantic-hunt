// The words of the Python code of ish, for a test that pins a copy of them.

import { readFileSync } from "node:fs";
import { join } from "node:path";

const repo = join(__dirname, "..", "..", "..", "..");

/** The text of the module *file* of `ish.interfaces`. */
export function pythonSource(file: string): string {
  return readFileSync(join(repo, "src", "ish", "interfaces", file), "utf8");
}

/** The text that the module *file* gives to the constant *name*. */
export function pythonText(file: string, name: string): string {
  const found = new RegExp(`^${name} = "([^"]+)"`, "m").exec(pythonSource(file));
  if (found === null) {
    throw new Error(`${file} gives no text to ${name}`);
  }
  return found[1];
}

/**
 * The pairs of the dict or of the enum *name* in the Python file *file*,
 * in their order. A key such as `Shared.OPEN` reads as `OPEN`. A value
 * that names a constant of the file reads as the text of the constant.
 */
export function pythonDict(file: string, name: string): Record<string, string> {
  const source = pythonSource(file);
  const dict = source.indexOf(`${name} = {`);
  const from = dict >= 0 ? dict : source.indexOf(`class ${name}(StrEnum):`);
  if (from < 0) {
    throw new Error(`${file} has no ${name}`);
  }
  const rest = source.slice(from);
  const body = rest.slice(0, dict >= 0 ? rest.indexOf("}") : rest.indexOf("\n\n\n"));
  const pairs = body.matchAll(/(?:^ +|\{|, )(?:"(\w+)"|(?:\w+\.)?(\w+))(?:: | = )(?:"([^"]+)"|([A-Z_]+)\b)/gm);
  return Object.fromEntries(
    [...pairs].map(([, text, member, value, constant]) => [text ?? member, value ?? pythonText(file, constant)]),
  );
}
