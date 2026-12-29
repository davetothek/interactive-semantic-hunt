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
from ish.interfaces._editing.keys import MAX_COUNT
from ish.interfaces._editing.motions import MOTIONS, Asked
from ish.interfaces._editing.objects import OBJECTS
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
  let state = rules.fresh(item.single);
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
    state = Editing(single=case.get("single", False))
    if case.get("start") != "insert":
        state = replace(state, normal=True, since=None)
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
    keys += [*"WBEXsSYpP~.;,", "ge", "gE", "f ", "Ta", "rø", "3w", "d2w", "2p"]
    keys += [a + b for a in "dc" for b in "dcwbe$0x"]
    keys += [a + b for a in "dcy" for b in ("jk;", "iw", "aW", 'i"', "ab", "2iB")]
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


def test_a_count_moves_the_window_from_another_widget() -> None:
    state, actions = Editing(normal=True, since=None), []
    for key in "12jyj3G0":
        step = editing.press(state, "abc", 1, key, typing=False)
        state, actions = step.state, [*actions, step.action]
        assert (step.text, step.cursor) == ("abc", 1)
    assert actions == [None, None, "move(12)", None, "move(1)", None, "bottom", None]


# What a person can do in the insert mode past a word typed at the cursor:
# the text and the cursor at i, the text at Esc, and what . types then.
TYPED = [
    ("one two", 4, "one six two", "six "),
    ("aab", 1, "aaab", "a"),
    ("foobar", 3, "foxobar", "x"),
    ("foobar", 3, "fobar", ""),
    ("foobar", 3, "", ""),
    ("one two", 0, "aone btwo", "aone b"),
    ("ab", 1, "aøb", "ø"),
]


@pytest.mark.parametrize(("text", "cursor", "after", "typed"), TYPED)
def test_the_dot_types_the_new_part_again(text, cursor, after, typed) -> None:
    """The person can move in the insert mode, and delete text before the cursor."""
    step = editing.press(Editing(normal=True, since=None), text, cursor, "i")
    left = editing.leave_insert(step.state, after, len(after))
    again = editing.press(left.state, "()", 1, ".")
    assert again.text == f"({typed})"


@needs_node
def test_the_dot_of_the_javascript_types_the_same() -> None:
    script = """
const rules = require(process.argv[1]);
const cases = JSON.parse(require("fs").readFileSync(0, "utf8"));
process.stdout.write(JSON.stringify(cases.map(([text, cursor, after]) => {
  const {state} = rules.press({...rules.fresh(), normal: true}, text, cursor, "i");
  const left = rules.leaveInsert(state, after, Array.from(after).length);
  return rules.press(left.state, "()", 1, ".").text;
})));
"""
    done = subprocess.run(
        [str(NODE), "-e", script, str(RULES)],
        input=json.dumps(TYPED),
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=True,
    )
    assert json.loads(done.stdout) == [f"({typed})" for *_, typed in TYPED]


def test_a_count_writes_a_bounded_text() -> None:
    """A long run of digits before p, i, or . must not fill the memory."""
    line = "x" * 1000
    state, text = Editing(normal=True, since=None), line
    for key in "yyY" + "9" * 40 + "p":
        step = editing.press(state, text, 0, key)
        state, text = step.state, step.text
    assert len(text) == 1000 + 100 * 1001
    inserting = editing.press(state, "", 0, "9")
    inserting = editing.press(inserting.state, "", 0, "i")
    left = editing.leave_insert(inserting.state, "y" * 90_000, 90_000)
    assert len(left.text) == 90_000


def test_a_long_run_of_digits_is_one_bounded_count() -> None:
    """Python refuses to read a number of more than 4,300 digits."""
    state = Editing(normal=True, since=None)
    for _ in range(5000):
        state = editing.press(state, "abc", 0, "9").state
    assert state.pending == "9999"
    assert editing.press(state, "abc", 0, "x").text == ""


@needs_node
def test_a_long_run_of_digits_is_one_bounded_count_in_javascript() -> None:
    found = in_a_page("""
let state = {...ishEditing.fresh(), normal: true};
for (let turn = 0; turn < 5000; turn += 1) {
  state = ishEditing.press(state, "abc", 0, "9").state;
}
out.pending = state.pending;
""")
    assert found == {"pending": "9999"}


class Counted(list[str]):
    """The characters of a text, and how many of them the rules read."""

    read = 0

    def __getitem__(self, key):
        found = super().__getitem__(key)
        self.read += len(found) if isinstance(key, slice) else 1
        return found


# Texts of about 2,000 characters in few lines, one for each way that a key
# can read a line again at each of its steps.
LONG = [
    '{"a": "b", ' * 180,
    "\"'`" * 700,
    '\\"' * 1000,
    "word " * 400,
    " " * 2000,
    "\n" * 2000,
    "{\n" + " " * 2000 + "}",
    "{" * 1000 + "}" * 1000,
    " " * 1000 + '"a"' + " " * 1000,
    '{ "a" }' + " " * 2000,
    "x" + " " * 2000 + '"a"b',
]
COUNTS = (1, MAX_COUNT)
# The most times that one key reads each character. The worst takes 13.
PASSES = 20


