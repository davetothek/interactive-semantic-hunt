// Test when the status bar item asks the server, and what it draws,
// with a fake editor, a fake server, and a clock the test turns.

import * as assert from "node:assert/strict";
import { test } from "node:test";

import type { IndexState } from "../src/server";
import type { StatusView } from "../src/status";
import {
  STATUS_MAX_MS,
  STATUS_MS,
  type StatusHost,
  StatusPoller,
  type StatusServer,
  WATCH_LIMIT_MS,
  WATCH_MS,
} from "../src/statusPoller";

const ROOT = "/tree";

/** Let every promise that waits settle. */
function settle(): Promise<void> {
  return new Promise((resolve) => setImmediate(resolve));
}

/** A server whose answers the test sets, and that counts the calls. */
class FakeServer implements StatusServer {
  calls = 0;
  refreshes = 0;
  answers: Array<IndexState | Error> = [];
  /** A call that waits until the test lets it go. */
  hold: Promise<void> | undefined;

  async status(): Promise<IndexState> {
    this.calls++;
    await this.hold;
    const answer = this.answers.length > 1 ? this.answers.shift() : this.answers[0];
    if (answer === undefined || answer instanceof Error) {
      throw answer ?? new Error("the server stopped");
    }
    return answer;
  }

  async refresh(): Promise<void> {
    this.refreshes++;
  }
}

/** The editor: focus, the picker, the side, the server, the item, and a clock. */
class FakeHost implements StatusHost {
  focus = true;
  open = false;
  chosen: { local: boolean; remote: boolean } | undefined = { local: true, remote: false };
  up: FakeServer | undefined = new FakeServer();
  drawn: Array<StatusView | undefined> = [];
  /** Each refresh that ended: its tree, and why it failed. */
  ends: Array<[string, string | undefined]> = [];
  timers = new Map<number, { run: () => void; ms: number }>();
  private next = 0;

  focused(): boolean {
    return this.focus;
  }
  busy(): boolean {
    return this.open;
  }
  side(): { local: boolean; remote: boolean } | undefined {
    return this.chosen;
  }
  server(): StatusServer | undefined {
    return this.up;
  }
  draw(view: StatusView | undefined): void {
    this.drawn.push(view);
  }
  ended(root: string, failed: string | undefined): void {
    this.ends.push([root, failed]);
  }
  later(run: () => void, ms: number): unknown {
    this.timers.set(++this.next, { run, ms });
    return this.next;
  }
  cancel(handle: unknown): void {
    this.timers.delete(handle as number);
  }

  /** The text last drawn, or undefined for a hidden item. */
  get text(): string | undefined {
    return this.drawn.at(-1)?.text;
  }

  /** The waits of the timers that are set. */
  get waits(): number[] {
    return [...this.timers.values()].map((timer) => timer.ms);
  }

  /** Run each timer of *ms*, and let what it starts settle. */
  async fire(ms: number): Promise<void> {
    for (const [id, timer] of [...this.timers]) {
      if (timer.ms === ms) {
        this.timers.delete(id);
        timer.run();
      }
    }
    await settle();
  }
}

function setup(): { host: FakeHost; server: FakeServer; poller: StatusPoller } {
  const host = new FakeHost();
  const server = host.up as FakeServer;
  const poller = new StatusPoller(host);
  return { host, server, poller };
}

test("a poll draws the chunks of the index and the side", async () => {
  const { host, server, poller } = setup();
  server.answers = [{ chunks: 12431 }];
  poller.follow(ROOT);
  await settle();
  assert.equal(server.calls, 1);
  assert.equal(host.text, "$(database) ish · 12,431 chunks · this machine");
  poller.dispose();
});

test("the slow pace asks again at its interval", async () => {
  const { host, server, poller } = setup();
  server.answers = [{ chunks: 5 }];
  poller.follow(ROOT);
  await settle();
  assert.deepEqual(host.waits, [STATUS_MS]);
  await host.fire(STATUS_MS);
  assert.equal(server.calls, 2);
  assert.deepEqual(host.waits, [STATUS_MS]);
  poller.dispose();
  assert.deepEqual(host.waits, []);
});

test("a window without focus asks nothing, and asks when it gets focus", async () => {
  const { host, server, poller } = setup();
  server.answers = [{ chunks: 5 }];
  host.focus = false;
  poller.follow(ROOT);
  await host.fire(STATUS_MS);
  assert.equal(server.calls, 0);
  host.focus = true;
  await poller.poll();
  assert.equal(server.calls, 1);
  poller.dispose();
});

test("an open picker goes first, and the poll asks nothing", async () => {
  const { host, server, poller } = setup();
  server.answers = [{ chunks: 5 }];
  host.open = true;
  poller.follow(ROOT);
  await settle();
  assert.equal(server.calls, 0);
  poller.dispose();
});

