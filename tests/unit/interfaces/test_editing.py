"""Test the keys of the normal mode of Vim, in Python and in JavaScript.

``editing_cases.json`` is one table for both: each case gives a text, a
cursor, keys, and what they leave. A key of the insert mode types itself,
and Esc leaves that mode, as a window does it.
"""

import json
import os
import shutil
import subprocess
from dataclasses import replace
from pathlib import Path

import pytest

from ish import interfaces
from ish.interfaces import editing
from ish.interfaces.editing import Editing

CASES = json.loads((Path(__file__).parent / "editing_cases.json").read_text("utf-8"))
RULES = Path(interfaces.__file__).parent / "assets" / "editing.js"
NODE = shutil.which("node")
# A run of CI fails without node, so no run of CI skips the JavaScript.
needs_node = pytest.mark.skipif(
    NODE is None and not os.environ.get("CI"),
    reason="node is not on PATH to run editing.js",
)

# Run each case on the JavaScript rules, as ``played()`` does on the others.
RUNNER = """
const rules = require(process.argv[1]);
const cases = JSON.parse(require("fs").readFileSync(0, "utf8"));
const results = cases.map((item) => {
  let state = rules.fresh();
  if (item.start !== "insert") state = {...state, normal: true, since: null};
  let text = item.text;
  let cursor = item.cursor;
  const actions = [];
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
    ({state, text, cursor} = step);
    if (step.action) actions.push(step.action);
  }
  return {want: [text, cursor, state.normal ? "normal" : "insert"], actions};
});
process.stdout.write(JSON.stringify(results));
"""


def played(case: dict) -> dict:
    """Return what the keys of *case* leave under the Python rules."""
    state = Editing()
    if case.get("start") != "insert":
        state = Editing(normal=True, since=None)
    text, cursor, actions = case["text"], case["cursor"], []
    for key in case["keys"]:
        if not state.normal and key != "escape":
            text = text[:cursor] + key + text[cursor:]
            cursor += 1
            continue
        step = (
            editing.press(state, text, cursor, key)
            if state.normal
            else editing.leave_insert(state, text, cursor)
        )
        state, text, cursor = step.state, step.text, step.cursor
        if step.action:
            actions.append(step.action)
    mode = "normal" if state.normal else "insert"
    return {"want": [text, cursor, mode], "actions": actions}


def expected(case: dict) -> dict:
    return {"want": case["want"], "actions": case.get("actions", [])}


@pytest.mark.parametrize("case", CASES, ids=[case["name"] for case in CASES])
def test_the_python_rules_keep_the_table(case: dict) -> None:
    assert played(case) == expected(case)


@needs_node
def test_the_javascript_rules_keep_the_table() -> None:
    done = subprocess.run(
        [str(NODE), "-e", RUNNER, str(RULES)],
        input=json.dumps(CASES),
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=True,
    )
    found = dict(zip((c["name"] for c in CASES), json.loads(done.stdout), strict=True))
    assert found == {case["name"]: expected(case) for case in CASES}


@needs_node
def test_both_sets_of_rules_answer_each_key_alike() -> None:
    """Run each key and chord at each place of a few texts through both."""
    keys = [*"hlwbe0^$xDCjkiaIAu", *"gGJKoyq?/]["]
    keys += [a + b for a in "dc" for b in "dcwbe$0x"]
    texts = ["", "a", "one two.three\n\n  four  \nfive_6 ", "\n", "a \U0001f680 b"]
    cases = [
        {
            "name": f"{text!r} {cursor} {key}",
            "text": text,
            "cursor": cursor,
            "keys": [*key, "escape", "u"],
        }
        for text in texts
        for cursor in range(len(text) + 1)
        for key in keys
    ]
    done = subprocess.run(
        [str(NODE), "-e", RUNNER, str(RULES)],
        input=json.dumps(cases),
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=True,
    )
    for case, found in zip(cases, json.loads(done.stdout), strict=True):
        assert found == played(case), case["name"]


def test_a_key_of_another_widget_edits_nothing() -> None:
    state = Editing(normal=True, since=None)
    for key in ("x", "h", "d", "c", "u", "j"):
        step = editing.press(state, "abc", 1, key, typing=False)
        assert (step.text, step.cursor, step.state.pending) == ("abc", 1, "")


def test_u_keeps_a_bounded_count_of_changes() -> None:
    state, text = Editing(normal=True, since=None), "x" * 200
    for _ in range(150):
        step = editing.press(state, text, 0, "x")
        state, text = step.state, step.text
    assert len(state.undo) == editing.UNDO_DEPTH


def test_a_sent_field_starts_with_nothing_to_take_back() -> None:
    state = Editing(normal=True, since=None, undo=(("a", 0),), pending="d")
    assert editing.sent(state) == Editing(normal=True, since=None)
    assert editing.sent(replace(state, normal=False)) == Editing()