@pytest.mark.parametrize("text", LONG, ids=range(len(LONG)))
def test_a_key_reads_a_long_line_a_few_times_only(text: str) -> None:
    """A key that reads the line again at each step freezes on a pasted text."""
    for at in (0, len(text) // 2, len(text) - 1):
        for count in COUNTS:
            for name, take in OBJECTS.items():
                parts = Counted(text)
                take(parts, at, count)
                assert parts.read <= PASSES * len(text), (name, at, count)
            for name, motion in MOTIONS.items():
                parts = Counted(text)
                motion(Asked(parts, at, count, "d", "a"))
                assert parts.read <= PASSES * len(text), (name, at, count)


@needs_node
def test_a_key_of_the_javascript_reads_a_long_line_a_few_times_only() -> None:
    """The rules make their own array, so count the reads of each one."""
    script = """
const source = require("fs").readFileSync(process.argv[1], "utf8");
const made = "const parts = [];";
if (source.split(made).length !== 2) throw new Error("split() makes no array");
let read = 0;
const counted = () => new Proxy([], {get(target, name) {
  if (typeof name === "string" && /^[0-9]+$/.test(name)) read += 1;
  return Reflect.get(target, name);
}});
const rules = new Function("counted",
  source.replace(made, "const parts = counted();") + "return ishEditing;")(counted);
const {texts, keys, counts} = JSON.parse(require("fs").readFileSync(0, "utf8"));
const most = [];
for (const text of texts) {
  for (const at of [0, text.length / 2 | 0, text.length - 1]) {
    for (const count of counts) {
      for (const key of keys) {
        let state = {...rules.fresh(), normal: true};
        read = 0;
        for (const each of ["y", ...String(count), ...key]) {
          state = rules.press(state, text, at, each).state;
        }
        most.push([read / text.length, key, count, at, text.slice(0, 9)]);
      }
    }
  }
}
process.stdout.write(JSON.stringify(most.sort((a, b) => b[0] - a[0])[0]));
"""
    finds = [name + "a" if name in "fFtT" else name for name in MOTIONS]
    done = subprocess.run(
        [str(NODE), "-e", script, str(RULES)],
        input=json.dumps({"texts": LONG, "keys": [*OBJECTS, *finds], "counts": COUNTS}),
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=True,
    )
    worst = json.loads(done.stdout)
    # A whole command also makes the text and the register of the step.
    assert 1 < worst[0] <= 2 * PASSES, worst


def test_the_register_shows_in_no_repr() -> None:
    """A log or a traceback can hold the state, and never the text it took."""
    state = Editing(normal=True, since=None)
    for key in "cw":
        step = editing.press(state, "secret", 0, key)
        state = step.state
    state = editing.pause_insert(state, "hidden")
    assert (state.register.text, state.last and state.last.typed) == (
        "secret",
        "hidden",
    )
    assert "secret" not in repr(state.register)
    assert "hidden" not in repr(state.last)


def test_a_sent_field_keeps_the_register_and_the_find() -> None:
    state = Editing(normal=True, since=None)
    for key in "fbdw":
        state = editing.press(state, "ab cd", 0, key).state
    sent = editing.sent(state)
    assert (sent.register, sent.find) == (state.register, ("f", "b"))
    assert editing.press(sent, "", 0, "p").text == "ab "
    # The insert mode that went on past the send is not the change of dw.
    typing = editing.sent(replace(state, normal=False, since=("", 0)))
    left = editing.leave_insert(typing, "new", 3)
    assert editing.press(left.state, "new", 2, ".").text == "neneww"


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
const platform = (name) => Object.defineProperty(globalThis, "navigator",
  {value: {platform: name}, configurable: true});
platform("Linux x86_64");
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
def test_a_dead_key_gives_the_sign_that_the_keys_before_it_can_use() -> None:
    found = in_a_page("""
const start = (text, at) => {
  press("Escape");
  field.value = text;
  field.setSelectionRange(at, at + 1);
};
const dead = (code, more = {}) => press("Dead", {code, ...more});
const altGr = {altGraph: true, ctrlKey: true, altKey: true};
start("aBc", 0);
out.tilde = dead("BracketRight", altGr);
// The browser gives the sign itself for Space after a dead key.
out.space = press("~", {code: "Space"});
press("Shift");
platform("MacIntel");
out.option = dead("BracketRight", {altKey: true});
platform("Win32");
out.arrow = press("ArrowLeft");
start("a `b c` d", 4);
press("d"); press("i");
out.backquote = dead("Equal", {shiftKey: true});
start("a `b c` d", 4);
press("c"); press("a");
out.usBackquote = dead("Backquote");
press("Escape");
start("a 'b c' d", 4);
press("d"); press("i");
out.quote = dead("Quote");
start("a ^ b", 0);
press("f");
out.find = dead("BracketRight", {shiftKey: true});
// The next letter comes with the accent that is used up.
press("0");
dead("BracketRight", {shiftKey: true});
out.letter = press("ê");
start("ab", 0);
press("r");
out.write = dead("Equal");
press("d");
out.unknown = dead("BracketRight", {});
out.other = dead("KeyA");
out.composed = press("w", {isComposing: true, keyCode: 229});
""")
    assert found == {
        "tilde": [True, True, "ABc", 1, 2, "normal"],
        "space": [True, True, "ABc", 1, 2, "normal"],
        "option": [True, True, "Abc", 2, 3, "normal"],
        "arrow": [True, True, "Abc", 1, 2, "normal"],
        "backquote": [True, True, "a `` d", 3, 4, "normal"],
        "usBackquote": [True, True, "a d", 2, 2, "insert"],
        "quote": [True, True, "a '' d", 3, 4, "normal"],
        "find": [True, True, "a ^ b", 2, 3, "normal"],
        "letter": [True, True, "a ^ b", 2, 3, "normal"],
        "write": [True, True, "´b", 0, 1, "normal"],
        "unknown": [True, True, "´b", 0, 1, "normal"],
        "other": [True, True, "´b", 0, 1, "normal"],
        # A key that an input method composes is no command.
        "composed": [False, False, "´b", 0, 1, "normal"],
    }


@needs_node
def test_option_types_a_character_on_macos_alone() -> None:
    """A Nordic keyboard of macOS types a bracket with Option."""
    found = in_a_page("""
press("Escape");
const inside = (name, modifiers) => {
  platform(name);
  field.value = "a [b c] d";
  field.setSelectionRange(3, 4);
  press("d"); press("i");
  // The keydown of the modifier comes first, and ends no command.
  press("Alt", modifiers);
  const [used, prevented, value] = press("[", modifiers);
  // The next key alone: the keys before it ended.
  return [used, prevented, value, press("x")[2]];
};
out.mac = inside("MacIntel", {altKey: true});
out.linux = inside("Linux x86_64", {altKey: true});
out.windows = inside("Win32", {ctrlKey: true, altKey: true});
out.altGr = inside("Win32", {ctrlKey: true, altKey: true, altGraph: true});
out.command = inside("MacIntel", {metaKey: true, altKey: true});
platform("MacIntel");
out.arrow = press("ArrowLeft", {altKey: true}).slice(0, 2);
""")
    kept = [False, False, "a [b c] d", "a [ c] d"]
    assert found == {
        "mac": [True, True, "a [] d", "a [ d"],
        "linux": kept,
        "windows": kept,
        "altGr": [True, True, "a [] d", "a [ d"],
        "command": kept,
        "arrow": [False, False],
    }


@needs_node
def test_a_key_that_types_nothing_is_no_character_of_f_or_r() -> None:
    found = in_a_page("""
press("Escape");
const waiting = (first, key, more = {}) => {
  field.value = "u zh";
  field.setSelectionRange(2, 3);
  press(first);
  const used = press(key, more);
  return [...used.slice(0, 4), press("x")[2]];
};
out.arrow = waiting("r", "ArrowLeft");
out.undo = waiting("r", "z", {ctrlKey: true});
out.page = waiting("F", "u", {ctrlKey: true});
out.backspace = waiting("d", "Backspace");
out.motion = (() => { press("0"); press("d"); return press("ArrowRight")[2]; })();
""")
    assert found == {
        "arrow": [True, True, "u zh", 2, "u h"],
        "undo": [True, True, "u zh", 2, "u h"],
        "page": [True, True, "u zh", 2, "u h"],
        "backspace": [True, True, "u zh", 2, "u h"],
        "motion": " h",
    }


@needs_node
def test_a_field_of_one_line_puts_a_line_with_no_line_feed() -> None:
    found = in_a_page("""
press("Escape");
press("d"); press("d");
out.area = press("p")[2];
ishField.reset(field);
field.tagName = "INPUT";
field.value = "one two";
field.setSelectionRange(0, 1);
press("Escape");
press("d"); press("d");
out.input = press("p")[2];
out.steps = ["move(12)", "move(-3)", "page(-1)"].map(ishField.stepOf);
""")
    assert found == {"area": "\none two", "input": "one two", "steps": [12, -3, -1]}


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
def test_the_page_goes_on_in_the_insert_mode_behind_its_text() -> None:
    found = in_a_page("""
press("Escape");
field.value = "/";
ishField.insert(field);
out.behind = [field.readOnly, field.selectionStart, field.selectionEnd,
  box.dataset.ishMode];
field.setSelectionRange(0, 0);
ishField.insert(field);
out.kept = [field.value, field.selectionStart];
""")
    # The insert mode is on already the second time, so nothing changes.
    assert found == {"behind": [False, 1, 1, "insert"], "kept": ["/", 0]}


@needs_node
def test_the_block_cursor_covers_a_character_with_its_mark() -> None:
    found = in_a_page("""
field.value = "ae\\u0301";
field.setSelectionRange(3, 3);
press("Escape");
out.block = [field.selectionStart, field.selectionEnd];
""")
    assert found == {"block": [1, 3]}
