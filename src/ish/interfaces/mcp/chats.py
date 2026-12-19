"""The chats of one MCP host, each a conversation the host continues by its id.

A host asks one question in a call. A follow-up is read in the light of
the turns before it, through the ``Chat`` use case that ``ish chat``
runs. Each turn is kept on this machine through ``chat_log``, so an id
that this process no longer holds goes on with the chat it kept. Only
a server on stdio holds chats, because it runs on the machine of the
person, with the language model of that machine. A server over HTTP
writes no answer, so it has no chat.

A call can carry a command of a chat in place of a question, as a
person types it in every other chat front end: ``/retry``, ``/edit``,
``/more``, ``/model``, ``/type``, ``/label``, and ``/under``. Each runs
through the function of ``conversation.py`` or of the ``Chat`` use case
that the other front ends call.
"""

import threading
import uuid
from collections.abc import Mapping
from dataclasses import dataclass, replace
from typing import Any

from ish.application.answer import Answer, AnswerStep
from ish.application.chat import Chat, Models, Reading, Turn
from ish.application.ports.chat_store import StoredChat
from ish.interfaces.conversation import (
    NEW,
    REPLACING,
    SAME,
    STEERING,
    command_of,
    standing,
    start_chat,
    steer,
)
from ish.interfaces.python.session import Session

# The chats one host keeps. A chat past this count is the one used
# longest ago, and it goes, so a host that never ends a chat cannot grow
# the process without a bound.
MAX_CHATS = 16

# What 'more' says for a chat opened again from the store, before it answers.
MORE_OF_A_KEPT_CHAT = (
    "'more' needs an answer that this chat wrote since it was opened again. "
    "Ask a question with this 'chat' to go on."
)

# The commands the 'command' argument takes.
COMMANDS = (*REPLACING, "/more", *STEERING)


@dataclass(frozen=True, slots=True)
class Outcome:
    """What one call of the ``chat`` tool did.

    *chat* is the id of the chat, empty for a command that steers with
    no chat, and *held* the chat itself. A call that
    answered gives its *turn*, how the turn stands to the turns before
    it in *standing*, and the *steps* of its answer. A command that
    steers gives the line *said* and no turn, and ``/model`` gives the
    *models* too. ``/edit`` with no question gives the *question* to
    change, and no turn.
    """

    chat: str
    held: Chat
    turn: Turn | None = None
    said: str = ""
    question: str = ""
    standing: str = NEW
    steps: tuple[AnswerStep, ...] = ()
    models: Models | None = None


class _Held:
    """One chat, the session it reads, and the filters of the call under way."""

    def __init__(
        self,
        session: Session,
        brief: bool,
        named: str,
        kept: StoredChat | None = None,
    ) -> None:
        self.session = session
        self.narrowing: dict[str, Any] = {}
        # The steps of the answer of the call under way.
        self.steps: list[AnswerStep] = []
        self.chat = start_chat(
            session, self._ask, brief=brief, kept=kept, conversation=named
        )

    def _ask(self, asked: str, reading: Reading, short: bool) -> Answer:
        return self.session.ask(
            asked,
            brief=short,
            reading=reading,
            on_step=self.steps.append,
            **reading.narrowed(self.narrowing),
        )


def _command(arguments: Mapping[str, Any]) -> tuple[str, str]:
    """Return the command of a call and its value, or two empty texts.

    Raise ``ValueError`` for a command that no chat knows.
    """
    line = str(arguments.get("command") or "").strip()
    if not line:
        return "", ""
    word, value = command_of(line)
    if word not in COMMANDS:
        raise ValueError(
            f"{word} is no command of a chat. Use one of: {', '.join(COMMANDS)}."
        )
    return word, value


def _steered(chat: Chat, word: str, value: str) -> tuple[str, Models | None]:
    """Run the command *word* of *chat*. Return its line, and the models of ``/model``.

    The session built its models to name them, so naming them again
    costs nothing.
    """
    said = steer(chat, word, value)
    return said, chat.models() if word == "/model" else None


