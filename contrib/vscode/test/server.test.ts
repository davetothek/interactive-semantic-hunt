// Test the client against a fake server that speaks the protocol.

import * as assert from "node:assert/strict";
import { join } from "node:path";
import { test } from "node:test";

import { IshServer, parseCommands, parseStatus } from "../src/server";
import { LISTED } from "./fake_commands";

const FAKE = join(__dirname, "fake_server.js");

function fake(extra: Partial<ConstructorParameters<typeof IshServer>[0]> = {}) {
  return new IshServer({
    command: process.execPath,
    args: [FAKE],
    cwd: __dirname,
    timeoutMs: 5_000,
    ...extra,
  });
}

test("a tool call returns its text", async () => {
  const server = fake();
  try {
    const text = await server.callTool("echo", { query: "hello" });
    assert.deepEqual(JSON.parse(text), { query: "hello" });
    assert.equal(server.running, true);
  } finally {
    server.stop();
  }
});

test("the process is spawned once and reused", async () => {
  const server = fake();
  try {
    await server.callTool("echo", { n: 1 });
    const first = (server as unknown as { child: { pid: number } }).child.pid;
    await server.callTool("echo", { n: 2 });
    const second = (server as unknown as { child: { pid: number } }).child.pid;
    assert.equal(first, second);
  } finally {
    server.stop();
  }
});

test("a tool failure rejects with the reason", async () => {
  const server = fake();
  try {
    await assert.rejects(server.callTool("fail", {}), /the tool broke/);
  } finally {
    server.stop();
  }
});

test("replies are matched by id, whatever order they arrive in", async () => {
  const server = fake();
  try {
    const slow = server.callTool("slow", { ms: 150 });
    const quick = server.callTool("echo", { quick: true });
    assert.deepEqual(JSON.parse(await quick), { quick: true });
    assert.equal(await slow, "late");
  } finally {
    server.stop();
  }
});

test("a reply split across two writes is joined", async () => {
  const server = fake();
  try {
    assert.equal(await server.callTool("split", {}), "joined");
  } finally {
    server.stop();
  }
});

/** Wait until *ready* holds, or give up after a second. */
async function until(ready: () => boolean): Promise<void> {
  for (let waited = 0; waited < 1_000 && !ready(); waited += 10) {
    await new Promise((resolve) => setTimeout(resolve, 10));
  }
}

test("stderr goes to the log and stdout noise is ignored", async () => {
  const logged: string[] = [];
  const server = fake({ log: (line) => logged.push(line) });
  try {
    assert.equal(await server.callTool("noise", {}), "after the noise");
    // stderr is its own pipe, so it may land after the reply did.
    await until(() => logged.length > 0);
    assert.deepEqual(logged, ["a warning on stderr"]);
  } finally {
    server.stop();
  }
});

test("a server that exits settles what was pending and can restart", async () => {
  const reasons: string[] = [];
  const server = fake({ onStopped: (reason) => reasons.push(reason) });
  try {
    await assert.rejects(server.callTool("crash", {}), /stopped with code 3/);
    assert.equal(server.running, false);
    assert.deepEqual(reasons, ["the server stopped with code 3"]);
    // The next question starts a new process.
    assert.deepEqual(JSON.parse(await server.callTool("echo", { again: 1 })), {
      again: 1,
    });
    assert.equal(server.running, true);
  } finally {
    server.stop();
  }
});

test("a command that cannot start rejects rather than hangs", async () => {
  const reasons: string[] = [];
  const server = new IshServer({
    command: join(__dirname, "no-such-command"),
    cwd: __dirname,
    timeoutMs: 5_000,
    onStopped: (reason) => reasons.push(reason),
  });
  await assert.rejects(server.callTool("echo", {}), /cannot start/);
  assert.equal(server.running, false);
  assert.equal(reasons.length, 1);
});

test("a write to a server that reads no more fails the call, and nothing else", async () => {
  // The process ends its input and stays for a moment, so each write to it breaks.
  const deaf = `require("node:fs").closeSync(0);
    console.error("no server answers");
    setTimeout(() => process.exit(3), 300);`;
  const reasons: string[] = [];
  const uncaught: Error[] = [];
  const keep = (error: Error) => void uncaught.push(error);
  process.on("uncaughtException", keep);
  const server = fake({ args: ["-e", deaf], onStopped: (reason) => reasons.push(reason) });
  try {
    server.ensure();
    while (server.lastError === "") {
      await new Promise((resolve) => setTimeout(resolve, 5));
    }
    assert.equal(await server.available(), false);
    while (server.running) {
      await new Promise((resolve) => setTimeout(resolve, 5));
    }
    assert.deepEqual(uncaught, []);
    assert.deepEqual(reasons, ["the server stopped with code 3"]);
    assert.equal(server.lastError, "no server answers");
  } finally {
    server.stop();
    process.off("uncaughtException", keep);
  }
});

