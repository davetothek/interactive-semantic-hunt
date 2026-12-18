"""One chat on a session, as a window shows it: each reply, and its sources apart.

The GUI and the chat of the TUI show the sources of a reply in a list of
their own, so the text of a reply lists none. A full reply shows a block
at a time as the model writes it, and what the model does shows until
the first block. The chat itself is the ``Chat`` use case, which the
line mode of ``ish chat`` and the ``chat`` tool run too. Each of them
starts it through ``start_chat()``, so each asks ``reach()`` of the
session the same way.

``reply`` and ``more`` run on the thread of the caller, which waits for
the model. ``write`` and ``step`` are called on that thread, so a window
hands each to its own loop.
"""

from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Any

from ish.application.answer import Answer
from ish.application.chat import NO_ANSWER, Ask, Chat, NothingToRead, Reading, Turn
from ish.application.ports.chat_store import StoredChat
from ish.domain.chunk import Chunk
from ish.interfaces import chat_log
from ish.interfaces.format import format_chat
from ish.interfaces.python.session import Session
from ish.interfaces.stream import StreamedAnswer


def start_chat(
    session: Session,
    ask: Ask,
    *,
    brief: bool,
    prior: str = "",
    conversation: str = "",
    prepared: bool = False,
    saved: set[str] | None = None,
) -> Chat:
    """Start a chat on *session* that answers through *ask*.

    Every chat front end starts its chat here: the GUI, the chat window
    of the terminal, the line chat, and the ``chat`` tool. Each turn
    asks ``reach()`` of the session first. A tree that reaches no index
    raises ``NothingToRead`` with the shared text, and a partial answer
    carries that text as the note of its turn. Build the models of the
    session after the first reach and before the first search, so a
    tree with no index says so before a missing model does. *prepared*
    says the caller built them already. Add the id of the chat to
    *saved* each time the store keeps it.
    """
    settings = session.settings
    built = [prepared]

    def reach() -> str | None:
        found = session.reach()
        if found.empty:
            raise NothingToRead(found.missing)
        if not built[0]:
            session.prepare(brief)
            built[0] = True
        return found.missing

    return Chat(
        ask,
        brief=brief,
        write_query=session.query_for,
        budget_tokens=settings.chat_history_tokens,
        query_tokens=settings.chat_query_tokens,
        on_turn=chat_log.recorder(session, saved=saved),
        prior=prior,
        conversation=conversation,
        reach=reach,
    )


def _no_link(_chunk: Chunk) -> str:
    """Link no source. A window lists the sources apart, and opens them itself."""
    return ""


def _quiet(_text: str) -> None:
    """Show nothing."""


@dataclass(frozen=True, slots=True)
class Reply:
    """The Markdown of one reply, its sources by number, and what it searched.

    *note* is the text of a partial answer, which a window shows beside it.
    """

    text: str
    cited: list[Chunk]
    searched: tuple[str, ...] = ()
    note: str | None = None

    @property
    def shown(self) -> str:
        """Return the Markdown a window shows: the reply, then its note."""
        return self.text if self.note is None else f"{self.text}\n\n> {self.note}"


@dataclass
class Conversation:
    """Hold one chat on *session*, and turn each answer into a reply to show.

    *narrowing* returns the filters of each question, such as the types
    and labels a window chose, as keywords of ``ask``. A brief chat
    writes the short answer alone, which streams nothing.
    """

    session: Session
    brief: bool = False
    narrowing: Callable[[], Mapping[str, object]] = dict
    # The id of each chat of this conversation that the store keeps.
    saved: set[str] = field(default_factory=set)
    _chat: Chat | None = field(default=None, init=False)
    _stream: StreamedAnswer | None = field(default=None, init=False)
    _step: Callable[[Any], None] | None = field(default=None, init=False)
    # The text of each source a reply cited. A server keeps the texts of
    # its last answer alone, and a window shows a source of any reply.
    _texts: dict[Chunk, str] = field(default_factory=dict, init=False)

    @property
    def chat(self) -> Chat | None:
        """Return the chat, or None before the first question."""
        return self._chat

    def reply(
        self,
        question: str,
        write: Callable[[str], None] = _quiet,
        step: Callable[[str], None] = _quiet,
    ) -> Reply:
        """Answer *question* in the light of the chat so far.

        Give *write* the text shown so far each time a block comes, and
        *step* what the model does until the first block. Raise
        ``NothingToRead`` with the shared text for a tree with no index.
        """
        return self._run(question, lambda chat: chat.ask(question), write, step)

    def more(
        self,
        write: Callable[[str], None] = _quiet,
        step: Callable[[str], None] = _quiet,
    ) -> Reply:
        """Write the full answer of the last question, from what it read.

        Raise ``LookupError`` before the first answer, with the text of
        ``Chat.more``.
        """
        if self._chat is None:
            raise LookupError(NO_ANSWER)
        last = self._chat.last
        question = last.question if last is not None else ""
        return self._run(question, lambda chat: chat.more(), write, step)

    def _begin(self, prior: str = "", conversation: str = "") -> Chat:
        """Start the chat, kept as it goes, and going on with *prior* when given."""
        return start_chat(
            self.session,
            self._answer,
            brief=self.brief,
            prior=prior,
            conversation=conversation,
            saved=self.saved,
        )

    def resume(self, kept: StoredChat) -> None:
        """Go on with the chat *kept*: the next question reads its history."""
        self._texts.clear()
        self._chat = self._begin(chat_log.resumed(kept), kept.id)

    def new(self) -> None:
        """Forget the chat so far, and the texts of its sources."""
        if self._chat is not None:
            self._chat.new()
        self._texts.clear()

    def text_of(self, chunk: Chunk) -> str | None:
        """Return the text a reply of this chat read for *chunk*, or None."""
        return self._texts.get(chunk)

    def _run(
        self,
        question: str,
        run: Callable[[Chat], Turn],
        write: Callable[[str], None],
        step: Callable[[str], None],
    ) -> Reply:
        session = self.session
        if self._chat is None:
            self._chat = self._begin()
        shown: list[str] = []

        def written(text: str) -> None:
            shown.append(text)
            write("".join(shown))

        def stepped(done: Any) -> None:
            # What the model does shows until a block takes its place.
            if not shown:
                step(str(done))

        self._step = stepped
        self._stream = StreamedAnswer(
            question,
            _no_link,
            write=written,
            footnotes=False,
            files=session.files,
            sources=False,
        )
        turn = run(self._chat)
        if self._stream.shown:
            rest = self._stream.rest(turn.answer, kind_of=session.kind_of)
            text, cited = f"{''.join(shown)}\n{rest}", self._stream.cited
        else:
            text, cited = format_chat(
                turn.answer,
                turn.question,
                _no_link,
                brief=turn.brief,
                kind_of=session.kind_of,
                files=session.files,
                sources=False,
            )
        for chunk in cited:
            kept = session.text_of(chunk)
            if kept:
                self._texts[chunk] = kept
        return Reply(text, cited, turn.searched, turn.note)

    def _answer(self, asked: str, reading: Reading, short: bool) -> Answer:
        """Ask the session, with each block of a full answer to the stream."""
        given: dict[str, Any] = dict(self.narrowing())
        if self._stream is not None and not short:
            given["on_block"] = self._stream.block
        if self._step is not None:
            given["on_step"] = self._step
        return self.session.ask(asked, brief=short, reading=reading, **given)
