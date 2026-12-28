"""Keep each chat of every front end, and go on with one that was kept.

The chat of the terminal, the line chat, the window, and the ``chat``
tool of the MCP server all call ``recorder``, so each keeps a chat the
same way, through the store of the session. ``keep_answer`` keeps an
answer of ``ish ask`` the same way, as a chat of one turn. ``resumed``
gives a new chat the history of a kept one, so a follow-up reads it as
it read the chat when it ran. ``fork`` keeps the first turns of a chat
as a new chat. This module alone writes a chat to the store.

``current`` gives a chat with every turn it holds, the kept turns that
it goes on with too, and ``exported`` writes such a chat as Markdown or
as JSON for ``/export``.

``pin_chat``, ``unpin_chat``, and ``delete_chat`` change a kept chat for
every front end. A pinned chat lists first, and the store never drops
it. A deleted chat leaves no file, and no title lands on it after.
"""

import atexit
import json
import logging
import re
import sys
import threading
import time
import uuid
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path
from typing import Any

from ish.application.answer import Answer
from ish.application.chat import Chat, OnTurn, Turn, cited, said
from ish.application.ports.chat_store import StoredChat, StoredSource, StoredTurn
from ish.application.ports.language_model import TITLE_CHARS
from ish.domain.chunk import Chunk
from ish.domain.text import fenced_lines
from ish.interfaces.format import format_answer
from ish.interfaces.python.session import Session

log = logging.getLogger(__name__)

# A Markdown heading.
_HEADING = re.compile(r"^(#{1,5}) ")

# A footnote mark of an answer.
_FOOTNOTE = re.compile(r"\[\^(\d+)\]")

# The forms that ``exported`` writes, by the word of ``/export``.
FORMS = ("md", "json")

# What the title of a fork ends with.
FORK = " (fork)"


def _no_link(_chunk: Chunk) -> str:
    return ""


def _base(place: str) -> Path | None:
    """Return the tree that a path of *place* shows against, or None for a URL."""
    return Path(place) if not place.startswith(("http://", "https://")) else None


def _saved(store: Any, chat: StoredChat) -> bool:
    """Keep *chat* in *store*. Return False, with a warning, when it cannot write."""
    try:
        store.save(chat)
    except OSError as exc:
        log.warning("Cannot keep the chat: %s", exc)
        return False
    return True


# The seconds a process waits as it ends for a title on its way, so the
# model of the title stops and leaves no child and no folder behind.
EXIT_SECONDS = 10.0

# What the end of the process says while it waits for a title.
WAITING = "Waiting for the title of the chat. Ctrl-C skips it."

# Each thread of a title that runs now, which the end of the process
# waits for.
_running: set[threading.Thread] = set()
_running_lock = threading.Lock()


def _spawn(work: Callable[[], None]) -> None:
    """Run *work* on a daemon thread, so no reply waits for it.

    The end of the process waits for it up to ``EXIT_SECONDS``, through
    ``wait_for_titles()``.
    """

    def run() -> None:
        try:
            work()
        finally:
            with _running_lock:
                _running.discard(thread)

    thread = threading.Thread(target=run, name="ish-chat-title", daemon=True)
    with _running_lock:
        _running.add(thread)
    thread.start()


def wait_for_titles(seconds: float = EXIT_SECONDS) -> None:
    """Wait at most *seconds* in all for each title thread that runs now.

    A title of ``claude-cli`` runs a child in a folder of its own, which
    the thread stops and removes as it ends. A daemon thread that the end
    of the process cuts off leaves both. Past *seconds*, the process ends
    all the same: a person who quits does not wait long. Say on stderr
    why the process waits, and let Ctrl-C end the wait with no traceback.
    """
    deadline = time.monotonic() + seconds
    with _running_lock:
        threads = [thread for thread in _running if thread.is_alive()]
    if not threads:
        return
    sys.stderr.write(f"{WAITING}\n")
    sys.stderr.flush()
    try:
        for thread in threads:
            thread.join(max(0.0, deadline - time.monotonic()))
    except KeyboardInterrupt:
        # The person chose not to wait: the title may stay unwritten.
        sys.stderr.write("\n")


atexit.register(wait_for_titles)

# The id of each chat that this process deleted, so a turn or a title that
# lands after the delete writes no file again.
_deleted: set[str] = set()