test("a poll waits for the answer of the last one, and asks once", async () => {
  const { host, server, poller } = setup();
  server.answers = [{ chunks: 5 }];
  let go = (): void => undefined;
  server.hold = new Promise((resolve) => {
    go = resolve;
  });
  poller.follow(ROOT);
  await poller.poll();
  await poller.poll();
  assert.equal(server.calls, 1);
  go();
  await settle();
  assert.equal(host.text, "$(database) ish · 5 chunks · this machine");
  poller.dispose();
});

test("a failed call draws the error and slows the pace, up to a cap", async () => {
  const { host, server, poller } = setup();
  server.answers = [new Error("the server stopped")];
  poller.follow(ROOT);
  await settle();
  assert.equal(host.text, "$(error) ish · server not answering · this machine");
  assert.equal(host.drawn.at(-1)?.level, "error");
  assert.equal(poller.interval, STATUS_MS * 2);
  for (let i = 0; i < 10; i++) {
    await poller.poll();
  }
  assert.equal(poller.interval, STATUS_MAX_MS);
  // An answer brings the pace back.
  server.answers = [{ chunks: 5 }];
  await poller.poll();
  assert.equal(poller.interval, STATUS_MS);
  assert.equal(host.text, "$(database) ish · 5 chunks · this machine");
  poller.dispose();
});

test("a server that does not run is an error, and the poll starts none", async () => {
  const { host, server, poller } = setup();
  host.up = undefined;
  poller.follow(ROOT);
  await settle();
  assert.equal(server.calls, 0);
  assert.equal(host.text, "$(error) ish · server stopped · this machine");
  poller.dispose();
});

test("no side chosen hides the item, and the server alone asks nothing", async () => {
  const { host, server, poller } = setup();
  host.chosen = undefined;
  poller.follow(ROOT);
  await settle();
  assert.equal(host.drawn.at(-1), undefined);
  host.chosen = { local: false, remote: true };
  await poller.poll();
  assert.equal(host.text, "$(cloud) ish · the server");
  assert.equal(server.calls, 0);
  poller.dispose();
});

test("a refresh shows its step until it is done, then the chunks", async () => {
  const { host, server, poller } = setup();
  server.answers = [
    { refreshing: "Embedding 3 of 9 chunks", chunks: 4 },
    { refreshing: "Embedding 6 of 9 chunks", chunks: 7 },
    { chunks: 10 },
  ];
  poller.start(server, ROOT);
  await settle();
  assert.equal(server.refreshes, 1);
  assert.equal(host.text, "$(sync~spin) ish · embedding 3 of 9 chunks");
  // The slow pace asks nothing while the watch follows the refresh.
  await poller.poll();
  assert.equal(server.calls, 1);
  await host.fire(WATCH_MS);
  assert.equal(host.text, "$(sync~spin) ish · embedding 6 of 9 chunks");
  await host.fire(WATCH_MS);
  assert.equal(host.text, "$(database) ish · 10 chunks · this machine");
  poller.dispose();
});

test("a watch waits while the picker is open", async () => {
  const { host, server, poller } = setup();
  server.answers = [{ chunks: 10 }];
  host.open = true;
  poller.start(server, ROOT);
  await settle();
  assert.equal(server.calls, 0);
  host.open = false;
  await host.fire(WATCH_MS);
  assert.equal(server.calls, 1);
  assert.equal(host.text, "$(database) ish · 10 chunks · this machine");
  poller.dispose();
});

test("a watch whose call fails draws the error, and the spinner stops", async () => {
  const { host, server, poller } = setup();
  server.answers = [{ refreshing: "Embedding 3 of 9 chunks" }, new Error("gone")];
  poller.start(server, ROOT);
  await settle();
  await host.fire(WATCH_MS);
  assert.equal(host.text, "$(error) ish · server not answering · this machine");
  assert.deepEqual(host.waits, [STATUS_MS]);
  poller.dispose();
});

test("a restart ends the watch, so the stopped server gets no call", async () => {
  const { host, server, poller } = setup();
  server.answers = [{ refreshing: "Embedding 3 of 9 chunks" }];
  poller.start(server, ROOT);
  await settle();
  const before = server.calls;
  poller.stop();
  for (let i = 0; i < 5; i++) {
    await host.fire(WATCH_MS);
  }
  assert.equal(server.calls, before);
  assert.deepEqual(host.waits, [STATUS_MS]);
  poller.dispose();
});

