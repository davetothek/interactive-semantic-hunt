"""Read the ``remotes`` option: the servers of ``ish remote`` by name.

Each entry gives a name to the URL of a server. The option ``remote``
chooses the server that a program reads: a URL, or a name of ``remotes``.
With no ``remote``, the only server is the one to read. With several, a
person names the server on each line, so no line reads a server that
nobody chose.
"""

import re
from collections.abc import Sequence
from dataclasses import dataclass

from ish.domain.address import quoted_entry

OPTION = "remotes"
SEPARATOR = "="

_NAME = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.-]*")

# The words that a name cannot be: the commands of `ish remote`, which
# stand where the name does, and the values of the `source` argument of
# an MCP tool, which takes a name too.
RESERVED = frozenset(
    "search ask mcp login logout chat list auto here server local remote".split()
)

_NONE = "No server is set. Set remote in the config file of the user, or ISH_REMOTE."


@dataclass(frozen=True, slots=True)
class NamedServer:
    """One server: its URL, and its name, or "" for a URL that has none."""

    url: str
    name: str = ""


def parse_servers(entries: Sequence[str]) -> tuple[NamedServer, ...]:
    """Return one server for each ``NAME=URL``, in the order of *entries*.

    Raise ``ValueError`` that names the option for an entry with no usable
    name, a URL that is not http or https, and two entries with one name or
    one URL.
    The error shows no password.
    """
    parsed: list[NamedServer] = []
    for number, entry in enumerate(entries, start=1):
        name, _separator, url = (part.strip() for part in entry.partition(SEPARATOR))
        if not _NAME.fullmatch(name) or name in RESERVED:
            raise ValueError(
                f"The {OPTION!r} option has an entry with no usable name, "
                f"number {number}{quoted_entry(entry)}. "
                f"Write it as 'NAME{SEPARATOR}URL'. A name holds letters, digits, "
                f"'_', '.', and '-', and is none of {', '.join(sorted(RESERVED))}."
            )
        if not url.startswith(("http://", "https://")):
            raise ValueError(
                f"The {OPTION!r} option entry {name!r} has no URL that starts "
                f"with http:// or https://."
            )
        for other in parsed:
            # Two names that differ in a sign or in case alone would share
            # the environment variable of a token.
            if _variable_part(other.name) == _variable_part(name):
                raise ValueError(
                    f"The {OPTION!r} option has two names that read as one: "
                    f"{other.name!r} and {name!r}."
                )
            if other.url == url:
                raise ValueError(
                    f"The {OPTION!r} option gives one URL two names: "
                    f"{other.name!r} and {name!r}."
                )
        parsed.append(NamedServer(url, name))
    return tuple(parsed)


def servers(remote: str, entries: Sequence[str]) -> tuple[NamedServer, ...]:
    """Return each server that a person can choose, once.

    They are the servers of *entries*, then the URL in *remote* when no
    entry names it.
    """
    named = parse_servers(entries)
    if "://" in remote and all(server.url != remote for server in named):
        return (*named, NamedServer(remote))
    return named


def chosen(remote: str, entries: Sequence[str]) -> str:
    """Return the URL of the server that *remote* chooses, or "" for none.

    A name of *entries* gives its URL. An empty *remote* gives the only
    server of *entries*. Every other *remote* comes back as it is, so the
    client of the server says what is wrong with it.
    """
    named = parse_servers(entries)
    if not remote and len(named) == 1:
        return named[0].url
    return next((server.url for server in named if server.name == remote), remote)


def name_of(remote: str, entries: Sequence[str]) -> str:
    """Return the name of the server at *remote*, or "" when it has none."""
    named = parse_servers(entries)
    return next((server.name for server in named if server.url == remote), "")


def problem(remote: str, entries: Sequence[str]) -> str:
    """Return why *remote* chooses no server, for a person, or "" when it does.

    An unknown name is a problem only beside servers with names. Without
    them, *remote* can only be a URL, and the client judges it.
    """
    names = ", ".join(server.name for server in parse_servers(entries))
    if not remote:
        return f"Several servers are set. Name one of: {names}." if names else _NONE
    if names and "://" not in remote:
        return f"No server has the name {remote!r}. Name one of: {names}."
    return ""


def token_variable(base: str, name: str) -> str:
    """Return the environment variable that holds the token of the server *name*.

    It is *base* for a server with no name. A server with a name has a
    variable of its own, so the token of one server never reaches another.
    """
    return f"{base}_{_variable_part(name)}" if name else base


def login_line(name: str) -> str:
    """Return the command that signs this machine in to the server *name*."""
    return f"ish remote login --url {name}" if name else "ish remote login"


def _variable_part(name: str) -> str:
    """Return *name* as the end of the name of an environment variable."""
    return re.sub(r"[^A-Za-z0-9]", "_", name).upper()
