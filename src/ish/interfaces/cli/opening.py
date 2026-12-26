"""Open the places that a program of the terminal goes to: a tree, or the server.

`ish chat`, `ish remote chat`, and `ish -i` build their `Places` here. A
place gets the settings of its own config files, with the options of the
command line over them, as if the person had started ish there.

A client of a server loads only once a person goes to the server. A tree
loads its session only once a person goes to a tree.
"""

from collections.abc import Mapping
from dataclasses import replace
from functools import partial
from pathlib import Path
from typing import Any

from ish.interfaces.places import Opened, Places, Refresh, servers_of
from ish.interfaces.threads import cap_blas_threads
from ish.settings import Settings, index_settings, load_settings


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


def after_a_refresh(settings: Settings, tree: Path) -> Settings:
    """Return the settings to open *tree* with, after a line with ``--refresh``.

    The refresh of the line visited the trees of the line once, before the
    window showed. A window that opens later has to refresh its tree itself.
    Take what decides the index from the config files, as the refresh of the
    line did, so no flag divides the index in another way.
    """
    if not settings.refresh:
        return settings
    return replace(index_settings(settings, tree), refresh=False)


def open_tree(overrides: Mapping[str, Any], chat: bool, path: Path) -> Opened:
    """Return the tree at *path*, open, for the picker or for a *chat*.

    Its refresh reads a stored index alone, so a tree with no index
    opens, and nothing builds one.
    """
    from ish.interfaces.python.api import Ish

    # A program that started on the server has loaded no numpy yet.
    cap_blas_threads()
    settings = after_a_refresh(load_settings(overrides, start=path), path)
    narrowing: dict[str, object] = {}
    if chat:
        settings, narrowing = for_chat_of_a_tree(settings)
    session = Ish(path, settings=settings)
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
