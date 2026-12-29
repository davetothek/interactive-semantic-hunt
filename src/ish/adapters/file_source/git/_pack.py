"""Read the objects of a git pack, in memory.

A pack holds objects one after another, each compressed, and some as a
delta against another object of the pack. A fetch that asks for no thin
pack gets every base it needs inside the pack, so this reader resolves
each delta from the pack alone.
"""

import hashlib
import zlib
from dataclasses import dataclass

from ish.adapters.file_source._requests import TooLarge, megabytes
from ish.adapters.file_source.git import _limits as limits
from ish.application.ports.file_source import FileSourceError

COMMIT, TREE, BLOB, TAG = 1, 2, 3, 4
_OFS_DELTA, _REF_DELTA = 6, 7
_NAMES = {COMMIT: b"commit", TREE: b"tree", BLOB: b"blob", TAG: b"tag"}
# How many bytes of a pack go to the decompressor at one time.
_PIECE_BYTES = 1 << 20
# The most bits of a size. A longer field is no size, and Python would
# make a number as long as the field.
_SIZE_BITS = 63


@dataclass(frozen=True, slots=True)
class GitObject:
    """One object of a pack: its kind, as the constants above, and its content."""

    kind: int
    data: bytes


class Room:
    """What one pack may still take: the bytes it makes, and the work of its deltas."""

    def __init__(self) -> None:
        self._left = limits.PACK_BYTES
        # How many instructions the deltas may still hold.
        self.instructions = limits.DELTA_INSTRUCTIONS

    def take(self, size: int) -> None:
        """Make room for an object of *size* bytes, before any byte of it is made."""
        if size > limits.OBJECT_BYTES:
            raise TooLarge(
                f"The git pack holds an object of {size} bytes, more than the "
                f"{megabytes(limits.OBJECT_BYTES)} that ish reads of one object"
            )
        self._left -= size
        if self._left < 0:
            raise TooLarge(
                f"The objects of the git pack hold more than "
                f"{megabytes(limits.PACK_BYTES)}, the most that ish reads in "
                f"one fetch"
            )


def read_pack(pack: bytes | bytearray) -> dict[str, GitObject]:
    """Return every object of *pack* by its id, with each delta resolved.

    Raise ``FileSourceError`` for a pack that does not read, and
    ``TooLarge`` for one past a limit.
    """
    if pack[:4] != b"PACK" or len(pack) < 12:
        raise FileSourceError("The server sent no git pack")
    version = int.from_bytes(pack[4:8], "big")
    if version not in (2, 3):
        raise FileSourceError(f"The server sent a git pack of version {version}")
    count = int.from_bytes(pack[8:12], "big")
    if count > limits.PACK_OBJECTS:
        raise TooLarge(
            f"The git pack holds {count} objects, more than the "
            f"{limits.PACK_OBJECTS} that ish reads in one fetch"
        )
    room = Room()
    made: list[tuple[int, GitObject]] = []
    # The deltas on each base, by the offset or the id of the base, each
    # with its own offset. A base finds its deltas here, so the time stays
    # linear for any order of the pack.
    deltas: dict[int | str, list[tuple[int, bytes]]] = {}
    offset = 12
    for _ in range(count):
        start = offset
        kind, size, offset = _header(pack, offset)
        room.take(size)
        base: int | str | None = None
        if kind == _OFS_DELTA:
            distance, offset = _distance(pack, offset)
            base = start - distance
        elif kind == _REF_DELTA:
            base = pack[offset : offset + 20].hex()
            offset += 20
        data, offset = _inflate(pack, offset, size)
        if base is None:
            made.append((start, GitObject(kind, data)))
        else:
            deltas.setdefault(base, []).append((start, data))

    objects: dict[str, GitObject] = {}
    # The list grows while the loop reads it: an object that a delta makes
    # can be the base of another delta.
    for start, found in made:
        oid = object_id(found)
        objects[oid] = found
        for at, delta in [*deltas.pop(start, ()), *deltas.pop(oid, ())]:
            room.take(_made_size(delta))
            data = apply_delta(found.data, delta, room)
            made.append((at, GitObject(found.kind, data)))
    if deltas:
        raise FileSourceError("The git pack holds a delta whose base it lacks")
    return objects


def object_id(made: GitObject) -> str:
    """Return the id git gives *made*: the SHA-1 of its kind, size, and content."""
    head = _NAMES[made.kind] + b" " + str(len(made.data)).encode() + b"\0"
    return hashlib.sha1(head + made.data, usedforsecurity=False).hexdigest()


