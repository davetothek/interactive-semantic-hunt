"""Open the places that a program of the terminal goes to: a tree, or the server.

`ish chat`, `ish remote chat`, and `ish -i` build their `Places` here. A
place gets the settings of its own config files, with the options of the
command line over them, as if the person had started ish there.

A client of a server loads only once a person goes to the server. A tree
loads its session only once a person goes to a tree.
"""

from collections.abc import Mapping, Sequence
from dataclasses import replace
from functools import partial
from pathlib import Path
from typing import Any, cast

from ish.application.filters import parse_query
from ish.interfaces.conversation import taken
from ish.interfaces.places import Opened, Places, Refresh, servers_of
from ish.interfaces.threads import cap_blas_threads
from ish.settings import Settings, load_settings


def for_chat(settings: Settings) -> Settings:
    """Return *settings* with the prompt cache and the compaction of a chat.

    A person reads a reply before the next question, which can come
    more than 5 minutes later. A chat keeps one session until it ends,
    and claude summarizes it when it grows past ``chat_autocompact``.
    """
    return replace(
        settings,
        prompt_cache=settings.chat_prompt_cache,
        autocompact=settings.chat_autocompact,
    )


def for_chat_of_a_tree(settings: Settings) -> tuple[Settings, dict[str, object]]:
    """Return *settings* for the chat of a tree, and the filters it starts with.

    A type, a label, or a path of the settings would filter every search
    of the session, and no command of the chat could clear it. They
    start as filters of the chat instead, which its commands change and
    its prompt or window names.
    """
    narrowing: dict[str, object] = {
        "type": list(settings.type),
        "label": list(settings.label),
        "under": settings.under,
    }
    return replace(for_chat(settings), type=(), label=(), under=""), narrowing


def turn_to_chat(opened: Opened) -> None:
    """Make the filters that the settings of a tree hold filters of its next chat."""
    session = opened.session
    if opened.place.host is not None or not _filters(session.settings):
        return
    session.settings, opened.narrowing = for_chat_of_a_tree(session.settings)


def turn_to_search(opened: Opened) -> None:
    """Give the filters that a chat of a tree starts with back to the settings.

    The picker takes them from there. It asks a server with those of the query alone.
    """
    given = {name: opened.narrowing.get(name) for name in ("type", "label", "under")}
    if opened.place.host is not None or not any(given.values()):
        return
    held: dict[str, Any] = {
        name: str(value or "")
        if name == "under"
        else tuple(cast(Sequence[str], value or ()))
        for name, value in given.items()
    }
    opened.session.settings = replace(opened.session.settings, **held)


def query_of(opened: Opened) -> str:
    """Return the filters that the line gives a server, as the start of a query.

    A picker sends a server the filters of its query alone. A tree has those of the
    line in its settings, so return nothing for it, and for filters that a query
    cannot hold, such as a folder with a space in its name.
    """
    if opened.place.host is None:
        return ""
    chosen, rest = taken(opened.narrowing)
    given = replace(chosen, lang=tuple(cast(Sequence[str], rest.get("lang") or ())))
    words = given.words()
    return f"{words} " if words and parse_query(words) == ("", given) else ""


def _filters(settings: Settings) -> bool:
    """Return True when *settings* narrow each search by a type, a label, or a path."""
    return bool(settings.type or settings.label or settings.under)


def open_tree(overrides: Mapping[str, Any], chat: bool, path: Path) -> Opened:
    """Return the tree at *path*, open, for the picker or for a *chat*.

    Its refresh reads a stored index alone, so a tree with no index
    opens, and nothing builds one.
    """
    from ish.interfaces.python.api import Ish

    # A program that started on the server has loaded no numpy yet.
    cap_blas_threads()
    settings = load_settings(overrides, start=path)
    narrowing: dict[str, object] = {}
    if chat:
        settings, narrowing = for_chat_of_a_tree(settings)
    session = Ish(path, settings=settings, flags=overrides)
    return Opened(session, narrowing, Refresh(session))


def open_server(overrides: Mapping[str, Any], chat: bool, url: str) -> Opened:
    """Return the client of the server at *url*, for the picker or for a *chat*.

    A filter of the configuration of this machine is for a tree of this
    machine, so none goes to the server. Raise what the client says of a
    server that it cannot ask, such as a login that is missing.
    """
    from ish.interfaces.python.remote import RemoteIsh

    settings = load_settings({**overrides, "remote": url}, start=Path.cwd())
    return Opened(RemoteIsh(for_chat(settings) if chat else settings))


def places(
    shown: Opened, settings: Settings, overrides: Mapping[str, Any], *, chat: bool
) -> Places:
    """Return what a program has open: *shown*, and how each other place opens.

    *settings* names the servers. *overrides* are the options of the
    command line, which hold in each place.
    """
    from ish import bootstrap

    # The first call keeps the version of this program, before an update changes it
    # on the disk. A tree then asks for a daemon of the version that runs here.
    bootstrap.build_daemon(settings).close()

    return Places(
        shown,
        open_tree=partial(open_tree, overrides, chat),
        open_server=partial(open_server, overrides, chat),
        remote=settings.remote,
        servers=servers_of(settings),
        signed_in=lambda url: bootstrap.build_login(
            replace(settings, remote=url)
        ).signed_in(),
    )
