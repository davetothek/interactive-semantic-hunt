import * as assert from "node:assert/strict";
import { test } from "node:test";

import { silentView, statusView, stepOf, stoppedView, waitingView } from "../src/status";

test("a refresh line gives its step, without the tree and the pace", () => {
  assert.equal(
    stepOf("Refreshing 2 of 4: docs, Embedding 312 of 488 chunks, 1.3 chunks/s, about 4 min left"),
    "embedding 312 of 488 chunks",
  );
  assert.equal(stepOf("Reading 30 of 120 files"), "reading 30 of 120 files");
  assert.equal(stepOf("Refreshing 1 of 1: ish, Looking for source files"), "looking for source files");
});

test("an index that stands shows its chunks and the side", () => {
  const view = statusView({ chunks: 12431 }, "this machine");
  assert.equal(view.text, "$(database) ish · 12,431 chunks · this machine");
  assert.equal(view.level, "ok");
  assert.match(view.tooltip, /12,431 chunks/);
});

test("a refresh that runs shows its step, and the bar in the tooltip", () => {
  const view = statusView(
    { refreshing: "Embedding 312 of 488 chunks", chunks: 900 },
    "this machine",
  );
  assert.equal(view.text, "$(sync~spin) ish · embedding 312 of 488 chunks");
  assert.equal(view.tooltip, "ish █████░░░ 64%\nEmbedding 312 of 488 chunks");
  assert.equal(view.level, "ok");
});

test("a tree with no index asks for attention", () => {
  for (const state of [{}, { chunks: 0 }]) {
    const view = statusView(state, "this machine");
    assert.equal(view.text, "$(warning) ish · no index · this machine");
    assert.equal(view.level, "warn");
  }
});

test("an index that ish cannot read is not a missing index", () => {
  const leftOut = "An older ish wrote the index of /tree. Refresh it before you read it.";
  const view = statusView({ chunks: 0, leftOut }, "this machine");
  assert.equal(view.text, "$(warning) ish · index not read · this machine");
  assert.ok(view.tooltip.startsWith(`ish: ${leftOut} Click to refresh`));
  assert.equal(view.level, "warn");
});

test("a source that answers beside such an index shows its count", () => {
  const view = statusView({ chunks: 5, leftOut: "Why." }, "this machine");
  assert.equal(view.text, "$(database) ish · 5 chunks · this machine");
});

test("a search of the server alone names the server and no count", () => {
  const view = statusView(undefined, "the server");
  assert.equal(view.text, "$(cloud) ish · the server");
  assert.equal(view.level, "ok");
});

test("a server that stopped is an error, and no spinner turns", () => {
  const view = stoppedView("this machine");
  assert.equal(view.text, "$(error) ish · server stopped · this machine");
  assert.equal(view.level, "error");
  assert.match(view.tooltip, /restart/);
});

test("a server that gave no answer is an error that does not say it stopped", () => {
  const view = silentView("this machine");
  assert.equal(view.text, "$(error) ish · server not answering · this machine");
  assert.equal(view.level, "error");
});

test("a refresh left running shows its step with no spinner", () => {
  const view = waitingView("Embedding 3 of 9 chunks", "this machine");
  assert.equal(view.text, "$(history) ish · embedding 3 of 9 chunks · this machine");
  assert.ok(!view.text.includes("~spin"));
});