class Chats:
    """Hold the chats of one host, and answer one turn of one of them."""

    def __init__(self) -> None:
        self._held: dict[str, _Held] = {}
        self._lock = threading.Lock()

    def __len__(self) -> int:
        return len(self._held)

    def close(self) -> None:
        """Forget every chat."""
        with self._lock:
            self._held.clear()

    def turn(
        self,
        session: Session,
        arguments: Mapping[str, Any],
        narrowing: Mapping[str, Any],
    ) -> Outcome:
        """Answer one turn on *session*, or run the command of the call.

        With no ``chat`` in *arguments*, start a chat. With ``more``,
        write the full answer of the last question of the chat. With a
        ``command``, run it as ``Outcome`` says. A command that steers
        and a ``question`` run in turn: the command, then the answer, so
        the answer uses what the command set. Pass *narrowing* to the
        search of this turn, as keywords of ``ask``. Raise
        ``ValueError`` for a call that names no question, a chat that is
        not open, a chat of another tree, an unknown command, a command
        with ``more``, a ``question`` with a command other than one
        that steers or ``/edit``, a command about the last answer with
        no chat, and ``more`` for a kept chat before it answers.
        """
        word, value = _command(arguments)
        question = str(arguments.get("question") or "").strip()
        if word and arguments.get("more"):
            raise ValueError("Give 'more' or a 'command', not both.")
        if word and question and word not in (*STEERING, "/edit"):
            raise ValueError(f"'{word}' takes no 'question'.")
        more = bool(arguments.get("more")) or word == "/more"
        named = str(arguments.get("chat") or "").strip()
        about_the_last = more or word in REPLACING
        if about_the_last and not named:
            asked = "more" if more else word
            raise ValueError(f"'{asked}' needs the 'chat' of the question it is about.")
        steered = (word, value) if word in STEERING else None
        if steered is not None and not question:
            return self._steer(session, named, narrowing, *steered)
        if not about_the_last and not question:
            raise ValueError("The 'question' argument is required.")
        if named:
            held = self._open(named, session)
        else:
            # The chat builds the models after its reach and before its
            # first search, so a machine with no allowed model says so then.
            held = _Held(session, bool(arguments.get("brief")), uuid.uuid4().hex[:12])
        held.narrowing = dict(narrowing)
        held.steps = []
        said, models = "", None
        if steered is not None:
            said, models = _steered(held.chat, *steered)
            word, value = "", ""
        outcome = self._go_on(held, held.chat.id, more, word, value or question)
        if not named:
            # Keep a chat only once it has an answer. The host learns the
            # id from the reply, so a first question that fails opens no
            # chat.
            self._keep(held)
        return replace(outcome, said=said, models=models)

    def _go_on(
        self, held: _Held, named: str, more: bool, word: str, text: str
    ) -> Outcome:
        """Answer the next turn of the chat *held*, as the call asks."""
        chat = held.chat
        if more:
            if chat.last is None:
                # A chat opened again from the store holds no chunk to
                # write a full answer from.
                raise ValueError(MORE_OF_A_KEPT_CHAT)
            turn, stands = chat.more(), SAME
        elif word == "/retry":
            stands = standing(chat)
            turn = chat.retry()
        elif word == "/edit":
            if not text:
                return Outcome(named, chat, question=chat.last_question())
            stands = standing(chat)
            turn = chat.edit(text)
        else:
            turn, stands = chat.ask(text), NEW
        return Outcome(named, chat, turn, standing=stands, steps=tuple(held.steps))

    def _steer(
        self,
        session: Session,
        named: str,
        narrowing: Mapping[str, Any],
        word: str,
        value: str,
    ) -> Outcome:
        """Run the command *word* that steers a chat, through ``steer()``.

        With no chat named, run it on a chat that is kept nowhere, so a
        host learns the line, the filters, and the models, and the value
        is checked. A chat with no answer holds no place among the chats
        kept. The host then sends the command with its first question.
        """
        if named:
            held = self._open(named, session)
        else:
            held = _Held(session, False, "")
        held.narrowing = dict(narrowing)
        said, models = _steered(held.chat, word, value)
        return Outcome(named, held.chat, said=said, models=models)

    def _keep(self, held: _Held) -> str:
        """Keep *held* under its id, and let go of the chat used longest ago."""
        named = held.chat.id
        with self._lock:
            self._held[named] = held
            while len(self._held) > MAX_CHATS:
                del self._held[next(iter(self._held))]
        return named

    def _kept(self, named: str, session: Session) -> _Held:
        """Return a chat that goes on with the chat *named* that this machine kept.

        Raise ``ValueError`` when no chat of that id is kept, or when it
        read another place.
        """
        store = session.chat_store()
        kept = store.load(named) if store is not None else None
        if kept is None:
            raise ValueError(
                f"No chat {named!r} is open. Ask with no 'chat' to start one."
            )
        if kept.place != session.place:
            raise ValueError(
                f"The chat {named!r} is about another tree. Start a new chat."
            )
        session.prepare(False)
        return _Held(session, False, named, kept)

    def _open(self, named: str, session: Session) -> _Held:
        """Return the chat *named*, and count it as the one used last."""
        with self._lock:
            held = self._held.pop(named, None)
        if held is None:
            held = self._kept(named, session)
        with self._lock:
            self._held[named] = held
            while len(self._held) > MAX_CHATS:
                del self._held[next(iter(self._held))]
        if held.session is not session:
            raise ValueError(
                f"The chat {named!r} is about another tree. Start a new chat."
            )
        return held
