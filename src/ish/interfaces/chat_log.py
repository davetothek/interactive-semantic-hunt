"""Keep each chat of every front end, and go on with one that was kept.

The chat of the terminal, the line chat, the window, and the ``chat``
tool of the MCP server all call ``recorder``, so each keeps a chat the
same way, through the store of the session. ``keep_answer`` keeps an
answer of ``ish ask`` the same way, as a chat of one turn. ``resumed``
gives a new chat the history of a kept one, so a follow-up reads it as
it read the chat when it ran.
"""

import logging
import time
import uuid
from collections.abc import Callable
from pathlib import Path
from typing import Any

from ish.application.answer import Answer
from ish.application.chat import OnTurn, Turn, cited, said
from ish.application.ports.chat_store import StoredChat, StoredSource, StoredTurn
from ish.domain.chunk import Chunk
from ish.interfaces.format import format_answer
from ish.interfaces.python.session import Session

log = logging.getLogger(__name__)


def _no_link(_chunk: Chunk) -> str:
    return ""


def recorder(
    session: Session,
    clock: Callable[[], float] = time.time,
    saved: set[str] | None = None,
) -> OnTurn | None:
    """Return what keeps each turn of a chat on *session*, or None when none are kept.

    A chat that goes on with a kept chat has the same id, and holds only
    its new turns. Keep the turns the store holds under that id in front
    of them, so the kept chat loses no turn. Add the id of each chat the
    store holds to *saved*, so a caller knows what this chat kept, apart
    from what another process kept. A store that cannot write warns once
    a turn, and the chat goes on.
    """
    store = session.chat_store()
    if store is None:
        return None
    place = session.place
    files = session.files
    base = Path(place) if not place.startswith(("http://", "https://")) else None
    started: dict[str, float] = {}
    # The turns the store held under each id before this chat wrote to it.
    earlier: dict[str, tuple[StoredTurn, ...]] = {}

    def keep(chat_id: str, turns: tuple[Turn, ...]) -> None:
        now = clock()
        if chat_id not in started:
            kept = store.load(chat_id)
            started[chat_id] = kept.started if kept is not None else now
            earlier[chat_id] = kept.turns if kept is not None else ()
        stored = StoredChat(
            chat_id,
            place,
            started[chat_id],
            now,
            earlier[chat_id] + tuple(_turn(t, base, files) for t in turns),
        )
        try:
            store.save(stored)
        except OSError as exc:
            log.warning("Cannot keep the chat: %s", exc)
            return
        if saved is not None:
            saved.add(chat_id)

    return keep


def keep_answer(
    session: Session,
    question: str,
    answer: Answer,
    *,
    brief: bool,
    clock: Callable[[], float] = time.time,
) -> bool:
    """Keep *answer* to *question* as a chat of one turn, so a chat goes on with it.

    Keep it through ``recorder``, as a chat keeps each turn. Return True
    when the store holds it.
    """
    saved: set[str] = set()
    keep = recorder(session, clock, saved)
    if keep is None:
        return False
    chat_id = uuid.uuid4().hex
    keep(chat_id, (Turn(question, answer, question, brief, note=answer.note),))
    return chat_id in saved


def _turn(turn: Turn, base: Path | None, files: Any) -> StoredTurn:
    answer = turn.answer
    return StoredTurn(
        turn.question,
        format_answer(answer, turn.question, _no_link, base=base, files=files),
        said(answer),
        tuple(
            StoredSource(str(c.path), c.start_line, c.end_line, c.symbol or "")
            for c in cited(answer)
        ),
    )


def resumed(chat: StoredChat) -> str:
    """Return the history of *chat* as a new chat that goes on with it reads it."""
    return "\n\n".join(f"Q: {t.question}\nA: {t.said}" for t in chat.turns)


def kept(session: Session) -> list[StoredChat]:
    """Return the chats kept of the place of *session*, the one updated last first.

    Leave out a chat with no turn, such as a file written by hand: there
    is nothing in it to show or to go on with.
    """
    store = session.chat_store()
    found = store.chats() if store is not None else []
    return [c for c in found if c.place == session.place and c.turns]


def last(session: Session) -> StoredChat | None:
    """Return the chat of the place of *session* that was updated last, or None."""
    found = kept(session)
    return found[0] if found else None


def listing(session: Session, chat_id: str = "") -> dict[str, Any]:
    """Return the chats kept of the place of *session*, or one in full, as data.

    With *chat_id*, return that chat with each question, answer, and
    source. Raise ``ValueError`` for an id that no kept chat of the
    place has.
    """
    found = kept(session)
    if not chat_id:
        return {
            "chats": [
                {
                    "chat": c.id,
                    "title": c.title,
                    "questions": len(c.turns),
                    "started": c.started,
                    "updated": c.updated,
                }
                for c in found
            ]
        }
    chosen = next((c for c in found if c.id == chat_id), None)
    if chosen is None:
        raise ValueError(f"No chat {chat_id!r} of this tree is kept.")
    return {
        "chat": chosen.id,
        "title": chosen.title,
        "started": chosen.started,
        "updated": chosen.updated,
        "turns": [
            {
                "question": t.question,
                "answer": t.answer,
                "sources": [
                    {
                        "path": s.path,
                        "start_line": s.start_line,
                        "end_line": s.end_line,
                        "title": s.title,
                    }
                    for s in t.sources
                ],
            }
            for t in chosen.turns
        ],
    }


def summary(chat: StoredChat) -> str:
    """Return one line that names *chat*: when, how many questions, and the first."""
    stamp = time.strftime("%Y-%m-%d %H:%M", time.localtime(chat.updated))
    count = len(chat.turns)
    asked = f"{count} question" + ("" if count == 1 else "s")
    return f"{stamp}  {asked}  {chat.title}"
