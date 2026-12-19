"""The Chat view of the window: questions, answers, and their sources.

Each reply streams a block at a time from a thread of its own. The
sources of each answer list in a sidebar, where a click shows the text.

The commands that steer the chat work as in the chat of the terminal.
``/type`` and ``/label`` set the filters of the window, which every view
shares, and a question takes them as the filters of the chat.
"""

import asyncio
import logging
from collections.abc import Callable, Sequence
from typing import Any

from nicegui import ui

from ish.application.filters import Filters
from ish.application.ports.chat_store import StoredChat
from ish.application.ports.language_model import LanguageModelError
from ish.domain.chunk import Chunk
from ish.interfaces import chat_log
from ish.interfaces.busy import STEP_LOG_SECONDS, StepLog
from ish.interfaces.conversation import (
    AGAIN,
    EDIT_CANCELLED,
    EDITING,
    NEW,
    REPLACE,
    REPLACING,
    STEERING,
    Conversation,
    Reply,
    command_of,
    filters_line,
    retried_question,
    standing,
)
from ish.interfaces.format import display_path, preview_title
from ish.interfaces.gui.home import Home, needs_login
from ish.interfaces.worker import DaemonWorker

log = logging.getLogger("ish.gui")

# The Markdown of an answer. ``code-friendly`` reads no underscore as
# emphasis, because a name such as ``IR_ISATR_AHT`` holds several.
MARKDOWN = ["fenced-code-blocks", "tables", "code-friendly", "cuddled-lists"]

# Keep the end of the chat in view. The box that scrolls is the column of
# the messages or a box above it, as the layout of the browser makes it.
# It remembers at each scroll whether the person is at the end, before a
# reply grows, because growing text moves the end away and scrolls nothing.
FOLLOW_SCRIPT = """
requestAnimationFrame(() => {
  let e = getHtmlElement(ID);
  while (e && e.scrollHeight <= e.clientHeight + 1) e = e.parentElement;
  if (!e) return;
  if (!e.dataset.ishFollow) {
    e.dataset.ishFollow = "yes";
    e.addEventListener("scroll", () => {
      const away = e.scrollHeight - e.scrollTop - e.clientHeight > 40;
      e.dataset.ishFollow = away ? "no" : "yes";
    });
  }
  if (ALWAYS || e.dataset.ishFollow === "yes") e.scrollTop = e.scrollHeight;
});
"""

# The commands of the Chat view.
COMMANDS = (*REPLACING, *STEERING)


