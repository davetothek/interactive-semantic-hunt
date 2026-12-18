"""The chats of one MCP host, each a conversation the host continues by its id.

A host asks one question in a call. A follow-up is read in the light of
the turns before it, through the ``Chat`` use case that ``ish chat``
runs. Each turn is kept on this machine through ``chat_log``, so an id
that this process no longer holds goes on with the chat it kept. Only
a server on stdio holds chats, because it runs on the machine of the
person, with the language model of that machine. A server over HTTP
writes no answer, so it has no chat.
"""

import threading
import uuid
from collections.abc import Mapping
from typing import Any

from ish.application.answer import Answer
from ish.application.chat import Reading, Turn
from ish.interfaces import chat_log
from ish.interfaces.conversation import start_chat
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


class _Held:
    """One chat, the session it reads, and the filters of the call under way."""

    def __init__(
        self,
        session: Session,
        brief: bool,
        named: str,
        prior: str = "",
    ) -> None:
        self.session = session
        self.narrowing: dict[str, Any] = {}
        self.chat = start_chat(
            session, self._ask, brief=brief, prior=prior, conversation=named
        )

    def _ask(self, asked: str, reading: Reading, short: bool) -> Answer:
        return self.session.ask(
            asked, brief=short, reading=reading, **reading.narrowed(self.narrowing)
        )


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
    ) -> tuple[str, Turn]:
        """Answer one turn on *session*. Return the id of its chat, and the turn.

        With no ``chat`` in *arguments*, start a chat. With ``more``,
        write the full answer of the last question of the chat. Pass
        *narrowing* to the search of this turn, as keywords of ``ask``.
        Raise ``ValueError`` for a call that names no question, a chat
        that is not open, a chat of another tree, or ``more`` for a kept
        chat before it answers.
        """
        more = bool(arguments.get("more"))
        question = str(arguments.get("question") or "").strip()
        named = str(arguments.get("chat") or "").strip()
        if more and not named:
            raise ValueError("'more' needs the 'chat' of the question it is about.")
        if not more and not question:
            raise ValueError("The 'question' argument is required.")
        if named:
            held = self._open(named, session)
            held.narrowing = dict(narrowing)
            if more and held.chat.last is None:
                # A chat opened again from the store holds no chunk to write
                # a full answer from. A host knows no command of a chat.
                raise ValueError(MORE_OF_A_KEPT_CHAT)
            return named, held.chat.more() if more else held.chat.ask(question)
        # The chat builds the models after its reach and before its first
        # search, so a machine with no allowed model says so before then.
        brief = bool(arguments.get("brief"))
        held = _Held(session, brief, uuid.uuid4().hex[:12])
        held.narrowing = dict(narrowing)
        turn = held.chat.ask(question)
        # Keep a chat only once it has an answer. The host learns the id
        # from the reply, so a first question that fails opens no chat.
        return self._keep(held), turn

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
        return _Held(session, False, named, chat_log.resumed(kept))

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
