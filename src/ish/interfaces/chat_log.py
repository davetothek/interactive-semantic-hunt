"""Keep each chat of every front end, and go on with one that was kept.

The chat of the terminal, the line chat, the window, and the ``chat``
tool of the MCP server all call ``recorder``, so each keeps a chat the
same way, through the store of the session. ``resumed`` gives a new
chat the history of a kept one, so a follow-up reads it as it read the
chat when it ran.
"""

import logging
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from ish.application.chat import OnTurn, Turn, cited, said
from ish.application.ports.chat_store import StoredChat, StoredSource, StoredTurn
from ish.domain.chunk import Chunk
from ish.interfaces.format import format_answer
from ish.interfaces.python.session import Session

log = logging.getLogger(__name__)


def _no_link(_chunk: Chunk) -> str:
    return ""


def recorder(session: Session, clock: Callable[[], float] = time.time) -> OnTurn | None:
    """Return what keeps each turn of a chat on *session*, or None when none are kept.

    A store that cannot write warns once a turn, and the chat goes on.
    """
    store = session.chat_store()
    if store is None:
        return None
    place = session.place
    files = session.files
    base = Path(place) if not place.startswith(("http://", "https://")) else None
    started: dict[str, float] = {}

    def keep(chat_id: str, turns: tuple[Turn, ...]) -> None:
        now = clock()
        if chat_id not in started:
            kept = store.load(chat_id)
            started[chat_id] = kept.started if kept is not None else now
        stored = StoredChat(
            chat_id,
            place,
            started[chat_id],
            now,
            tuple(_turn(t, base, files) for t in turns),
        )
        try:
            store.save(stored)
        except OSError as exc:
            log.warning("Cannot keep the chat: %s", exc)

    return keep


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
    """Return the chats kept of the place of *session*, the one updated last first."""
    store = session.chat_store()
    found = store.chats() if store is not None else []
    return [c for c in found if c.place == session.place]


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
