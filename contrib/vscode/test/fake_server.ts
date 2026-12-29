// A stand-in for ish-mcp, for the client tests.
//
// Speak enough of the protocol to exercise the client: answer
// `initialize`, answer `tools/call` by tool name, and misbehave on
// request. Run it as `node fake_server.js`.

import { spawn } from "node:child_process";
import * as readline from "node:readline";

import { LISTED } from "./fake_commands";

interface Message {
  id?: number;
  method?: string;
  params?: { name?: string; arguments?: Record<string, unknown> };
}

function reply(id: number, result: unknown): void {
  process.stdout.write(JSON.stringify({ jsonrpc: "2.0", id, result }) + "\n");
}

function text(id: number, value: string, isError = false): void {
  reply(id, { content: [{ type: "text", text: value }], isError });
}

/** An ish of 0.21.0 or older lists its chats with no commands. */
const OLDER = process.argv.includes("--older");

/** How many times this process listed the chats. */
let listings = 0;

const lines = readline.createInterface({ input: process.stdin });
lines.on("line", (line) => {
  const message = JSON.parse(line) as Message;
  if (message.id === undefined) {
    return; // a notification takes no reply
  }
  const id = message.id;
  if (message.method === "initialize") {
    const keymap = process.argv.includes("--vim") ? { _meta: { keymap: "vim" } } : {};
    reply(id, { protocolVersion: "2025-06-18", serverInfo: { name: "fake" }, ...keymap });
    return;
  }
  if (message.method !== "tools/call") {
    process.stdout.write(
      JSON.stringify({
        jsonrpc: "2.0",
        id,
        error: { code: -32601, message: `Unknown method: ${message.method}` },
      }) + "\n",
    );
    return;
  }
  const name = message.params?.name;
  const args = message.params?.arguments ?? {};
  switch (name) {
    case "echo":
      text(id, JSON.stringify(args));
      return;
    case "fail":
      text(id, "the tool broke", true);
      return;
    case "slow":
      setTimeout(() => text(id, "late"), Number(args.ms ?? 200));
      return;
    case "split": {
      // Write one reply in two pieces, so the client has to buffer.
      const whole = JSON.stringify({
        jsonrpc: "2.0",
        id,
        result: { content: [{ type: "text", text: "joined" }], isError: false },
      });
      process.stdout.write(whole.slice(0, 10));
      setTimeout(() => process.stdout.write(whole.slice(10) + "\n"), 20);
      return;
    }
    case "noise":
      process.stderr.write("a warning on stderr\n");
      process.stdout.write("not json at all\n");
      text(id, "after the noise");
      return;
    case "crash":
      // Exit never returns, so the fall-through below is never taken.
      process.exit(3);
    case "search_code":
      if (args.query === "partial") {
        reply(id, {
          content: [{ type: "text", text: "[0.60] w.py:1-2  function  walrus\nno index here" }],
          isError: false,
          _meta: { note: "no index here" },
        });
        return;
      }
      if (args.query === "foo:1:2:") {
        reply(id, {
          content: [{ type: "text", text: "No results for 'foo:1:2:' under /tmp/tree." }],
          isError: false,
          _meta: { results: [] },
        });
        return;
      }
      if (args.query === "bracket") {
        // A note that starts as a result line does, and an entry that is no text.
        reply(id, {
          content: [{ type: "text", text: "[0.60] w.py:1-2  function  walrus\n[a note]" }],
          isError: false,
          _meta: { results: ["[0.60] w.py:1-2  function  walrus", 7], note: "[a note]" },
        });
        return;
      }
      if (args.query === "reason" || args.query === "bad reason") {
        const good = { text: "No type has the name x.", step: "Press Tab after type: to see the names." };
        reply(id, {
          content: [{ type: "text", text: "No results for 'reason' under /tmp/tree." }],
          isError: false,
          _meta: {
            results: [],
            nothing: args.query === "reason" ? good : { text: 3 },
            typing: args.query === "reason" ? true : "yes",
          },
        });
        return;
      }
      if (args.query === "entries") {
        reply(id, {
          content: [{ type: "text", text: "[0.60] w.py:1-2  function  walrus" }],
          isError: false,
          _meta: {
            results: ["[0.60] w.py:1-2  function  walrus"],
            entries: [{ path: "w.py", kind: "function", symbol: "walrus" }],
          },
        });
        return;
      }
      if (args.query === "nothing") {
        text(id, "ish has no index of /tree.", true);
        return;
      }
      text(
        id,
        [
          "[0.71] src/app.py:14-31  function  parse_config",
          "[0.52] docs/guide.md:1-9  section  Guide",
        ].join("\n"),
      );
      return;
    case "index_status":
      text(
        id,
        [
          "Index for /tree",
          "  refreshing: Reading 3 of 9 files",
          "  chunks   : 104",
        ].join("\n"),
      );
      return;
    case "grandchild": {
      // Start a process of its own, as ish starts claude for an answer.
      const started = spawn(process.execPath, ["-e", "setTimeout(() => {}, 60000)"], {
        stdio: "ignore",
      });
      text(id, String(started.pid));
      return;
    }
    case "chat":
      // A server that knows commands sends _meta. One of before them sends text alone.
      if (args.command !== undefined) {
        reply(id, {
          content: [{ type: "text", text: JSON.stringify({ chat: "c1", said: "Filters: type:doc" }) }],
          isError: false,
          _meta: { chat: "c1", filters: { type: ["doc"], label: [], under: "" } },
        });
        return;
      }
      text(id, JSON.stringify({ chat: "c1", text: "An answer." }));
      return;
    case "chats":
      listings++;
      text(id, JSON.stringify(OLDER ? { chats: [] } : { chats: [], commands: LISTED }));
      return;
    case "listings":
      text(id, String(listings));
      return;
    case "complete_filter":
      text(id, JSON.stringify({ text: "type:co", candidates: ["code", "config"] }));
      return;
    default:
      text(id, `Unknown tool: ${name}`, true);
  }
});