def _header(pack: bytes | bytearray, offset: int) -> tuple[int, int, int]:
    """Return the kind and the size of the object at *offset*, and where it goes on."""
    byte = _byte(pack, offset)
    kind = (byte >> 4) & 7
    size, shift = byte & 0x0F, 4
    offset += 1
    while byte & 0x80:
        byte = _byte(pack, offset)
        offset += 1
        size = _grown(size, byte, shift)
        shift += 7
    if kind not in (COMMIT, TREE, BLOB, TAG, _OFS_DELTA, _REF_DELTA):
        raise FileSourceError(f"The git pack holds an object of kind {kind}")
    return kind, size, offset


def _grown(size: int, byte: int, shift: int) -> int:
    """Return *size* with the seven bits of *byte* added at *shift*."""
    if shift > _SIZE_BITS:
        raise FileSourceError("The git pack holds a size of more than 63 bits")
    return size | (byte & 0x7F) << shift


def _distance(pack: bytes | bytearray, offset: int) -> tuple[int, int]:
    """Return how far back the base of an offset delta starts."""
    byte = _byte(pack, offset)
    offset += 1
    distance = byte & 0x7F
    while byte & 0x80:
        if distance > offset:
            raise FileSourceError("A git delta names a base before the pack")
        byte = _byte(pack, offset)
        offset += 1
        distance = ((distance + 1) << 7) | (byte & 0x7F)
    return distance, offset


def _inflate(pack: bytes | bytearray, offset: int, size: int) -> tuple[bytes, int]:
    """Return the *size* bytes compressed at *offset*, and where the next object starts.

    Stop at the first byte past *size*, so the content never takes more
    memory than the header of the object declares.
    """
    stream = zlib.decompressobj()
    parts: list[bytes] = []
    left = size
    while not stream.eof:
        # Most objects end within their own size, so a small object copies
        # few bytes of the objects after it.
        piece = pack[offset : offset + min(size + 64, _PIECE_BYTES)]
        if not piece:
            raise FileSourceError("The git pack ends inside an object")
        offset += len(piece)
        try:
            part = stream.decompress(piece, left + 1)
        except zlib.error as exc:
            raise FileSourceError(f"The git pack is damaged: {exc}") from exc
        left -= len(part)
        if left < 0:
            raise FileSourceError(
                f"The git pack holds an object larger than the {size} bytes it declares"
            )
        parts.append(part)
    if left:
        raise FileSourceError(
            f"The git pack holds an object smaller than the {size} bytes it declares"
        )
    return b"".join(parts), offset - len(stream.unused_data)


def _byte(pack: bytes | bytearray, offset: int) -> int:
    if offset >= len(pack):
        raise FileSourceError("The git pack ends inside a header")
    return pack[offset]


def apply_delta(base: bytes, delta: bytes, room: Room) -> bytes:
    """Return the object that *delta* makes from *base*.

    A delta names the size of its base and of its result, then copies
    ranges of the base and inserts new bytes. Stop once the object is
    larger than the delta says. Take each instruction out of *room*, and
    raise ``TooLarge`` when it has none left.
    """
    size, offset = _size(delta, 0)
    if size != len(base):
        raise FileSourceError("A git delta names a base of another size")
    size, offset = _size(delta, offset)
    out = bytearray()
    left = room.instructions
    while offset < len(delta) and len(out) <= size:
        if not left:
            raise TooLarge(
                f"The deltas of the git pack hold more than "
                f"{limits.DELTA_INSTRUCTIONS} instructions, the most that ish reads "
                f"in one fetch"
            )
        left -= 1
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
    room.instructions = left
    if len(out) != size:
        raise FileSourceError("A git delta makes an object of another size")
    return bytes(out)


def _made_size(delta: bytes) -> int:
    """Return the size of the object that *delta* says it makes."""
    _base, offset = _size(delta, 0)
    return _size(delta, offset)[0]


def _size(delta: bytes, offset: int) -> tuple[int, int]:
    """Return a size written seven bits a byte, and where the next field starts."""
    size = shift = 0
    while True:
        if offset >= len(delta):
            raise FileSourceError("A git delta ends inside its header")
        byte = delta[offset]
        offset += 1
        size = _grown(size, byte, shift)
        shift += 7
        if not byte & 0x80:
            return size, offset
