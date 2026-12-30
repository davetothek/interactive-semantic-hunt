"""The Chat view of the window: the kept chats, a chat, and the sources of an answer.

Chat is the one place of the window that asks a question. The kept chats
of the side the window reads list at the left, newest first, with "New
chat" and ``ctrl+n`` above them. Each reply streams a block at a time
from a thread of its own. Each citation of a reply is a chip: hover
shows its source, and a click selects the source in the panel at the
right. The panel lists the sources of one answer: the cited ones first,
then the ones the model read and did not cite, each marked when no
earlier answer of the chat read it. Below each answer, a button opens
the cited sources in the editor, a button copies the answer, and a line
says what the answer read, took, and cost. Select a sentence of an
answer, and "Ask about this" quotes it into the question field.

The view writes the HTML of a reply itself. The Markdown of the model
renders with its raw HTML escaped, so a reply holds no element that the
model wrote. A chip carries a token that the view made for it, and a
click acts only on a token the view knows. A link of a reply shows as
text, so no click leads the window away.

``ctrl+g``, or the button beside Send, makes the question field large, and
small again. The size stays while the window is open.

``/new`` starts a new chat, as ``ctrl+n`` does.

While an answer runs, the button of the question is Stop, and Esc stops the
answer too. A question sent then stays in the field.

The commands that steer the chat work as in the chat of the terminal.
``/type`` and ``/label`` set the filters of the window, which every view
shares, and a question takes them as the filters of the chat. So do the
commands that keep and reuse a chat: ``/pin``, ``/unpin``, ``/why``,
``/fork``, and ``/export``. The line of the filters names the pins, and
``/fork`` goes on with the new chat, as a click on a kept chat does. A
kept chat lists under the title that the rerank model wrote, else under
its first question.

Each kept chat has a menu: Pin chat or Unpin chat, and Delete chat. A
right click on the row opens it, and so do the context-menu key and
``shift+F10`` on the focused row, and the ``⋯`` button that shows on
hover and focus. A pinned chat lists first, under Pinned. Delete asks
first in a dialog, because nothing brings a deleted chat back.
"""

import asyncio
import html
import logging
import re
import secrets
import sys
import time
from collections.abc import Callable, Coroutine, Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

import markdown2
from nicegui import background_tasks, ui
from nicegui.events import GenericEventArguments, KeyEventArguments
from pygments import highlight
from pygments.formatters.html import HtmlFormatter
from pygments.lexers import get_lexer_by_name
from pygments.util import ClassNotFound

from ish.application.filters import Filters
from ish.application.ports.chat_store import StoredChat, StoredTurn
from ish.application.ports.language_model import LanguageModelError
from ish.domain.chunk import Chunk
from ish.domain.stop import Stop
from ish.domain.text import fences
from ish.interfaces import chat_log
from ish.interfaces.busy import STEP_LOG_SECONDS, StepLog
from ish.interfaces.conversation import (
    ABOUT,
    AGAIN,
    CHAT_HINTS,
    COUNTING,
    EDIT_CANCELLED,
    EDITING,
    EXAMPLE_QUESTIONS,
    KEEPING,
    LABELS,
    MODELS,
    NEW,
    NOT_READ_AGAIN,
    READING_AGAIN,
    REPLACE,
    REPLACING,
    STEERING,
    TYPES,
    WAIT,
    Conversation,
    FailedAnswer,
    KeptText,
    Reply,
    Suggestion,
    ask_about,
    asks,
    chat_commands,
    command_of,
    copy_text,
    failed_answer,
    filters_line,
    first_mark,
    forked_line,
    kept_chunk,
    kept_credits,
    kept_opening,
    picked,
    read_kept,
    retried_question,
    standing,
    starts_values,
    stopped_text,
    suggestions,
    without_sources,
)
from ish.interfaces.format import (
    CLOSEST_SOURCES,
    SourceLine,
    credit_lines,
    display_path,
    mark_citations,
    source_list,
)
from ish.interfaces.gui.home import (
    OPEN_IN_EDITOR,
    OPEN_PAGE,
    TRY_AGAIN,
    Home,
    dialog_open,
    key_script,
    reveal,
)
from ish.interfaces.gui.keys import (
    COPY_KEY,
    KEEP_FOCUS,
    Entry,
    Rows,
    second_click,
    tip,
)
from ish.interfaces.gui.offer import IndexOffer
from ish.interfaces.gui.palette import COMMANDS as COMMAND_GROUP
from ish.interfaces.gui.palette import Action
from ish.interfaces.gui.theme import CODE_CLASS, CODE_PANE
from ish.interfaces.icons import ASSETS
from ish.interfaces.places import needs_login
from ish.interfaces.results import lines_of
from ish.interfaces.vocabulary import (
    BAR_LABELS,
    CHAT_HELP,
    HELP_LABELS,
    LARGE_HELP,
    LARGE_KEY,
    SHARED,
    ChatAction,
    HelpGroup,
    Shared,
    name_of_server,
    sentence,
    side_words,
)
from ish.interfaces.worker import DaemonWorker, RunningReply, in_thread
from ish.settings import Settings, keymap_of

log = logging.getLogger("ish.gui")

# The Markdown of an answer. ``code-friendly`` reads no underscore as
# emphasis, because a name such as ``IR_ISATR_AHT`` holds several. Fenced
# code takes the class of the code colors of the scheme.
MARKDOWN: dict[str, Any] = {
    "fenced-code-blocks": {"cssclass": CODE_CLASS},
    "tables": None,
    "code-friendly": None,
    "cuddled-lists": None,
}

# A piece of the HTML that markdown2 writes that may be a tag. markdown2
# escapes most raw HTML of a reply, and not all of it: some input leaves
# a bare ``<`` in the text. So each piece is read again below, and only
# a tag of ``TAGS`` stays a tag.
TAG = re.compile(r"(<[^<>]*>)")
TAG_PARTS = re.compile(r"<(/?)([A-Za-z][A-Za-z0-9]*)\b([^<>]*)>")
CLASS = re.compile(r'\bclass="([\w -]*)"')

# The tags of Markdown that a reply keeps, each with its class alone. A
# link becomes a ``span`` of its text, so no click leads the window away,
# and an image loads nothing.
TAGS = frozenset(
    "p em strong del code pre ul ol li blockquote h1 h2 h3 h4 h5 h6 hr br "
    "table thead tbody tr th td div span sup sub".split()
)
LINK_TAG = "a"
IMAGE_TAG = "img"

# The tags whose text is code, where a ``[1]`` is no citation.
CODE_TAGS = frozenset({"code", "pre"})

# Keep the chat in view. The box that scrolls is the column of the messages
# or a box above it, as the layout of the browser makes it. A new question
# goes to the end. When its answer comes, the question goes to the top, so
# the person reads the answer from its first line. Of a question taller than
# a third of the box, only the end shows, in that third. A short answer shows
# whole, at the end.
#
# The box moves only while the person is at the end, or where it put the last
# question. It remembers that at each scroll, before a reply grows, because
# growing text moves the end away and scrolls nothing. The browser tells of a
# scroll at its next frame, when a fast reply can stand below the question. So a
# box that is where this script put it is one that no person scrolled, until a
# person moves it. A person who goes to the end of a long answer, or who sends a
# question, follows the end from then on.
FOLLOW_SCRIPT = """
requestAnimationFrame(() => {
  let e = getHtmlElement(ID);
  while (e && e.scrollHeight <= e.clientHeight + 1) e = e.parentElement;
  if (!e) return;
  const at = (place) => place !== undefined
    && Math.abs(e.scrollTop - Number(place)) < 2;
  const placed = () => at(e.dataset.ishPlaced);
  const put = (top) => {
    e.scrollTop = top;
    e.dataset.ishPut = e.scrollTop;
  };
  if (!e.dataset.ishFollow) {
    e.dataset.ishFollow = "yes";
    e.addEventListener("scroll", () => {
      const away = e.scrollHeight - e.scrollTop - e.clientHeight > 40;
      const moved = !placed() && !at(e.dataset.ishPut);
      if (moved) delete e.dataset.ishPut;
      e.dataset.ishFollow = away && moved ? "no" : "yes";
    });
  }
  if (!(ALWAYS || e.dataset.ishFollow === "yes")) return;
  const asked = ALWAYS ? null : getHtmlElement(ASKED);
  if (ALWAYS) {
    e.dataset.ishFollow = "yes";
    delete e.dataset.ishPlaced;
  }
  if (e.dataset.ishPlaced !== undefined) {
    if (!placed()) put(e.scrollHeight);
    return;
  }
  if (asked) {
    const box = asked.getBoundingClientRect();
    const top = box.top - e.getBoundingClientRect().top + e.scrollTop;
    const start = Math.max(top - 8, top + box.height - e.clientHeight / 3);
    if (start < e.scrollHeight - e.clientHeight - 1) {
      put(start);
      e.dataset.ishPlaced = e.scrollTop;
      return;
    }
  }
  put(e.scrollHeight);
});
"""

# A click in the messages sends the token of the chip it hit, and no
# other click. A chip is a button, so Enter and Space click it too.
CHIP_SCRIPT = """(event) => {
  const chip = event.target.closest && event.target.closest(".ish-cite[data-ish-cite]");
  if (chip) emit(chip.dataset.ishCite);
}"""

# The keys of the question that the browser decides on, as it alone knows
# whether the list of the commands shows at the moment of the key. While
# it shows, the arrows move its mark, and Tab and Enter take the marked
# line, with the text the field holds. Else Enter sends the question, and
# Shift+Enter writes a new line. Esc closes the list, cancels /edit, or stops
# the answer that runs. Esc that only leaves the insert mode says so.
# Under the keymap vim, ``ishField`` takes the keys of the normal mode
# first, scrolls the chat, and sends each other action of the window. A key
# that an input method composes is left alone, apart from a dead key that
# ``ishField`` takes in the normal mode.
COMPOSER_KEYS_SCRIPT = """(event) => {
  const list = document.getElementById("LIST");
  const open = !!(list && list.offsetParent !== null
    && list.querySelector("[role=option]"));
  const act = (action) => {
    const chat = document.getElementById("CHAT");
    const half = chat.clientHeight / 2;
    const by = (size) => chat.scrollBy(0, ishField.stepOf(action) * size);
    if (action.startsWith("move(")) by(40);
    else if (action.startsWith("page(")) by(half);
    else if (action === "top") chat.scrollTop = 0;
    else if (action === "bottom") chat.scrollTop = chat.scrollHeight;
    else emit({vim: action});
  };
  const inserts = !!event.target.closest(".ish-vim") && !event.target.readOnly;
  if (window.ishField && ishField.key(event, open, act)) return;
  if (event.isComposing || event.keyCode === 229) return;
  if (event.key === "Escape") {
    emit({escape: true, list: open, inserts});
    return;
  }
  const plain = !event.ctrlKey && !event.altKey && !event.metaKey && !event.shiftKey;
  if (open && plain) {
    if (event.key === "ArrowDown" || event.key === "ArrowUp") {
      event.preventDefault();
      emit({move: event.key === "ArrowDown" ? 1 : -1});
      return;
    }
    if (event.key === "Tab" || event.key === "Enter") {
      event.preventDefault();
      emit({pick: true, enter: event.key === "Enter", text: event.target.value});
      return;
    }
  }
  if (event.key !== "Enter" || event.shiftKey) return;
  event.preventDefault();
  emit({send: true});
}"""

# The rules of the keys of Vim, and their use on a textarea.
VIM_FILES = ("editing.js", "editing_field.js")

# Run a function of ``ishField`` on the textarea of the question.
FIELD_SCRIPT = """
(() => {
  const root = document.getElementById("ID");
  const field = root && (root.matches("textarea")
    ? root : root.querySelector("textarea"));
  if (field && window.ishField) ishField.NAME(field);
})();
"""

# The keys of each mode that the lines below the question name.
VIM_HINTS = {
    "insert": (("esc", "normal"), ("↵", "ask"), ("/", "commands")),
    "normal": (
        ("i a", "insert"),
        ("w b", "word"),
        ("cw", "change"),
        ("dd", "clear"),
        ("↵", "ask"),
    ),
}

# The keys that the card adds to each group under the keymap vim.
VIM_QUESTION_KEYS: Rows = (
    (("Esc",), "the normal mode, from the question, and there it stops the answer"),
    (("i", "a", "I", "A"), "type at the cursor, after it, at the start or end"),
    (("h", "l", "0", "^", "$"), "move by character, or to an end of the line"),
    (("w", "b", "e", "ge"), "move by word"),
    (("W", "B", "E", "gE"), "move by word between blanks"),
    (("f", "F", "t", "T"), "to a character of the line"),
    ((";", ","), "to the next one, and back"),
    (("d", "c", "y"), "delete, change, or yank up to a motion"),
    (("iw", "aw", "iW", "aW"), "after d, c, or y: the word at the cursor"),
    (("i(", "i[", "i{", "i<", "ib", "iB"), "after d, c, or y: the text in brackets"),
    (('i"', "i'", "i`"), "after d, c, or y: the text in quotes"),
    (("a(", 'a"'), "the same, with the brackets or the quotes"),
    (("dd", "cc", "S", "Y"), "delete, change, or yank the line"),
    (("D", "C", "x", "X", "s"), "delete or change the rest, or a character"),
    (("r", "~"), "write over a character, or swap its case"),
    (("p", "P"), "put the text of the last d, c, or y"),
    ((".", "u"), "repeat the last change, or undo it"),
    (("3w", "2dd", "d2w", "3."), "a count does it that many times"),
    (("j", "k"), "move a line, and scroll the chat from the first or last line"),
)
VIM_SOURCE_KEYS: Rows = (
    (("o",), HELP_LABELS[Shared.OPEN]),
    (("J", "K"), "the next or the previous source"),
    (("]f", "[f"), "the sources of the next or the previous answer"),
)
VIM_VIEW_KEYS: Rows = (
    (("gg", "G"), "the start or the end of the chat"),
    (("ctrl+d", "ctrl+u"), "scroll the chat half a page"),
    (("yy",), CHAT_HELP[ChatAction.COPY_ANSWER]),
)