class ChatView:
    """Answer questions about the side the window reads, and show the sources."""

    def __init__(self, home: Home) -> None:
        self.home = home
        self._asker = DaemonWorker("ish-gui-ask")
        # The chat of the view, made at its first question.
        self.conversation: Conversation | None = None
        self._source: Chunk | None = None
        # True while the field holds the last question for /edit.
        self.editing = False
        # The elements of the last turn, in the messages and the sidebar,
        # which /retry and /edit replace.
        self._last_shown: list[Any] = []
        # The question and the reply of an answer that failed, which a new
        # turn for that question takes the place of.
        self._failed_shown: list[Any] = []

    def build(self) -> None:
        """Add the widgets of the view to the page."""
        with ui.splitter(value=68).classes("w-full h-full") as split:
            with split.before, ui.column().classes("w-full h-full no-wrap pr-2"):
                self.messages = (
                    ui.column()
                    .classes("w-full grow overflow-auto ish-chat pr-3")
                    .mark("messages")
                )
                with ui.row().classes("w-full items-center no-wrap"):
                    self.question = (
                        ui.input(placeholder="Ask a question about the tree...")
                        .props("outlined dense")
                        .classes("grow")
                        .mark("question")
                    )
                    self.question.on("keydown.enter", self.ask)
                    self.question.on("keydown.escape", self.cancel_edit)
                    ui.button("Ask", on_click=self.ask).props("no-caps")
                    ui.button(icon="add", on_click=self.new_chat).props(
                        "flat round"
                    ).tooltip("New chat").mark("new-chat")
                    ui.button(icon="history", on_click=self.show_kept).props(
                        "flat round"
                    ).tooltip("Kept chats").mark("kept-chats")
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
                    .classes("ish-muted text-sm")
                    .mark("chat-filters")
                )
            with (
                split.after,
                ui.column().classes("w-full h-full no-wrap pl-2 gap-1 ish-sidebar"),
            ):
                # The list folds away, and the preview follows it at once.
                with (
                    ui.expansion("Sources", value=True)
                    .classes("w-full ish-source-box")
                    .props("dense header-class=text-lg")
                    .mark("sources-box") as self.source_box
                ):
                    self.source_list = (
                        ui.column()
                        .classes("w-full gap-0 ish-source-list")
                        .mark("sources")
                    )
                with ui.row().classes("w-full items-center no-wrap"):
                    self.source_title = (
                        ui.label("")
                        .classes("grow min-w-0 ish-muted ish-line")
                        .mark("source-title")
                    )
                    # Always there, so showing a source moves nothing.
                    self.source_open = (
                        ui.button("Open", on_click=self._open_source)
                        .props("flat dense no-caps disable")
                        .classes("shrink-0")
                        .mark("open-source")
                    )
                self.source_preview = (
                    ui.html("")
                    .classes("w-full ish-source-preview")
                    .mark("source-preview")
                )
        self._source = None
        self.home.source_texts.clear()

    async def ask(self) -> None:
        """Answer the question in the field, a block at a time, or run its command."""
        line = (self.question.value or "").strip()
        if not line:
            self.cancel_edit()
            return
        self.question.set_value("")
        editing, self.editing = self.editing, False
        conversation = self._conversation()
        word, value = command_of(line)
        if editing and not line.startswith("/"):
            await self._run(
                line,
                lambda show, step: conversation.edit(line, show, step),
                turn=standing(conversation.chat),
            )
        elif word == "/retry":
            await self._run(
                retried_question(conversation.chat),
                conversation.retry,
                turn=standing(conversation.chat),
            )
        elif word == "/edit":
            self.begin_edit()
        elif word in STEERING:
            await self.steer(word, value)
        elif line.startswith("/"):
            ui.notify(f"{word} is no command. Use {', '.join(COMMANDS)}.")
        else:
            await self._run(
                line, lambda show, step: conversation.reply(line, show, step)
            )

    def _conversation(self) -> Conversation:
        """Return the chat of the view, made at its first question or command."""
        if self.conversation is None:
            self.conversation = Conversation(self.home.source)
        return self.conversation

    def _take_filters(self) -> None:
        """Make the types and labels the window chose the filters of the chat.

        The window holds one choice for every view, so a question asks with
        what the window shows when it is asked.
        """
        chat = self._conversation().chat
        chat.narrow("type", " ".join(self.home.types))
        chat.narrow("label", " ".join(self.home.labels))
        self.filter_status.set_text(filters_line(chat.filters))

    def begin_edit(self) -> None:
        """Put the last question in the field, for the person to change and send."""
        try:
            question = self._conversation().last_question()
        except LookupError as exc:
            ui.notify(str(exc))
            return
        self.question.set_value(question)
        self.editing = True
        ui.notify(EDITING)

    def cancel_edit(self) -> None:
        """Stop an edit of the last question, and keep the last turn."""
        if not self.editing:
            return
        self.editing = False
        self.question.set_value("")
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
        self.filter_status.set_text(filters_line(filters))
        ui.notify(said)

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
        """
        self._take_filters()
        steps = StepLog()
        with self.messages:
            asked = ui.chat_message(question, name="You", sent=True).classes("w-full")
            with ui.chat_message(name="ish").classes("w-full") as answer:
                reply = ui.markdown(steps.markdown(), extras=MARKDOWN).classes(
                    "ish-answer"
                )
                # The steps show, and their clock moves, until the first block.
                stepping = ui.timer(
                    STEP_LOG_SECONDS, lambda: reply.set_content(steps.markdown())
                )
        self.follow(always=True)
        loop = asyncio.get_running_loop()

        def shown(text: str) -> None:
            stepping.cancel()
            reply.set_content(text)
            self.follow()

        def show(text: str) -> None:
            loop.call_soon_threadsafe(shown, text)

        def step(done: str) -> None:
            loop.call_soon_threadsafe(steps.step, done)

        try:
            try:
                answered = await self._asker.submit(loop, run, show, step)
            finally:
                stepping.cancel()
        except LanguageModelError as exc:
            reply.set_content(
                f"{exc}\n\nName a language model in Settings: "
                "`language_model` and `allowed_language_models`."
            )
            self._failed_reply([asked, answer], turn)
            return
        except LookupError as exc:
            # A tree that reaches no index asked no model, and a chat with
            # no answer yet has no turn to replace.
            reply.set_content(str(exc))
            self._failed_reply([asked, answer], turn)
            return
        except Exception as exc:
            log.debug("Traceback:", exc_info=True)
            reply.set_content(f"The question failed: {exc}")
            self._failed_reply([asked, answer], turn)
            if self.home.remote_on and needs_login(exc):
                self.home.ask_sign_in()
            return
        reply.set_content(answered.shown)
        with answer:
            ui.label(answered.usage).classes(
                "ish-muted font-mono text-xs whitespace-pre"
            ).mark("usage")
        self.follow()
        if turn == REPLACE:
            for element in self._last_shown:
                element.delete()
        if turn == AGAIN:
            for element in self._failed_shown:
                element.delete()
        self._failed_shown = []
        self._last_shown = [
            asked,
            answer,
            self._list_sources(question, answered.cited),
        ]

    def _failed_reply(self, parts: list[Any], turn: str) -> None:
        """Keep the elements of a failed reply with what it stands to."""
        if turn == REPLACE:
            self._last_shown += parts
        elif turn == AGAIN:
            self._failed_shown += parts
        else:
            self._failed_shown = parts

    def follow(self, always: bool = False) -> None:
        """Keep the end of the chat in view as a reply grows.

        Follow it only while the person is at the end, so a streaming reply
        does not pull away a person who scrolled up to read. Whether they
        are is known before the reply grows: the box remembers it at each
        scroll, and growing text scrolls nothing. A question always goes
        to the end.
        """
        self.messages.client.run_javascript(
            FOLLOW_SCRIPT.replace("ID", str(self.messages.id)).replace(
                "ALWAYS", "true" if always else "false"
            )
        )

    def _list_sources(self, question: str, cited: Sequence[Chunk]) -> Any:
        """Add the sources of one answer to the sidebar, under its question.

        Return the group that holds them, with their tooltips, so a reply
        in place of the answer removes it.
        """
        home = self.home
        remote = home.remote if home.remote_on else None
        if remote is not None:
            for chunk in cited:
                text = remote.text_of(chunk)
                if text:
                    home.source_texts[chunk] = text
        with self.source_list, ui.column().classes("w-full gap-0") as group:
            ui.label(question).classes("ish-hit text-sm pt-2 ish-line").tooltip(
                question
            )
            for number, chunk in enumerate(cited, 1):
                shown = display_path(
                    chunk.path, home.session.path, home.source.files, openable=False
                )
                place = f"{shown}{chunk.location.render()}"
                (
                    ui.item(
                        f"[{number}] {place}",
                        on_click=lambda c=chunk: self.show_source(c),
                    )
                    .props("dense clickable")
                    .classes("font-mono text-sm ish-line ish-source")
                    .tooltip(place)
                    .mark("source")
                )
        return group

    async def show_kept(self) -> None:
        """List the chats kept of the place the window reads, to go on with one."""
        loop = asyncio.get_running_loop()
        source = self.home.source
        listed = await self.home.lister.submit(loop, chat_log.kept, source)
        with ui.dialog() as dialog, ui.card().classes("w-[40rem]"):
            ui.label("Kept chats").classes("text-lg")
            if not listed:
                ui.label("No chat of this tree is kept.").classes("ish-muted")
            for kept in listed:
                ui.item(
                    chat_log.summary(kept),
                    on_click=lambda k=kept: (dialog.close(), self.resume(k)),
                ).props("dense clickable").classes("ish-line").mark("kept-chat")
        dialog.open()

    def resume(self, kept: StoredChat) -> None:
        """Show the turns of the chat *kept*, and go on with it.

        Keep the model and the filters of the chat so far, which the store
        does not keep.
        """
        self.new_chat()
        self._conversation().resume(kept)
        with self.messages:
            for turn in kept.turns:
                ui.chat_message(turn.question, name="You", sent=True).classes("w-full")
                with ui.chat_message(name="ish").classes("w-full"):
                    ui.markdown(turn.answer, extras=MARKDOWN).classes("ish-answer")
        with self.source_list:
            for turn in kept.turns:
                ui.label(turn.question).classes("ish-hit text-sm pt-2 ish-line")
                for number, cited in enumerate(turn.sources, 1):
                    ui.label(
                        f"[{number}] {cited.path}:{cited.start_line}-{cited.end_line}"
                    ).classes("font-mono text-sm ish-line ish-muted")
        self.follow(always=True)

    def new_chat(self) -> None:
        """Forget the chat so far, and clear its messages and its sources."""
        if self.conversation is not None:
            self.conversation.new()
        self.messages.clear()
        self.source_list.clear()
        self.source_title.set_text("")
        self.source_preview.set_content("")
        self.source_open.props("disable")
        self._source = None
        self.home.source_texts.clear()
        self._last_shown = []
        self._failed_shown = []

    def forget(self, *, tree: bool) -> None:
        """Start a chat again, because its history is of the tree or side before."""
        if tree:
            self.conversation = None
            self.new_chat()
        else:
            self.new_chat()
            self.conversation = None

    def show_source(self, chunk: Chunk) -> None:
        """Show the text of a source in the sidebar, with a button that opens it."""
        self._source = chunk
        self.source_title.set_text(preview_title(chunk, chunk.path))
        self.source_preview.set_content(self.home.source_html(chunk))
        self.source_open.props(remove="disable")

    def _open_source(self) -> None:
        """Open the source the sidebar shows."""
        if self._source is not None:
            self.home.open_in_editor(self._source)