test("stop rejects what is in flight", async () => {
  const server = fake();
  const slow = server.callTool("slow", { ms: 2_000 });
  server.stop();
  await assert.rejects(slow, /was stopped/);
  assert.equal(server.running, false);
});

test("search returns only result lines", async () => {
  const server = fake();
  try {
    const found = await server.search("parse config", "/tree", 40);
    assert.equal(found.lines.length, 2);
    assert.match(found.lines[0], /^\[0\.71\]/);
    // A full answer, and an old server, give no note.
    assert.equal(found.note, undefined);
  } finally {
    server.stop();
  }
});

test("search gives the note of a partial answer from _meta, apart from the lines", async () => {
  const server = fake();
  try {
    assert.deepEqual(await server.search("partial", "/tree", 40), {
      lines: ["[0.60] w.py:1-2  function  walrus"],
      note: "no index here",
    });
  } finally {
    server.stop();
  }
});

test("search with no result gives no line, whatever the prose looks like", async () => {
  const server = fake();
  try {
    assert.deepEqual(await server.search("foo:1:2:", "/tree", 40), { lines: [] });
  } finally {
    server.stop();
  }
});

test("search reads the results from _meta, not from the text", async () => {
  const server = fake();
  try {
    assert.deepEqual(await server.search("bracket", "/tree", 40), {
      lines: ["[0.60] w.py:1-2  function  walrus"],
      note: "[a note]",
    });
  } finally {
    server.stop();
  }
});

test("search gives why nothing matched, and that a filter word is half typed", async () => {
  const server = fake();
  try {
    assert.deepEqual(await server.search("reason", "/tree", 40), {
      lines: [],
      nothing: { text: "No type has the name x.", step: "Press Tab after type: to see the names." },
      typing: true,
    });
    // Another shape, and none from an older server, give no field.
    assert.deepEqual(await server.search("bad reason", "/tree", 40), { lines: [] });
  } finally {
    server.stop();
  }
});

test("search passes on the entries of _meta beside the lines", async () => {
  const server = fake();
  try {
    assert.deepEqual(await server.search("entries", "/tree", 40), {
      lines: ["[0.60] w.py:1-2  function  walrus"],
      entries: [{ path: "w.py", kind: "function", symbol: "walrus" }],
    });
  } finally {
    server.stop();
  }
});

test("a tool reply gives its _meta, and a server that sends none gives the text alone", async () => {
  const server = fake();
  try {
    const steered = await server.callToolReply("chat", { command: "/type doc" });
    assert.deepEqual(JSON.parse(steered.text), { chat: "c1", said: "Filters: type:doc" });
    assert.deepEqual(steered.meta?.filters, { type: ["doc"], label: [], under: "" });
    const older = await server.callToolReply("chat", { question: "why?" });
    assert.deepEqual(older, { text: JSON.stringify({ chat: "c1", text: "An answer." }) });
  } finally {
    server.stop();
  }
});

test("a stopped server fails the call in flight, and the next call starts it again", async () => {
  // The Stop of the Chat view stops the server of the chat, because ish
  // reads no message while a call runs, so it cannot hear a cancel.
  const server = fake();
  try {
    const slow = server.callTool("slow", { ms: 2_000 });
    await new Promise((resolve) => setImmediate(resolve));
    server.stop();
    await assert.rejects(slow, /the server was stopped/);
    assert.equal(server.running, false);
    assert.equal(JSON.parse(await server.callTool("echo", { again: true })).again, true);
  } finally {
    server.stop();
  }
});

test("the count of starts moves as a process goes, before the next call starts one", async () => {
  // The count moved only when the next process started, after the view
  // had asked whether its model was still chosen, so the first question
  // after a Stop went out with no /model.
  const server = fake();
  try {
    assert.equal(server.starts, -1);
    await server.callTool("echo", {});
    const first = server.starts;
    assert.ok(first > 0);
    server.stop();
    assert.notEqual(server.starts, first);
    await server.callTool("echo", {});
    const second = server.starts;
    assert.ok(second > first);
    // A crash moves it too.
    await assert.rejects(server.callTool("crash", {}), /stopped with code 3/);
    assert.notEqual(server.starts, second);
  } finally {
    server.stop();
  }
});

test("a server made again counts on from the last process of any server", async () => {
  // A restart of the servers makes new objects. Each counted from 1, so
  // a chat whose model the first process held took the first process of
  // the new server for it, and sent no /model.
  const before = fake();
  const after = fake();
  try {
    await before.callTool("echo", {});
    const held = before.starts;
    before.stop();
    await after.callTool("echo", {});
    assert.notEqual(after.starts, held);
    assert.ok(after.starts > held);
  } finally {
    before.stop();
    after.stop();
  }
});

/** Whether a process with id *pid* is there. */
function alive(pid: number): boolean {
  try {
    process.kill(pid, 0);
    return true;
  } catch {
    return false;
  }
}