# What the view says of a click on ``commands`` while the question holds text.
DRAFT_FIRST = (
    "Send or clear the question first. / lists the commands from an empty one."
)

NO_ANSWER = "There is no answer yet. Ask a question first."

# Show "Ask about this" below a text selected in an answer, and keep the
# text, because a click on the button can clear the selection. A chip
# goes into the text as its number in brackets, as the reply writes it.
# Any other selection hides the button.
QUOTE_SCRIPT = """
<script>
(() => {
  const look = () => setTimeout(() => {
    const button = document.querySelector(".ish-quote-ask");
    if (!button) return;
    const chosen = window.getSelection();
    const text = chosen ? chosen.toString().trim() : "";
    const node = chosen && chosen.rangeCount
      ? chosen.getRangeAt(0).commonAncestorContainer : null;
    const element = node && (node.nodeType === 1 ? node : node.parentElement);
    if (!text || !element || !element.closest(".ish-answer")) {
      if (!button.contains(document.activeElement)) {
        button.classList.remove("ish-shown");
      }
      return;
    }
    const part = document.createElement("div");
    part.appendChild(chosen.getRangeAt(0).cloneContents());
    part.querySelectorAll(".ish-cite")
      .forEach((chip) => chip.replaceWith(`[${chip.textContent.trim()}]`));
    window.ishQuote = part.textContent.trim();
    const box = chosen.getRangeAt(0).getBoundingClientRect();
    button.style.left = `${Math.max(8, box.left)}px`;
    button.style.top = `${box.bottom + 6}px`;
    button.classList.add("ish-shown");
  });
  document.addEventListener("mouseup", look, true);
  document.addEventListener("keyup", look, true);
})();
</script>
"""

# The click of "Ask about this": hide it, and send the text it kept.
QUOTE_CLICK = """() => {
  const button = document.querySelector(".ish-quote-ask");
  if (button) button.classList.remove("ish-shown");
  emit(window.ishQuote || "");
}"""

# Keep a click on the text or a button of an open source from its card,
# which closes on a click. Quasar makes a click of the card from each
# Enter and Space that a key ends inside it.
INSIDE_SCRIPT = """(event) => {
  if (event.type === "click" || event.key === "Enter" || event.key === " ") {
    event.stopPropagation();
  }
}"""

# Mark the chips of one answer that cite the selected source.
MARK_SCRIPT = """
(() => {
  document.querySelectorAll(".ish-cite.ish-on")
    .forEach((chip) => chip.classList.remove("ish-on"));
  const answer = getHtmlElement(ID);
  if (!answer) return;
  answer.querySelectorAll('.ish-cite[data-ish-n="N"]')
    .forEach((chip) => chip.classList.add("ish-on"));
})();
"""

# The tip of a chip: one element of the page, fixed to the window, so a
# long path never widens the chat. Hover and the keyboard focus show it.
# It wraps inside the column of the chat, and it moves left at the right
# edge, and below the chip at the top edge. A chip names its source in
# its label, so the tip is hidden from a screen reader.
TIP_SCRIPT = """
<script>
(() => {
  const tip = document.createElement("div");
  tip.className = "ish-cite-tip";
  tip.setAttribute("aria-hidden", "true");
  document.body.appendChild(tip);
  const chipOf = (node) =>
    node && node.closest ? node.closest(".ish-cite[data-ish-tip]") : null;
  const hide = () => tip.classList.remove("ish-shown");
  const show = (chip) => {
    const column = chip.closest(".ish-chat") || document.body;
    const box = column.getBoundingClientRect();
    tip.textContent = chip.dataset.ishTip;
    tip.style.maxWidth = `${Math.max(120, Math.min(TIP_WIDTH, box.width - 16))}px`;
    tip.classList.add("ish-shown");
    const at = chip.getBoundingClientRect();
    const size = tip.getBoundingClientRect();
    const left = Math.max(box.left + 8, Math.min(at.left, box.right - 8 - size.width));
    let top = at.top - size.height - 6;
    if (top < box.top + 4) top = at.bottom + 6;
    tip.style.left = `${left}px`;
    tip.style.top = `${top}px`;
  };
  const look = (event) => {
    const chip = chipOf(event.target);
    if (chip) show(chip);
    else hide();
  };
  document.addEventListener("mouseover", look, true);
  document.addEventListener("focusin", look, true);
  document.addEventListener("focusout", hide, true);
  document.addEventListener("scroll", hide, true);
})();
</script>
"""

# The widest a tip grows, in pixels, in a column wide enough for it.
TIP_WIDTH = 420


def panel_keys(platform: str = sys.platform) -> tuple[str, str]:
    """Return the keys that hide or show the chats and the sources on *platform*.

    The keys are those of the side bars of VS Code. macOS keeps ``ctrl+b``
    to move back a letter in a text field, so the keys take ``cmd`` there,
    as the key of the palette does.
    """
    held = "cmd" if platform == "darwin" else "ctrl"
    return f"{held}+b", f"{held}+alt+b"


CHATS_KEY, SOURCES_KEY = panel_keys()

# The global event of the key that switches the size of the question.
LARGE_EVENT = "ish-chat-large"
# The icon of the button of the size, while the field is small or large.
LARGE_ICONS = {False: "open_in_full", True: "close_fullscreen"}

# The option that keeps each side panel, the global event of its key,
# what its button and the palette call it, and the icon of its button
# while the panel is hidden and while it shows.
CHATS, SOURCES = "gui_chat_list", "gui_chat_sources"
PANEL_EVENTS = {CHATS: "ish-chat-list", SOURCES: "ish-chat-sources"}
PANEL_ACTIONS = {
    CHATS: ("chats", CHATS_KEY, "view_sidebar"),
    SOURCES: ("sources", SOURCES_KEY, "vertical_split"),
}
# The width of each side panel in pixels: its default, its least, and its
# most. The chat in the middle keeps at least CENTRE_MIN, so the script
# of a drag never gives a panel the room that the chat needs.
WIDTH_OPTIONS = {CHATS: "gui_chat_list_width", SOURCES: "gui_chat_sources_width"}
PANEL_WIDTHS = {CHATS: (240, 180, 520), SOURCES: (340, 240, 720)}
RESIZE_LABELS = {CHATS: "Resize the list of chats", SOURCES: "Resize the sources"}
CENTRE_MIN = 280
RESIZE_EVENT = "ish-chat-resized"
RESIZE_STEP, RESIZE_BIG_STEP = 16, 64


def panel_width(name: str, value: object) -> int:
    """Return the width of side panel *name* that *value* asks for, kept in range.

    The config file is untrusted, so a value that is no whole number
    gives the default, and any other value is cut to the range.
    """
    default, least, most = PANEL_WIDTHS[name]
    if isinstance(value, bool) or not isinstance(value, int):
        return default
    return max(least, min(most, value))


# Resize a side panel by its separator. The drag, the arrow keys, and a
# double click all run in the page, so no call to Python runs for each
# pixel. A panel never takes the room of the chat in the middle, nor
# goes below its least width. The preferred width stays while the window
# is too narrow for it. One event reports the width when a drag or a run
# of keys ends.
RESIZE_SCRIPT = (
    """
<script>
(() => {
  const view = () => document.querySelector(".ish-chat-view");
  const panelOf = (handle) => handle.dataset.ishSide === "right"
    ? handle.previousElementSibling : handle.nextElementSibling;
  const limits = (handle) => {
    const root = view();
    const own = panelOf(handle);
    let others = 0;
    root.querySelectorAll(".ish-side").forEach((panel) => {
      if (panel === own || !panel.offsetParent) return;
      others += panel.getBoundingClientRect().width;
    });
    const least = +handle.dataset.ishMin;
    const room = root.clientWidth - others - CENTRE_MIN;
    return [least, Math.max(least, Math.min(+handle.dataset.ishMax, room))];
  };
  // A narrow window shrinks a panel below the width that was chosen. The
  // value of a separator is the width that its panel has now.
  const describe = (handle) => {
    const [least, most] = limits(handle);
    const actual = Math.round(panelOf(handle).getBoundingClientRect().width);
    handle.setAttribute("aria-valuenow", actual);
    handle.setAttribute("aria-valuemin", Math.min(least, actual));
    handle.setAttribute("aria-valuemax", Math.max(most, actual));
  };
  const describeAll = () => {
    document.querySelectorAll(".ish-resizer").forEach((handle) => {
      if (panelOf(handle).offsetParent) describe(handle);
    });
  };
  const place = (handle, wanted) => {
    const [least, most] = limits(handle);
    const width = Math.round(Math.max(least, Math.min(most, wanted)));
    view().style.setProperty(handle.dataset.ishVar, `${width}px`);
    handle.dataset.ishChosen = width;
    // One panel gives room to the other, so each one is read again.
    describeAll();
    return width;
  };
  const choose = (handle, wanted) => {
    handle.dataset.ishWant = wanted;
    return place(handle, wanted);
  };
  const report = (handle) => emitEvent("RESIZE_EVENT",
    {name: handle.dataset.ishName, width: +handle.dataset.ishChosen});
  let drag = null;
  let pause = null;
  document.addEventListener("pointerdown", (event) => {
    const handle = event.target.closest ? event.target.closest(".ish-resizer") : null;
    if (!handle || event.button !== 0) return;
    event.preventDefault();
    handle.setPointerCapture(event.pointerId);
    const start = panelOf(handle).getBoundingClientRect().width;
    drag = {handle, x: event.clientX, start};
    handle.classList.add("ish-dragging");
    view().classList.add("ish-resizing");
  });
  document.addEventListener("pointermove", (event) => {
    if (!drag) return;
    const sign = drag.handle.dataset.ishSide === "right" ? 1 : -1;
    choose(drag.handle, drag.start + sign * (event.clientX - drag.x));
  });
  const stop = () => {
    if (!drag) return;
    const handle = drag.handle;
    drag = null;
    handle.classList.remove("ish-dragging");
    view().classList.remove("ish-resizing");
    report(handle);
  };
  document.addEventListener("pointerup", stop);
  document.addEventListener("pointercancel", stop);
  document.addEventListener("dblclick", (event) => {
    const handle = event.target.closest ? event.target.closest(".ish-resizer") : null;
    if (!handle) return;
    choose(handle, +handle.dataset.ishDefault);
    report(handle);
  });
  document.addEventListener("keydown", (event) => {
    const handle = event.target.closest ? event.target.closest(".ish-resizer") : null;
    if (!handle || event.ctrlKey || event.altKey || event.metaKey) return;
    const [least, most] = limits(handle);
    const now = +handle.getAttribute("aria-valuenow");
    const step = event.shiftKey ? RESIZE_BIG : RESIZE_STEP;
    const grow = handle.dataset.ishSide === "right" ? "ArrowRight" : "ArrowLeft";
    const shrink = handle.dataset.ishSide === "right" ? "ArrowLeft" : "ArrowRight";
    let wanted;
    if (event.key === grow) wanted = now + step;
    else if (event.key === shrink) wanted = now - step;
    else if (event.key === "Home") wanted = least;
    else if (event.key === "End") wanted = most;
    else return;
    event.preventDefault();
    choose(handle, wanted);
    clearTimeout(pause);
    pause = setTimeout(() => report(handle), 400);
  });
  document.addEventListener("focusin", (event) => {
    const handle = event.target.closest ? event.target.closest(".ish-resizer") : null;
    if (handle && panelOf(handle).offsetParent) describe(handle);
  });
  new ResizeObserver(describeAll).observe(document.documentElement);
  window.addEventListener("resize", () => {
    document.querySelectorAll(".ish-resizer").forEach((handle) => {
      if (handle.dataset.ishWant && panelOf(handle).offsetParent) {
        place(handle, +handle.dataset.ishWant);
      }
    });
    describeAll();
  });
})();
</script>
""".replace("CENTRE_MIN", str(CENTRE_MIN))
    .replace("RESIZE_EVENT", RESIZE_EVENT)
    .replace("RESIZE_BIG", str(RESIZE_BIG_STEP))
    .replace("RESIZE_STEP", str(RESIZE_STEP))
)

PANEL_ICONS = {
    CHATS: {False: "last_page", True: "first_page"},
    SOURCES: {False: "first_page", True: "last_page"},
}

# The key that starts a new chat, and what the lists of keys say of the key
# that copies the place of a source and of the key of the list of the chats.
NEW_KEY = "ctrl+n"
COPY_HELP = "copy the place of the open source, as path:line"
CHATS_HELP = "hide or show the chats"

# Every key of the view, as the card lists it.
KEYS: dict[HelpGroup, Rows] = {
    HelpGroup.QUESTION: (
        (("Enter",), HELP_LABELS[Shared.ASK]),
        (("Shift+Enter",), "a new line in the question"),
        (("Esc",), CHAT_HELP[ChatAction.STOP]),
        (("/",), f"{CHAT_HELP[ChatAction.COMMANDS]}, from an empty question"),
        (("↓", "↑"), "move in the list of the commands"),
        (("Tab", "Enter"), "take the marked command, or its value"),
        (("Esc",), "close the list of the commands, or cancel /edit"),
        ((LARGE_KEY,), CHAT_HELP[ChatAction.LARGE]),
    ),
    HelpGroup.SOURCES: (
        ((COPY_KEY,), COPY_HELP),
        ((SOURCES_KEY,), "hide or show the sources"),
    ),
    HelpGroup.CHATS: (
        ((NEW_KEY,), CHAT_HELP[ChatAction.NEW]),
        ((CHATS_KEY,), CHATS_HELP),
        (("Shift+F10", "Menu"), "pin, unpin, or delete the focused chat"),
    ),
}

