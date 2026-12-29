// A stand-in for `ish remote mcp`, for the test of the picker.
//
// Answer a search with two results of a tree that this machine does not
// hold. A query with `type:c` finds nothing, and one with `unread` fails as
// a tree with no index does. No daemon refreshes an index. Write each call to the file that FAKE_REMOTE_LOG names. An open of
// `slow.py` waits until the file beside it, with `.go`, exists.

import * as fs from "node:fs";
import * as readline from "node:readline";

const LOG = process.env.FAKE_REMOTE_LOG ?? "";

function entry(path: string, symbol: string, start: number): Record<string, unknown> {
  const location = { kind: "lines", start, end: start + 2 };
  return { path, symbol, kind: "function", type: "code", location, url: "", score: 0.9 };
}

function send(id: number, result: unknown): void {
  process.stdout.write(`${JSON.stringify({ jsonrpc: "2.0", id, result })}\n`);
}

function said(id: number, text: string, meta?: Record<string, unknown>): void {
  send(id, { content: [{ type: "text", text }], isError: false, ...(meta && { _meta: meta }) });
}

function failed(id: number, text: string): void {
  send(id, { content: [{ type: "text", text }], isError: true });
}

function open(id: number, file: string): void {
  const answer = () => said(id, JSON.stringify({ file: `/run/ish/${file}`, first: 4, last: 6, note: "" }));
  if (file !== "slow.py") {
    answer();
    return;
  }
  const timer = setInterval(() => {
    if (fs.existsSync(`${LOG}.go`)) {
      clearInterval(timer);
      answer();
    }
  }, 5);
}

readline.createInterface({ input: process.stdin }).on("line", (line) => {
  const { id, method, params } = JSON.parse(line);
  if (id === undefined) {
    return;
  }
  if (method === "initialize") {
    send(id, { protocolVersion: "2025-06-18", serverInfo: { name: "fake" } });
    return;
  }
  const { name, arguments: args } = params;
  fs.appendFileSync(LOG, `${JSON.stringify({ pid: process.pid, name, args })}\n`);
  if (name === "search_code" && String(args.query).includes("type:c")) {
    const nothing = { text: "No type has the name c.", step: "Press Tab after type: to see the names." };
    said(id, "", { results: [], nothing, ...(!String(args.query).endsWith(" ") && { typing: true }) });
  } else if (name === "search_code" && String(args.query).includes("unread")) {
    failed(id, "ish has no index of the tree.");
  } else if (name === "refresh_index") {
    failed(id, "ish cannot start its daemon.");
  } else if (name === "search_code") {
    const entries = [entry("src/far.py", "reset", 12), entry("slow.py", "slow", 1)];
    said(id, "", { results: ["a", "b"], entries });
  } else if (name === "open_source") {
    open(id, String(args.file));
  } else if (name === "chat") {
    said(id, JSON.stringify({ chat: "c1", text: "It resets.", cited: [], searched: [] }));
  } else if (name === "complete_filter") {
    said(id, JSON.stringify({ text: args.text, candidates: [] }));
  } else {
    said(id, "{}");
  }
});
