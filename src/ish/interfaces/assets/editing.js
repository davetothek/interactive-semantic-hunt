/* The keys of the normal mode of Vim, as pure rules on the text of a field.
 *
 * These are the rules of `interfaces/editing.py` and of the package
 * `_editing` beside it, for a browser: the same functions in the same
 * order, one section for each module. The file imports nothing, so any
 * page can load it. It defines `ishEditing`, and the cases of
 * `tests/unit/interfaces/editing_cases.json` hold both sets of rules to
 * one answer. A cursor counts characters, not the UTF-16 units of a
 * string. `units()` and `characters()` change one into the other. A
 * character and its combining marks are one character to each key.
 */
var ishEditing = (() => {
  const characters = (text, unit) => Array.from(text.slice(0, unit)).length;
  const units = (text, cursor) => Array.from(text).slice(0, cursor).join("").length;

  // text.py: the characters, the lines, and the words. The rules take the
  // characters of a text as an array, one string for each character with
  // its marks. A position counts those characters. The line feed at the
  // end of a line is a position too, and so is the end of the text.

  // The blank characters, which `text.py` holds too.
  const BLANKS = new Set([
    ..."\t\n\v\f\r \u00a0\u1680\u2028\u2029\u202f\u205f\u3000\ufeff",
    ...Array.from({length: 11}, (_, i) => String.fromCharCode(0x2000 + i)),
  ]);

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
  const indexOf = (parts, cursor) => {
    for (let index = 0; index < parts.length; index += 1) {
      cursor -= length(parts[index]);
      if (cursor < 0) return index;
    }
    return parts.length;
  };
  const offset = (parts, index) =>
    parts.slice(0, index).reduce((sum, part) => sum + length(part), 0);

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

  // The class at a position: blank, a part of a word, or a sign. With
  // `big`, as W reads a text, a sign is a part of a word too.
  const kind = (text, at, big = false) => {
    if (at >= text.length) return 0;
    const first = String.fromCodePoint(text[at].codePointAt(0));
    if (BLANKS.has(first)) return 0;
    return big || /[\p{L}\p{N}_]/u.test(first) ? 1 : 2;
  };
  const isEnd = (text, at) => at >= text.length || text[at] === "\n";
  const isLineStart = (text, at) => !at || text[at - 1] === "\n";
  // An empty line is a word to w and b.
  const isEmptyLine = (text, at) => isEnd(text, at) && isLineStart(text, at);
  const afterBlanks = (text, at) => {
    while (!isEnd(text, at) && !kind(text, at)) at += 1;
    return at;
  };
  const firstWord = (text, at) =>
    onCharacter(text, afterBlanks(text, lineStart(text, at)));

  // Where w puts the cursor. For an operator, stop at the end of the line
  // that the last word leaves.
  const nextWord = (text, at, count, big, operator) => {
    for (let left = count - 1; left >= 0; left -= 1) {
      let found = kind(text, at, big);
      let moved = false;
      while (at < text.length) {
        const here = kind(text, at, big);
        if (moved) {
          // Past the word, pass the blanks after it.
          found = here === found ? found : 0;
          if (!found && (here || isEmptyLine(text, at))) break;
        }
        const over = isEnd(text, at);
        at += 1;
        moved = true;
        if (operator && !left && (over || isEnd(text, at))) return at;
      }
    }
    return at;
  };
  // Where b puts the cursor, and whether it had a way to go.
  const previousWord = (text, at, count, big) => {
    for (let turn = 0; turn < count; turn += 1) {
      if (!at) return [at, false];
      at -= 1;
      while (at && !kind(text, at) && !isEmptyLine(text, at)) at -= 1;
      const found = kind(text, at, big);
      while (found && at && kind(text, at - 1, big) === found) at -= 1;
      if (!at && !isEmptyLine(text, at)) break;
    }
    return [at, true];
  };
  // Where e puts the cursor, or null past the last word. With `stay`, as cw
  // does, the last character of a word is its own end. With `empty`, as a
  // text object does, an empty line is a word.
  const wordEnd = (text, at, count, big, {stay = false, empty = false} = {}) => {
    for (let turn = 0; turn < count; turn += 1) {
      if (at >= text.length) return null;
      let found = kind(text, at, big);
      at += 1;
      if (!(found && kind(text, at, big) === found) && !(stay && found)) {
        while (!kind(text, at)) {
          if (empty && isEmptyLine(text, at)) break;
          if (at >= text.length) return null;
          at += 1;
        }
        found = kind(text, at, big);
        if (!found) continue;
      }
      while (found && kind(text, at, big) === found) at += 1;
      at -= 1;
      stay = false;
    }
    return at;
  };
  // Where ge puts the cursor, and whether it had a way to go.
  const previousEnd = (text, at, count, big) => {
    for (let turn = 0; turn < count; turn += 1) {
      if (!at) return [at, false];
      const found = kind(text, at, big);
      at -= 1;
      while (found && kind(text, at, big) === found) {
        if (!at) return [at, true];
        at -= 1;
      }
      while (!kind(text, at) && !isEmptyLine(text, at)) {
        if (!at) return [at, true];
        at -= 1;
      }
    }
    return [at, true];
  };

  // motions.py: where each motion puts the cursor. `MOTIONS` is the one
  // table. A motion gets the text, the cursor, the count, the operator, the
  // character of a find, and whether ; or , repeats that find. It gives a
  // place, or null. `beyond` counts the lines that the text lacks, and an
  // operator can use a place only when it is `reached`.

  const place = (at, more = {}) =>
    ({at, inclusive: false, byLine: false, beyond: 0, reached: true, ...more});

  const left = ({text, at, count}) => place(Math.max(lineStart(text, at), at - count));
  const right = ({text, at, count}) => place(Math.min(lineEnd(text, at), at + count));
  const start = ({text, at}) => place(lineStart(text, at));
  const toFirstWord = ({text, at}) => place(firstWord(text, at));

  // The start of the line `step` lines on, and the lines it lacks.
  const lines = ({text, at}, step) => {
    let from = lineStart(text, at);
    while (step > 0 && lineEnd(text, from) < text.length) {
      from = lineEnd(text, from) + 1;
      step -= 1;
    }
    while (step < 0 && from) {
      from = lineStart(text, from - 1);
      step += 1;
    }
    return [from, step];
  };
  // Go lines down, in the column of the cursor. An operator takes the lines
  // that there are, when there is one.
  const line = (asked, step) => {
    const {text, at} = asked;
    const [from, beyond] = lines(asked, step);
    const there = Math.min(from + at - lineStart(text, at), lineEnd(text, from));
    return place(there, {byLine: true, beyond, reached: !beyond || beyond !== step});
  };
  // The line of the cursor and the ones below it, as 2dd takes them.
  const wholeLines = (asked) => line(asked, asked.count - 1);
  const end = (asked) => {
    const {at, reached} = wholeLines(asked);
    if (!reached) return null;
    return place(onCharacter(asked.text, lineEnd(asked.text, at)), {inclusive: true});
  };

  // The place of a word motion that can end past a line. As Vim, take the
  // last character of the line then, and not its end.
  const onText = ({text, at}, there, inclusive) =>
    (there > at && isEnd(text, there) && there > lineStart(text, there)
      ? place(there - 1, {inclusive: true}) : place(there, {inclusive}));
  const toEnd = (asked, big, stay = false) => {
    const at = wordEnd(asked.text, asked.at, asked.count, big, {stay});
    return onText(asked, at === null ? asked.text.length : at, true);
  };
  const word = (big) => (asked) => {
    const {text, at, count, operator} = asked;
    // cw changes to the end of the word, as in Vim.
    if (operator === "c" && !isEnd(text, at) && !BLANK.includes(text[at])) {
      return toEnd(asked, big, true);
    }
    return onText(asked, nextWord(text, at, count, big, operator !== ""), false);
  };
  const toWordEnd = (big) => (asked) => toEnd(asked, big);
  const toPreviousWord = (big) => ({text, at, count}) => {
    const [there, reached] = previousWord(text, at, count, big);
    return place(there, {reached});
  };
  const toPreviousEnd = (big) => ({text, at, count}) => {
    const [there, reached] = previousEnd(text, at, count, big);
    return place(there, {inclusive: true, reached});
  };

  // The motion to a character of the line, or `till` the one before it.
  const find = (step, till) => ({text, at, count, character, again}) => {
    // A repeat of t leaves the character that the last one stopped at.
    let skips = again && till && count === 1;
    const first = lineStart(text, at);
    const stop = lineEnd(text, at);
    for (let turn = 0; turn < count; turn += 1) {
      for (;;) {
        at += step;
        if (at < first || at >= stop) return null;
        if (text[at].startsWith(character) && !skips) break;
        skips = false;
      }
    }
    return place(till ? at - step : at, {inclusive: step > 0});
  };

  const BLANK = [" ", "\t"];
  // The finds. Each waits for a character, and ; and , repeat the last one.
  const FINDS = new Map([
    ["f", find(1, false)],
    ["F", find(-1, false)],
    ["t", find(1, true)],
    ["T", find(-1, true)],
  ]);
  const AGAIN = [";", ","];
  const MOTIONS = new Map([
    ["h", left],
    ["l", right],
    ["j", (asked) => line(asked, asked.count)],
    ["k", (asked) => line(asked, -asked.count)],
    ["w", word(false)],
    ["W", word(true)],
    ["b", toPreviousWord(false)],
    ["B", toPreviousWord(true)],
    ["e", toWordEnd(false)],
    ["E", toWordEnd(true)],
    ["ge", toPreviousEnd(false)],
    ["gE", toPreviousEnd(true)],
    ["0", start],
    ["^", toFirstWord],
    ["$", end],
    ...FINDS,
  ]);

  // The find that ; or , makes of the last one.
  const repeated = ([name, character], key) => {
    const back = name === name.toLowerCase() ? name.toUpperCase() : name.toLowerCase();
    return [key === ";" ? name : back, character];
  };

  // objects.py: what iw, a", or i( takes around the cursor. `OBJECTS` is
  // the one table. An object gets the text, the cursor, and the count, and
  // gives a span: two ends, and whether it takes the last one, or null. A
  // pasted text can hold one very long line. So no loop here looks for an
  // end of the line at each of its steps.

  const span = (first, last, inclusive = false, byLine = false) =>
    ({first, last, inclusive, byLine});

  // The next character, past the end of a line, or null at the last one.
  const forward = (text, at) => {
    if (at < text.length && text[at] !== "\n") {
      at += 1;
      if (!isEnd(text, at)) return at;
    }
    return at < text.length ? at + 1 : null;
  };
  // The character before, past the end of a line. An empty line is a place.
  const back = (text, at) => {
    if (at && text[at - 1] === "\n" && !isLineStart(text, at - 1)) return at - 2;
    return Math.max(0, at - 1);
  };
  // Where the run of one class starts in its line.
  const runStart = (text, at, big) => {
    const found = kind(text, at, big);
    const from = lineStart(text, at);
    while (at > from && kind(text, at - 1, big) === found) at -= 1;
    return at;
  };

  // The word or the blanks, or with `around` the word and blanks.
  const wordObject = (big, around) => {
    // The end of the object that starts at a place, and if it is taken.
    const one = (text, at) => {
      if (!kind(text, at) === around) {
        const last = wordEnd(text, at, 1, big, {stay: true, empty: true});
        return last === null ? null : [last, true];
      }
      const there = nextWord(text, at, 1, big, true);
      return isLineStart(text, there) ? [there, false] : [there - 1, true];
    };
    return (text, at, count) => {
      let first = runStart(text, at, big);
      let found = one(text, first);
      if (found === null) return null;
      let [last, inclusive] = found;
      if (!inclusive) {
        last = Math.max(first, back(text, last));
        inclusive = true;
      }
      for (let turn = 1; turn < count; turn += 1) {
        const after = forward(text, last);
        found = after === null ? null : one(text, after);
        if (found === null) return null;
        [last, inclusive] = found;
      }
      // As Vim, take the blanks before the word when none comes after it,
      // but not the indent of the line.
      if (around && kind(text, first) && (kind(text, last) || !inclusive)) {
        const from = lineStart(text, first);
        const blanks = runStart(text, Math.max(from, first - 1), big);
        if (!kind(text, blanks) && blanks > from) first = blanks;
      }
      return span(first, last, inclusive);
    };
  };

  // True for a character after an odd count of backslashes.
  const escaped = (text, at) => {
    const from = at;
    while (at && text[at - 1] === "\\") at -= 1;
    return (from - at) % 2 === 1;
  };
  // The next quote before the `stop` of the line, or null. With `escapes`,
  // pass each one that has a backslash before it.
  const nextQuote = (text, at, stop, quote, escapes = false) => {
    while (at < stop) {
      if (escapes && text[at] === "\\") at += 1;
      else if (text[at] === quote) return at;
      at += 1;
    }
    return null;
  };
  // The last quote of the line before a place with no backslash, or null.
  const quoteBefore = (text, at, quote) => {
    const from = lineStart(text, at);
    for (let there = at - 1; there >= from; there -= 1) {
      if (text[there] === quote && !escaped(text, there)) return there;
    }
    return null;
  };
  // The two quotes that the cursor is in, else the next two.
  const pair = (text, at, quote) => {
    const [from, stop] = [lineStart(text, at), lineEnd(text, at)];
    const onQuote = text[at] === quote;
    // On a quote, count from the start of the line, to know which one opens.
    let first = onQuote ? null : quoteBefore(text, at, quote);
    // As Vim, take a quote with a backslash too, also one before the place.
    if (first === null) first = nextQuote(text, from, stop, quote);
    while (first !== null) {
      const last = nextQuote(text, first + 1, stop, quote, true);
      if (last === null) return null;
      if (last >= at || !onQuote) return [first, last];
      first = nextQuote(text, last + 1, stop, quote);
    }
    return null;
  };
  // The text in a quote on the line, or with `around` the quotes too.
  const quotes = (quote, around) => (text, at, count) => {
    const found = pair(text, at, quote);
    if (found === null) return null;
    let [first, last] = found;
    // As Vim, 2i" takes the quotes too, and no blank.
    if (!around) return count === 1 ? span(first + 1, last) : span(first, last + 1);
    last += 1;
    if (BLANK.includes(text[last])) {
      while (BLANK.includes(text[last])) last += 1;
    } else {
      while (first && BLANK.includes(text[first - 1])) first -= 1;
    }
    return span(first, last);
  };

  // True when the line holds an even count of double quotes.
  const hasPairs = (text, at) => {
    let count = 0;
    const stop = lineEnd(text, at);
    for (let there = lineStart(text, at); there < stop; there += 1) {
      if (text[there] === '"' && !escaped(text, there)
          && !(text[there - 1] === "'" && text[there + 1] === "'")) count += 1;
    }
    return count % 2 === 0;
  };
  // The places after `from` in quotes, which hold no bracket to Vim. Double
  // quotes count on a line that holds pairs of them. Single quotes count
  // around one character.
  const quoted = (text, from) => {
    const found = new Set();
    let inside = false;
    let pairs = hasPairs(text, from);
    for (let at = from + 1; at < text.length; at += 1) {
      if (text[at] === "\n") {
        inside = false;
        pairs = hasPairs(text, at + 1);
      } else if (text[at] === '"' && pairs && !escaped(text, at)) {
        inside = !inside;
      } else if (text[at] === "'") {
        const closed = at + (text[at + 1] === "\\" ? 3 : 2);
        if (!text.slice(at, closed).includes("\n") && text[closed] === "'") {
          while (at < closed) {
            found.add(at);
            at += 1;
          }
        }
      } else if (inside) {
        found.add(at);
      }
    }
    return found;
  };
  // The next bracket after a place that no other on the way pairs with, or
  // null. Pass a bracket with a backslash, and each one in `skipped`.
  const bracket = (text, at, step, wanted, other, skipped = new Set()) => {
    let depth = 0;
    for (at += step; at >= 0 && at < text.length; at += step) {
      const sign = text[at];
      if ((sign === wanted || sign === other) && !skipped.has(at) && !escaped(text, at)) {
        if (sign === other) depth += 1;
        else if (!depth) return at;
        else depth -= 1;
      }
    }
    return null;
  };
  // Where the indent of the line ends.
  const indentEnd = (text, at) => {
    at = lineStart(text, at);
    while (BLANK.includes(text[at])) at += 1;
    return at;
  };
  // The text between two brackets. As Vim, leave the line feed after the
  // first one, and the indent of a line that holds nothing before the
  // second one.
  const between = (text, opened, closed) => {
    let first = opened + 1;
    if (first < closed && text[first] === "\n") first += 1;
    const last = indentEnd(text, closed) === closed ? lineStart(text, closed) : closed;
    return span(first, Math.max(first, last));
  };
  // The text in the brackets, or with `around` the brackets too.
  const brackets = (opening, closing, around) => (text, at, count) => {
    if (opening === "{") at = Math.max(at, indentEnd(text, at));
    // The brackets around the cursor, else the next ones after it.
    let first = text[at] === opening ? at + 1 : at;
    const step = bracket(text, first, -1, opening, closing) === null ? 1 : -1;
    for (let turn = 0; turn < count && first !== null; turn += 1) {
      first = bracket(text, first, step, opening, closing);
    }
    if (first === null) return null;
    const last = bracket(text, first, 1, closing, opening, quoted(text, first));
    if (last === null) return null;
    return around ? span(first, last, true) : between(text, first, last);
  };

  // Each object by its two keys, with every name of each bracket.
  const objects = () => {
    const found = new Map();
    for (const [key, around] of [["i", false], ["a", true]]) {
      found.set(key + "w", wordObject(false, around));
      found.set(key + "W", wordObject(true, around));
      for (const quote of "\"'`") found.set(key + quote, quotes(quote, around));
      for (const [opening, closing, ...more] of ["()b", "[]", "{}B", "<>"]) {
        const taken = brackets(opening, closing, around);
        for (const name of [opening, closing, ...more]) found.set(key + name, taken);
      }
    }
    return found;
  };
  const OBJECTS = objects();

  // state.py: the state of the field between two keys. A command is a key
  // with its count, 0 for none, its operator, and the character that f, F,
  // t, T, or r waited for.

  // The count of changes that `u` can take back.
  const UNDO_DEPTH = 100;
  // The most characters that a count writes, so no count fills the memory.
  const MAX_WRITTEN = 100000;

  const makeCommand = (key, count = 0, operator = "", character = "") =>
    ({key, count, operator, character});
  const timesOf = (command) => Math.max(1, command.count);

  // `single` says that the field holds one line, so a put writes no line
  // feed. `pending` holds the keys of a command so far. `since` is the text
  // and the cursor that u goes back to after the insert mode, and `began`
  // is where the person began to type. The register holds the text that
  // the last d, c, or y took, and never reaches the clipboard. `find` is
  // the last f, F, t, or T with its character. `last` is the last change.
  const fresh = (single = false) => ({
    normal: false, single, pending: "", undo: [], since: ["", 0], began: ["", 0],
    register: {text: "", lines: false}, find: null, last: null,
  });
  // A step inside the rules holds the array and a position in it.
  const move = (state, text, at, action = null) => ({state, text, at, action});

  const kept = (text, at) => [text.join(""), offset(text, at)];
  const changed = (state, before, text) => {
    if (text === before[0]) return state;
    return {...state, undo: [...state.undo, before].slice(-UNDO_DEPTH)};
  };
  const insert = (state, before, text, at) => move(
    {...state, normal: false, since: before, began: kept(text, at)}, text, at, "insert");
  // How often a count writes a text, at least once.
  const times = (size, count) =>
    Math.max(1, Math.min(count, Math.floor(MAX_WRITTEN / Math.max(1, size))));

  // operators.py: each operator takes one region of the text, whatever key
  // gave it: its start, its end, and if it is whole lines. The line feed of
  // the last line is no part of the region.

  const region = (text, {first, last, inclusive, byLine}, operator) => {
    const whole = {first: lineStart(text, first), stop: lineEnd(text, last), lines: true};
    if (byLine) return whole;
    const indented = first <= afterBlanks(text, lineStart(text, first));
    // As Vim, a span that ends at the start of a later line ends on the
    // line before, and takes whole lines from the indent of the first.
    if (!inclusive && lineStart(text, last) === last && last > lineEnd(text, first)) {
      last -= 1;
      if (indented) return {...whole, stop: last};
      if (last > lineStart(text, last)) {
        last -= 1;
        inclusive = true;
      }
    }
    const stop = Math.min(last + (inclusive ? 1 : 0), lineEnd(text, last));
    // As Vim, a delete over lines that leaves blanks alone takes the lines.
    if (operator === "d" && indented && whole.first !== lineStart(text, last)
        && isEnd(text, afterBlanks(text, stop))) {
      return whole;
    }
    return {first, stop, lines: false};
  };

  const without = (text, first, stop) => [...text.slice(0, first), ...text.slice(stop)];
  // The state with the text of the region in its register.
  const taken = (state, text, {first, stop, lines: whole}) =>
    ({...state, register: {text: text.slice(first, stop).join(""), lines: whole}});

  const deleteRegion = (state, text, at, part) => {
    const {first, stop, lines: whole} = part;
    if (!text.length || (first === stop && !whole)) return move(state, text, at);
    let after;
    let there;
    if (!whole) {
      after = without(text, first, stop);
      there = onCharacter(after, first);
    } else if (stop < text.length) {
      after = without(text, first, stop + 1);
      there = firstWord(after, first);
    } else {
      after = text.slice(0, Math.max(0, first - 1));
      there = firstWord(after, after.length);
    }
    const next = changed(taken(state, text, part), kept(text, at), after.join(""));
    return move(next, after, there);
  };
  const changeRegion = (state, text, at, part) => {
    const {first, stop, lines: whole} = part;
    const next = first < stop || (whole && text.length) ? taken(state, text, part) : state;
    return insert(next, kept(text, at), without(text, first, stop), first);
  };
  const yankRegion = (state, text, at, part) =>
    move(taken(state, text, part), text, onCharacter(text, at));

  const OPERATORS = new Map([["d", deleteRegion], ["c", changeRegion], ["y", yankRegion]]);

  // edits.py: the keys that edit the text with no motion. `EDITS` is the
  // one table of them. An edit gives null when it has nothing to act on.

  const written = (state, text, at, after) =>
    changed(state, kept(text, at), after.join(""));

  // Write the character over the next ones, or nothing when there are too few.
  const replaceCharacters = (state, text, at, command) => {
    const stop = at + timesOf(command);
    if (stop > lineEnd(text, at)) return null;
    const after = [...text.slice(0, at),
      ...Array(timesOf(command)).fill(command.character), ...text.slice(stop)];
    return move(written(state, text, at, after), after, stop - 1);
  };

  // The character in the other case, when that is one character too.
  const otherCase = (part) => {
    const [letter, ...marks] = Array.from(part);
    for (const other of [letter.toUpperCase(), letter.toLowerCase()]) {
      if (other !== letter && length(other) === 1) return other + marks.join("");
    }
    return part;
  };
  const swapCase = (state, text, at, command) => {
    const stop = Math.min(at + timesOf(command), lineEnd(text, at));
    if (stop === at) return null;
    const after = [...text.slice(0, at), ...text.slice(at, stop).map(otherCase),
      ...text.slice(stop)];
    return move(written(state, text, at, after), after, onCharacter(after, stop));
  };

  const many = (parts, count) => Array(count).fill(parts).flat();
  // The edit that writes the register, behind the cursor or before it.
  const put = (behind) => (state, text, at, command) => {
    const held = state.register;
    if (!held.text && !held.lines) return move(state, text, at);
    const count = times(length(held.text), timesOf(command));
    if (held.lines) return putLines(state, text, at, count, behind);
    const block = many(split(held.text), count);
    const there = behind && !isEnd(text, at) ? at + 1 : at;
    const after = [...text.slice(0, there), ...block, ...text.slice(there)];
    const cursor = onCharacter(after,
      block.includes("\n") ? there : there + block.length - 1);
    return move(written(state, text, at, after), after, cursor);
  };
  // Write the lines of the register below the line, or above it. A field of
  // one line has no other line, so the text goes to its end or its start
  // with no line feed.
  const putLines = (state, text, at, count, behind) => {
    const feed = state.single ? [] : ["\n"];
    const block = split(state.register.text);
    const all = [...block, ...many([...feed, ...block], count - 1)];
    let after;
    let there;
    if (behind) {
      const stop = lineEnd(text, at);
      after = [...text.slice(0, stop), ...feed, ...all, ...text.slice(stop)];
      there = stop + feed.length;
    } else {
      there = lineStart(text, at);
      after = [...text.slice(0, there), ...all, ...feed, ...text.slice(there)];
    }
    const cursor = feed.length ? firstWord(after, there) : there;
    return move(written(state, text, at, after), after, cursor);
  };

  const undo = (state, text, at, command) => {
    const undone = state.undo.slice(-timesOf(command));
    if (!undone.length) return move(state, text, at);
    const [was, there] = undone[0];
    const parts = split(was);
    const rest = {...state, undo: state.undo.slice(0, -undone.length)};
    return move(rest, parts, onCharacter(parts, indexOf(parts, there)));
  };

  const EDITS = new Map([
    ["r", replaceCharacters],
    ["~", swapCase],
    ["p", put(true)],
    ["P", put(false)],
    ["u", undo],
  ]);

  // keys.py: which keys make a whole command.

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
  // The keys that go to the insert mode.
  const INSERTS = [...NORMAL.keys()].filter((key) => NORMAL.get(key) === "insert");
  // The key that runs the last change again.
  const REPEAT = ".";
  // The keys that stand for an operator with a motion, as in Vim. Y takes
  // the line, because yy is a key of the window.
  const SHORT = new Map([
    ["x", ["d", "l"]],
    ["X", ["d", "h"]],
    ["D", ["d", "$"]],
    ["C", ["c", "$"]],
    ["s", ["c", "l"]],
    ["S", ["c", "c"]],
    ["Y", ["y", "y"]],
  ]);
  // The keys that wait for any character.
  const WAITING = [...FINDS.keys(), "r"];
  // The most that a count says, so a long run of digits stops no program.
  const MAX_COUNT = 9999;

  // The keys that act after an operator, and the ones that act with none.
  const AFTER_OPERATOR = [...MOTIONS.keys(), ...AGAIN, ...OBJECTS.keys()];
  const ALONE = [...NORMAL.keys(), ...MOTIONS.keys(), ...AGAIN, ...OPERATORS.keys(),
    ...SHORT.keys(), ...EDITS.keys(), REPEAT];
  const OF_THE_WINDOW = [...NORMAL.keys()];

  // A count, an operator, a count, and the first key of a chord.
  const PENDING = new RegExp(
    `^([1-9][0-9]*)?([${[...OPERATORS.keys()].join("")}]?)([1-9][0-9]*)?(.*)$`, "su");

  // The count of a command, the product of both, or 0 for none.
  const countOf = (outer, inner) =>
    (outer || inner ? Math.min(MAX_COUNT, Number(outer || 1) * Number(inner || 1)) : 0);

  // The first of two keys. `ctrl+d` is the name of one key.
  const startsAChord = (name, keys) =>
    keys.some((chord) => chord.length === 2 && chord[0] === name);

  // The command that a key ends, or the keys that wait for more as a
  // string, or null for a key that does nothing or cancels the keys before
  // it. With `typing` false, only the keys of the window count.
  const read = (pending, key, typing) => {
    const [, outer, operator, inner, first] = PENDING.exec(pending);
    if (pending && key === "escape") return null;
    if (WAITING.includes(first)) {
      if (length(key) !== 1) return null;
      return makeCommand(first, countOf(outer, inner), operator, key);
    }
    const digits = operator ? inner : outer;
    if (!first && /^[0-9]$/.test(key) && (digits || key !== "0")) {
      const number = String(Math.min(MAX_COUNT, Number((digits || "") + key)));
      return operator ? (outer || "") + operator + number : number;
    }
    const count = countOf(outer, inner);
    const name = first + key;
    if (NORMAL.has(operator + name)) return makeCommand(operator + name, count);
    let known;
    if (operator) known = typing ? [...AFTER_OPERATOR, operator] : [];
    else known = typing ? ALONE : OF_THE_WINDOW;
    const waits = WAITING.includes(name) || (OPERATORS.has(name) && !operator);
    if ((waits && known.includes(name)) || startsAChord(name, known)) return pending + key;
    if (SHORT.has(name) && known.includes(name)) {
      const [short, target] = SHORT.get(name);
      return makeCommand(target, count, short);
    }
    if (known.includes(name)) return makeCommand(name, count, operator);
    if (typing && operator) return null;
    // A key that ends no chord acts alone.
    return pending ? read("", key, typing) : null;
  };

  // editing.py: run a command.

  // The state and the place of the motion of a command, or null. A find
  // leaves its key and its character in the state, for ; and ,.
  const placeOf = (state, text, at, command) => {
    const {operator} = command;
    let {key, character} = command;
    const again = AGAIN.includes(key);
    if (again) {
      if (state.find === null) return [state, null];
      [key, character] = repeated(state.find, key);
    } else if (FINDS.has(key)) {
      state = {...state, find: [key, character]};
    }
    const motion = key === operator ? wholeLines : MOTIONS.get(key);
    const asked = {text, at, count: timesOf(command), operator, character, again};
    return [state, motion(asked)];
  };
  // A motion with no operator.
  const moveBy = (before, text, at, command) => {
    const [state, found] = placeOf(before, text, at, command);
    if (found === null) return move(state, text, at);
    const action = found.beyond ? `move(${found.beyond})` : null;
    return move(state, text, onCharacter(text, found.at), action);
  };
  // The span between two places, or null when the motion did not reach it.
  const spanTo = (at, {at: there, inclusive, byLine, reached}) =>
    (reached ? span(Math.min(at, there), Math.max(at, there), inclusive, byLine) : null);
  // An operator with its motion, its object, or its lines.
  const operate = (state, text, at, command) => {
    const {key, operator} = command;
    let found;
    if (OBJECTS.has(key)) {
      found = OBJECTS.get(key)(text, at, timesOf(command));
    } else {
      let there;
      [state, there] = placeOf(state, text, at, command);
      found = there === null ? null : spanTo(at, there);
      // As Vim, the cursor goes where the motion stopped.
      if (there !== null && found === null) at = there.at;
    }
    if (found === null) return move(state, text, at);
    const part = region(text, found, operator);
    const done = OPERATORS.get(operator)(state, text, found.first, part);
    if (operator === "y") return done;
    return {...done, state: {...done.state, last: {command, typed: ""}}};
  };
  // A key that goes to the insert mode.
  const enter = (state, text, at, command) => {
    at = Math.max(0, Math.min(at, text.length));
    const stop = lineEnd(text, at);
    let there = at;
    if (command.key === "a") there = Math.min(stop, at + 1);
    else if (command.key === "A") there = stop;
    else if (command.key === "I") there = afterBlanks(text, lineStart(text, at));
    const next = {...state, last: {command, typed: ""}};
    return insert(next, kept(text, there), text, there);
  };
  const edit = (state, text, at, command) => {
    const done = EDITS.get(command.key)(state, text, at, command);
    if (done === null) return move(state, text, at);
    if (command.key === "u") return done;
    return {...done, state: {...done.state, last: {command, typed: ""}}};
  };
  // The last change again, with its typed text. A count takes the place of
  // the count of the change. The find of ; and , stays the one that the
  // person typed.
  const repeat = (state, text, at, count) => {
    if (state.last === null) return move(state, text, at);
    const {command, typed} = state.last;
    let done = obey(state, text, at, {...command, count: count || command.count});
    if (done.action === "insert") {
      const after = [...done.text.slice(0, done.at), typed, ...done.text.slice(done.at)];
      const cursor = offset(done.text, done.at) + length(typed);
      const step = leaveInsert(done.state, after.join(""), cursor);
      const parts = split(step.text);
      done = move(step.state, parts, indexOf(parts, step.cursor));
    }
    return {...done, state: {...done.state, find: state.find}};
  };
  // A whole command of the field or of the window.
  const obey = (state, text, at, command) => {
    const {key, operator} = command;
    if (INSERTS.includes(key) && !operator) return enter(state, text, at, command);
    const here = onCharacter(text, at);
    if (operator) return operate(state, text, here, command);
    if (key === REPEAT) return repeat(state, text, here, command.count);
    if (EDITS.has(key)) return edit(state, text, here, command);
    if (MOTIONS.has(key) || AGAIN.includes(key)) return moveBy(state, text, here, command);
    return move(state, text, at, actionOf(command));
  };
  // The action of a key of the window. A count moves that many rows.
  const actionOf = (command) => {
    const action = NORMAL.get(command.key);
    if (!action.startsWith("move(")) return action;
    return action.replace("1", String(timesOf(command)));
  };

  // What one key of the normal mode gives. `typing` is false while another
  // element than the field has the focus.
  const press = (before, text, cursor, key, typing = true) => {
    const command = read(before.pending, key, typing);
    if (command === null || typeof command === "string") {
      return {state: {...before, pending: command || ""}, text, cursor, action: null};
    }
    const state = {...before, pending: ""};
    if (!typing && !INSERTS.includes(command.key)) {
      return {state, text, cursor, action: actionOf(command)};
    }
    const parts = split(text);
    const at = indexOf(parts, cursor);
    const done = obey(state, parts, at, command);
    // A key that leaves the cursor keeps it, inside a character too.
    const there = done.text === parts && done.at === at ? cursor : offset(done.text, done.at);
    return {state: done.state, text: done.text.join(""), cursor: there, action: done.action};
  };

  // How many characters two arrays share from their start.
  const shared = (one, other) => {
    let count = 0;
    while (count < one.length && count < other.length && one[count] === other[count]) {
      count += 1;
    }
    return count;
  };
  // What the person typed since a text and a cursor. When the person also
  // changed the text around it, return the part that is new.
  const typedSince = ([was, cursor], now) => {
    const before = Array.from(was);
    const text = Array.from(now);
    let head = cursor;
    let tail = before.length - cursor;
    if (text.length < before.length || shared(before, text) < head
        || shared([...before].reverse(), [...text].reverse()) < tail) {
      head = shared(before, text);
      const rest = Math.min(before.length, text.length) - head;
      tail = Math.min(rest, shared([...before].reverse(), [...text].reverse()));
    }
    return text.slice(head, text.length - tail).join("");
  };

  // The normal mode of a field that the person left, with its cursor. Keep
  // the change of the insert mode as one step of `u`, and the typed text
  // for `.`.
  const pauseInsert = (state, text) => {
    if (!state.normal && state.since !== null) {
      const command = state.last === null ? makeCommand("i") : state.last.command;
      const last = {command, typed: typedSince(state.began, text)};
      state = {...changed(state, state.since, text), last};
    }
    return {...state, normal: true, pending: "", since: null};
  };

  // Esc in the insert mode, with the cursor one back. After a count and a
  // key such as i, write the typed text that often.
  const leaveInsert = (before, text, cursor) => {
    const inserting = !before.normal;
    const state = pauseInsert(before, text);
    if (inserting && state.last !== null) {
      const {command, typed} = state.last;
      if (INSERTS.includes(command.key) && !command.operator) {
        const more = typed.repeat(times(length(typed), timesOf(command)) - 1);
        const all = Array.from(text);
        text = [...all.slice(0, cursor), more, ...all.slice(cursor)].join("");
        cursor += length(more);
      }
    }
    const parts = split(text);
    let at = indexOf(parts, cursor);
    if (inserting) at = Math.max(lineStart(parts, at), at - 1);
    const there = offset(parts, onCharacter(parts, at));
    return {state, text, cursor: there, action: null};
  };

  // The state for a field whose text the program wrote. `u` starts again
  // from that text, and so does `.` in the insert mode. The register and
  // the last find stay.
  const filled = (state, text, cursor) => ({
    ...state, pending: "", undo: [], since: state.normal ? null : [text, cursor],
    began: [text, cursor], last: state.normal ? state.last : null,
  });
  // The state for the empty field after its text was sent.
  const sent = (state) => filled(state, "", 0);

  // The step of a cut of a selection in the normal mode.
  const cut = (state, text, from, to) => {
    const all = Array.from(text);
    const after = [...all.slice(0, from), ...all.slice(to)].join("");
    const next = changed({...state, pending: ""}, [text, from], after);
    const parts = split(after);
    const there = offset(parts, onCharacter(parts, indexOf(parts, from)));
    return {state: next, text: after, cursor: there, action: null};
  };
  // Whether a key goes on with a command, or ends one.
  const knows = (state, key) => read(state.pending, key, true) !== null;
  // Whether the next key is a character to find or to write.
  const waits = (state) => WAITING.includes(PENDING.exec(state.pending)[4]);

  return {
    characters, units, fresh, press, pauseInsert, leaveInsert, filled, sent, cut,
    knows, waits,
  };
})();
if (typeof module !== "undefined") module.exports = ishEditing;
