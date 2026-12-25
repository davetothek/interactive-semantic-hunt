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
    # Marks, blank lines, and the characters that are blank to one language
    # and not to the other.
    texts += [
        "e\u0301a \u0301b\n\n\n c",
        "a\u001cb\u0085c\ufeffd\u00a0e\u2007f\n  \n",
    ]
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


# A textarea and a document that hold only what ``editing_field.js`` reads.
# ``press()`` dispatches one keydown, and ``fire()`` one event of the page.
FAKE_PAGE = """
const listeners = {};
globalThis.window = globalThis;
globalThis.document = {
  addEventListener: (name, run) => { (listeners[name] ||= []).push(run); },
  getElementById: () => null,
};
globalThis.setTimeout = (run) => run();
const load = (path) => require("fs").readFileSync(path, "utf8");
const [rules, glue] = process.argv.slice(1);
const {ishEditing, ishField} = new Function(
  load(rules) + load(glue) + "return {ishEditing, ishField};")();
globalThis.ishField = ishField;
const box = {dataset: {}, vim: true};
const inputs = [];
const field = {
  tagName: "TEXTAREA", value: "one two", selectionStart: 7, selectionEnd: 7,
  readOnly: false,
  closest: (name) => (name === ".ish-vim" ? (box.vim ? box : null) : box),
  setSelectionRange(from, to) { this.selectionStart = from; this.selectionEnd = to; },
  dispatchEvent() {
    inputs.push([this.value, this.selectionStart, this.selectionEnd]);
  },
};
const fire = (name, more = {}) => {
  let prevented = false;
  const event = {target: field, preventDefault: () => { prevented = true; }, ...more};
  for (const run of listeners[name] || []) run(event);
  return prevented;
};
const keydown = (key, more = {}) => {
  let prevented = false;
  const {altGraph, ...rest} = more;
  return {target: field, key, preventDefault: () => { prevented = true; },
    getModifierState: (name) => name === "AltGraph" && !!altGraph,
    get defaultPrevented() { return prevented; }, ...rest};
};
const actions = [];
const press = (key, more = {}, listOpen = false) => {
  const event = keydown(key, more);
  const used = ishField.key(event, listOpen, (action) => actions.push(action));
  return [used, event.defaultPrevented, field.value, field.selectionStart,
    field.selectionEnd, box.dataset.ishMode || ""];
};
"""