# Held by a delete, and by the save of a turn or a title from its check of
# ``_deleted`` to its write, so a delete never lands between the two.
_deleting = threading.Lock()


def recorder(
    session: Session,
    clock: Callable[[], float] = time.time,
    saved: set[str] | None = None,
    title: Callable[[Turn], str] | None = None,
    on_title: Callable[[str, str], None] | None = None,
) -> OnTurn | None:
    """Return what keeps each turn of a chat on *session*, or None when none are kept.

    A chat that goes on with a kept chat has the same id, and holds only
    its new turns. Keep the turns the store holds under that id in front
    of them, so the kept chat loses no turn, and keep its title. Add the
    id of each chat the store holds to *saved*, so a caller knows what
    this chat kept, apart from what another process kept. A store that
    cannot write warns once a turn, and the chat goes on.

    With *title*, ask it once for the title of a new chat, after the
    store keeps its first answer, on a thread of its own: the reply, its
    footer, and a reply of MCP never wait for the model. The title joins
    the chat as the store holds it when the title comes, so a turn that
    another writer kept meanwhile stays, such as a window that went on
    with the same chat. Each later save keeps a title that the store
    holds. Give *on_title* the id and the title when it lands, on the
    thread of the title. An empty title leaves the first question as the
    name of the chat.

    Read the files of the session only to keep a turn. An invalid entry of
    the ``sources`` option then fails a question, and never the start of a
    chat.
    """
    store = session.chat_store()
    if store is None:
        return None
    place = session.place
    # One lock for the state below, which the thread of a title shares.
    lock = threading.Lock()
    started: dict[str, float] = {}
    # The turns the store held under each id before this chat wrote to it.
    earlier: dict[str, tuple[StoredTurn, ...]] = {}
    titles: dict[str, str] = {}
    # The chat as this recorder saved it last, by its id.
    latest: dict[str, StoredChat] = {}
    # The chats whose title was asked for, so a chat costs one call.
    asked: set[str] = set()

    def keep(chat_id: str, turns: tuple[Turn, ...]) -> None:
        with lock, _deleting:
            if chat_id in _deleted:
                # A person deleted the chat while this turn was on its way.
                return
            now = clock()
            if chat_id not in started:
                kept = store.load(chat_id)
                started[chat_id] = kept.started if kept is not None else now
                earlier[chat_id] = kept.turns if kept is not None else ()
                titles[chat_id] = kept.title if kept is not None else ""
                pinned = kept is not None and kept.pinned
            else:
                # Another writer of this chat can have given it a title,
                # or a person can have pinned it or unpinned it, since.
                kept = store.load(chat_id)
                if kept is not None and kept.title:
                    titles[chat_id] = kept.title
                pinned = kept is not None and kept.pinned
            stored = StoredChat(
                chat_id,
                place,
                started[chat_id],
                now,
                earlier[chat_id] + tuple(_turn(session, t) for t in turns),
                titles[chat_id],
                pinned,
            )
            if not _saved(store, stored):
                return
            latest[chat_id] = stored
            if saved is not None:
                saved.add(chat_id)
            new = not earlier[chat_id] and not titles[chat_id] and len(turns) == 1
            if title is None or not new or chat_id in asked:
                return
            asked.add(chat_id)
        first = turns[0]
        _spawn(lambda: name(chat_id, first))

    def name(chat_id: str, first: Turn) -> None:
        assert title is not None
        try:
            named = title(first)
        except Exception as exc:
            # The thread is no part of the chat: say why, and let it go.
            log.warning("No title of the chat: %s", exc)
            return
        if not named:
            return
        with lock, _deleting:
            if chat_id in _deleted:
                # A person deleted the chat while its title was on its way.
                return
            # What the store holds now, which another writer of this chat
            # can have grown since this one saved it.
            now = store.load(chat_id)
            titles[chat_id] = named
            now = now or latest[chat_id]
            if not _saved(store, replace(now, title=named)):
                return
        if on_title is None:
            return
        try:
            on_title(chat_id, named)
        except Exception as exc:
            # The window that would show it closed: the store holds it.
            log.debug("No window showed the title of the chat: %s", exc)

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

    Keep it through ``recorder``, as a chat keeps each turn, with no
    title, so an answer costs no call for one. Return True when the
    store holds it.
    """
    saved: set[str] = set()
    keep = recorder(session, clock, saved)
    if keep is None:
        return False
    chat_id = uuid.uuid4().hex
    keep(chat_id, (Turn(question, answer, question, brief, note=answer.note),))
    return chat_id in saved


def _markdown(session: Session, turn: Turn) -> str:
    """Return the Markdown that the store keeps for *turn*, with its credits.

    A copy and an export read this text, so the credit leaves ish with it.
    """
    return format_answer(
        turn.answer,
        turn.question,
        _no_link,
        base=_base(session.place),
        files=session.files,
        credit_of=session.credit_of,
    )


def markdown_of(session: Session, turn: Turn) -> str:
    """Return the Markdown of *turn* as the store of *session* keeps it.

    It is the form of ``ish ask --copy``: the answer, a footnote for each
    citation, and the list of its sources. A window gives it to ``copy_text()``
    for a new reply, so a new reply and a kept one copy the same text.
    """
    return _markdown(session, turn)


def _turn(session: Session, turn: Turn) -> StoredTurn:
    answer = turn.answer
    return StoredTurn(
        turn.question,
        _markdown(session, turn),
        said(answer),
        tuple(
            StoredSource(str(c.path), c.start_line, c.end_line, c.symbol or "")
            for c in cited(answer)
        ),
    )


def current(session: Session, chat: Chat) -> StoredChat:
    """Return *chat* as the store keeps it, with every turn it holds.

    A chat that goes on with a kept chat holds the kept turns too. A
    chat the store does not hold, as with ``keep_chats`` off, gives its
    own turns. Raise ``LookupError`` for a chat with no turn.
    """
    store = session.chat_store()
    kept = store.load(chat.id) if store is not None else None
    if kept is None:
        now = time.time()
        place = session.place
        turns = tuple(_turn(session, t) for t in chat.turns)
        kept = StoredChat(chat.id, place, now, now, turns)
    if not kept.turns:
        raise LookupError("The chat has no turn yet. Ask a question first.")
    return kept


# What a front end asks before it leaves a chat that no store keeps.
LEAVE_UNKEPT = "This chat is not kept. Leave it?"


def is_unkept(session: Session, chat: Chat) -> bool:
    """Return True when *chat* has a turn that the store does not hold.

    That turn ends with the chat: ``keep_chats`` is off, or a save failed.
    """
    return bool(chat.turns) and for_return(session, chat) is None


def for_return(session: Session, chat: Chat) -> StoredChat | None:
    """Return *chat* from the store, when the store holds each turn of it.

    A front end that leaves the place of *chat* goes on with it later, and
    may say that it is kept. Return None for a chat with no turn, and for
    one that ``is_unkept()`` names. A store that cannot be read holds
    nothing, because this question must not end a window.
    """
    try:
        store = session.chat_store()
        kept = store.load(chat.id) if store is not None else None
    except (OSError, RuntimeError) as exc:
        # RuntimeError: the user has no home directory for the store.
        log.warning("Cannot read the kept chat: %s", exc)
        return None
    if kept is None or not kept.turns:
        return None
    # The store also holds the turns before a chat that goes on.
    own = [(turn.question, said(turn.answer)) for turn in chat.turns]
    last = [(turn.question, turn.said) for turn in kept.turns][-len(own) :]
    return kept if not own or last == own else None


def fork(
    session: Session,
    chat: Chat,
    upto: int | None = None,
    clock: Callable[[], float] = time.time,
) -> StoredChat:
    """Keep the turns 1 to *upto* of *chat* as a new chat, and return it.

    With no *upto*, take every turn. The new chat has a new id, and the
    name of *chat* with "(fork)" after it as its title. A front end goes
    on with it as with any kept chat. Without a store, the new chat
    lives while the front end runs. The new chat began when *chat* began,
    because its turns were answered then, and a window marks a source
    whose file changed after that. It is updated now, so it lists first.
    Raise ``LookupError`` for a chat with no turn, and ``ValueError``
    for a turn the chat does not have.
    """
    kept = current(session, chat)
    count = len(kept.turns)
    upto = count if upto is None else upto
    if not 1 <= upto <= count:
        raise ValueError(f"Give the number of a turn: /fork 1 to /fork {count}.")
    now = clock()
    forked = StoredChat(
        uuid.uuid4().hex,
        kept.place,
        kept.started,
        now,
        kept.turns[:upto],
        forked_title(kept),
    )
    store = session.chat_store()
    if store is not None:
        _saved(store, forked)
    return forked


def forked_title(kept: StoredChat) -> str:
    """Return the title of a fork of *kept*: its name and ``FORK`` once, one line.

    The name is cut so the whole title fits ``TITLE_CHARS``, and a fork of
    a fork keeps one ``FORK``.
    """
    name = " ".join(kept.name.split()).removesuffix(FORK)
    room = TITLE_CHARS - len(FORK)
    if len(name) > room:
        name = name[: room - 1].rstrip() + "…"
    return f"{name}{FORK}"


def title_of(session: Session, chat: Chat) -> str:
    """Return the name of *chat*: the title the store keeps, else its first question.

    Return empty for a chat with no question yet.
    """
    store = session.chat_store()
    kept = store.load(chat.id) if store is not None else None
    if kept is not None and kept.name:
        return kept.name
    return chat.turns[0].question if chat.turns else ""


def resumed(chat: StoredChat) -> str:
    """Return the history of *chat* as a new chat that goes on with it reads it."""
    return "\n\n".join(f"Q: {t.question}\nA: {t.said}" for t in chat.turns)


def kept(session: Session) -> list[StoredChat]:
    """Return the chats kept of the place of *session*, the pinned ones first.

    Within the pinned chats and within the others, the one updated last
    comes first. Leave out a chat with no turn, such as a file written
    by hand: there is nothing in it to show or to go on with.
    """
    store = session.chat_store()
    found = store.chats() if store is not None else []
    own = [c for c in found if c.place == session.place and c.turns]
    # The sort is stable, so each group keeps the order of the store.
    return sorted(own, key=lambda c: not c.pinned)


# What a change of a kept chat says when the session keeps no chat.
NOT_KEPT = "No chat is kept: keep_chats is off."

# What a front end says before it deletes a chat.
DELETE_WARNING = "This deletes the chat from this machine. You cannot undo it."


def _own(session: Session, chat_id: str) -> tuple[Any, StoredChat]:
    """Return the store of *session*, and its kept chat *chat_id* of the place.

    Raise ``ValueError`` when the session keeps no chat, for an id that
    no kept chat of the place has, and for a file that holds a chat of
    another id, which a person wrote or copied by hand.
    """
    store = session.chat_store()
    if store is None:
        raise ValueError(NOT_KEPT)
    chosen = store.load(chat_id)
    if chosen is None or chosen.place != session.place or not chosen.turns:
        raise ValueError(f"No chat {chat_id!r} of this tree is kept.")
    if chosen.id != chat_id:
        raise ValueError(
            f"The file of the chat {chat_id!r} holds the chat {chosen.id!r}. "
            "Correct the id in the file, or remove the file."
        )
    return store, chosen


def pin_chat(session: Session, chat_id: str) -> StoredChat:
    """Pin the kept chat *chat_id*, so it lists first and the store keeps it.

    Keep the time it was updated, so the order of the other chats stays.
    Return the chat as the store holds it now. Raise ``ValueError`` as
    ``_own()`` does, and ``OSError`` when the store cannot write.
    """
    return _pinned(session, chat_id, True)


def unpin_chat(
    session: Session, chat_id: str, clock: Callable[[], float] = time.time
) -> StoredChat:
    """Unpin the kept chat *chat_id*, and make it the chat updated last.

    The store drops a chat past its age or its count as it saves. A chat
    that was pinned for long would go at once, with no question. Updated
    now, it lives for the full age again, and lists first of the chats
    that are not pinned. Raise as ``pin_chat()`` does.
    """
    return _pinned(session, chat_id, False, clock())


def switch_pin(session: Session, chat: StoredChat) -> StoredChat:
    """Unpin *chat* when it is pinned, else pin it. Return it as the store holds it."""
    if chat.pinned:
        return unpin_chat(session, chat.id)
    return pin_chat(session, chat.id)


def _pinned(
    session: Session, chat_id: str, pinned: bool, updated: float | None = None
) -> StoredChat:
    store, chosen = _own(session, chat_id)
    changed = replace(chosen, pinned=pinned)
    if updated is not None:
        changed = replace(changed, updated=updated)
    store.save(changed)
    return changed


def delete_chat(session: Session, chat_id: str) -> StoredChat:
    """Delete the kept chat *chat_id* from the store, and return what it held.

    A front end asks the person first, with ``DELETE_WARNING``, because
    the file goes and nothing brings it back. A turn or a title on its way
    to the chat lands nowhere. Raise ``ValueError`` as ``_own()`` does.
    """
    with _deleting:
        store, chosen = _own(session, chat_id)
        _deleted.add(chat_id)
        store.delete(chat_id)
    return chosen


def last(session: Session) -> StoredChat | None:
    """Return the chat of the place of *session* that was updated last, or None.

    A pinned chat lists first, but a pin does not count here. An unpin
    counts as an update, so ``--continue`` goes on with a chat that was
    unpinned after the last question.
    """
    found = kept(session)
    return max(found, key=lambda c: c.updated) if found else None


def listing(session: Session, chat_id: str = "") -> dict[str, Any]:
    """Return the chats kept of the place of *session*, or one in full, as data.

    With *chat_id*, return that chat with each question, answer, and
    source. Raise ``ValueError`` for an id that no kept chat of the
    place has. A title is the one the rerank model wrote, else the
    first question. A pinned chat lists first.
    """
    found = kept(session)
    if not chat_id:
        return {
            "chats": [
                {
                    "chat": c.id,
                    "title": c.name,
                    "questions": len(c.turns),
                    "started": c.started,
                    "updated": c.updated,
                    "pinned": c.pinned,
                }
                for c in found
            ]
        }
    chosen = next((c for c in found if c.id == chat_id), None)
    if chosen is None:
        raise ValueError(f"No chat {chat_id!r} of this tree is kept.")
    return _data(chosen)


def _data(chosen: StoredChat) -> dict[str, Any]:
    """Return *chosen* in full as data: each question, answer, and source."""
    return {
        "chat": chosen.id,
        "title": chosen.name,
        "started": chosen.started,
        "updated": chosen.updated,
        "pinned": chosen.pinned,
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


# What marks a pinned chat in a line of a list.
PINNED_MARK = "pinned"


def summary(chat: StoredChat) -> str:
    """Return one line that names *chat*: when, how many questions, and its name.

    A pinned chat says so before its name.
    """
    count = len(chat.turns)
    asked = f"{count} question" + ("" if count == 1 else "s")
    mark = f"{PINNED_MARK}  " if chat.pinned else ""
    return f"{_stamp(chat.updated)}  {asked}  {mark}{chat.name}"


def exported(chat: StoredChat, form: str = "md") -> str:
    """Return *chat* as the text of a file, in the *form* ``md`` or ``json``.

    Both hold what a kept chat holds: each question, its answer, and the
    path and lines of each source, and no text of a source. JSON is the
    chat in full as the ``chats`` tool gives it, with its place. Markdown
    puts each turn under a heading of its own, and gives each footnote
    of an answer the number of its turn, so no two turns share one.
    Raise ``ValueError`` for another form.
    """
    if form == "json":
        data = _data(chat) | {"place": chat.place}
        return json.dumps(data, ensure_ascii=False, indent=2) + "\n"
    if form != "md":
        raise ValueError(f"{form} is no form of an export. Use md or json.")
    lines = [
        f"# {chat.name}",
        "",
        f"- Place: {chat.place}",
        f"- Started: {_stamp(chat.started)}",
        f"- Updated: {_stamp(chat.updated)}",
    ]
    for number, turn in enumerate(chat.turns, 1):
        lines += ["", f"## {number}. {turn.question}", ""]
        lines += _lowered(turn.answer, number)
    return "\n".join(lines).rstrip() + "\n"


def _stamp(when: float) -> str:
    return time.strftime("%Y-%m-%d %H:%M", time.localtime(when))


def _lowered(answer: str, number: int) -> list[str]:
    """Return the lines of *answer*, to stand under the heading of turn *number*.

    Drop its first heading, the question, which the turn names. Put each
    other heading one level lower, and mark each footnote with the turn.
    Leave the lines of a fence of code as they are.
    """
    lines = answer.splitlines()
    if lines and lines[0].startswith("# "):
        lines = lines[1:]
        while lines and not lines[0].strip():
            lines = lines[1:]
    found = []
    for line, code in zip(lines, fenced_lines("\n".join(lines)), strict=True):
        if not code:
            line = _HEADING.sub(r"#\1 ", line)
            line = _FOOTNOTE.sub(rf"[^{number}-\1]", line)
        found.append(line)
    return found
