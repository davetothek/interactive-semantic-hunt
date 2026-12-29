/* The keys of `editing.js` on a text field of a page: a textarea, or an
 * input of one line.
 *
 * It imports nothing and names no window. A field reads the normal mode
 * while an element above it has the class `ish-vim`. That element gets the
 * attribute `data-ish-mode`, `insert` or `normal`, for its style sheet.
 * The selection of one character is the block cursor of the normal mode.
 * The field is read-only there, so no input method and no dead key can
 * change its text. The page passes each keydown to `key()`, also one that
 * an input method composes, and runs the actions of the window that
 * `key()` gives to `act()`. After the page writes the text, it calls
 * `refresh()`, or `sent()` for the empty field after a send.
 */
var ishField = (() => {
  const states = new WeakMap();
  // The selection that is the block cursor, apart from one of the person.
  const blocks = new WeakMap();
  // The field with pending keys, and where the last of them was typed.
  let chord = null;
  const boxOf = (field) =>
    field && (field.tagName === "TEXTAREA" || field.tagName === "INPUT")
      ? field.closest(".ish-vim") : null;
  const stateOf = (field) =>
    states.get(field) || ishEditing.fresh(field.tagName === "INPUT");
  const isNormal = (field) => !!boxOf(field) && stateOf(field).normal;
  const cursorOf = (field) => ishEditing.characters(field.value, field.selectionStart);

  // Leave the field as a page without the keymap holds it.
  const forget = (field) => {
    if (!states.has(field)) return;
    states.delete(field);
    blocks.delete(field);
    field.readOnly = false;
    const marked = field.closest("[data-ish-mode]");
    if (marked) delete marked.dataset.ishMode;
  };

  // Show the mode, and select the character of the cursor.
  const paint = (field) => {
    const box = boxOf(field);
    if (!box) return;
    const state = stateOf(field);
    box.dataset.ishMode = state.normal ? "normal" : "insert";
    field.readOnly = state.normal;
    if (!state.normal) return;
    const value = field.value;
    let from = field.selectionStart;
    // The cursor stands on a character, and not behind the end of a line.
    if (from > 0 && value[from - 1] !== "\n"
        && (from >= value.length || value[from] === "\n")) {
      from -= /[\uDC00-\uDFFF]/.test(value[from - 1]) ? 2 : 1;
    }
    while (from > 0 && /^\p{M}/u.test(value.slice(from)) && value[from - 1] !== "\n") {
      from -= 1;
    }
    const found = /^[^\n]\p{M}*/u.exec(value.slice(from));
    const to = from + (found ? found[0].length : 0);
    blocks.set(field, [from, to]);
    field.setSelectionRange(from, to);
  };

  // Take a step of the rules: the state, the text, and the cursor.
  const apply = (field, step) => {
    states.set(field, step.state);
    const written = step.text !== field.value;
    if (written) field.value = step.text;
    const at = ishEditing.units(step.text, step.cursor);
    field.setSelectionRange(at, at);
    paint(field);
    chord = step.state.pending
      ? {field, value: field.value, at: field.selectionStart} : null;
    // The event comes last. A component can keep the selection that the
    // field has at the event, and set it again after it draws the value.
    if (written) field.dispatchEvent(new Event("input", {bubbles: true}));
  };

  // End a command that waits for its last key, such as d2i.
  const drop = () => {
    if (!chord) return;
    states.set(chord.field, {...stateOf(chord.field), pending: ""});
    chord = null;
  };

  const ARROWS = {
    ArrowLeft: "h", ArrowRight: "l", ArrowDown: "j", ArrowUp: "k",
    Home: "0", End: "$",
  };

  // The signs that a dead key can stand for, by its place on the keyboard:
  // alone, with Shift, and with AltGr or Option. They are the ones of the
  // Nordic, the German, and the US International layouts. A browser reports
  // each one as `Dead`, and does not name the layout.
  const DEAD = {
    BracketRight: ["¨", "^", "~"],
    Backquote: ["^`", "", ""],
    Equal: ["´", "`", "´"],
    Quote: ["'", '"', ""],
  };
  // True while the person holds the key for the third sign of a key, such as
  // the brackets of a Nordic keyboard: AltGr, or Option on macOS. Windows
  // reports AltGr as ctrl and alt together too.
  const isThirdSign = (event) =>
    (!!event.getModifierState && event.getModifierState("AltGraph"))
    || (event.altKey && !event.ctrlKey && !event.metaKey
      && navigator.platform.startsWith("Mac"));
  // The first sign of a dead key that the rules can use now, or nothing.
  const deadSign = (event, state) => {
    const signs = DEAD[event.code] || ["", "", ""];
    const level = isThirdSign(event) ? 2 : Number(!!event.shiftKey);
    return Array.from(signs[level]).find((sign) => ishEditing.knows(state, sign));
  };
  const MODIFIERS = ["Shift", "Control", "Alt", "AltGraph", "Meta", "CapsLock"];
  // The sign of the dead key before this key, when it acted.
  let acted = "";
  // The character that a key gives after a dead key that acted. Space gives
  // the sign itself, which is used up. A letter can come with its accent.
  const afterDead = (name, sign) =>
    (name === sign ? "" : Array.from(name.normalize("NFD"))[0]);

  // Return true when the key is used up. Leave a key that the page also
  // reads, such as Enter and Esc, and return false. `listOpen` says that
  // a list over the field takes Esc first.
  const key = (event, listOpen, act) => {
    const field = event.target;
    if (!boxOf(field)) {
      // Without the keymap, forget the mode, so it starts in insert again.
      forget(field);
      return false;
    }
    // The field changed where no key did, so no chord goes on.
    if (chord && chord.field === field
        && (chord.value !== field.value || chord.at !== field.selectionStart)) {
      drop();
    }
    const state = stateOf(field);
    let name = event.key;
    // The key that follows a modifier says what both do.
    if (MODIFIERS.includes(name)) return false;
    const dead = name === "Dead";
    const sign = acted;
    acted = "";
    // An input method keeps each key of the insert mode.
    if ((event.isComposing || event.keyCode === 229) && !(state.normal && dead)) {
      return false;
    }
    if (name === "Escape") {
      if (!state.normal) {
        if (!listOpen) {
          apply(field, ishEditing.leaveInsert(state, field.value, cursorOf(field)));
        }
        return false;
      }
      if (!state.pending) return false;
      drop();
      event.preventDefault();
      return true;
    }
    if (!state.normal) return false;
    if (dead) {
      event.preventDefault();
      acted = deadSign(event, state) || "";
      if (!acted) return true;
      name = acted;
    } else if (sign && Array.from(name).length === 1) {
      name = afterDead(name, sign);
      if (!name) {
        event.preventDefault();
        return true;
      }
    }
    if (name === "Enter") {
      drop();
      if (!event.shiftKey) return false;
      event.preventDefault();
      return true;
    }
    const typed = name;
    const types = dead || (isThirdSign(event) && Array.from(name).length === 1);
    if (!types && (event.ctrlKey || event.altKey || event.metaKey)) {
      const plain = !event.altKey && !event.shiftKey;
      if (plain && name === "z") name = "u";
      else if (plain && !event.metaKey && (name === "d" || name === "u")) {
        name = "ctrl+" + name;
      } else {
        // The page runs the shortcut, so the keys before it end here.
        drop();
        return false;
      }
    } else if (name in ARROWS) {
      if (event.shiftKey) return false;
      name = ARROWS[name];
    } else if (name === "Backspace" || name === "Delete") {
      drop();
      event.preventDefault();
      return true;
    } else if (Array.from(name).length !== 1) {
      return false;
    }
    event.preventDefault();
    // An arrow or a shortcut is no character for f or r, so it ends them.
    if (name !== typed && ishEditing.waits(state)) {
      drop();
      return true;
    }
    const step = ishEditing.press(state, field.value, cursorOf(field), name);
    apply(field, step);
    if (step.action && step.action !== "insert") act(step.action);
    return true;
  };

  // The number of an action, such as -3 of `move(-3)`.
  const stepOf = (action) => Number(/-?\d+/.exec(action)[0]);

  // The page sent the text, so `u` starts again.
  const sent = (field) => {
    if (!boxOf(field)) return;
    states.set(field, ishEditing.sent(stateOf(field)));
    chord = null;
    setTimeout(() => paint(field), 50);
  };
  // The page wrote the text or changed the keymap: `u` starts again from
  // the text, and the cursor shows.
  const refresh = (field) => setTimeout(() => {
    if (!boxOf(field)) {
      forget(field);
      return;
    }
    chord = null;
    states.set(field, ishEditing.filled(stateOf(field), field.value, cursorOf(field)));
    paint(field);
  }, 50);
  // The page wrote the start of a line, and the person goes on with it in the
  // insert mode, at its end.
  const insert = (field) => setTimeout(() => {
    if (!isNormal(field)) return;
    apply(field, ishEditing.press(stateOf(field), field.value, cursorOf(field), "A"));
  }, 50);
  // A click or a lost focus ends a chord.
  document.addEventListener("mousedown", drop, true);
  document.addEventListener("focusout", drop, true);
  // Paste, drop, and cut type nothing in the normal mode.
  document.addEventListener("beforeinput", (event) => {
    if (isNormal(event.target)) event.preventDefault();
  }, true);
  // A read-only field cuts nothing itself. Cut a selection of the person,
  // and not the block cursor.
  document.addEventListener("beforecut", (event) => {
    if (isNormal(event.target)) event.preventDefault();
  }, true);
  document.addEventListener("cut", (event) => {
    const field = event.target;
    if (!isNormal(field)) return;
    event.preventDefault();
    const {selectionStart: from, selectionEnd: to, value} = field;
    const block = blocks.get(field) || [];
    if (from === to || (from === block[0] && to === block[1])) return;
    event.clipboardData.setData("text/plain", value.slice(from, to));
    apply(field, ishEditing.cut(stateOf(field), value,
      ishEditing.characters(value, from), ishEditing.characters(value, to)));
  }, true);
  // A click puts the cursor on a character again.
  document.addEventListener("mouseup", (event) => {
    const field = event.target;
    if (!isNormal(field)) return;
    setTimeout(() => {
      if (field.selectionStart === field.selectionEnd) paint(field);
    });
  }, true);

  return {key, sent, refresh, insert, stepOf, reset: forget};
})();
