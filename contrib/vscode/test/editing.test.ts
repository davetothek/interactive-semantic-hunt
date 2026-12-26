// The editing rules that the extension ships: they are the files of the
// Python package, the package keeps them, and they answer the table of
// cases that holds the Python rules.

import { strict as assert } from "node:assert";
import { spawnSync } from "node:child_process";
import { mkdtempSync, readFileSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { test } from "node:test";

import { editingScript, RULE_FILES } from "../src/vim";

const root = join(__dirname, "..", "..");
const repository = join(root, "..", "..");
const shipped = join(root, "out", "assets");

test("the build ships each file of the editing rules as the Python package holds it", () => {
  for (const name of RULE_FILES) {
    const source = join(repository, "src", "ish", "interfaces", "assets", name);
    assert.ok(readFileSync(join(shipped, name)).equals(readFileSync(source)), name);
  }
  assert.ok(editingScript().includes("var ishEditing"));
  assert.ok(editingScript().includes("var ishField"));
  assert.ok(!editingScript().includes("</script"));
});

test("the package builds the files, and leaves none of them out", () => {
  const manifest = JSON.parse(readFileSync(join(root, "package.json"), "utf8"));
  assert.equal(manifest.scripts["vscode:prepublish"], "npm run build");
  assert.match(manifest.scripts.build, /node scripts\/assets\.js/);
  const left = readFileSync(join(root, ".vscodeignore"), "utf8").split("\n");
  assert.deepEqual(left.filter((line) => line.startsWith("out/assets") || line === "out/**"), []);
});

interface Case {
  name: string;
  text: string;
  cursor: number;
  keys: string[];
  start?: string;
  single?: boolean;
  want: [string, number, string];
  actions?: string[];
}

interface State {
  normal: boolean;
}

interface Step {
  state: State;
  text: string;
  cursor: number;
  action?: string | null;
}

interface Rules {
  fresh(single?: boolean): State;
  press(state: State, text: string, cursor: number, key: string): Step;
  leaveInsert(state: State, text: string, cursor: number): Step;
}

/** What the keys of *item* leave, played as the Python test plays them. */
function played(rules: Rules, item: Case) {
  let state: State = rules.fresh(item.single);
  if (item.start !== "insert") {
    state = { ...state, normal: true, since: null } as State;
  }
  let { text, cursor } = item;
  const actions: string[] = [];
  for (const key of item.keys) {
    if (!state.normal && key !== "escape") {
      const all = Array.from(text);
      all.splice(cursor, 0, key);
      text = all.join("");
      cursor += 1;
      continue;
    }
    const step = state.normal
      ? rules.press(state, text, cursor, key)
      : rules.leaveInsert(state, text, cursor);
    ({ state, text, cursor } = step);
    if (step.action) {
      actions.push(step.action);
    }
  }
  return { want: [text, cursor, state.normal ? "normal" : "insert"], actions };
}

test("the shipped rules keep the table of cases", () => {
  // eslint-disable-next-line @typescript-eslint/no-require-imports
  const rules = require(join(shipped, "editing.js")) as Rules;
  const cases = JSON.parse(
    readFileSync(join(repository, "tests", "unit", "interfaces", "editing_cases.json"), "utf8"),
  ) as Case[];
  assert.ok(cases.length > 50);
  for (const item of cases) {
    assert.deepEqual(played(rules, item), { want: item.want, actions: item.actions ?? [] }, item.name);
  }
});

test("watch copies the files before it compiles", () => {
  const manifest = JSON.parse(readFileSync(join(root, "package.json"), "utf8"));
  assert.match(manifest.scripts.watch, /^node scripts\/assets\.js && tsc -watch/);
});

test("the build names a file of the editing rules that is missing", () => {
  const empty = mkdtempSync(join(tmpdir(), "ish-assets-"));
  try {
    const run = spawnSync(process.execPath, [join(root, "scripts", "assets.js"), empty, join(empty, "out")], {
      encoding: "utf8",
    });
    assert.equal(run.status, 1);
    assert.equal(run.stderr, `assets: ${join(empty, "editing.js")} is missing. Build from a checkout of ish.\n`);
  } finally {
    rmSync(empty, { recursive: true, force: true });
  }
});
