import "./vscode_stub";
import { strict as assert } from "node:assert";
import { beforeEach, test } from "node:test";
import { type Listed, type OpenHost, openSource, previewSource } from "../src/opening";
import type { Copy } from "../src/serverSource";
import * as vscode from "./fake_vscode";

/** The stand-in gives the window no active editor of its own. */
const view = vscode.window as unknown as { activeTextEditor?: unknown };

/** Put the person in *file*. */
function goTo(file: string | undefined): void {
  view.activeTextEditor =
    file === undefined ? undefined : { document: { uri: { toString: () => file } } };
}

/** Each file that an editor showed. */
function opened(): string[] {
  return vscode.documents.map(({ uri }) => (uri as { fsPath: string }).fsPath);
}

/** A server whose copies arrive when the test says so. */
class Late {
  private readonly waiting = new Map<string, (copy: Copy) => void>();
  readonly marked: number[] = [];

  readonly host: OpenHost = {
    marks: () =>
      ({ show: (_editor: unknown, first: number) => this.marked.push(first) }) as never,
    copies: {
      look: (_root, { path }) => this.wait(path),
      want: (_root, { path }) => this.wait(path),
    },
  };

  private wait(path: string): Promise<Copy> {
    return new Promise((resolve) => this.waiting.set(path, resolve));
  }

  arrive(path: string, note = "", more: Partial<Copy> = {}): void {
    this.waiting.get(path)?.({ file: `/run/${path}`, first: 7, last: 9, note, ...more });
  }
}

function listed(path: string, onServer = true): Listed {
  return { root: "/tree", source: { path, symbol: "f", startLine: 3, endLine: 5 }, onServer, query: "q" };
}

const always = () => true;

beforeEach(() => {
  goTo("/tree/first.py");
  vscode.documents.length = 0;
  vscode.shown.length = 0;
  vscode.browsed.length = 0;
  vscode.browser.opens = true;
});

test("a source of the server that arrives late does not cover a newer open", async () => {
  const late = new Late();
  const slow = openSource(listed("slow.py"), late.host);
  await openSource(listed("here.py", false), late.host);
  late.arrive("slow.py", "the file is too large");
  await slow;
  assert.deepEqual(opened(), ["/tree/here.py"]);
  assert.deepEqual(late.marked, [3]);
  assert.ok(!vscode.shown.some((message) => message.includes("too large")));
});

test("of two opens of the server, the newest one shows, whichever arrives last", async () => {
  const late = new Late();
  const both = [openSource(listed("a.py"), late.host), openSource(listed("b.py"), late.host)];
  late.arrive("b.py");
  await both[1];
  late.arrive("a.py");
  await both[0];
  assert.deepEqual(opened(), ["/run/b.py"]);
});

test("an open that arrives after the person went to another file says so, and shows nothing", async () => {
  const late = new Late();
  const open = openSource(listed("slow.py"), late.host);
  goTo("/tree/second.py");
  late.arrive("slow.py");
  await open;
  assert.deepEqual(opened(), []);
  assert.equal(
    vscode.shown.at(-1),
    "ish: did not open slow.py: you went to another file before it arrived",
  );
});

test("a preview that arrives after the person went to another file shows nothing", async () => {
  const late = new Late();
  const preview = previewSource(listed("slow.py"), late.host, always);
  goTo("/tree/second.py");
  late.arrive("slow.py", "the file is too large");
  assert.equal(await preview, false);
  assert.deepEqual(opened(), []);
  assert.deepEqual(vscode.shown, []);
});

test("a preview changes the active editor, and an open after it still shows", async () => {
  const late = new Late();
  const open = openSource(listed("wanted.py"), late.host);
  const preview = previewSource(listed("looked.py"), late.host, always);
  late.arrive("looked.py");
  assert.equal(await preview, true);
  // VS Code makes the preview the active editor, though it takes no focus.
  goTo(String(vscode.documents[0].uri));
  late.arrive("wanted.py", "the server gives a part");
  await open;
  assert.deepEqual(opened(), ["/run/looked.py", "/run/wanted.py"]);
  assert.ok(vscode.shown.includes("ish: the server gives a part"));
});

test("a preview that is no longer current when its editor shows leaves no mark", async () => {
  const late = new Late();
  let asked = 0;
  // The highlight moves on while the editor opens.
  const preview = previewSource(listed("a.py", false), late.host, () => ++asked === 1);
  assert.equal(await preview, true);
  assert.deepEqual(late.marked, []);
});

const PAGE = "https://wiki.example.com/pages/viewpage.action?pageId=12345";

/** A result whose original is a web page, as `entries` gives it. */
function wiki(path: string, onServer: boolean): Listed {
  const found = listed(path, onServer);
  return { ...found, source: { ...found.source, page: PAGE } };
}

test("a result with a page opens the page in the browser, and asks no server for a copy", async () => {
  const late = new Late();
  await openSource(wiki("Start (12345).md", false), late.host);
  await openSource(wiki("Start (12345).md", true), late.host);
  assert.deepEqual(vscode.browsed, [PAGE, PAGE]);
  assert.deepEqual(opened(), []);
  assert.deepEqual(vscode.shown, []);
});

test("a page that only the reply of open_source names opens in the browser", async () => {
  // A kept chat gives a path alone, and the server says that it is a page.
  const late = new Late();
  const open = openSource(listed("Start (12345).md"), late.host);
  late.arrive("Start (12345).md", "", { page: PAGE });
  await open;
  assert.deepEqual(vscode.browsed, [PAGE]);
  assert.deepEqual(opened(), []);
});

test("a preview of a page still shows the text that ish read", async () => {
  const late = new Late();
  const preview = previewSource(wiki("Start (12345).md", true), late.host, always);
  late.arrive("Start (12345).md", "", { page: PAGE });
  assert.equal(await preview, true);
  assert.deepEqual(opened(), ["/run/Start (12345).md"]);
  assert.deepEqual(vscode.browsed, []);
});

test("a page that no browser opens shows its address", async () => {
  vscode.browser.opens = false;
  await openSource(wiki("Start (12345).md", true), new Late().host);
  assert.deepEqual(vscode.shown, [`ish: the page did not open. Its address is ${PAGE}`]);
});
