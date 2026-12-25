import * as assert from "node:assert/strict";
import { test } from "node:test";

import { BAR_COLORS, barImage, type MarkHost, Marker, markLines, type MarkSide } from "../src/mark";

/** An editor of a test: a document, and the lines each side marks on it. */
interface Editor {
  document: string;
  lines: number;
  marked: Partial<Record<MarkSide, [number, number]>>;
}

function editor(document: string, lines = 100): Editor {
  return { document, lines, marked: {} };
}

function marker(editors: Editor[]) {
  const host: MarkHost<Editor> = {
    visible: () => editors,
    document: (e) => e.document,
    lineCount: (e) => e.lines,
    decorate: (e, side, lines) => {
      if (lines === undefined) {
        delete e.marked[side];
      } else {
        e.marked[side] = lines;
      }
    },
  };
  return new Marker(host);
}

test("the lines of a mark are 0-based and stop at the last line of a short file", () => {
  assert.deepEqual(markLines(41, 118, 500), [40, 117]);
  assert.deepEqual(markLines(7, 7, 500), [6, 6]);
  assert.deepEqual(markLines(90, 120, 100), [89, 99]);
  assert.deepEqual(markLines(120, 130, 100), [99, 99]);
  assert.deepEqual(markLines(1, 1, 0), [0, 0]);
});

test("a mark stays after the time the old timer gave it", async (t) => {
  t.mock.timers.enable({ apis: ["setTimeout"] });
  const a = editor("a.py");
  const marks = marker([a]);
  marks.show(a, 5, 9, "local");
  t.mock.timers.tick(60_000);
  assert.deepEqual(a.marked, { local: [4, 8] });
  assert.equal(marks.shown, true);
});

test("one mark exists in the window: the next result takes it over", () => {
  const a = editor("a.py");
  const b = editor("b.py");
  const marks = marker([a, b]);
  marks.show(a, 5, 9, "local");
  marks.show(b, 1, 3, "remote");
  assert.deepEqual(a.marked, {});
  assert.deepEqual(b.marked, { remote: [0, 2] });
});

test("a result of the same file moves the mark, and the other side's mark goes", () => {
  const a = editor("a.py");
  const marks = marker([a]);
  marks.show(a, 5, 9, "local");
  marks.show(a, 20, 22, "remote");
  assert.deepEqual(a.marked, { remote: [19, 21] });
});

test("a tab that comes back gets the mark again", () => {
  // A decoration belongs to an editor instance, so the new instance is bare.
  const first = editor("a.py");
  const shown = [first];
  const marks = marker(shown);
  marks.show(first, 5, 9, "local");
  const second = editor("a.py");
  shown.splice(0, 1, second);
  assert.deepEqual(second.marked, {});
  marks.apply();
  assert.deepEqual(second.marked, { local: [4, 8] });
});

test("a change of the marked document ends the mark, and another document does not", () => {
  const a = editor("a.py");
  const b = editor("b.py");
  const marks = marker([a, b]);
  marks.show(a, 5, 9, "local");
  marks.forget("b.py");
  assert.deepEqual(a.marked, { local: [4, 8] });
  marks.forget("a.py");
  assert.deepEqual(a.marked, {});
  assert.equal(marks.shown, false);
  // An editor that shows later gets no mark of the document that ended it.
  marks.apply();
  assert.deepEqual(a.marked, {});
});

test("the bar is the accent of the palettes of ish, orange here and teal for a server", () => {
  assert.deepEqual(BAR_COLORS.local, { light: "#b4460a", dark: "#f0894a" });
  assert.deepEqual(BAR_COLORS.remote, { light: "#0b6e7f", dark: "#4fb8c9" });
  const image = decodeURIComponent(barImage("#f0894a"));
  assert.ok(image.startsWith("data:image/svg+xml;utf8,<svg"));
  assert.ok(image.includes("fill='#f0894a'"));
});