test(
  "a stop ends each process the server started, as claude for an answer",
  { skip: process.platform === "win32" ? "taskkill ends the tree on Windows" : false },
  async () => {
    // A server with no handler of SIGTERM left claude running, and it
    // spent the quota of the person after each Stop.
    const server = fake();
    let pid = 0;
    try {
      pid = Number(await server.callTool("grandchild", {}));
      assert.equal(alive(pid), true);
      const starts = server.starts;
      server.stop();
      // The group ends at once, and init takes a moment to reap it.
      const deadline = Date.now() + 5_000;
      while (alive(pid) && Date.now() < deadline) {
        await new Promise((resolve) => setTimeout(resolve, 20));
      }
      assert.equal(alive(pid), false);
      await server.callTool("echo", {});
      assert.ok(server.starts > starts);
    } finally {
      server.stop();
      if (pid > 0 && alive(pid)) {
        process.kill(pid);
      }
    }
  },
);

test("search of a tree that reaches nothing rejects with the text", async () => {
  const server = fake();
  try {
    await assert.rejects(server.search("nothing", "/tree", 40), /ish has no index of \/tree\./);
  } finally {
    server.stop();
  }
});

test("status reads what the refresh is doing and the chunk count", async () => {
  const server = fake();
  try {
    assert.deepEqual(await server.status("/tree"), {
      refreshing: "Reading 3 of 9 files",
      chunks: 104,
    });
  } finally {
    server.stop();
  }
});

test("complete reads the text and the candidates", async () => {
  const server = fake();
  try {
    assert.deepEqual(await server.complete("type:c", "/tree"), {
      text: "type:co",
      candidates: ["code", "config"],
    });
  } finally {
    server.stop();
  }
});

test("an idle status has no refreshing field", () => {
  const state = parseStatus("Index for x\n  refreshing: no\n  chunks   : 7\n");
  assert.deepEqual(state, { chunks: 7 });
});

test("a status says why a search leaves an index out", () => {
  const text = "Index for x\n  refreshing: no\n  left out : An older ish wrote it.\n  chunks   : 0\n";
  assert.deepEqual(parseStatus(text), { chunks: 0, leftOut: "An older ish wrote it." });
});

test("the status gives the reason of a refresh that failed", () => {
  const text = "Index for x\n  refreshing: no\n  chunks   : 0\n  problem  : /a: no model\n  problem  : /b: locked\n";
  assert.deepEqual(parseStatus(text), { chunks: 0, problem: "/a: no model /b: locked" });
});

test("a status with nothing readable is empty", () => {
  assert.deepEqual(parseStatus("garbage"), {});
});

test("the commands of a chat come from the chats listing, once for each process", async () => {
  const server = fake();
  try {
    assert.deepEqual(await server.chatCommands("/tree"), LISTED);
    assert.deepEqual(await server.chatCommands("/tree"), LISTED);
    assert.equal(await server.callTool("listings", {}), "1");
    server.stop();
    // A new process can be a newer ish, so it is asked again.
    assert.deepEqual(await server.chatCommands("/tree"), LISTED);
    assert.equal(await server.callTool("listings", {}), "1");
  } finally {
    server.stop();
  }
});

test("an older ish gives no commands of a chat, and the client keeps its own", async () => {
  const server = fake({ args: [FAKE, "--older"] });
  try {
    assert.equal(await server.chatCommands("/tree"), undefined);
  } finally {
    server.stop();
  }
});

test("a server that cannot list its chats gives no commands", async () => {
  const server = fake({ args: [FAKE], command: "ish-no-such-command" });
  assert.equal(await server.chatCommands("/tree"), undefined);
  server.stop();
});

test("an empty command gives no commands of a chat, and throws nothing", async () => {
  // spawn throws at once for an empty command, before any process runs.
  const server = fake({ command: "" });
  assert.equal(await server.chatCommands("/tree"), undefined);
  assert.equal(server.running, false);
});

test("the commands of a listing are read in order, and an entry that is no command is left out", () => {
  const reply = JSON.stringify({
    chats: [],
    commands: [
      { name: "/retry", argument: "", description: "ask again" },
      "not an entry",
      null,
      { name: "retry", description: "no slash" },
      { name: "/pin", argument: "N" },
    ],
  });
  assert.deepEqual(parseCommands(reply), [
    { name: "/retry", argument: "", description: "ask again" },
    { name: "/pin", argument: "N", description: "" },
  ]);
  assert.equal(parseCommands(JSON.stringify({ chats: [] })), undefined);
  assert.equal(parseCommands(JSON.stringify({ chats: [], commands: "all" })), undefined);
  assert.equal(parseCommands("null"), undefined);
  assert.equal(parseCommands("not json"), undefined);
});

test("the handshake of each process gives the keymap, and an older ish gives none", async () => {
  for (const [args, keymap] of [[[FAKE, "--vim"], "vim"], [[FAKE], undefined]] as const) {
    const told: unknown[] = [];
    const server = fake({ args: [...args], onKeymap: (value) => told.push(value) });
    try {
      await server.callTool("echo", {});
      assert.deepEqual(told, [keymap]);
    } finally {
      server.stop();
    }
  }
});