test("a watch calls only the server that runs now", async () => {
  // A call to a stopped server would start its process again, and
  // nothing would keep that process.
  const { host, server, poller } = setup();
  server.answers = [{ refreshing: "Embedding 3 of 9 chunks" }];
  poller.start(server, ROOT);
  await settle();
  const before = server.calls;
  host.up = undefined;
  await host.fire(WATCH_MS);
  assert.equal(server.calls, before);
  assert.equal(host.text, "$(error) ish · server stopped · this machine");
  // A new server of the same tree is another server, and gets no call either.
  poller.start(server, ROOT);
  await settle();
  host.up = new FakeServer();
  await host.fire(WATCH_MS);
  assert.equal(host.up.calls, 0);
  poller.dispose();
});

test("a refresh that the server refuses draws the error", async () => {
  const { host, server, poller } = setup();
  server.refresh = async () => {
    throw new Error("gone");
  };
  poller.start(server, ROOT);
  await settle();
  assert.equal(host.text, "$(error) ish · server not answering · this machine");
  poller.dispose();
});

test("the end of a refresh is told once, with the reason when it failed", async () => {
  const ending = async (change: (server: FakeServer, host: FakeHost) => void) => {
    const { host, server, poller } = setup();
    server.answers = [{ chunks: 3 }];
    change(server, host);
    poller.start(server, ROOT);
    await settle();
    poller.dispose();
    return host.ends;
  };
  assert.deepEqual(await ending(() => undefined), [[ROOT, undefined]]);
  const refused = await ending((server) => {
    server.refresh = async () => {
      throw new Error("ish cannot start its daemon.");
    };
  });
  assert.deepEqual(refused, [[ROOT, "ish cannot start its daemon."]]);
  const problem = "cannot reach the embedder";
  assert.deepEqual(await ending((server) => (server.answers = [{ chunks: 0, problem }])), [[ROOT, problem]]);
  assert.deepEqual(await ending((server) => (server.answers = [new Error("no answer")])), [[ROOT, "no answer"]]);
  const stopped = await ending((_server, host) => (host.up = undefined));
  assert.deepEqual(stopped, [[ROOT, "The ish server of this tree stopped."]]);
});

test("a refresh that still runs, or that a restart stops, has no end", async () => {
  const { host, server, poller } = setup();
  server.answers = [{ refreshing: "Embedding 3 of 9 chunks" }];
  poller.start(server, ROOT);
  await settle();
  for (let waited = 0; waited <= WATCH_LIMIT_MS; waited += WATCH_MS) {
    await host.fire(WATCH_MS);
  }
  assert.deepEqual(host.ends, []);
  // The slow pace finds the refresh again, and then its end.
  await host.fire(STATUS_MS);
  server.answers = [{ chunks: 9 }];
  await host.fire(WATCH_MS);
  assert.deepEqual(host.ends, [[ROOT, undefined]]);
  poller.start(server, ROOT);
  poller.stop();
  await settle();
  assert.equal(host.ends.length, 1);
  poller.dispose();
});

test("a refresh that outlasts the watch shows its step with no spinner", async () => {
  const { host, server, poller } = setup();
  server.answers = [{ refreshing: "Embedding 3 of 9 chunks" }];
  poller.start(server, ROOT);
  await settle();
  for (let waited = 0; waited <= WATCH_LIMIT_MS; waited += WATCH_MS) {
    await host.fire(WATCH_MS);
  }
  assert.equal(host.text, "$(history) ish · embedding 3 of 9 chunks · this machine");
  assert.deepEqual(host.waits, [STATUS_MS]);
  poller.dispose();
});

test("a watch that never got an answer hides the item", async () => {
  const { host, server, poller } = setup();
  host.open = true;
  poller.start(server, ROOT);
  await settle();
  for (let waited = 0; waited <= WATCH_LIMIT_MS; waited += WATCH_MS) {
    await host.fire(WATCH_MS);
  }
  assert.equal(server.calls, 0);
  assert.equal(host.drawn.at(-1), undefined);
  poller.dispose();
});

test("a new watch stops the one before it", async () => {
  const { host, server, poller } = setup();
  server.answers = [{ refreshing: "Embedding 3 of 9 chunks" }];
  poller.start(server, ROOT);
  await settle();
  poller.start(server, ROOT);
  await settle();
  // One timer of a watch: the first watch set none after the second began.
  assert.equal(host.waits.filter((ms) => ms === WATCH_MS).length, 1);
  poller.dispose();
});

test("the item draws only the tree it reports", async () => {
  const { host, server, poller } = setup();
  server.answers = [{ chunks: 5 }];
  let go = (): void => undefined;
  server.hold = new Promise((resolve) => {
    go = resolve;
  });
  poller.follow(ROOT);
  await settle();
  const drawn = host.drawn.length;
  poller.follow("/other");
  go();
  await settle();
  // The answer for /tree arrives after the item moved to /other.
  assert.ok(host.drawn.slice(drawn).every((view) => !view?.text.includes("5 chunks")));
  poller.dispose();
});
