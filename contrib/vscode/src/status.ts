// The text of the status bar item of ish: how fresh the index is, and
// which side a search reads.
//
// `ish · 12,431 chunks · this machine` when the index stands, and
// `ish · embedding 312 of 488 chunks` while a refresh runs. Nothing here
// touches the editor, so the text is tested alone.

import { counted } from "./pick";
import { render } from "./progress";
import type { IndexState } from "./server";

/** The command a click on the item runs. The manifest declares it. */
export const STATUS_COMMAND = "ish.indexMenu";

/** How much the item asks for attention: none, a warning, or an error. */
export type Level = "ok" | "warn" | "error";

/** What the item shows: the text with its codicon, the tooltip, and the level. */
export interface StatusView {
  text: string;
  tooltip: string;
  level: Level;
  /** The step of a refresh that runs, as `stepOf` gives it. */
  refreshing?: string;
}

/** What a click offers, after each tooltip. */
const CLICK = "Click to refresh, to restart, or to choose the side.";

/**
 * The step a refresh line names, without the tree it is in and without
 * its pace: `Refreshing 2 of 4: docs, Embedding 312 of 488 chunks, 1.3
 * chunks/s` gives `embedding 312 of 488 chunks`.
 */
export function stepOf(refreshing: string): string {
  const step = refreshing.replace(/^Refreshing \d+ of \d+: [^,]*, /, "").split(", ")[0];
  return step.charAt(0).toLowerCase() + step.slice(1);
}

/**
 * The view of the status of a tree.
 *
 * *state* is what `index_status` reported, or undefined when only the
 * server is read: the index of a server is its own. *side* names where
 * a search goes.
 */
export function statusView(state: IndexState | undefined, side: string): StatusView {
  if (state?.refreshing !== undefined) {
    // The tooltip carries the whole line and the bar of how far it is.
    return {
      text: `$(sync~spin) ish · ${stepOf(state.refreshing)}`,
      tooltip: `${render(state.refreshing)}\n${state.refreshing}`,
      level: "ok",
      refreshing: stepOf(state.refreshing),
    };
  }
  if (state === undefined) {
    return {
      text: `$(cloud) ish · ${side}`,
      tooltip: `ish searches ${side}. ${CLICK}`,
      level: "ok",
    };
  }
  if (!state.chunks && state.leftOut !== undefined) {
    // The tree has an index, and this ish cannot read it as it is.
    return {
      text: `$(warning) ish · index not read · ${side}`,
      tooltip: `ish: ${state.leftOut} ${CLICK}`,
      level: "warn",
    };
  }
  if (!state.chunks) {
    return {
      text: `$(warning) ish · no index · ${side}`,
      tooltip: `ish has no index of this tree. ${CLICK}`,
      level: "warn",
    };
  }
  const chunks = counted(state.chunks, "chunk");
  return {
    text: `$(database) ish · ${chunks} · ${side}`,
    tooltip: `ish: the index holds ${chunks}, and a search reads ${side}. ${CLICK}`,
    level: "ok",
  };
}

/** What a view says of a server whose process stopped. */
export const STOPPED = "The ish server of this tree stopped.";

/** The view of a server whose process stopped. */
export function stoppedView(side: string): StatusView {
  return {
    text: `$(error) ish · server stopped · ${side}`,
    tooltip: `${STOPPED} ${CLICK}`,
    level: "error",
  };
}

/**
 * The view of a server that failed a call or gave no answer in time. It
 * can still run, busy with a long call, so the item does not say it stopped.
 */
export function silentView(side: string): StatusView {
  return {
    text: `$(error) ish · server not answering · ${side}`,
    tooltip: `The ish server of this tree gave no answer. ${CLICK}`,
    level: "error",
  };
}

/**
 * The view of a refresh that still ran when the item stopped following
 * it closely. The item asks again at its own pace.
 */
export function waitingView(refreshing: string, side: string): StatusView {
  return {
    text: `$(history) ish · ${stepOf(refreshing)} · ${side}`,
    tooltip: `ish: ${refreshing}. The refresh still runs, and ish asks again later. ${CLICK}`,
    level: "ok",
    refreshing: stepOf(refreshing),
  };
}
