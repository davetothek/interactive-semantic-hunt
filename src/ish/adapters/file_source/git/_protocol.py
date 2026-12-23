"""Speak version 2 of the git protocol: the lines, the commands, and the answers.

A message is a run of pkt-lines. Each line starts with its length in
four hex digits, the four included. ``0000`` ends a message and ``0001``
ends the arguments of a command. A pack arrives in the lines of its
section, each led by a band byte: 1 for data, 2 for progress, and 3 for
an error.
"""

import re
from collections.abc import Iterator, Sequence

from ish.application.ports.file_source import FileSourceError
from ish.domain.address import words_of

FLUSH = b"0000"
DELIM = b"0001"

_LENGTH = re.compile(rb"[0-9a-fA-F]{4}")


def pkt(line: str) -> bytes:
    """Return *line* as one pkt-line, with the newline git expects."""
    data = (line + "\n").encode()
    return f"{len(data) + 4:04x}".encode() + data


def lines(message: bytes) -> Iterator[bytes | None]:
    """Yield each line of *message*. Yield None for each flush or delimiter."""
    offset = 0
    while offset < len(message):
        head = message[offset : offset + 4]
        if not _LENGTH.fullmatch(head):
            raise FileSourceError("The server sent a line that is not a pkt-line")
        length = int(head, 16)
        if length < 4:
            yield None
            offset += 4
            continue
        if offset + length > len(message):
            raise FileSourceError("The server sent a message that ends inside a line")
        yield message[offset + 4 : offset + length]
        offset += length


def text(line: bytes) -> str:
    """Return a line of text without its newline."""
    return line.decode("utf-8", "replace").rstrip("\n")


def capabilities(advertised: bytes) -> dict[str, str]:
    """Return what a server can do, from its answer to ``info/refs``.

    Raise ``FileSourceError`` for a server that does not speak version 2.
    A server over HTTP may first name the service, then flush.
    """
    found = [text(line) for line in lines(advertised) if line is not None]
    if found and found[0].startswith("# service="):
        found = found[1:]
    if not found or found[0] != "version 2":
        raise FileSourceError("The server does not speak version 2 of the git protocol")
    offered: dict[str, str] = {}
    for line in found[1:]:
        name, _, value = line.partition("=")
        offered[name] = value
    return offered


def command(name: str, arguments: Sequence[str]) -> bytes:
    """Return the request body of one command and its arguments."""
    head = pkt(f"command={name}") + pkt("object-format=sha1")
    return head + DELIM + b"".join(pkt(a) for a in arguments) + FLUSH


def refs(answer: bytes) -> dict[str, tuple[str, str | None]]:
    """Return each ref of an ``ls-refs`` answer, with its id and the id it peels to.

    A symbolic ref, such as HEAD, has the id of its target.
    """
    found: dict[str, tuple[str, str | None]] = {}
    for line in lines(answer):
        if line is None:
            continue
        oid, _, rest = text(line).partition(" ")
        name, *attributes = rest.split(" ")
        peeled = None
        for attribute in attributes:
            if attribute.startswith("peeled:"):
                peeled = attribute.removeprefix("peeled:")
        found[name] = (oid, peeled)
    return found


def pack_of(answer: bytes) -> bytearray:
    """Return the pack of a ``fetch`` answer, from the data band of its section.

    A pack can be as long as a fetch may be. Return the bytes as they were
    joined, because a copy of them adds the size of the pack once more.
    Raise ``FileSourceError`` with the words of the server when it sends
    an error, or when the answer holds no pack.
    """
    pack = bytearray()
    section = ""
    seen = False
    for line in lines(answer):
        if line is None:
            continue
        if section != "packfile":
            name = text(line)
            if name.startswith("ERR "):
                raise FileSourceError(
                    f"The server refused the fetch: {words_of(name[4:])}"
                )
            if name in ("shallow-info", "acknowledgments", "wanted-refs", "packfile"):
                section = name
                seen = seen or name == "packfile"
            continue
        if not line:
            raise FileSourceError("The server sent a line of a pack with no band")
        band, data = line[0], line[1:]
        if band == 1:
            pack += data
        elif band == 3:
            raise FileSourceError(
                f"The server stopped the fetch: {words_of(text(data))}"
            )
    if not seen:
        raise FileSourceError("The server sent no pack")
    return pack
