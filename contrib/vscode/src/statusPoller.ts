// When the status bar item asks the server, and what it draws.
//
// While a refresh runs, the item follows it closely. Otherwise it asks
// at a slow pace, only while the window has focus, and never while the
// picker searches, because the server answers one call at a time. It
// asks only a server that runs, so the item starts no process. A server
// whose process stopped, and a call that fails or times out, draw an
// error, and the pace slows after each failure.
// The editor comes in through *host*, so the rules are tested alone.

import { sideName } from "./pick";
import type { IndexState } from "./server";
import { silentView, STOPPED, statusView, stoppedView, type StatusView, waitingView } from "./status";

/** How often to ask what the index is doing, while it is doing it. */
export const WATCH_MS = 700;
/** Stop following a refresh after this long. The slow pace finds a refresh that still runs. */
export const WATCH_LIMIT_MS = 10 * 60 * 1000;
/** How often to ask for the state of the index, while the window has focus.
 * A status call on a large index takes about a second, so the pace stays slow. */
export const STATUS_MS = 30_000;
/** The slowest pace, after several failures in a row. */
export const STATUS_MAX_MS = 5 * 60 * 1000;

/** What the item asks of a server. */
export interface StatusServer {
  status(root: string): Promise<IndexState>;
  refresh(root: string): Promise<void>;
}

/** What the item asks of the editor. */
export interface StatusHost {
  /** Whether the window has focus. */
  focused(): boolean;
  /** Whether the picker is open, and its searches go first. */
  busy(): boolean;
  /** The sides chosen for *root*, or undefined before a search chose them. */
  side(root: string): { local: boolean; remote: boolean } | undefined;
  /** The server of *root* that runs now, or undefined. Asking starts none. */
  server(root: string): StatusServer | undefined;
  /** Show *view*, or hide the item for undefined. */
  draw(view: StatusView | undefined): void;
  /**
   * Told once that a refresh of *root* ended, with the reason when it
   * *failed*. A refresh that a restart stops has no end.
   */
  ended(root: string, failed: string | undefined): void;
  /** Run *run* after *ms*, and return a handle for `cancel`. */
  later(run: () => void, ms: number): unknown;
  cancel(handle: unknown): void;
}

/**
 * What to draw for a tree: a state, a server whose process stopped, a
 * server that gave no answer, or a refresh left running.
 */
type Shown =
  | { state: IndexState | undefined }
  | { stopped: true }
  | { silent: true }
  | { waiting: string };

export class StatusPoller {
  private root: string | undefined;
  /** Whether a watch follows a refresh now. */
  private watching = false;
  /** Which watch is the current one, so an old one stops. */
  private generation = 0;
  /** Whether a call of the slow pace waits for its answer. */
  private asking = false;
  /** The failures in a row, which slow the pace. */
  private failures = 0;
  private pollTimer: unknown;
  private watchTimer: unknown;
  private disposed = false;

  constructor(private readonly host: StatusHost) {
    this.schedule();
  }

  /** The time to the next call of the slow pace. */
  get interval(): number {
    return Math.min(STATUS_MS * 2 ** this.failures, STATUS_MAX_MS);
  }

  /** Report *root* from now on, and ask for its state once. */
  follow(root: string): void {
    this.root = root;
    void this.poll();
  }

  /** Ask *server* to refresh *root*, and follow the refresh until it is done. */
  start(server: StatusServer, root: string): void {
    this.root = root;
    this.watching = true;
    const mine = ++this.generation;
    this.host.cancel(this.watchTimer);
    server.refresh(root).then(
      () => {
        if (mine === this.generation) {
          this.watch(server, root);
        }
      },
      (error) => {
        if (mine === this.generation) {
          this.end(root, { silent: true }, reason(error));
        }
      },
    );
  }

  /**
   * Stop following a refresh, as when the servers restart. A watch must
   * not call a server that stopped, because a call starts its process
   * again, and nothing keeps that process.
   */
  stop(): void {
    this.generation++;
    this.watching = false;
    this.host.cancel(this.watchTimer);
  }

