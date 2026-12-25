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
  // The field with a pending key, and where that key was typed.
  let chord = null;
  const boxOf = (field) =>
    field && (field.tagName === "TEXTAREA" || field.tagName === "INPUT")
      ? field.closest(".ish-vim") : null;
  const stateOf = (field) => states.get(field) || ishEditing.fresh();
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

  // End a chord, such as the d of dw.
  const drop = () => {
    if (!chord) return;
    states.set(chord.field, {...stateOf(chord.field), pending: ""});
    chord = null;
  };

  const ARROWS = {
    ArrowLeft: "h", ArrowRight: "l", ArrowDown: "j", ArrowUp: "k",
    Home: "0", End: "$",
  };

  // A dead key that gives ^ on a Nordic or a German layout.
  const deadCaret = (event) =>
    (event.code === "BracketRight" && event.shiftKey)
    || (event.code === "Backquote" && !event.shiftKey);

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
    const dead = name === "Dead";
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
      if (!deadCaret(event)) return true;
      name = "^";
    }
    if (name === "Enter") {
      drop();
      if (!event.shiftKey) return false;
      event.preventDefault();
      return true;
    }
    // AltGr types a character of some layouts, and is no shortcut. Windows
    // reports it as ctrl and alt together.
    const altGr = event.getModifierState && event.getModifierState("AltGraph");
    if (!altGr && (event.ctrlKey || event.altKey || event.metaKey)) {
      const plain = !event.altKey && !event.shiftKey;
      if (plain && name === "z") name = "u";
      else if (plain && !event.metaKey && (name === "d" || name === "u")) {
        name = "ctrl+" + name;
      } else return false;
    } else if (name in ARROWS) {
      if (event.shiftKey) return false;
      name = ARROWS[name];
    } else if (name === "Backspace" || name === "Delete") {
      event.preventDefault();
      return true;
    } else if (Array.from(name).length !== 1) {
      return false;
    }
    event.preventDefault();
    const step = ishEditing.press(state, field.value, cursorOf(field), name);
    apply(field, step);
    if (step.action && step.action !== "insert") act(step.action);
    return true;
  };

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

  return {key, sent, refresh, reset: forget};
})();