# The keys of the view under the keymap vim.
VIM_KEYS: dict[HelpGroup, Rows] = {
    **KEYS,
    HelpGroup.QUESTION: (*KEYS[HelpGroup.QUESTION], *VIM_QUESTION_KEYS),
    HelpGroup.SOURCES: (*KEYS[HelpGroup.SOURCES], *VIM_SOURCE_KEYS),
    HelpGroup.VIEW: VIM_VIEW_KEYS,
}

# The icon and the name of the button of the question, and the hint beside it,
# by what the button does.
SEND = ("arrow_upward", "Send", "Enter to send · Shift+Enter for a new line")
STOP = ("stop", "Stop", "Esc to stop")

# What the list of the kept chats names the group of the pinned ones.
PINNED = "Pinned"

# Open the menu of a kept chat from its row: a right click, the
# context-menu key, or shift+F10. The ⋯ button of the row holds the menu,
# so a click on it opens the one menu of the row.
ROW_MENU_SCRIPT = """(event) => {
  if (event.type === "keydown"
      && event.key !== "ContextMenu" && !(event.shiftKey && event.key === "F10")) {
    return;
  }
  event.preventDefault();
  const more = event.currentTarget.parentElement.querySelector(".ish-chat-more");
  if (more) more.click();
}"""

# Give the focus to an element, so a keyboard keeps its place after the
# list of the kept chats is drawn again.
FOCUS_SCRIPT = """
(() => {
  const element = getHtmlElement(ID);
  if (element) element.focus();
})();
"""

# The commands of the Chat view, and what the list of the commands offers.
COMMANDS = (*REPLACING, *STEERING, *KEEPING, ABOUT, "/new")
OFFERED = chat_commands(COMMANDS)

# The most characters of a quote that the question field takes.
QUOTE_CHARS = 400

PLACEHOLDER = "Ask a question about the tree..."


@dataclass(frozen=True, slots=True)
class Chip:
    """A citation the view made: the token a click sends back, and the source."""

    token: str
    tip: str


def reply_html(
    text: str, chips: Mapping[int, Chip] | None = None, *, titled: bool = False
) -> str:
    """Return the Markdown *text* of a reply as HTML, each citation a chip.

    Escape the raw HTML of *text*, so the model writes no element. Keep
    each tag of ``TAGS`` with its class alone, show a link as its text,
    leave an image out, and write any other ``<`` as text. Make citation
    *n* the chip
    of ``chips[n]``, which a click selects. With *chips* None, as while a
    reply streams, make each citation a chip that does nothing. Keep a
    citation that *chips* does not hold as text, and every ``[n]`` of
    code as code. Leave out the heading a full answer opens with, because
    the question shows above the reply. With *titled*, keep it, as the title of
    a doc.
    """
    if not titled and text.startswith("# "):
        text = text.partition("\n")[2]
    named, blocks = _set_aside(_backticked(text))
    # markdown2 calls itself for each tab of a line, so give it none.
    named = named.expandtabs(4)
    written = markdown2.markdown(named, extras=MARKDOWN, safe_mode="escape")
    # A text can hold a name that stands for no block.
    written = _NAME.sub(
        lambda name: "".join(blocks[int(name[1] or name[2]) :][:1]), written
    )
    out: list[str] = []
    code = 0
    for piece in TAG.split(written):
        tag = TAG_PARTS.fullmatch(piece)
        if tag is None:
            piece = piece.replace("<", "&lt;").replace(">", "&gt;")
            out.append(piece if code else mark_citations(piece, _chips(chips)))
            continue
        closing, name, rest = tag[1], tag[2].lower(), tag[3]
        if name == LINK_TAG:
            out.append("</span>" if closing else '<span class="ish-link">')
        elif name in TAGS:
            if name in CODE_TAGS:
                code += -1 if closing else 1
            kept = CLASS.search(rest)
            named = f' class="{kept[1]}"' if kept and not closing else ""
            out.append(f"<{closing}{name}{named}>")
        elif name != IMAGE_TAG:
            out.append(html.escape(piece, quote=False))
    return "".join(out)


# The name of a block of code that is set aside, alone in a block or in words.
_NAME = re.compile(r"<pre><code>\ue000(\d+)\ue001\s*</code></pre>|\ue000(\d+)\ue001")


def _set_aside(text: str) -> tuple[str, list[str]]:
    """Return *text* with a name for the code of each block, and the HTML of each.

    *text* is as ``_backticked()`` gives it. markdown2 reads code again after it wrote
    the colors. A line of code that starts with "- " is an item of a list to it, and a
    ``*`` is a mark. A block in a quote stays, because its lines have the mark of the
    quote.
    """
    out: list[str] = []
    blocks: list[str] = []
    start = 0
    for fence in fences(text):
        opening, *code, _closing = text[fence.start : fence.end].split("\n")
        lead, _, language = opening.partition(fence.mark)
        if ">" in lead:
            continue
        name = f"\ue000{len(blocks)}\ue001"
        out.append(text[start : fence.start])
        out.append(f"{lead}{fence.mark}\n{lead}{name}\n{lead}{fence.mark}")
        start = fence.end
        inside = "\n".join(_without_indent(line, len(lead)) for line in code)
        blocks.append(_colored(inside.expandtabs(4), language.strip()))
    return "".join([*out, text[start:]]), blocks


def _without_indent(line: str, width: int) -> str:
    """Return *line* without at most *width* columns of its indent."""
    if "\t" in line[:width]:
        line = line.expandtabs(4)
    return line[width - len(line[:width].lstrip()) :]


def _colored(code: str, language: str) -> str:
    """Return *code* as a block of HTML, in the colors of *language* when it has any."""
    try:
        lexer = get_lexer_by_name(language)
    except ClassNotFound:
        return f"<pre><code>{html.escape(code, quote=False)}\n</code></pre>"
    return highlight(code, lexer, HtmlFormatter(cssclass=CODE_CLASS, wrapcode=True))


# A run of backticks at the start of a line, after its spaces and quote
# markers, and the run of a closing fence.
_TICKS = re.compile(r"^[ >]*(`{3,})", re.MULTILINE)
_MARKS = re.compile(r"`+|~+")


def _backticked(text: str) -> str:
    """Return *text* with each fenced block as markdown2 reads one.

    markdown2 reads a fence of backticks alone, a block that a line
    closes, and an info string of one word. So fence each block of
    tildes with backticks, close a block that no line closes, and keep
    the first word of the info string alone, with no backtick in it. The
    new fence is at least as long as the old one, and longer than each
    run of backticks that starts a line of the block, so no line of code
    closes it.
    """
    out: list[str] = []
    start = 0
    for fence in fences(text):
        lines = text[fence.start : fence.end].split("\n")
        lead, _, info = lines[0].partition(fence.mark)
        word = next(iter(info.split()), "").replace("`", "")
        if fence.mark[0] == "`" and fence.closed and info.strip() == word:
            continue
        runs = [
            len(run[1]) + 1 for run in _TICKS.finditer(text, fence.start, fence.end)
        ]
        ticks = "`" * max([len(fence.mark), *runs])
        lines[0] = f"{lead}{ticks}{word}"
        if fence.closed:
            lines[-1] = _MARKS.sub(ticks, lines[-1], count=1)
        else:
            lines.append(f"{lead}{ticks}")
        out += [text[start : fence.start], "\n".join(lines)]
        start = fence.end
    return "".join([*out, text[start:]])


def _chips(chips: Mapping[int, Chip] | None) -> Callable[[int], str]:
    """Return what writes citation *n* as its chip."""
    return lambda number: _chip(number, chips)


def _chip(number: int, chips: Mapping[int, Chip] | None) -> str:
    """Return the chip of citation *number*, or its text when it has none."""
    if chips is None:
        return f'<span class="ish-cite">{number}</span>'
    chip = chips.get(number)
    if chip is None:
        return f"[{number}]"
    tip = html.escape(chip.tip, quote=True)
    return (
        f'<button type="button" class="ish-cite" data-ish-cite="{chip.token}" '
        f'data-ish-n="{number}" data-ish-tip="{tip}" '
        f'aria-label="Source {number}: {tip}">{number}</button>'
    )


@dataclass(frozen=True, slots=True)
class Listed:
    """One source in the panel: its line, its lines, and its chunk.

    The chunk of a source of a kept chat names a path and lines alone,
    because a kept chat keeps where a source is and not its text.
    *cited* says the answer cites it, and *new* that no earlier answer
    of the chat read it. *key* tells the source from another across the
    turns of a chat.
    """

    line: SourceLine
    lines: str
    chunk: Chunk
    cited: bool
    new: bool
    key: tuple[str, int, int]

    @property
    def name(self) -> str:
        """Return the name of the source: its symbol, or its file."""
        return self.line.symbol or Path(self.line.path).name

    @property
    def place(self) -> str:
        """Return where the source is: its path and its lines."""
        return f"{self.line.path}:{self.lines}"

    @property
    def tip(self) -> str:
        """Return what the chip of the source shows on hover."""
        return f"{self.line.symbol} · {self.place}" if self.line.symbol else self.place


def chunk_key(chunk: Chunk) -> tuple[str, int, int]:
    """Return what tells the source *chunk* from another: its path and lines."""
    return (str(chunk.path), chunk.start_line, chunk.end_line)


def listed_sources(
    cited: Sequence[Chunk],
    read: Sequence[Chunk],
    seen: set[tuple[str, int, int]] | None,
    *,
    kind_of: Callable[[Chunk], str],
    files: Any,
    base: Path,
) -> list[Listed]:
    """Return the sources of one answer: the cited ones first, then the rest it read.

    Number them as ``source_list`` does, so source *n* is citation *n*.
    Mark each source that *seen*, the sources of the earlier answers,
    does not hold. The first answer, with *seen* None, marks none.
    """
    citing = set(cited)
    rest = [c for c in dict.fromkeys(read) if c not in citing]
    chunks = [*cited, *rest]
    lines = source_list(True, chunks, _no_link, kind_of, files, base).lines
    return [
        Listed(
            line,
            lines_of(chunk),
            chunk,
            index < len(cited),
            seen is not None and chunk_key(chunk) not in seen,
            chunk_key(chunk),
        )
        for index, (line, chunk) in enumerate(zip(lines, chunks, strict=True))
    ]


def kept_sources(
    turn: StoredTurn,
    seen: set[tuple[str, int, int]] | None,
    *,
    files: Any,
    base: Path,
) -> list[Listed]:
    """Return the cited sources of a kept turn, as the panel lists them."""
    found = []
    for number, source in enumerate(turn.sources, 1):
        shown = display_path(Path(source.path), base, files, openable=False)
        line = SourceLine(
            number=number,
            path=shown.as_posix(),
            where=f":{source.start_line}",
            symbol=source.title.rsplit(" > ", 1)[-1],
            kind="",
            url="",
        )
        key = (source.path, source.start_line, source.end_line)
        lines = f"{source.start_line}-{source.end_line}"
        new = seen is not None and key not in seen
        found.append(Listed(line, lines, kept_chunk(source), True, new, key))
    return found


def _no_link(_chunk: Chunk) -> str:
    """Link no source. The panel lists the sources, and the view opens them."""
    return ""


def day_of(updated: float, now: float | None = None) -> str:
    """Return the heading a kept chat lists under: Today, or Earlier."""
    today = time.localtime(time.time() if now is None else now)[:3]
    return "Today" if time.localtime(updated)[:3] == today else "Earlier"


def chat_meta(chat: StoredChat, now: float | None = None) -> str:
    """Return the line below the title of a kept chat: its questions and when."""
    count = len(chat.turns)
    asked = f"{count} question" + ("" if count == 1 else "s")
    form = "%H:%M" if day_of(chat.updated, now) == "Today" else "%Y-%m-%d"
    return f"{asked} · {time.strftime(form, time.localtime(chat.updated))}"


def open_cited_label(pages: Sequence[bool]) -> str:
    """Return what the button says that opens each source an answer cites.

    *pages* says for each source whether its original is a web page.
    """
    where = "" if any(pages) else " in the editor"
    if all(pages):
        where = " in the browser"
    return f"Open the {len(pages)} cited{where}"


def quoted(text: str) -> str:
    """Return the start of a question about *text*, a part of an answer.

    Write the text on one line and in quotes, cut to ``QUOTE_CHARS``.
    """
    text = " ".join(text.split())
    if len(text) > QUOTE_CHARS:
        text = text[: QUOTE_CHARS - 1].rstrip() + "…"
    return f'About "{text}": '


@dataclass
class Shown:
    """One turn as the view shows it: its elements, and its sources."""

    number: int
    question: str
    sources: list[Listed]
    reply: Any
    elements: list[Any]
    # True for a turn of a kept chat, which knows only the cited sources.
    kept: bool = False
    # The time the kept chat began, which tells a file that changed since.
    since: float = 0.0
    tokens: list[str] = field(default_factory=list)
    # The reply as the store keeps it, which ``yy`` copies.
    answer: str = ""
    # The line of each credit that the sources ask for, once.
    credits: list[str] = field(default_factory=list)
    # True for an answer that the documents do not cover. It cites no source,
    # so the panel shows what the model read as the closest ones.
    closest: bool = False