  /** Ask for the state of the tree in view, when that costs no new process. */
  async poll(): Promise<void> {
    const root = this.root;
    if (root === undefined || this.watching || this.asking || !this.host.focused()) {
      return;
    }
    const side = this.host.side(root);
    if (side === undefined || !side.local) {
      this.show(root, { state: undefined });
      return;
    }
    const server = this.host.server(root);
    if (server === undefined) {
      this.show(root, { stopped: true });
      return;
    }
    // A search that began since goes first.
    if (this.host.busy()) {
      return;
    }
    this.asking = true;
    let state: IndexState;
    try {
      state = await server.status(root);
    } catch {
      this.failures++;
      this.show(root, { silent: true });
      return;
    } finally {
      this.asking = false;
    }
    this.failures = 0;
    if (this.watching) {
      return; // a watch began while the call ran, and it draws the item
    }
    if (state.refreshing !== undefined) {
      this.watch(server, root);
    } else {
      this.show(root, { state });
    }
  }

  /** Stop every timer. */
  dispose(): void {
    this.disposed = true;
    this.generation++;
    this.host.cancel(this.pollTimer);
    this.host.cancel(this.watchTimer);
  }

  /** Call `poll` after the interval, and again after each call. */
  private schedule(): void {
    if (this.disposed) {
      return;
    }
    this.pollTimer = this.host.later(() => {
      void this.poll().finally(() => this.schedule());
    }, this.interval);
  }

  /** Follow a refresh of *root* that runs, until it is done. */
  private watch(server: StatusServer, root: string): void {
    const mine = ++this.generation;
    this.watching = true;
    let waited = 0;
    let last: IndexState | undefined;
    const again = (): void => {
      this.watchTimer = this.host.later(() => void tick(), WATCH_MS);
    };
    const tick = async (): Promise<void> => {
      if (mine !== this.generation) {
        return;
      }
      if (waited >= WATCH_LIMIT_MS) {
        this.end(root, last?.refreshing === undefined ? { state: last } : { waiting: last.refreshing });
        return;
      }
      waited += WATCH_MS;
      // A search that began since goes first.
      if (this.host.busy()) {
        again();
        return;
      }
      // A server that stopped, or that a restart replaced, gets no call.
      if (this.host.server(root) !== server) {
        this.end(root, { stopped: true }, STOPPED);
        return;
      }
      let state: IndexState;
      try {
        state = await server.status(root);
      } catch (error) {
        if (mine === this.generation) {
          this.end(root, { silent: true }, reason(error));
        }
        return;
      }
      if (mine !== this.generation) {
        return;
      }
      if (state.refreshing === undefined) {
        this.end(root, { state });
        return;
      }
      last = state;
      this.show(root, { state });
      again();
    };
    void tick();
  }

  /**
   * Stop following a refresh, and draw what it left. *failed* is the reason
   * of a server that gave no answer, which slows the pace. A refresh that
   * still runs has no end yet, and the slow pace finds it again.
   */
  private end(root: string, shown: Shown, failed?: string): void {
    this.watching = false;
    this.failures = failed === undefined ? 0 : this.failures + 1;
    if (!("waiting" in shown)) {
      this.host.ended(root, failed ?? ("state" in shown ? shown.state?.problem : undefined));
    }
    this.show(root, shown);
  }

  /** Draw *shown* for *root*, when the item still reports it. */
  private show(root: string, shown: Shown): void {
    if (root !== this.root) {
      return;
    }
    const side = this.host.side(root);
    if (side === undefined) {
      this.host.draw(undefined);
      return;
    }
    const name = sideName(side);
    if ("stopped" in shown) {
      this.host.draw(stoppedView(name));
    } else if ("silent" in shown) {
      this.host.draw(silentView(name));
    } else if ("waiting" in shown) {
      this.host.draw(waitingView(shown.waiting, name));
    } else if (shown.state === undefined && side.local) {
      // A watch that never got an answer leaves nothing to show.
      this.host.draw(undefined);
    } else {
      this.host.draw(statusView(side.local ? shown.state : undefined, name));
    }
  }
}

function reason(error: unknown): string {
  return error instanceof Error ? error.message : String(error);
}