def in_a_page(script: str) -> dict:
    """Run *script* after ``FAKE_PAGE`` in node, and return its ``out``."""
    glue = RULES.parent / "editing_field.js"
    program = (
        FAKE_PAGE
        + "const out = {};\n"
        + script
        + "\nprocess.stdout.write(JSON.stringify(out));"
    )
    done = subprocess.run(
        [str(NODE), "-e", program, str(RULES), str(glue)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=True,
    )
    return json.loads(done.stdout)


@needs_node
def test_a_textarea_reads_the_normal_mode() -> None:
    found = in_a_page("""
out.typing = press("x");
out.pasteInInsert = fire("beforeinput");
out.escOfAList = press("Escape", {}, true);
out.esc = press("Escape");
out.readOnly = field.readOnly;
out.pasteInNormal = fire("beforeinput");
out.move = press("b");
out.cut = press("x");
out.event = inputs.at(-1);
out.backspace = press("Backspace");
out.tab = press("Tab");
out.shortcut = press("k", {ctrlKey: true});
out.page = press("d", {ctrlKey: true});
out.left = press("ArrowLeft");
out.newLine = press("Enter", {shiftKey: true});
out.ask = press("Enter");
press("d");
out.escOfAChord = press("Escape");
ishField.sent(field);
out.undoAfterSent = press("u");
box.vim = false;
out.standard = press("x");
out.writable = field.readOnly;
box.vim = true;
out.again = press("x");
out.actions = actions;
""")
    assert found == {
        "typing": [False, False, "one two", 7, 7, ""],
        "pasteInInsert": False,
        "escOfAList": [False, False, "one two", 7, 7, ""],
        "esc": [False, False, "one two", 6, 7, "normal"],
        # No input method and no dead key writes into a read-only field.
        "readOnly": True,
        "pasteInNormal": True,
        "move": [True, True, "one two", 4, 5, "normal"],
        "cut": [True, True, "one wo", 4, 5, "normal"],
        # The selection is the block cursor when the page reads the value.
        "event": ["one wo", 4, 5],
        "backspace": [True, True, "one wo", 4, 5, "normal"],
        "tab": [False, False, "one wo", 4, 5, "normal"],
        "shortcut": [False, False, "one wo", 4, 5, "normal"],
        "page": [True, True, "one wo", 4, 5, "normal"],
        "left": [True, True, "one wo", 3, 4, "normal"],
        "newLine": [True, True, "one wo", 3, 4, "normal"],
        "ask": [False, False, "one wo", 3, 4, "normal"],
        "escOfAChord": [True, True, "one wo", 3, 4, "normal"],
        "undoAfterSent": [True, True, "one wo", 3, 4, "normal"],
        "standard": [False, False, "one wo", 3, 4, ""],
        "writable": False,
        "again": [False, False, "one wo", 3, 4, ""],
        "actions": ["page(1)"],
    }


@needs_node
def test_the_pending_key_ends_where_the_cursor_moves() -> None:
    found = in_a_page("""
const chorded = (between) => {
  field.value = "one two";
  field.setSelectionRange(0, 0);
  press("Escape");
  press("0");
  press("d");
  between();
  return press("w")[2];
};
out.click = chorded(() => fire("mousedown", {target: {}}));
out.focus = chorded(() => fire("focusout"));
out.moved = chorded(() => field.setSelectionRange(2, 3));
out.written = chorded(() => { field.value = "six ten"; });
out.kept = chorded(() => {});
""")
    assert found == {
        "click": "one two",
        "focus": "one two",
        "moved": "one two",
        "written": "six ten",
        "kept": "two",
    }


@needs_node
def test_a_dead_key_types_nothing_and_gives_the_caret() -> None:
    found = in_a_page("""
field.value = "  one two";
field.setSelectionRange(9, 9);
press("Escape");
const dead = (code, shiftKey, more = {}) => {
  field.setSelectionRange(8, 9);
  return press("Dead", {code, shiftKey, ...more});
};
out.nordic = dead("BracketRight", true);
out.german = dead("Backquote", false, {isComposing: true, keyCode: 229});
out.acute = dead("Equal", false);
out.degree = dead("Backquote", true);
field.setSelectionRange(8, 9);
out.caret = press("^", {shiftKey: true});
// AltGr+4 types $, and Windows reports AltGr as ctrl and alt together.
field.setSelectionRange(2, 3);
out.dollar = press("$", {ctrlKey: true, altKey: true, altGraph: true});
out.shortcut = press("$", {ctrlKey: true, altKey: true});
press("i");
out.composing = press("Dead", {code: "BracketRight", shiftKey: true,
  isComposing: true, keyCode: 229});
out.imeKey = press("a", {isComposing: true, keyCode: 229});
out.imeEsc = press("Escape", {isComposing: true, keyCode: 229});
""")
    assert found == {
        "nordic": [True, True, "  one two", 2, 3, "normal"],
        "german": [True, True, "  one two", 2, 3, "normal"],
        "acute": [True, True, "  one two", 8, 9, "normal"],
        "degree": [True, True, "  one two", 8, 9, "normal"],
        "caret": [True, True, "  one two", 2, 3, "normal"],
        "dollar": [True, True, "  one two", 8, 9, "normal"],
        "shortcut": [False, False, "  one two", 8, 9, "normal"],
        # The input method of the insert mode keeps its keys.
        "composing": [False, False, "  one two", 8, 8, "insert"],
        "imeKey": [False, False, "  one two", 8, 8, "insert"],
        "imeEsc": [False, False, "  one two", 8, 8, "insert"],
    }


@needs_node
def test_the_normal_mode_cuts_a_selection_and_undoes() -> None:
    found = in_a_page("""
press("Escape");
const copied = [];
const cut = () => fire("cut",
  {clipboardData: {setData: (kind, text) => copied.push(text)}});
out.enabled = fire("beforecut");
out.block = [cut(), field.value];
field.setSelectionRange(0, 4);
out.selection = [cut(), field.value, field.selectionStart, field.selectionEnd];
out.undo = press("z", {ctrlKey: true});
out.meta = [press("x"), press("z", {metaKey: true})][1];
out.redo = press("z", {ctrlKey: true, shiftKey: true});
out.copied = copied;
press("i");
out.inserting = [fire("cut"), press("z", {ctrlKey: true})[0]];
""")
    assert found == {
        "enabled": True,
        "block": [True, "one two"],
        "selection": [True, "two", 0, 1],
        "undo": [True, True, "one two", 0, 1, "normal"],
        "meta": [True, True, "one two", 0, 1, "normal"],
        "redo": [False, False, "one two", 0, 1, "normal"],
        "copied": ["one "],
        "inserting": [False, False],
    }


@needs_node
def test_a_text_that_the_page_wrote_starts_u_again() -> None:
    found = in_a_page("""
press("Escape");
press("x");
field.value = "a quote";
ishField.refresh(field);
out.undo = press("u")[2];
press("A");
box.vim = false;
ishField.refresh(field);
out.standard = [field.readOnly, box.dataset.ishMode || ""];
""")
    assert found == {"undo": "a quote", "standard": [False, ""]}


@needs_node
def test_the_block_cursor_covers_a_character_with_its_mark() -> None:
    found = in_a_page("""
field.value = "ae\\u0301";
field.setSelectionRange(3, 3);
press("Escape");
out.block = [field.selectionStart, field.selectionEnd];
""")
    assert found == {"block": [1, 3]}