class ChatView:
    """Answer questions about the side the window reads, and show the sources."""

    def __init__(self, home: Home) -> None:
        self.home = home
        self._asker = DaemonWorker("ish-gui-ask")
        # The chat of the view, made at its first question.
        self.conversation: Conversation | None = None
        # The chat of the question asked last, which can be a chat that the
        # view left before its answer came.
        self._asking: Conversation | None = None
        # The answer that runs in the chat of the view, which Stop ends.
        self._running: RunningReply | None = None
        # The handle of each answer that runs, also of a chat that the view
        # left, for the end of the window.
        self._stops: set[Stop] = set()
        # True while the field holds the last question for /edit.
        self.editing = False
        # True while the question field is large. It lasts while the window
        # is open, and no file holds it.
        self.large = False
        # The elements of the last turn, which /retry and /edit replace,
        # with each failed reply of that turn.
        self._last_shown: list[Any] = []
        # The question and the reply of an answer that failed, which a new
        # turn for that question takes the place of.
        self._failed_shown: list[Any] = []
        # True while the chat shows what /about said, which is no turn.
        self._about_shown = False
        # The way on below the last failed answer, while no question follows it.
        self._way_on: Any = None
        # That answer, while it waits for a person to set a language model.
        self._unset: FailedAnswer | None = None
        # The offer to build an index, which an empty chat shows.
        self.offer = IndexOffer(home, "chat")
        # Each turn shown, oldest first.
        self.turns: list[Shown] = []
        # The turn and the source of each chip the view made, by its token.
        # A click acts on these tokens alone.
        self._chips: dict[str, tuple[int, int]] = {}
        self._nonce = secrets.token_hex(8)
        self._numbered = 0
        # The turn the panel shows, and the source selected in it.
        self.panel_turn: int | None = None
        self.selected: int | None = None
        # The kept chats of the side the window reads, newest first.
        self.kept: list[StoredChat] = []
        self._title = ""
        # The text of the selected source, while the panel shows one.
        self.source_preview: Any = None
        # Each source of a kept chat read again, while the chat shows.
        self._kept_texts: dict[tuple[str, int, int], KeptText] = {}
        # The sources of a kept chat read now, so a click during a read
        # starts no second one, and the chat each read is for.
        self._kept_reading: set[tuple[str, int, int]] = set()
        self._kept_round = 0
        # One thread reads the sources of a kept chat in turn, because a
        # server embeds a query for each read. It is not the thread of the
        # lists, so an Open and the filter lists never wait behind a read.
        self._reader = DaemonWorker("ish-gui-kept")
        # The loop of the window, which a title from its thread goes to.
        self._loop: asyncio.AbstractEventLoop | None = None
        # Whether each side panel shows, by the option that keeps it, with
        # its box and the button that hides or shows it.
        self._shown: dict[str, bool] = {CHATS: True, SOURCES: True}
        # The width of each side panel, and its separator. A hidden panel
        # keeps its width.
        self._widths: dict[str, int] = {}
        self._resizers: dict[str, Any] = {}
        self._boxes: dict[str, Any] = {}
        self._toggles: dict[str, Any] = {}
        # The lines of the list of the commands, the marked one, each line
        # shown, the values each list of values holds, the lists asked of
        # the side the window reads, and the text whose list Esc closed.
        self._slash: list[Suggestion] = []
        self._slash_mark = -1
        # True once the arrows moved the mark, so Enter runs a choice.
        self._slash_moved = False
        self._slash_rows: list[Any] = []
        self._values: dict[str, list[str]] = {}
        self._asked: set[str] = set()
        self._closed_for: str | None = None
        # The text of the field that the list of the commands saw last.
        self._slash_line = ""
        # The row of each kept chat as the list shows it, by the id of the chat.
        self._rows: dict[str, Any] = {}
        # The settings that hold the keymap options, as the window has them.
        self._keymaps = Settings()
        # What opens the selected source, while the panel can open it.
        self._open_selected: Callable[[], None] | None = None

    # ------------------------------------------------------------------
    # Layout
    # ------------------------------------------------------------------

    def build(self) -> None:
        """Add the widgets of the view to the page."""
        ui.add_body_html(QUOTE_SCRIPT)
        for name in VIM_FILES:
            ui.add_body_html(f"<script>{(ASSETS / name).read_text('utf-8')}</script>")
        for name, event in PANEL_EVENTS.items():
            key = PANEL_ACTIONS[name][1]
            ui.add_body_html(key_script(key, event, scope=".ish-chat-view"))
            ui.on(event, lambda n=name: self._panel_key(n))
        ui.add_body_html(TIP_SCRIPT.replace("TIP_WIDTH", str(TIP_WIDTH)))
        ui.add_body_html(RESIZE_SCRIPT)
        ui.on(RESIZE_EVENT, self._resized)
        ui.add_body_html(key_script(LARGE_KEY, LARGE_EVENT, scope=".ish-chat-view"))
        ui.on(LARGE_EVENT, self._large_key)
        self.keys = ui.keyboard(on_key=self.on_key).mark("chat-keys")
        settings = self.home.session.settings
        for name, option in WIDTH_OPTIONS.items():
            self._widths.setdefault(name, panel_width(name, getattr(settings, option)))
        with (
            ui.row()
            .classes("w-full h-full no-wrap gap-0 ish-chat-view")
            .style(
                f"--ish-chats-w: {self._widths[CHATS]}px; "
                f"--ish-sources-w: {self._widths[SOURCES]}px"
            )
        ):
            self._build_chats()
            self._build_resizer(CHATS, "right")
            with ui.column().classes("grow h-full no-wrap gap-0 ish-chat-main"):
                self._build_head()
                self.hello = ui.column().classes("w-full grow ish-chat")
                self.messages = (
                    ui.column()
                    .classes("w-full grow overflow-auto no-wrap ish-chat")
                    .props('role=log aria-label="Chat"')
                    .mark("messages")
                )
                self.messages.on("click", self._chip_clicked, js_handler=CHIP_SCRIPT)
                self._build_composer()
            self._build_resizer(SOURCES, "left")
            self._build_sources()
        self.quote_button = (
            ui.button("Ask about this", icon="format_quote")
            .props("unelevated no-caps")
            .classes("ish-quote-ask")
            .mark("quote")
        )
        self.quote_button.on("click", self._quote_clicked, js_handler=QUOTE_CLICK)
        self.home.source_texts.clear()
        self.show_panel(CHATS, settings.gui_chat_list)
        self.show_panel(SOURCES, settings.gui_chat_sources)
        self._keymaps = settings
        self._show_keymap()
        self._show_large()
        self._show_head()
        self._show_sources()
        self.show_hello()
        self._draw_chats()
        ui.timer(0, self.show_chats, once=True)

    def _build_chats(self) -> None:
        with (
            ui.column()
            .classes("h-full no-wrap ish-side ish-chats")
            .props('role=navigation aria-label="Chats"')
            .mark("chats-panel") as box
        ):
            self._boxes[CHATS] = box
            with (
                ui.button(on_click=self.start_chat)
                .props("outline no-caps")
                .classes("ish-new-chat")
                .mark("new-chat")
            ):
                ui.icon("add")
                ui.label("New chat")
                ui.space()
                ui.label(NEW_KEY).classes("ish-kbd")
            self.chat_list = ui.column().classes("w-full gap-0").mark("chats")

    def _build_resizer(self, name: str, side: str) -> None:
        """Add the separator on the inner edge of side panel *name*.

        *side* is the edge of the panel it sits on: right for the chats,
        left for the sources. It hides and shows with its panel.
        """
        default, least, most = PANEL_WIDTHS[name]
        width = self._widths[name]
        var = "--ish-chats-w" if name == CHATS else "--ish-sources-w"
        handle = (
            ui.element("div")
            .classes("ish-resizer")
            .props(
                f"role=separator aria-orientation=vertical tabindex=0 "
                f'aria-label="{RESIZE_LABELS[name]}" aria-valuenow={width} '
                f"aria-valuemin={least} aria-valuemax={most}"
            )
            .mark(f"{name}-resizer")
        )
        handle._props.update(
            {
                "data-ish-side": side,
                "data-ish-name": name,
                "data-ish-var": var,
                "data-ish-min": least,
                "data-ish-max": most,
                "data-ish-default": default,
            }
        )
        self._resizers[name] = handle

    def _resized(self, event: GenericEventArguments) -> None:
        """Keep the width of a panel in the config file, as a drag or the keys end."""
        args = event.args
        if not isinstance(args, dict) or args.get("name") not in WIDTH_OPTIONS:
            return
        name, width = args["name"], args.get("width")
        if isinstance(width, float) and width.is_integer():
            width = int(width)
        width = panel_width(name, width)
        self._widths[name] = width
        self.home.save_option(WIDTH_OPTIONS[name], width)

    def _build_head(self) -> None:
        with ui.row().classes("w-full items-center no-wrap ish-chat-head"):
            self._toggle_button(CHATS)
            with (
                ui.label("")
                .classes("ish-chat-title ish-line")
                .mark("chat-title") as self.head_title
            ):
                self.head_tip = ui.tooltip("")
            ui.space()
            self.side_pill = ui.label("").classes("ish-pill shrink-0").mark("chat-side")
            self.model_label = (
                ui.label("").classes("ish-muted text-xs shrink-0").mark("chat-model")
            )
            self._toggle_button(SOURCES)

    def _toggle_button(self, name: str) -> None:
        """Add the button that hides or shows the side panel that *name* keeps."""
        thing = PANEL_ACTIONS[name][0]
        self._toggles[name] = (
            ui.button(on_click=lambda: self.toggle_panel(name))
            .props("flat round dense")
            .classes("shrink-0 ish-panel-toggle")
            .mark(f"toggle-{thing}")
        )

    def take_keymap(self, name: str, value: str) -> None:
        """Use *value* of the keymap option *name* in the question."""
        self._keymaps = replace(self._keymaps, **{name: value})
        self._show_keymap()
        self._on_field("refresh")
        self.home.refresh_keys()

    @property
    def vim(self) -> bool:
        """Return True while the question reads the keys of Vim."""
        return keymap_of(self._keymaps, "gui") == "vim"

    def _show_keymap(self) -> None:
        if self.vim:
            self.composer_box.classes(add="ish-vim")
        else:
            self.composer_box.classes(remove="ish-vim")

    def _on_field(self, name: str) -> None:
        """Run the function *name* of ``ishField`` on the question."""
        self.question.client.run_javascript(
            FIELD_SCRIPT.replace("ID", self.question.html_id).replace("NAME", name)
        )

    def _write_question(self, text: str) -> None:
        """Put *text* in the question, and draw the cursor of Vim again."""
        self.question.set_value(text)
        if self.vim:
            self._on_field("refresh")

    def _build_composer(self) -> None:
        with ui.column().classes("w-full ish-composer-box") as self.composer_box:
            # The field names the marked line, so the list takes no focus.
            self.slash_list = (
                ui.column()
                .classes("w-full gap-0 ish-slash")
                .props('role=listbox aria-label="Commands"')
                .mark("slash")
            )
            self.slash_list.set_visibility(False)
            with ui.row().classes("w-full ish-vim-modes"):
                for mode in VIM_HINTS:
                    ui.label(f"-- {mode.upper()} --").classes(f"ish-vim-{mode}").mark(
                        f"vim-{mode}"
                    )
            with ui.column().classes("w-full gap-1 ish-composer"):
                # The question is a combobox of the list of the commands.
                self.question = (
                    ui.textarea(
                        placeholder=PLACEHOLDER,
                        on_change=lambda e: self.show_slash(e.value or ""),
                    )
                    .props(
                        'borderless autogrow rows=1 autofocus aria-label="Question" '
                        "role=combobox aria-autocomplete=list aria-expanded=false "
                        f"aria-controls={self.slash_list.html_id}"
                    )
                    .classes("w-full ish-question")
                    .mark("question")
                )
                self.question.on(
                    "keydown",
                    self._composer_key,
                    js_handler=COMPOSER_KEYS_SCRIPT.replace(
                        "LIST", self.slash_list.html_id
                    ).replace("CHAT", self.messages.html_id),
                )
                self.question.on("keydown.ctrl.n.prevent", self.start_chat)
                with ui.row().classes("w-full items-center no-wrap gap-2"):
                    with ui.element("div").classes("ish-composer-filters"):
                        self.home.filters_row("chat")
                    self.filter_status = (
                        ui.label(
                            filters_line(
                                Filters(
                                    type=tuple(self.home.types),
                                    label=tuple(self.home.labels),
                                )
                            )
                        )
                        .classes("ish-muted text-xs shrink-0")
                        .mark("chat-filters")
                    )
                    ui.space()
                    self.send_hint = (
                        ui.label()
                        .classes("ish-muted text-xs ish-line ish-send-hint")
                        .mark("send-hint")
                    )
                    self.large_button = (
                        ui.button(on_click=self.toggle_large)
                        .props("flat round dense")
                        .classes("shrink-0 ish-large-toggle")
                        .mark("toggle-large")
                    )
                    tip(
                        self.large_button,
                        sentence(LARGE_HELP),
                        LARGE_KEY,
                        name="Large question field",
                    ).mark("toggle-large-tip")
                    self.large_button.on("mousedown", js_handler=KEEP_FOCUS)
                    self.send_button = (
                        ui.button()
                        .props("unelevated round dense")
                        .classes("ish-send shrink-0")
                        .mark("send")
                    )
                    # The browser counts the clicks that come in a row.
                    self.send_button.on("click", self._send_clicked, args=["detail"])
                    # The keyboard element ignores the keys of a button, and a
                    # click on Send leaves the focus there.
                    self.send_button.on("keydown.esc", self.stop_answer)
                    self._show_send()
            for mode, keys in VIM_HINTS.items():
                with ui.row().classes(f"w-full ish-vim-keys ish-vim-{mode}"):
                    for key, does in keys:
                        ui.html(f"<b>{html.escape(key)}</b> {html.escape(does)}")

    def _send_clicked(
        self, event: GenericEventArguments
    ) -> Coroutine[Any, Any, None] | None:
        """Send the question, or stop the answer that runs.

        A double click is one click. Its first half changes what the button
        does, so its second half would stop the question that it sent. Return
        the question to send, which NiceGUI awaits in the slot of the button.
        """
        if second_click(event):
            return None
        if self._running is None:
            return self.ask()
        self.stop_answer()
        return None

    def _show_send(self) -> None:
        """Show Stop on the button while an answer runs, and Send otherwise."""
        icon, label, hint = SEND if self._running is None else STOP
        self.send_hint.set_text(hint)
        self.send_button.props(f'icon={icon} aria-label="{label}" title="{label}"')

    def stop_answer(self) -> None:
        """Stop the answer that runs in the chat of the view, if one does.

        Take the next question at once. The thread that answers can still
        wait for the end of a call, and the next question then waits for it.
        """
        if self._running is None or self.conversation is None:
            return
        said = self.conversation.stop()
        if not said:
            # The answer is kept already, and shows in a moment.
            return
        self._running.end(said)
        self._runs(None)

    def _runs(self, running: RunningReply | None) -> None:
        """Take *running* as the answer that runs in the chat of the view."""
        self._running = running
        self._show_send()
        self.home.refresh_keys()

    def close(self) -> None:
        """Stop each answer that runs, as the window ends and nobody reads one."""
        for stop in tuple(self._stops):
            stop.stop()

    def toggle_large(self) -> None:
        """Make the question field large, or small again."""
        self.large = not self.large
        self._show_large()
        # A larger field takes room from the chat, so keep its end in view.
        self.follow()

    def _show_large(self) -> None:
        """Show the question field in its size, and say it on the button.

        The style sheet sets the height of the large field. A small field
        grows with its text, up to a lower height. The field stays the
        same element, so its text, its cursor, and its mode stay.
        """
        if self.large:
            self.composer_box.classes(add="ish-large")
            self.question.props(remove="autogrow")
        else:
            self.composer_box.classes(remove="ish-large")
            self.question.props("autogrow")
        self.large_button.props(
            f"icon={LARGE_ICONS[self.large]} aria-pressed={str(self.large).lower()}"
        )

    def _large_key(self) -> None:
        """Answer the key of the size, while Chat shows and no dialog is open."""
        if self.home.tabs.value != "chat" or dialog_open(self.keys.client):
            return
        self.toggle_large()

    def _build_sources(self) -> None:
        with (
            ui.column()
            .classes("h-full no-wrap gap-0 ish-side ish-sources")
            .props('role=complementary aria-label="Sources"')
            .mark("sources-panel") as box
        ):
            self._boxes[SOURCES] = box
            with ui.row().classes("w-full items-center no-wrap ish-sources-head"):
                ui.label("Sources").classes("ish-sources-title")
                self.cited_count = (
                    ui.label("").classes("ish-pill text-xs").mark("cited-count")
                )
                self.read_count = (
                    ui.label("").classes("ish-pill text-xs").mark("read-count")
                )
            self.source_list = (
                ui.column().classes("w-full no-wrap ish-source-cards").mark("sources")
            )

    # ------------------------------------------------------------------
    # The side panels
    # ------------------------------------------------------------------

    def panel_shown(self, name: str) -> bool:
        """Return True while the side panel that option *name* keeps shows."""
        return self._shown[name]

    def show_panel(self, name: str, shown: bool) -> None:
        """Show or hide the side panel that option *name* keeps.

        Its button names the panel it controls, says whether the panel
        shows, and names the key that does the same.
        """
        self._shown[name] = shown
        box, button = self._boxes[name], self._toggles[name]
        box.set_visibility(shown)
        if name in self._resizers:
            resizer = self._resizers[name]
            resizer.set_visibility(shown)
            resizer.props(f"aria-controls={box.html_id}")
        thing, key, _icon = PANEL_ACTIONS[name]
        button.props(
            f"icon={PANEL_ICONS[name][shown]} "
            f"aria-expanded={'true' if shown else 'false'} "
            f"aria-controls={box.html_id}"
        )
        does = f"{'Hide' if shown else 'Show'} the {thing}"
        tip(button, does, key, name=thing.capitalize())
        self.home.refresh_keys()

    def toggle_panel(self, name: str) -> None:
        """Hide or show the side panel that option *name* keeps, and keep the choice."""
        shown = not self._shown[name]
        self.show_panel(name, shown)
        self.home.save_option(name, shown)

    def _panel_key(self, name: str) -> None:
        """Answer the key of a side panel, while Chat shows and no dialog is open."""
        if self.home.tabs.value != "chat" or dialog_open(self.keys.client):
            return
        self.toggle_panel(name)

    # ------------------------------------------------------------------
    # The head and the kept chats
    # ------------------------------------------------------------------

    def _show_head(self) -> None:
        """Name the chat, the side it reads, and the model that answers."""
        home = self.home
        self.head_title.set_text(self._title or "New chat")
        self.head_tip.set_text(self._title or "New chat")
        remote = home.remote if home.remote_on else None
        side = "ish-side-server" if remote is not None else "ish-side-local"
        self.side_pill.classes(replace=f"ish-pill shrink-0 {side}")
        # Only the words of this machine take a capital letter.
        self.side_pill.set_text(
            name_of_server(home.server_settings)
            if remote is not None
            else sentence(side_words(None))
        )
        chosen = self.conversation.chat.model if self.conversation else ""
        settings = home.source.settings
        self.model_label.set_text(
            chosen or settings.answer_model or settings.language_model
        )

    def _title_landed(self, chat_id: str, title: str) -> None:
        """Hand a title that the rerank model wrote to the loop of the window.

        It comes on the thread of the title, after a turn, whose run gave
        the loop. A loop that closed, as the window closed, shows nothing,
        and the store holds the title all the same.
        """
        if self._loop is None:
            return
        try:
            self._loop.call_soon_threadsafe(self.show_title, chat_id, title)
        except RuntimeError as exc:
            log.debug("The window closed before the title of the chat: %s", exc)

    def show_title(self, chat_id: str, title: str) -> None:
        """Name the chat *chat_id* by *title* in the head, and list the chats again."""
        if self.conversation is not None and self.conversation.chat.id == chat_id:
            self._title = title
            self._show_head()
        background_tasks.create(self.show_chats())

    async def show_chats(self) -> None:
        """List the chats kept of the side the window reads, newest first."""
        loop = asyncio.get_running_loop()
        try:
            self.kept = await self.home.lister.submit(
                loop, chat_log.kept, self.home.source
            )
        except Exception as exc:
            log.warning("Cannot list the kept chats: %s", exc)
            self.kept = []
        self._draw_chats()

    def _draw_chats(self) -> None:
        current = self.conversation.chat.id if self.conversation else ""
        self.chat_list.clear()
        self._rows = {}
        with self.chat_list:
            if not self.kept:
                ui.label("No chat of this tree is kept.").classes(
                    "ish-muted text-sm ish-day"
                ).mark("no-chats")
            heading = ""
            for kept in self.kept:
                day = PINNED if kept.pinned else day_of(kept.updated)
                if day != heading:
                    ui.label(day).classes("ish-caps ish-day")
                    heading = day
                self._chat_row(kept, kept.id == current)

    def _chat_row(self, kept: StoredChat, on: bool) -> None:
        """Add the row of the kept chat *kept*, with its ⋯ button and its menu."""
        with ui.element("div").classes("ish-chat-item").mark("kept-item"):
            with (
                ui.button(on_click=lambda k=kept: self.open_kept(k))
                .props(
                    f"flat no-caps align=left aria-current={'true' if on else 'false'}"
                )
                .classes("ish-chat-row" + (" ish-on" if on else ""))
                .mark("kept-chat") as row
            ):
                self._rows[kept.id] = row
                with ui.column().classes("gap-0 items-start min-w-0 w-full"):
                    with ui.row().classes("w-full no-wrap items-center gap-1"):
                        if kept.pinned:
                            ui.icon("push_pin").classes("ish-chat-pin").props(
                                'role=img aria-label="Pinned"'
                            ).mark("chat-pinned")
                        ui.label(kept.name).classes("ish-chat-name ish-line")
                    ui.label(chat_meta(kept)).classes("ish-muted text-xs")
            for event in ("contextmenu", "keydown"):
                row.on(event, js_handler=ROW_MENU_SCRIPT)
            more = ui.button(icon="more_horiz").props(
                "flat dense round aria-haspopup=menu"
            )
            tip(more, "More", "Shift+F10", name=f"More for {kept.name}")
            with more.classes("ish-chat-more").mark("chat-more"):
                with ui.menu().props('aria-label="Kept chat"').mark("chat-menu"):
                    pinning = "Unpin chat" if kept.pinned else "Pin chat"
                    ui.menu_item(
                        pinning, on_click=lambda k=kept: self.pin_kept(k)
                    ).mark("chat-pin")
                    ui.menu_item(
                        "Delete chat...", on_click=lambda k=kept: self.ask_delete(k)
                    ).mark("chat-delete")

    async def pin_kept(self, kept: StoredChat) -> None:
        """Pin the kept chat *kept*, or unpin it, and list the chats again."""
        try:
            changed = chat_log.switch_pin(self.home.source, kept)
        except (ValueError, OSError) as exc:
            ui.notify(str(exc), type="negative", multi_line=True)
            return
        said = "Pinned" if changed.pinned else "Unpinned"
        ui.notify(f"{said} the chat: {kept.name}")
        await self.show_chats()
        # The menu that had the focus went with the list. The row takes it.
        row = self._rows.get(kept.id)
        if row is not None:
            row.client.run_javascript(FOCUS_SCRIPT.replace("ID", str(row.id)))

    def ask_delete(self, kept: StoredChat) -> None:
        """Ask whether to delete the kept chat *kept*, in a dialog.

        The dialog stands in the panel of the kept chats, outside the list,
        because the list is drawn again while the dialog still runs.
        """
        with (
            self._boxes[CHATS],
            ui.dialog()
            .props('aria-label="Delete a chat"')
            .mark("delete-dialog") as dialog,
            ui.card().classes("w-96"),
        ):
            ui.label("Delete this chat?").classes("text-lg")
            ui.label(kept.name).classes("ish-chat-name ish-wrap")
            ui.label(chat_log.DELETE_WARNING).classes("ish-muted")
            with ui.row().classes("w-full justify-end"):
                ui.button("Cancel", on_click=dialog.close).props(
                    "flat no-caps autofocus"
                ).mark("delete-cancel")

                async def chosen() -> None:
                    dialog.close()
                    await self.delete_kept(kept)

                ui.button("Delete", on_click=chosen).props("no-caps").classes(
                    "ish-danger"
                ).mark("delete-confirm")
        dialog.on("hide", dialog.delete)
        dialog.open()

    async def delete_kept(self, kept: StoredChat) -> None:
        """Delete the kept chat *kept*. Start a new chat when it is the open one."""
        try:
            gone = self._conversation().delete_chat(kept.id)
        except (ValueError, OSError) as exc:
            ui.notify(str(exc), type="negative", multi_line=True)
            return
        if gone:
            self.new_chat()
        ui.notify(f"Deleted the chat: {kept.name}")
        await self.show_chats()
        # The row that had the focus is gone. The question takes it.
        self.focus_field()

    def open_chat(self) -> StoredChat | None:
        """Return the kept chat that the view shows, or None."""
        if self.conversation is None:
            return None
        current = self.conversation.chat.id
        return next((k for k in self.kept if k.id == current), None)

    def chat_actions(self) -> list[Action]:
        """Return the actions of the palette on the kept chat that the view shows."""
        kept = self.open_chat()
        if kept is None:
            return []
        return [
            Action(
                COMMAND_GROUP,
                "Unpin this chat" if kept.pinned else "Pin this chat",
                lambda: self.pin_kept(kept),
                "push_pin",
                detail=kept.name,
                words="chat keep top",
            ),
            Action(
                COMMAND_GROUP,
                "Delete this chat...",
                lambda: self.ask_delete(kept),
                "delete",
                detail=kept.name,
                words="chat remove forget",
                focus=True,
            ),
        ]

    # ------------------------------------------------------------------
    # The list of the commands
    # ------------------------------------------------------------------

    def show_slash(self, line: str) -> None:
        """List the commands, or the values of one, that *line* starts.

        Esc closes the list until the text changes. Ask for the values of
        a command as ``_want_values()`` says.
        """
        if line != self._closed_for:
            self._closed_for = None
        self._want_values(line)
        found: list[Suggestion] = []
        if self._closed_for is None:
            found = suggestions(line, OFFERED, self._values)
        self._slash = found
        self._slash_rows = []
        self.slash_list.clear()
        with self.slash_list:
            for index, suggestion in enumerate(found):
                self._slash_rows.append(self._slash_row(index, suggestion))
        self.slash_list.set_visibility(bool(found))
        self.question.props(f"aria-expanded={'true' if found else 'false'}")
        self._slash_mark = -1
        self._slash_moved = False
        self.question.props(remove="aria-activedescendant")
        mark = first_mark(line)
        if found and mark >= 0:
            self._mark_slash(mark)

    def _slash_row(self, index: int, suggestion: Suggestion) -> Any:
        """Add the line of *suggestion* at *index*: one element, an option."""
        detail = (
            f'<span class="ish-slash-detail">{html.escape(suggestion.detail)}</span>'
            if suggestion.detail
            else ""
        )
        name = f'<span class="ish-slash-name">{html.escape(suggestion.label)}</span>'
        return (
            ui.html(name + detail, sanitize=False)
            .classes("ish-slash-row")
            .props("role=option aria-selected=false")
            .on("click", lambda: self._slash_clicked(index))
            .mark("slash-row")
        )

    def _mark_slash(self, index: int) -> None:
        """Mark the line at *index*, and name it to a screen reader."""
        if 0 <= self._slash_mark < len(self._slash_rows):
            before = self._slash_rows[self._slash_mark]
            before.classes(remove="ish-selected")
            before.props("aria-selected=false")
        self._slash_mark = index
        row = self._slash_rows[index]
        row.classes(add="ish-selected")
        row.props("aria-selected=true")
        self.question.props(f"aria-activedescendant={row.html_id}")
        reveal(row)

    def move_slash(self, step: int) -> None:
        """Move the mark by *step*, and stop at the first and the last line."""
        if self._slash_rows:
            self._slash_moved = True
            last = len(self._slash_rows) - 1
            self._mark_slash(max(0, min(last, self._slash_mark + step)))

    def pick_slash(self, text: str, *, enter: bool) -> Coroutine[Any, Any, None] | None:
        """Take the marked line into the field, and send it when ``picked()`` says.

        *text* is what the field held at the key, which a fast typist may
        have changed since the list was drawn. Return the question to
        send, for the handler to return: NiceGUI awaits a coroutine that
        a handler returns in the slot of its element, where a reply and a
        notice find the page.
        """
        if text != (self.question.value or ""):
            self.question.set_value(text)
        chosen, send = picked(
            text, self._slash, self._slash_mark, enter=enter, moved=self._slash_moved
        )
        if chosen != text:
            self._write_question(chosen)
        if send:
            self.show_slash("")
            return self.ask()
        self.focus_field()
        return None

    def _ask_clicked(self) -> Coroutine[Any, Any, None] | None:
        """Do what Enter does: take the marked command of the list, or ask."""
        if self._slash:
            return self.pick_slash(self.question.value or "", enter=True)
        return self.ask()

    def close_slash(self) -> None:
        """Close the list of the commands until the text of the field changes."""
        self._closed_for = self.question.value or ""
        self.show_slash(self._closed_for)

    def _slash_clicked(self, index: int) -> None:
        """Take the line at *index*, as Tab takes the marked one."""
        self._mark_slash(index)
        self.pick_slash(self.question.value or "", enter=False)

    def _composer_key(
        self, event: GenericEventArguments
    ) -> Coroutine[Any, Any, None] | None:
        """Act on a key of the question that the browser decided on.

        Act at once, and return the question to send, which NiceGUI
        awaits in the slot of the field.
        """
        key = dict(event.args) if isinstance(event.args, dict) else {}
        if key.get("escape"):
            if self._slash and key.get("list", True):
                self.close_slash()
            elif self.editing:
                self.cancel_edit()
            elif not key.get("inserts"):
                self.stop_answer()
        elif "move" in key:
            self.move_slash(int(key["move"]))
        elif key.get("pick"):
            text = str(key.get("text", self.question.value or ""))
            return self.pick_slash(text, enter=bool(key.get("enter")))
        elif key.get("send"):
            return self.ask()
        elif "vim" in key:
            self.vim_action(str(key["vim"]))
        return None

    def vim_action(self, action: str) -> None:
        """Run an action of the normal mode that the browser leaves to the view.

        The browser scrolls the chat itself. ``q`` closes nothing.
        """
        if action in ("aside(1)", "aside(-1)"):
            self._step_source(1 if action == "aside(1)" else -1)
        elif action in ("file(1)", "file(-1)"):
            self._step_answer(1 if action == "file(1)" else -1)
        elif action == "open":
            self._open_source()
        elif action == "copy":
            self._copy_last()
        elif action == "keys":
            self.show_keys()

    def _open_source(self) -> None:
        """Open the source that the panel shows, if it can open it."""
        if self._open_selected is not None:
            self._open_selected()

    def _step_source(self, step: int) -> None:
        """Select the source *step* on in the panel, or its first one."""
        shown = self._turn(self.panel_turn) or (self.turns[-1] if self.turns else None)
        if shown is None or not shown.sources:
            return
        at = 0
        if self.selected is not None and self.panel_turn == shown.number:
            at = max(0, min(len(shown.sources) - 1, self.selected + step))
        self.select_source(shown.number, at)

    def _step_answer(self, step: int) -> None:
        """Select the first source of the next or the previous answer."""
        listed = [turn for turn in self.turns if turn.sources]
        if not listed:
            return
        shown = self._turn(self.panel_turn)
        at = listed.index(shown) if shown in listed else len(listed) - 1
        self.select_source(listed[max(0, min(len(listed) - 1, at + step))].number, 0)

    def _copy_last(self) -> None:
        answer = next((t.answer for t in reversed(self.turns) if t.answer), "")
        if answer:
            self.copy(answer)
        else:
            ui.notify(NO_ANSWER, type="warning")

    def _want_values(self, line: str) -> None:
        """Ask for the values that *line* needs, once for the side the window reads.

        Ask for the labels again each time ``/label`` starts, because a refresh of
        another process can bring new ones while the window stays open.
        """
        seen, self._slash_line = self._slash_line, line
        if starts_values(line, seen, "/label"):
            self._asked.discard(LABELS)
        for kind, start in (
            (MODELS, "/model "),
            (TYPES, "/type "),
            (LABELS, "/label "),
        ):
            if line.startswith(start) and kind not in self._asked:
                self._asked.add(kind)
                background_tasks.create(self._load_values(kind))

    async def _load_values(self, kind: str) -> None:
        """Offer the models, the types, or the labels of the side the window reads."""
        source = self.home.source

        def names() -> list[str]:
            if kind == MODELS:
                return list(source.models())
            return [str(entry["name"]) for entry in source.entries(kind)]

        loop = asyncio.get_running_loop()
        try:
            self._values[kind] = await self.home.lister.submit(loop, names)
        except Exception as exc:
            log.warning("Cannot list the %s: %s", kind, exc)
            return
        self.show_slash(self.question.value or "")

    # ------------------------------------------------------------------
    # Asking
    # ------------------------------------------------------------------

    def show_hello(self) -> None:
        """Say in an empty chat what it reads, or that the open tree has no index."""
        if self.turns or self._failed_shown or self._about_shown:
            return
        if self._running is not None:
            return
        self._drop_hello()
        self.hello.set_visibility(True)
        self.messages.set_visibility(False)
        home = self.home
        with self.hello, ui.column().classes("ish-hello items-center gap-1"):
            if home.missing and not home.remote_on:
                self.offer.draw(home.missing)
                return
            name = (
                name_of_server(home.server_settings)
                if home.remote_on
                else home.session.path.name or str(home.session.path)
            )
            ui.label(ask_about(name)).classes("ish-muted text-base ish-wrap pb-2")
            for hint in CHAT_HINTS:
                ui.label(hint).classes("ish-muted text-sm")
            with ui.row().classes("justify-center gap-2 pt-4"):
                for question in EXAMPLE_QUESTIONS:
                    ui.button(
                        question, on_click=lambda q=question: self._take_example(q)
                    ).props("no-caps outline").mark("example")

    def _drop_hello(self) -> None:
        """Show the chat in place of what an empty chat says."""
        self.hello.clear()
        self.hello.set_visibility(False)
        self.messages.set_visibility(True)

    def _take_example(self, question: str) -> None:
        """Put *question* in the field. The person sends it, or changes it first."""
        self._write_question(question)
        self.focus_field()

    async def ask_text(self, question: str) -> None:
        """Answer *question* as a question, a block at a time.

        The text never reads as a command, so a query that starts with a
        slash is asked as it is. A question that the field holds stays.
        While an answer runs, ask nothing. *question* stays where the person
        typed it.
        """
        if self._waits():
            return
        conversation = self._conversation()
        await self._run(
            question,
            lambda show, step, stop: conversation.reply(question, show, step, stop),
        )

    def _waits(self) -> bool:
        """Return True while an answer runs, and say that a new line waits for it."""
        if self._running is None:
            return False
        ui.notify(WAIT)
        return True

    async def ask(self) -> None:
        """Answer the question in the field, a block at a time, or run its command."""
        line = (self.question.value or "").strip()
        if not line:
            self.cancel_edit()
            return
        # A question stays in the field while an answer runs.
        if asks(line) and self._waits():
            return
        self.question.set_value("")
        if self.vim:
            self._on_field("sent")
        editing, self.editing = self.editing, False
        conversation = self._conversation()
        word, value = command_of(line)
        if editing and not line.startswith("/"):
            await self._run(
                line,
                lambda show, step, stop: conversation.edit(line, show, step, stop),
                turn=standing(conversation.chat),
            )
        elif word == "/retry":
            await self._retry()
        elif word == "/edit":
            self.begin_edit()
        elif word in STEERING:
            await self.steer(word, value)
        elif word in KEEPING:
            await self.keep(word, value)
        elif word == ABOUT:
            await self.about(line, value)
        elif word == "/new":
            self.new_chat()
        elif line.startswith("/"):
            ui.notify(f"{word} is no command. Use {', '.join(COMMANDS)}.")
        else:
            await self._run(
                line,
                lambda show, step, stop: conversation.reply(line, show, step, stop),
            )

    async def _retry(self) -> None:
        """Ask the last question again, as ``/retry`` does."""
        conversation = self._conversation()
        await self._run(
            retried_question(conversation.chat),
            conversation.retry,
            turn=standing(conversation.chat),
        )

    async def _try_again(self) -> None:
        """Ask the question that failed again, unless an answer runs."""
        if not self._waits():
            await self._retry()

    def _conversation(self) -> Conversation:
        """Return the chat of the view, made at its first question or command."""
        if self.conversation is None:
            self.conversation = Conversation(
                self.home.source, on_title=self._title_landed
            )
        return self.conversation

    def _take_filters(self) -> None:
        """Make the types and labels the window chose the filters of the chat.

        The window holds one choice for every view, so a question asks with
        what the window shows when it is asked.
        """
        chat = self._conversation().chat
        chat.narrow("type", " ".join(self.home.types))
        chat.narrow("label", " ".join(self.home.labels))
        self.filter_status.set_text(filters_line(chat.filters, chat.pins))

    def begin_edit(self) -> None:
        """Put the last question in the field, for the person to change and send."""
        try:
            question = self._conversation().last_question()
        except LookupError as exc:
            ui.notify(str(exc))
            return
        self._write_question(question)
        self.editing = True
        ui.notify(EDITING)

    def cancel_edit(self) -> None:
        """Stop an edit of the last question, and keep the last turn."""
        if not self.editing:
            return
        self.editing = False
        self._write_question("")
        ui.notify(EDIT_CANCELLED)

    async def steer(self, word: str, value: str) -> None:
        """Run the command *word* that steers the chat, and say what it set.

        A type and a label go to the filters of the window, so the window
        shows them where the person can change them.
        """
        conversation = self._conversation()
        if word != "/model":
            self._take_filters()
        try:
            said = conversation.steer(word, value)
        except (ValueError, LanguageModelError) as exc:
            ui.notify(str(exc), type="warning")
            return
        filters = conversation.chat.filters
        if (list(filters.type), list(filters.label)) != (
            self.home.types,
            self.home.labels,
        ):
            self.home.types = list(filters.type)
            self.home.labels = list(filters.label)
            await self.home.load_filters()
        self.filter_status.set_text(filters_line(filters, conversation.chat.pins))
        self._show_head()
        ui.notify(said)

    async def keep(self, word: str, value: str) -> None:
        """Run the command *word* that keeps or reuses the chat, and say what it did.

        ``/why`` shows its lines in the chat, and ``/fork`` goes on with
        the new chat, as a click on a kept chat does.
        """
        conversation = self._conversation()
        try:
            if word == "/fork":
                kept = conversation.fork(value)
            elif word == "/why":
                said = conversation.why()
            elif word == "/export":
                said = conversation.export(value)
            elif word == "/pin":
                said = conversation.pin(value)
            else:
                said = conversation.unpin()
        except (LookupError, ValueError) as exc:
            ui.notify(str(exc), type="warning")
            return
        if word == "/fork":
            self.resume(kept)
            ui.notify(forked_line(kept))
            await self.show_chats()
            return
        if word == "/why":
            with self.messages:
                ui.label(said).classes("ish-muted text-xs whitespace-pre-line").mark(
                    "why"
                )
            self.follow(always=True)
            return
        chat = conversation.chat
        self.filter_status.set_text(filters_line(chat.filters, chat.pins))
        ui.notify(said)

    async def about(self, line: str, value: str) -> None:
        """Say in the chat what the tree holds, as ``/about`` does.

        Show *line* now, and count on a thread of its own, because a server can
        take a minute, and the lists and the next question wait for no count. This
        is no turn, so each command about the last answer still means that answer.
        """
        self._take_filters()
        self._about_shown = True
        run = self._conversation().about
        self._drop_hello()
        with self.messages:
            asked = ui.label(line).classes("ish-asked").mark("asked")
            with ui.column().classes("w-full gap-1 ish-reply"):
                # The browser sanitizes the HTML too, after reply_html().
                told = (
                    ui.html(reply_html(COUNTING), sanitize=True)
                    .classes("ish-answer")
                    .mark("about")
                )
        self.follow(always=True)
        try:
            loop = asyncio.get_running_loop()
            reply = await in_thread(loop, run, value, name="ish-gui-about")
            page = reply_html(reply.shown, {}, titled=True)
        except Exception as exc:
            page = reply_html(str(exc), {}, titled=True)
            told.classes("ish-level-fail")
        # A new chat takes the old one off the view.
        if not told.is_deleted:
            told.set_content(page)
            self.show_reply(asked)

    async def _run(
        self,
        question: str,
        run: Callable[..., Reply],
        *,
        turn: str = NEW,
    ) -> None:
        """Show *question*, and the reply that *run* writes, a block at a time.

        *turn* says how the reply stands to the last turn. A reply in place
        of the last turn removes every reply of that turn, a failed reply
        too. A new turn for the question whose answer failed removes that
        failed reply.

        The person can leave the chat before the answer comes. The answer
        then ends in the chat that asked for it, and the store keeps it
        there. The chat that the view shows gets no part of it.

        A stop ends the reply at once. The blocks that showed stay, above the
        text that says so, and no chat keeps them.
        """
        self._take_filters()
        conversation = self._asking = self._conversation()
        running = RunningReply(conversation.begin(question, turn))
        self._stops.add(running.stop)
        self._runs(running)
        try:
            await self._show_run(conversation, running, question, run, turn)
        finally:
            self._stops.discard(running.stop)
            # After a stop or in a new chat, another answer can be the one
            # that runs.
            if self._running is running:
                self._runs(None)

    async def _show_run(
        self,
        conversation: Conversation,
        running: RunningReply,
        question: str,
        run: Callable[..., Reply],
        turn: str,
    ) -> None:
        """Show the reply that *run* writes for *conversation*, as ``_run()`` says."""
        steps = StepLog()
        self._drop_hello()
        if self._way_on is not None and not self._way_on.is_deleted:
            # ``/retry`` asks this question from now on, and not the one before.
            self._way_on.delete()
        with self.messages:
            asked = ui.label(question).classes("ish-asked").mark("asked")
            with ui.column().classes("w-full gap-1 ish-reply") as answer:
                # The browser sanitizes the HTML too, after reply_html().
                reply = (
                    ui.html(reply_html(steps.markdown()), sanitize=True)
                    .classes("ish-answer")
                    .mark("reply")
                )
                # The steps show, and their clock moves, until the first block.
                stepping = ui.timer(
                    STEP_LOG_SECONDS,
                    lambda: reply.set_content(reply_html(steps.markdown())),
                )
        self.follow(always=True)
        loop = self._loop = asyncio.get_running_loop()
        blocks = ""

        def end_steps() -> None:
            # A tick is a task of its own. One that began and did not draw yet
            # would draw the steps over the text that shows next.
            stepping.cancel(with_current_invocation=True)

        def shown(text: str) -> None:
            nonlocal blocks
            # The thread wrote this before the stop, and it comes after.
            if self.conversation is not conversation or running.stop.stopped:
                return
            end_steps()
            blocks = text
            reply.set_content(reply_html(text))
            self.show_reply(asked)

        def show(text: str) -> None:
            loop.call_soon_threadsafe(shown, text)

        def step(done: str) -> None:
            loop.call_soon_threadsafe(steps.step, done)

        try:
            try:
                answered = await running.result(
                    self._asker.submit(loop, run, show, step, running.stop)
                )
            except Exception as exc:
                if self.conversation is conversation:
                    raise
                if running.stop.stopped:
                    return
                log.warning("The answer in a chat that you left failed: %s", exc)
                return
            finally:
                end_steps()
        except Exception as exc:
            log.debug("Traceback:", exc_info=True)
            failed = failed_answer(exc, self.home.session.settings)
            reply.set_content(reply_html(failed.text))
            reply.classes("ish-level-fail")
            with answer:
                self._show_way_on(failed)
            self._failed_reply([asked, answer], turn)
            if failed.again and self.home.remote_on and needs_login(exc):
                self.home.ask_sign_in()
            return
        if running.said:
            if self.conversation is conversation:
                reply.set_content(reply_html(stopped_text(blocks, running.said)))
                self._failed_reply([asked, answer], turn)
                self.show_reply(asked)
            return
        if self.conversation is not conversation:
            await self._late(conversation)
            return
        if turn == REPLACE:
            for element in self._last_shown:
                element.delete()
            if self.turns:
                self._drop(self.turns.pop())
        if turn == AGAIN:
            for element in self._failed_shown:
                element.delete()
        self._failed_shown = []
        self._last_shown = [asked, answer]
        self._keep_texts([*answered.cited, *answered.read, *answered.closest])
        sources = listed_sources(
            answered.cited,
            answered.closest or answered.read,
            self._seen(),
            kind_of=self.home.source.kind_of,
            files=self.home.source.files,
            base=self.home.session.path,
        )
        # The answer read each source, so this asks no server.
        credits = credit_lines(
            (listed.chunk.path for listed in sources), self.home.source.credit_of
        )
        shown_turn = self._add_turn(
            question,
            sources,
            reply,
            [asked, answer],
            credits,
            closest=bool(answered.closest),
        )
        reply.set_content(reply_html(answered.shown, self._chips_of(shown_turn)))
        with answer:
            self._actions(answered.markdown, answered.cited, answered.usage)
        shown_turn.answer = answered.markdown
        self.show_reply(asked)
        # The store keeps the title the rerank model wrote after the first
        # answer, which names the chat in place of its first question.
        self._title = conversation.title() or self._title
        self._show_head()
        await self.show_chats()

    async def _late(self, conversation: Conversation) -> None:
        """List the chat of an answer that came after the view left *conversation*.

        A person who went back to that chat sees its turns as the store
        held them before the answer. Show them again with the answer,
        unless a later question waits in the chat in view.
        """
        await self.show_chats()
        kept = self.open_chat()
        if (
            kept is not None
            and kept.id == conversation.chat.id
            and self._asking is not self.conversation
        ):
            self.resume(kept)

    def model_set(self) -> None:
        """Offer the question that failed again, now that a model can answer it."""
        failed = self._unset
        if failed is None or self._way_on.is_deleted:
            return
        with self._way_on.parent_slot:
            self._way_on.delete()
            self._show_way_on(replace(failed, again=True, unset=False))

    def _show_way_on(self, failed: FailedAnswer) -> None:
        """Add what helps below an answer that failed, when something does."""
        self._unset = failed if failed.unset else None
        if not failed.again and not failed.unset:
            return
        with (
            ui.row().classes("items-center gap-3 ish-actions").mark("way-on")
        ) as self._way_on:
            if failed.unset:
                ui.button("Choose a model", on_click=self.home.choose_model).props(
                    "no-caps outline"
                ).mark("choose-model")
                return
            ui.label(failed.way_on).classes("ish-muted text-sm")
            ui.button(TRY_AGAIN, on_click=self._try_again).props(
                "no-caps outline"
            ).mark("try-again-chat")

    def _failed_reply(self, parts: list[Any], turn: str) -> None:
        """Keep the elements of a failed reply with what it stands to."""
        if turn == REPLACE:
            self._last_shown += parts
        elif turn == AGAIN:
            self._failed_shown += parts
        else:
            self._failed_shown = parts

    def _keep_texts(self, chunks: Iterable[Chunk]) -> None:
        """Keep the text a server sent of each of *chunks*, for the panel.

        A server keeps the texts of its last answer alone, so a source of
        an earlier answer would have none when the person selects it.
        """
        home = self.home
        remote = home.remote if home.remote_on else None
        if remote is None:
            return
        for chunk in dict.fromkeys(chunks):
            text = remote.text_of(chunk)
            if text:
                home.source_texts[chunk] = text

    def _seen(self) -> set[tuple[str, int, int]] | None:
        """Return the key of each source that a turn shown so far lists.

        Return None before the first turn, which marks no source new.
        """
        if not self.turns:
            return None
        return {listed.key for shown in self.turns for listed in shown.sources}

    def _add_turn(
        self,
        question: str,
        sources: list[Listed],
        reply: Any,
        elements: list[Any],
        credits: list[str],
        *,
        closest: bool = False,
    ) -> Shown:
        """Number a turn, make the tokens of its chips, and show its sources."""
        self._numbered += 1
        shown = Shown(
            self._numbered,
            question,
            sources,
            reply,
            elements,
            credits=credits,
            closest=closest,
        )
        for index, listed in enumerate(sources):
            if not listed.cited:
                continue
            token = f"{self._nonce}-{shown.number}-{listed.line.number}"
            self._chips[token] = (shown.number, index)
            shown.tokens.append(token)
        self.turns.append(shown)
        self.panel_turn, self.selected = shown.number, None
        self._show_sources()
        return shown

    def _drop(self, shown: Shown) -> None:
        """Forget the chips of a turn that is no longer shown."""
        for token in shown.tokens:
            self._chips.pop(token, None)
        if self.panel_turn == shown.number:
            self.panel_turn, self.selected = None, None

    def _chips_of(self, shown: Shown) -> dict[int, Chip]:
        """Return the chip of each cited source of *shown*, by its number."""
        chips = {}
        for token in shown.tokens:
            listed = shown.sources[self._chips[token][1]]
            chips[listed.line.number] = Chip(token, listed.tip)
        return chips

    def _actions(self, text: str, cited: Sequence[Chunk], usage: str) -> None:
        """Add the buttons and the line of what it took below an answer.

        *text* is the reply as the store keeps it, which Copy gives.
        """
        with ui.row().classes("items-center no-wrap ish-actions"):
            if cited:
                page_of = self.home.source.page_of
                ui.button(
                    open_cited_label([bool(page_of(chunk)) for chunk in cited]),
                    icon="open_in_new",
                    on_click=lambda: self.open_cited(cited),
                ).props("outline no-caps").mark("open-cited")
            ui.button("Copy", on_click=lambda: self.copy(text)).props(
                "outline no-caps"
            ).mark("copy")
            if usage:
                font = " font-mono" if "\n" in usage else ""
                ui.label(usage).classes(f"ish-muted text-xs ish-usage{font}").mark(
                    "usage"
                )

    def open_cited(self, cited: Sequence[Chunk]) -> None:
        """Open each file an answer cites once, at its first source.

        A file opens in the editor, and a web page in the browser.
        """
        opened: set[Path] = set()
        for chunk in cited:
            if chunk.path in opened:
                continue
            opened.add(chunk.path)
            self.home.open_in_editor(chunk)

    def copy(self, text: str) -> None:
        """Copy a reply, new or kept, as ``copy_text()`` gives it.

        The chat of the terminal copies a reply by the same rule.
        """
        self.home.copy(copy_text(text), "the answer.")

    def follow(self, always: bool = False) -> None:
        """Keep the chat in view as it grows, while the person did not scroll away.

        With *always*, go to the end, as a question does when it is sent.
        Otherwise keep the end in view, or the question that a reply put at
        the top.
        """
        self._scroll(always=always)

    def show_reply(self, asked: Any) -> None:
        """Show the reply to the question element *asked* from its first line.

        Move only a person who did not scroll away, as ``FOLLOW_SCRIPT`` says.
        """
        self._scroll(asked=asked.id)

    def _scroll(self, *, always: bool = False, asked: int = 0) -> None:
        script = FOLLOW_SCRIPT.replace("ID", str(self.messages.id))
        script = script.replace("ALWAYS", "true" if always else "false")
        self.messages.client.run_javascript(script.replace("ASKED", str(asked)))

    # ------------------------------------------------------------------
    # The sources
    # ------------------------------------------------------------------

    def _chip_clicked(self, event: GenericEventArguments) -> None:
        """Select the source of the chip that the person clicked.

        Act only on a token the view made. A reply holds no element that
        the model wrote, and a token of a turn no longer shown is gone.
        """
        token = event.args if isinstance(event.args, str) else ""
        found = self._chips.get(token)
        if found is not None:
            self.select_source(*found)

    def _turn(self, number: int | None) -> Shown | None:
        return next((t for t in self.turns if t.number == number), None)

    def select_source(self, number: int, index: int) -> None:
        """Select source *index* of turn *number* in the panel, and show its text."""
        shown = self._turn(number)
        if shown is None or not 0 <= index < len(shown.sources):
            return
        if not self._shown[SOURCES]:
            # A chip shows its source in the panel that the person hid.
            # The config file keeps the choice: a look at one source
            # changes no choice.
            self.show_panel(SOURCES, True)
        # A click on a source whose read failed reads it again. A redraw
        # of the panel alone starts no read, so no failure loops.
        key = shown.sources[index].key
        failed = self._kept_texts.get(key)
        retried = failed is not None and failed.retry
        if retried:
            del self._kept_texts[key]
        if (self.panel_turn, self.selected) == (number, index):
            if retried:
                self._show_sources()
            return
        self.panel_turn, self.selected = number, index
        self._show_sources()
        listed = shown.sources[index]
        self._mark_chips(shown, listed.line.number if listed.cited else 0)

    def _mark_chips(self, shown: Shown, number: int) -> None:
        """Mark the chips of *shown* that cite source *number*, or none for 0."""
        self.messages.client.run_javascript(
            MARK_SCRIPT.replace("ID", str(shown.reply.id)).replace("N", str(number))
        )

    def _click_source(self, number: int, index: int) -> None:
        """Open the source of a card, or close it when it is open.

        A click on an open source whose read failed reads it again.
        """
        shown = self._turn(number)
        if shown is None or (self.panel_turn, self.selected) != (number, index):
            self.select_source(number, index)
            return
        failed = self._kept_texts.get(shown.sources[index].key)
        if failed is not None and failed.retry:
            self.select_source(number, index)
            return
        self.selected = None
        self._show_sources()
        self._mark_chips(shown, 0)

    def _show_sources(self) -> None:
        """List the sources of the turn the panel shows: cited, then read."""
        shown = self._turn(self.panel_turn) or (self.turns[-1] if self.turns else None)
        self.source_list.clear()
        self.source_preview = None
        self._open_selected = None
        self._draw_sources(shown)
        self.home.refresh_keys()

    def _draw_sources(self, shown: Shown | None) -> None:
        """Fill the panel with the sources of *shown*, the counts first."""
        if shown is None:
            self.cited_count.set_visibility(False)
            self.read_count.set_visibility(False)
            with self.source_list:
                ui.label("The sources of an answer show here.").classes(
                    "ish-muted text-sm"
                )
            return
        cited = sum(listed.cited for listed in shown.sources)
        self.cited_count.set_text(f"Cited {cited}")
        self.cited_count.set_visibility(not shown.closest)
        self.read_count.set_text(f"Read {len(shown.sources)}")
        self.read_count.set_visibility(not shown.kept)
        with self.source_list:
            ui.label(shown.question).classes("ish-muted text-xs ish-line").tooltip(
                shown.question
            ).mark("sources-of")
            for index, listed in enumerate(shown.sources):
                if index == cited:
                    heading = CLOSEST_SOURCES if shown.closest else "Read, not cited"
                    ui.label(heading).classes("ish-caps pt-2").mark("read-heading")
                self._card(shown, index, listed)
            if not shown.sources:
                ui.label("This answer cites no source.").classes("ish-muted text-sm")
            for credit in shown.credits:
                ui.label(credit).classes("ish-muted text-xs ish-credit").mark("credit")

    def _card(self, shown: Shown, index: int, listed: Listed) -> None:
        """Add the card of one source. The selected card shows its text."""
        on = shown.number == self.panel_turn and index == self.selected
        with (
            ui.item(on_click=lambda: self._click_source(shown.number, index))
            .props("clickable")
            .classes("ish-source-card" + (" ish-selected" if on else ""))
            .mark("source") as card,
            ui.column().classes("w-full gap-1 min-w-0"),
        ):
            with ui.row().classes("w-full items-center no-wrap gap-2"):
                if listed.cited:
                    ui.label(str(listed.line.number)).classes("ish-cite-badge")
                # A doc names its section in the font of text, as Search does.
                doc = " ish-source-doc" if listed.line.kind == "doc" else ""
                ui.label(listed.name).classes(f"ish-source-name ish-line{doc}")
                if listed.new:
                    ui.label("new").classes("ish-new shrink-0").mark("new")
                ui.space()
                ui.label(listed.line.kind).classes("ish-muted text-xs shrink-0")
            ui.label(listed.place).classes("ish-source-path ish-line")
            if on:
                with ui.column().classes("w-full gap-1 min-w-0") as inside:
                    self._open_card(listed, shown)
                for event in ("click", "keyup"):
                    inside.on(event, js_handler=INSIDE_SCRIPT)
        card._props["aria-label"] = listed.tip
        card._props["aria-expanded"] = "true" if on else "false"
        if on:
            # Keep the selected source in view in the panel.
            reveal(card)

    def _open_card(self, listed: Listed, shown: Shown) -> None:
        """Show the text of the selected source, and a button that opens it.

        A source of a kept chat shows its lines read again, through
        ``read_kept()``, below a line that says so, or why none show. It
        offers no Open button when no lines show, as for a path outside
        the tree. Its Open goes through ``kept_opening()``, off the loop,
        which opens the whole file of a server, or the lines read again,
        because a kept chat keeps no text.
        """
        chunk = listed.chunk
        home = self.home
        if shown.kept:
            found = self._kept_texts.get(listed.key)
            if found is None:
                ui.label(READING_AGAIN).classes("text-xs ish-kept-note").mark(
                    "kept-note"
                )
                if listed.key not in self._kept_reading:
                    # A click goes ahead of the reads that wait: the reads
                    # ahead queue one at a time behind the one that runs.
                    self._kept_reading.add(listed.key)
                    background_tasks.create(self._read_kept(listed, shown))
                return
            note = "ish-kept-note" + (" ish-changed" if found.changed else "")
            ui.label(found.note).classes(f"text-xs {note}").mark("kept-note")
            if not found.read:
                ui.label(found.text).classes("text-xs ish-kept-gone").mark("kept-gone")
                return
            code = home.code_html(found.chunk, found.text)
            # The chat kept its credits. A text that shows now can have one
            # that it did not keep. The read reached the source, so this asks
            # no server.
            for credit in credit_lines([found.chunk.path], home.source.credit_of):
                if credit not in shown.credits:
                    shown.credits.append(credit)
            read = found
            page = home.source.page_of(read.chunk)

            def open_it() -> None:
                source = home.source
                home.open_from(chunk, lambda: kept_opening(source, read))

            def read_it() -> None:
                source = home.source
                home.show_source(
                    read.chunk,
                    whole=lambda: source.whole(read.chunk),
                    text=lambda: read.text,
                    edit=open_it,
                )

        else:
            code = home.source_html(chunk)
            page = home.source.page_of(chunk)

            def open_it() -> None:
                home.open_in_editor(chunk)

            def read_it() -> None:
                home.read_in_window(chunk)

        self._open_selected = open_it
        self.source_preview = (
            ui.html(code)
            .classes(f"w-full ish-source-code {CODE_PANE}")
            .mark("source-preview")
        )
        with ui.row().classes("items-center no-wrap gap-2"):
            ui.button("Read file", icon="article", on_click=read_it).props(
                "outline no-caps dense"
            ).mark("read-source")
            label = OPEN_PAGE if page else OPEN_IN_EDITOR
            ui.button(label, icon="open_in_new", on_click=open_it).props(
                "outline no-caps dense"
            ).mark("open-source")

    async def _read_kept(self, listed: Listed, shown: Shown) -> KeptText | None:
        """Read a source of a kept chat on the reader thread, once a chat.

        The read is a file of a tree, or a call to a server, so it runs
        off the loop of the window, once for each source while it runs.
        The caller marks the source in ``_kept_reading`` before it calls.
        Keep what it gave while the chat shows, and draw the panel again
        only while the card of that source is selected. A read for a chat
        that is gone keeps nothing, and gives None.
        """
        loop = asyncio.get_running_loop()
        round_ = self._kept_round
        try:
            found = await self._reader.submit(
                loop, read_kept, self.home.source, listed.chunk, shown.since
            )
        except Exception as exc:
            log.warning("Cannot read %s again: %s", listed.place, exc)
            found = KeptText(
                f"Cannot read the source: {exc}",
                NOT_READ_AGAIN,
                False,
                listed.chunk,
                retry=True,
            )
        if round_ != self._kept_round:
            return None
        self._kept_reading.discard(listed.key)
        self._kept_texts[listed.key] = found
        current, index = self._turn(self.panel_turn), self.selected
        marked = None if current is None or index is None else current.sources[index]
        if marked is not None and marked.key == listed.key:
            self._show_sources()
        return found

    async def _read_ahead(self, round_: int) -> None:
        """Read each source of the kept chat that shows, the newest turn first.

        Read one source at a time, each source once. Stop when the chat
        changes, or when the server did not answer: a click on a source
        tries again.
        """
        for shown in reversed(self.turns):
            for listed in shown.sources:
                if round_ != self._kept_round:
                    return
                if listed.key in self._kept_texts or listed.key in self._kept_reading:
                    continue
                self._kept_reading.add(listed.key)
                found = await self._read_kept(listed, shown)
                if found is None or found.down:
                    return

    # ------------------------------------------------------------------
    # A quote of an answer
    # ------------------------------------------------------------------

    def _quote_clicked(self, event: GenericEventArguments) -> None:
        self.quote(event.args if isinstance(event.args, str) else "")

    def quote(self, text: str) -> None:
        """Start a question about *text*, a part of an answer, in the field."""
        if not text.strip():
            return
        asked = quoted(text)
        before = (self.question.value or "").rstrip()
        self._write_question(f"{before}\n{asked}" if before else asked)
        self.focus_field()

    # ------------------------------------------------------------------
    # Keys
    # ------------------------------------------------------------------

    def on_key(self, event: KeyEventArguments) -> None:
        """Answer a key outside a text field, while Chat shows and no dialog is open.

        ``ctrl+n`` starts a new chat, and Esc stops the answer that runs. The
        question field takes ``ctrl+n`` itself, because the keyboard
        element ignores a key while a field has the focus.
        """
        if not event.action.keydown or self.home.tabs.value != "chat":
            return
        if dialog_open(self.keys.client):
            return
        if event.modifiers.ctrl and event.key.name == "n":
            self.start_chat()
        elif event.key.name == "Escape":
            self.stop_answer()

    def show_keys(self) -> None:
        """Show the card of the keys, for ``?`` of the normal mode of Vim."""
        self.home.toggle_keys("chat")

    def key_groups(self) -> dict[HelpGroup, Rows]:
        """Return each key of the view, by the group that lists it."""
        return VIM_KEYS if self.vim else KEYS

    def key_entries(self) -> list[Entry]:
        """Return the entries of the key bar: the shared actions, then those of a chat.

        ``stop`` comes first and holds its room. The bar ends at the edge of the
        window, so its room there reads as a part of the status text.
        No key opens the filters of the window, so the bar leaves them out. The
        normal mode of Vim alone has a key to open a source and to copy an
        answer.
        """
        answered = {
            Shared.OPEN: Entry(
                "o",
                BAR_LABELS[Shared.OPEN],
                HELP_LABELS[Shared.OPEN],
                self._open_source,
                shown=lambda: self.vim and self._open_selected is not None,
            ),
            Shared.COPY: Entry(
                COPY_KEY,
                BAR_LABELS[Shared.COPY],
                COPY_HELP,
                self.copy_path,
                shown=lambda: self._source_shown() is not None,
            ),
            Shared.ASK: Entry(
                "Enter",
                BAR_LABELS[Shared.ASK],
                HELP_LABELS[Shared.ASK],
                self._ask_clicked,
            ),
            Shared.KEYS: Entry(
                "F1",
                BAR_LABELS[Shared.KEYS],
                HELP_LABELS[Shared.KEYS],
                self.home.toggle_keys,
                keep=True,
            ),
        }
        stop = Entry(
            "Esc",
            ChatAction.STOP,
            CHAT_HELP[ChatAction.STOP],
            self.stop_answer,
            shown=lambda: self._running is not None,
            holds=True,
        )
        own = {
            ChatAction.COMMANDS: Entry(
                "/",
                ChatAction.COMMANDS,
                CHAT_HELP[ChatAction.COMMANDS],
                self.list_commands,
            ),
            ChatAction.CHATS: Entry(
                CHATS_KEY,
                ChatAction.CHATS,
                CHATS_HELP,
                lambda: self.toggle_panel(CHATS),
            ),
            ChatAction.NEW: Entry(
                NEW_KEY, ChatAction.NEW, CHAT_HELP[ChatAction.NEW], self.start_chat
            ),
            ChatAction.COPY_ANSWER: Entry(
                "yy",
                ChatAction.COPY_ANSWER,
                CHAT_HELP[ChatAction.COPY_ANSWER],
                self._copy_last,
                shown=lambda: self.vim,
            ),
            ChatAction.LARGE: Entry(
                LARGE_KEY,
                ChatAction.LARGE,
                CHAT_HELP[ChatAction.LARGE],
                self.toggle_large,
            ),
        }
        return [
            stop,
            *(answered[action] for action in SHARED if action in answered),
            *(own[action] for action in ChatAction if action in own),
        ]

    def _source_shown(self) -> Chunk | None:
        """Return the open source of the panel, while the panel shows."""
        shown = self._turn(self.panel_turn)
        if shown is None or self.selected is None or not self._shown[SOURCES]:
            return None
        return shown.sources[self.selected].chunk

    def copy_path(self) -> None:
        """Copy the place of the open source, for ``ctrl+y`` and a click."""
        chunk = self._source_shown()
        if chunk is not None:
            self.home.copy_place(chunk)

    def list_commands(self) -> None:
        """Start a command in the empty question, so the list of them shows.

        Keep a question that the person wrote, and say so. The normal mode of
        Vim lists no command, so the question goes to the insert mode.
        """
        if (self.question.value or "").strip() not in ("", "/"):
            ui.notify(DRAFT_FIRST)
            return
        self._closed_for = None
        self.question.set_value("/")
        self.show_slash("/")
        self.focus_field()
        if self.vim:
            self._on_field("insert")

    # ------------------------------------------------------------------
    # Kept chats and a new chat
    # ------------------------------------------------------------------

    def open_kept(self, kept: StoredChat) -> None:
        """Go on with the chat *kept*, unless the view shows it already.

        Either way the question takes the focus, for the next line.

        The chat the view shows keeps the text of each source of its
        answers. A resume of it would show its turns as kept, with no
        text, so a click on it moves the focus to the question alone.
        """
        if self.conversation is None or self.conversation.chat.id != kept.id:
            self.resume(kept)
        self.focus_field()

    def resume(self, kept: StoredChat) -> None:
        """Show the turns of the chat *kept*, and go on with it.

        Keep the model and the filters of the chat so far, which the store
        does not keep. Change nothing when the ``sources`` option holds an
        invalid entry, and say so.
        """
        home = self.home
        try:
            files = home.source.files
        except ValueError as exc:
            ui.notify(str(exc), type="negative", multi_line=True)
            return
        self.new_chat()
        self._drop_hello()
        self._conversation().resume(kept)
        for turn in kept.turns:
            sources = kept_sources(
                turn,
                self._seen(),
                files=files,
                base=home.session.path,
            )
            with self.messages:
                asked = ui.label(turn.question).classes("ish-asked").mark("asked")
                with ui.column().classes("w-full gap-1 ish-reply") as answer:
                    reply = (
                        ui.html("", sanitize=True).classes("ish-answer").mark("reply")
                    )
            shown = self._add_turn(
                turn.question,
                sources,
                reply,
                [asked, answer],
                kept_credits(turn.answer),
            )
            shown.kept = True
            shown.since = kept.started
            shown.answer = turn.answer
            answered = without_sources(turn.answer)
            reply.set_content(reply_html(answered, self._chips_of(shown)))
            with answer:
                self._actions(turn.answer, (), "")
        self._title = kept.name
        self._show_sources()
        self._show_head()
        self._draw_chats()
        self.follow(always=True)
        background_tasks.create(self._read_ahead(self._kept_round))

    def focus_field(self) -> None:
        """Give the question the focus, so the next key writes in it."""
        self.question.run_method("focus")

    def start_chat(self) -> None:
        """Start a new chat, as a person asks for one, and give the question the focus.

        ``new_chat()`` alone moves no focus. The window also calls it on
        its own, while the person can type somewhere else.
        """
        self.new_chat()
        self.focus_field()

    def new_chat(self) -> None:
        """Forget the chat so far, and clear its messages and its sources.

        The new chat is another conversation, so an answer on its way ends
        in the chat before.
        """
        if self.conversation is not None:
            self.conversation = self.conversation.afresh()
        self._kept_texts.clear()
        self._kept_reading.clear()
        self._kept_round += 1
        self.messages.clear()
        self.home.source_texts.clear()
        self._last_shown = []
        self._failed_shown = []
        self._about_shown = False
        self.turns = []
        self._chips = {}
        self.panel_turn, self.selected = None, None
        self._title = ""
        # The answer of the chat before is no answer of this one.
        self._runs(None)
        # No turn is left to edit, so the next line is a new question.
        self.editing = False
        # A draft stays, and u no longer reaches the chat before.
        if self.vim:
            self._on_field("refresh")
        self._show_sources()
        self._show_head()
        self.show_hello()
        self._draw_chats()

    def forget(self, *, tree: bool) -> None:
        """Start a chat again, because its history is of the tree or side before.

        List the kept chats of the tree or side the window reads now, and
        ask for the values of the commands again.
        """
        self._values = {}
        self._asked = set()
        if tree:
            self.conversation = None
            self.new_chat()
        else:
            self.new_chat()
            self.conversation = None
        self._show_head()
        background_tasks.create(self.show_chats())
