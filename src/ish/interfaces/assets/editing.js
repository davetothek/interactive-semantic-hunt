/* The keys of the normal mode of Vim, as pure rules on the text of a field.
 *
 * These are the rules of `interfaces/editing.py`, for a browser. The file
 * imports nothing, so any page can load it. It defines `ishEditing`, and
 * the cases of `tests/unit/interfaces/editing_cases.json` hold both sets
 * of rules to one answer. A cursor counts characters, not the UTF-16
 * units of a string. `units()` and `characters()` change one into the
 * other. A character and its combining marks are one character to each
 * key. `editing.py` names the limits of the word motions.
 */
var ishEditing = (() => {
  const NORMAL = new Map(Object.entries({
    "j": "move(1)",
    "k": "move(-1)",
    "gg": "top",
    "G": "bottom",
    "ctrl+d": "page(1)",
    "ctrl+u": "page(-1)",
    "J": "aside(1)",
    "K": "aside(-1)",
    "]f": "file(1)",
    "[f": "file(-1)",
    "o": "open",
    "yy": "copy",
    "i": "insert",
    "a": "insert",
    "I": "insert",
    "A": "insert",
    "/": "insert",
    "q": "quit",
    "escape": "cancel",
    "?": "keys",
  }));
  const TARGETS = ["w", "b", "e", "$", "0"];
  const CHORDS = ["gg", "yy", "]f", "[f"];
  const OPERATORS = ["d", "c"];
  const UNDO_DEPTH = 100;
  // Where the cursor goes after a delete of whole lines.
  const COLUMN = "column";
  const WORD = "word";
  // The blank characters, which `editing.py` holds too.
  const BLANKS = new Set([
    ..."\t\n\v\f\r \u00a0\u1680\u2028\u2029\u202f\u205f\u3000\ufeff",
    ...Array.from({length: 11}, (_, i) => String.fromCharCode(0x2000 + i)),
  ]);

  const fresh = () => ({normal: false, pending: "", undo: [], since: ["", 0]});

  const characters = (text, unit) => Array.from(text.slice(0, unit)).length;
  const units = (text, cursor) => Array.from(text).slice(0, cursor).join("").length;

  // Return the characters of a text, each with its combining marks.
  const split = (text) => {
    const parts = [];
    for (const character of text) {
      const last = parts.length - 1;
      if (/^\p{M}$/u.test(character) && last >= 0 && parts[last] !== "\n") {
        parts[last] += character;
      } else {
        parts.push(character);
      }
    }
    return parts;
  };
  // Code points of a part, and where parts start.
  const length = (part) => Array.from(part).length;
  const offset = (parts, index) =>
    parts.slice(0, index).reduce((sum, part) => sum + length(part), 0);
  const indexOf = (parts, cursor) => {
    for (let index = 0; index < parts.length; index += 1) {
      cursor -= length(parts[index]);
      if (cursor < 0) return index;
    }
    return parts.length;
  };

  // The rules below take the characters of a text as an array, one string
  // for each character with its marks. A position counts those characters.
  const lineStart = (text, at) => {
    while (at > 0 && text[at - 1] !== "\n") at -= 1;
    return at;
  };
  const lineEnd = (text, at) => {
    while (at < text.length && text[at] !== "\n") at += 1;
    return at;
  };
  const onCharacter = (text, at) => {
    at = Math.max(0, Math.min(at, text.length));
    return Math.max(lineStart(text, at), Math.min(at, lineEnd(text, at) - 1));
  };

  // The class at a position: blank, a part of a word, or a sign.
  const kind = (text, at) => {
    if (at >= text.length) return 0;
    const first = String.fromCodePoint(text[at].codePointAt(0));
    if (BLANKS.has(first)) return 0;
    return /[\p{L}\p{N}_]/u.test(first) ? 1 : 2;
  };
  const isEnd = (text, at) => at >= text.length || text[at] === "\n";
  // An empty line is a word to w and b.
  const isEmptyLine = (text, at) => lineStart(text, at) === at && isEnd(text, at);

  // Where w puts the cursor. For an operator, stop at the end of the line
  // that the word leaves.
  const nextWord = (text, at, operator) => {
    const first = kind(text, at);
    if (at >= text.length) return at;
    let stop = false;
    const step = () => {
      const over = text[at] === "\n";
      at += 1;
      stop = operator && (over || isEnd(text, at));
    };
    step();
    while (!stop && first && kind(text, at) === first) step();
    while (!stop && !kind(text, at)) {
      if (at >= text.length || isEmptyLine(text, at)) break;
      step();
    }
    return at;
  };
  const previousWord = (text, at) => {
    at -= 1;
    while (at > 0 && !kind(text, at) && !isEmptyLine(text, at)) at -= 1;
    if (at <= 0) return 0;
    const found = kind(text, at);
    if (found) while (at > 0 && kind(text, at - 1) === found) at -= 1;
    return at;
  };
  // With `stay`, as cw does, the last character of a word is its own end.
  const wordEnd = (text, at, stay = false) => {
    if (at >= text.length) return at;
    let found = kind(text, at);
    at += 1;
    if (!(found && kind(text, at) === found)) {
      if (stay && found) return at - 1;
      while (!kind(text, at)) {
        if (at >= text.length) return at;
        at += 1;
      }
      found = kind(text, at);
    }
    while (kind(text, at) === found) at += 1;
    return at - 1;
  };
  const afterBlanks = (text, at) => {
    while (!isEnd(text, at) && !kind(text, at)) at += 1;
    return at;
  };
  const firstWord = (text, at) =>
    onCharacter(text, afterBlanks(text, lineStart(text, at)));

  const motion = (text, at, key) => {
    const start = lineStart(text, at);
    const end = lineEnd(text, at);
    switch (key) {
      case "h": return Math.max(start, at - 1);
      case "l": return onCharacter(text, Math.min(end, at + 1));
      case "w": return onCharacter(text, nextWord(text, at, false));
      case "b": return onCharacter(text, previousWord(text, at));
      case "e": return onCharacter(text, wordEnd(text, at));
      case "0": return start;
      case "^": return firstWord(text, at);
      case "$": return onCharacter(text, end);
      default: return null;
    }
  };
  const lineMove = (text, at, down) => {
    const start = lineStart(text, at);
    const end = lineEnd(text, at);
    if ((down && end === text.length) || (!down && start === 0)) return null;
    const other = down ? end + 1 : lineStart(text, start - 1);
    return onCharacter(text, Math.min(other + at - start, lineEnd(text, other)));
  };
  // The two ends of a target, and whether it takes the last one.
  const span = (text, at, operator, target) => {
    const start = lineStart(text, at);
    const end = lineEnd(text, at);
    if (target === "0") return [start, at, false];
    if (target === "$") return [at, Math.max(at, end - 1), true];
    if (target === "b") return [previousWord(text, at), at, false];
    // cw changes to the end of the word, as in Vim.
    const blank = isEnd(text, at) || text[at] === " " || text[at] === "\t";
    const inclusive = target === "e" || (operator === "c" && !blank);
    let there;
    if (target === "e") there = wordEnd(text, at);
    else if (inclusive) there = wordEnd(text, at, true);
    else there = nextWord(text, at, true);
    if (there > at && isEnd(text, there) && there > lineStart(text, there)) {
      return [at, there - 1, true];
    }
    return [at, there, inclusive];
  };
  // What an operator takes: its start, its end, and how. The third value
  // is empty for characters, and else says where the cursor goes.
  const region = (text, at, operator, target) => {
    if (target === operator) return [lineStart(text, at), lineEnd(text, at), WORD];
    let [first, last, inclusive] = span(text, at, operator, target);
    const indented = first <= afterBlanks(text, lineStart(text, first));
    // As Vim, a motion that ends at the start of a later line ends on the
    // line before, and takes whole lines from the indent of the first.
    if (!inclusive && lineStart(text, last) === last && last > lineEnd(text, first)) {
      last -= 1;
      if (indented) return [lineStart(text, first), last, WORD];
      if (last > lineStart(text, last)) {
        last -= 1;
        inclusive = true;
      }
    }
    const stop = Math.min(last + (inclusive ? 1 : 0), lineEnd(text, last));
    // As Vim, a delete over lines that leaves blanks alone takes the lines.
    if (operator === "d" && indented
      && lineStart(text, first) !== lineStart(text, last)
      && isEnd(text, afterBlanks(text, stop))) {
      return [lineStart(text, first), lineEnd(text, last), COLUMN];
    }
    return [first, stop, ""];
  };

  const without = (text, start, end) => [...text.slice(0, start), ...text.slice(end)];

  const changed = (state, before, text) => {
    if (text === before[0]) return state;
    return {...state, undo: [...state.undo, before].slice(-UNDO_DEPTH)};
  };
  const kept = (text, at) => [text.join(""), offset(text, at)];
  // A step inside the rules holds the array and a position in it.
  const step = (state, text, at, action = null) => ({state, text, at, action});
  const insert = (state, before, text, at) =>
    step({...state, normal: false, since: before}, text, at, "insert");

  const operate = (state, text, at, operator, target) => {
    if (target !== operator && !TARGETS.includes(target)) return null;
    // b has nowhere to go, so the chord does nothing.
    if (target === "b" && !at) return step(state, text, at);
    const before = kept(text, at);
    const [first, last, lines] = region(text, at, operator, target);
    if (operator === "c") return insert(state, before, without(text, first, last), first);
    let after;
    let there;
    if (!lines) {
      after = without(text, first, last);
      there = onCharacter(after, first);
    } else {
      after = last < text.length
        ? without(text, first, last + 1)
        : text.slice(0, Math.max(0, first - 1));
      // dd goes to the first word, as in Vim. A motion that takes lines
      // goes where Neovim puts the cursor.
      const line = lineStart(after, Math.min(first, after.length));
      there = lines === WORD ? firstWord(after, line) : onCharacter(
        after, Math.min(line + at - lineStart(text, at), lineEnd(after, line)));
    }
    return step(changed(state, before, after.join("")), after, there);
  };

  const command = (state, text, position, key) => {
    const at = onCharacter(text, position);
    const moved = motion(text, at, key);
    if (moved !== null) return step(state, text, moved);
    const start = lineStart(text, at);
    const end = lineEnd(text, at);
    const before = kept(text, at);
    const cutTo = (after) =>
      step(changed(state, before, after.join("")), after, onCharacter(after, at));
    switch (key) {
      case "j":
      case "k": {
        const there = lineMove(text, at, key === "j");
        return there === null ? null : step(state, text, there);
      }
      case "x": return cutTo(start < end ? without(text, at, at + 1) : text);
      case "D": return cutTo(without(text, at, end));
      case "C": return insert(state, before, without(text, at, end), at);
      case "u": {
        if (!state.undo.length) return step(state, text, at);
        const [was, there] = state.undo[state.undo.length - 1];
        const back = split(was);
        const rest = {...state, undo: state.undo.slice(0, -1)};
        return step(rest, back, onCharacter(back, indexOf(back, there)));
      }
      default: return null;
    }
  };

  const enter = (state, text, at, key) => {
    at = Math.max(0, Math.min(at, text.length));
    const end = lineEnd(text, at);
    let there = at;
    if (key === "a") there = Math.min(end, at + 1);
    else if (key === "A") there = end;
    else if (key === "I") there = afterBlanks(text, lineStart(text, at));
    return insert(state, kept(text, at), text, there);
  };

  const run = (before, text, at, key, typing) => {
    const first = before.pending;
    const state = {...before, pending: ""};
    const nothing = step(state, text, at);
    if (first && key === "escape") return nothing;
    const chord = first + key;
    if (OPERATORS.includes(first)) {
      return operate(state, text, onCharacter(text, at), first, key) || nothing;
    }
    if (CHORDS.includes(chord)) return {...nothing, action: NORMAL.get(chord)};
    const starts = CHORDS.some((name) => name.startsWith(chord));
    if (starts || (typing && OPERATORS.includes(chord))) {
      return {...nothing, state: {...state, pending: chord}};
    }
    if (first) return run(state, text, at, key, typing);
    const action = NORMAL.has(chord) ? NORMAL.get(chord) : null;
    if (action === "insert") return enter(state, text, at, key);
    const done = typing ? command(state, text, at, key) : null;
    return done || {...nothing, action};
  };

  // What one key of the normal mode gives. `typing` is false while another
  // element than the field has the focus.
  const press = (state, text, cursor, key, typing = true) => {
    const parts = split(text);
    const at = indexOf(parts, cursor);
    const done = run(state, parts, at, key, typing);
    // A key that leaves the cursor keeps it, inside a character too.
    const there = done.text === parts && done.at === at ? cursor : offset(done.text, done.at);
    return {state: done.state, text: done.text.join(""), cursor: there, action: done.action};
  };

  // The normal mode of a field that the person left, with its cursor.
  const pauseInsert = (state, text) => {
    if (!state.normal && state.since !== null) {
      state = changed(state, state.since, text);
    }
    return {...state, normal: true, pending: "", since: null};
  };

  // Esc in the insert mode, with the cursor one back.
  const leaveInsert = (state, text, cursor) => {
    const parts = split(text);
    let at = indexOf(parts, cursor);
    if (!state.normal) at = Math.max(lineStart(parts, at), at - 1);
    const there = offset(parts, onCharacter(parts, at));
    return {state: pauseInsert(state, text), text, cursor: there, action: null};
  };

  // The state for a field whose text the program wrote. `u` starts again
  // from that text.
  const filled = (state, text, cursor) => ({
    ...fresh(), normal: state.normal, since: state.normal ? null : [text, cursor],
  });
  // The state for the empty field after its text was sent.
  const sent = (state) => filled(state, "", 0);

  // The step of a cut of a selection in the normal mode.
  const cut = (state, text, start, end) => {
    const all = Array.from(text);
    const after = [...all.slice(0, start), ...all.slice(end)].join("");
    const next = changed({...state, pending: ""}, [text, start], after);
    const parts = split(after);
    const there = offset(parts, onCharacter(parts, indexOf(parts, start)));
    return {state: next, text: after, cursor: there, action: null};
  };

  return {characters, units, fresh, press, pauseInsert, leaveInsert, filled, sent, cut};
})();
if (typeof module !== "undefined") module.exports = ishEditing;
