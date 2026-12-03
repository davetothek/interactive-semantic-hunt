"""Read the objects of a git pack, in memory.

A pack holds objects one after another, each compressed, and some as a
delta against another object of the pack. A fetch that asks for no thin
pack gets every base it needs inside the pack, so this reader resolves
each delta from the pack alone.
"""

import hashlib
import zlib
from dataclasses import dataclass

from ish.application.ports.file_source import FileSourceError

COMMIT, TREE, BLOB, TAG = 1, 2, 3, 4
_OFS_DELTA, _REF_DELTA = 6, 7
_NAMES = {COMMIT: b"commit", TREE: b"tree", BLOB: b"blob", TAG: b"tag"}


@dataclass(frozen=True, slots=True)
class GitObject:
    """One object of a pack: its kind, as the constants above, and its content."""

    kind: int
    data: bytes


def read_pack(pack: bytes) -> dict[str, GitObject]:
    """Return every object of *pack* by its id, with each delta resolved.

    Raise ``FileSourceError`` for a pack that does not read.
    """
    if pack[:4] != b"PACK" or len(pack) < 12:
        raise FileSourceError("The server sent no git pack")
    version = int.from_bytes(pack[4:8], "big")
    if version not in (2, 3):
        raise FileSourceError(f"The server sent a git pack of version {version}")
    count = int.from_bytes(pack[8:12], "big")
    entries: dict[int, tuple[int, bytes, int | str | None]] = {}
    offset = 12
    for _ in range(count):
        start = offset
        kind, offset = _header(pack, offset)
        base: int | str | None = None
        if kind == _OFS_DELTA:
            distance, offset = _distance(pack, offset)
            base = start - distance
        elif kind == _REF_DELTA:
            base = pack[offset : offset + 20].hex()
            offset += 20
        data, offset = _inflate(pack, offset)
        entries[start] = (kind, data, base)

    objects: dict[str, GitObject] = {}
    by_offset: dict[int, GitObject] = {}
    pending = list(entries)
    while pending:
        waiting = []
        for start in pending:
            kind, data, base = entries[start]
            if base is None:
                made = GitObject(kind, data)
            else:
                found = by_offset.get(base) if isinstance(base, int) else None
                if isinstance(base, str):
                    found = objects.get(base)
                if found is None:
                    waiting.append(start)
                    continue
                made = GitObject(found.kind, apply_delta(found.data, data))
            by_offset[start] = made
            objects[object_id(made)] = made
        if len(waiting) == len(pending):
            raise FileSourceError("The git pack holds a delta whose base it lacks")
        pending = waiting
    return objects


def object_id(made: GitObject) -> str:
    """Return the id git gives *made*: the SHA-1 of its kind, size, and content."""
    head = _NAMES[made.kind] + b" " + str(len(made.data)).encode() + b"\0"
    return hashlib.sha1(head + made.data, usedforsecurity=False).hexdigest()


def _header(pack: bytes, offset: int) -> tuple[int, int]:
    """Return the kind of the object at *offset* and where its body starts."""
    byte = _byte(pack, offset)
    kind = (byte >> 4) & 7
    offset += 1
    while byte & 0x80:
        byte = _byte(pack, offset)
        offset += 1
    if kind not in (COMMIT, TREE, BLOB, TAG, _OFS_DELTA, _REF_DELTA):
        raise FileSourceError(f"The git pack holds an object of kind {kind}")
    return kind, offset


def _distance(pack: bytes, offset: int) -> tuple[int, int]:
    """Return how far back the base of an offset delta starts."""
    byte = _byte(pack, offset)
    offset += 1
    distance = byte & 0x7F
    while byte & 0x80:
        byte = _byte(pack, offset)
        offset += 1
        distance = ((distance + 1) << 7) | (byte & 0x7F)
    return distance, offset


def _inflate(pack: bytes, offset: int) -> tuple[bytes, int]:
    """Return the content compressed at *offset*, and where the next object starts."""
    stream = zlib.decompressobj()
    try:
        data = stream.decompress(pack[offset:])
    except zlib.error as exc:
        raise FileSourceError(f"The git pack is damaged: {exc}") from exc
    if not stream.eof:
        raise FileSourceError("The git pack ends inside an object")
    return data, len(pack) - len(stream.unused_data)


def _byte(pack: bytes, offset: int) -> int:
    if offset >= len(pack):
        raise FileSourceError("The git pack ends inside a header")
    return pack[offset]


def apply_delta(base: bytes, delta: bytes) -> bytes:
    """Return the object that *delta* makes from *base*.

    A delta names the size of its base and of its result, then copies
    ranges of the base and inserts new bytes.
    """
    size, offset = _size(delta, 0)
    if size != len(base):
        raise FileSourceError("A git delta names a base of another size")
    size, offset = _size(delta, offset)
    out = bytearray()
    while offset < len(delta):
        op = delta[offset]
        offset += 1
        if op & 0x80:
            start = length = 0
            for bit in range(7):
                if op & (1 << bit):
                    if offset >= len(delta):
                        raise FileSourceError("A git delta ends inside a copy")
                    value = delta[offset] << (8 * (bit % 4 if bit < 4 else bit - 4))
                    if bit < 4:
                        start |= value
                    else:
                        length |= value
                    offset += 1
            length = length or 0x10000
            if start + length > len(base):
                raise FileSourceError("A git delta copies past the end of its base")
            out += base[start : start + length]
        elif op:
            out += delta[offset : offset + op]
            offset += op
        else:
            raise FileSourceError("A git delta holds an instruction of 0")
    if len(out) != size:
        raise FileSourceError("A git delta makes an object of another size")
    return bytes(out)


def _size(delta: bytes, offset: int) -> tuple[int, int]:
    """Return a size written seven bits a byte, and where the next field starts."""
    size = shift = 0
    while True:
        if offset >= len(delta):
            raise FileSourceError("A git delta ends inside its header")
        byte = delta[offset]
        offset += 1
        size |= (byte & 0x7F) << shift
        shift += 7
        if not byte & 0x80:
            return size, offset
