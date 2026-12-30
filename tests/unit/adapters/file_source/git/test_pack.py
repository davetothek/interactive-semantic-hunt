"""Test the pack reader against packs git writes and packs a test writes."""

import contextlib
import hashlib
import subprocess
import tracemalloc
import zlib
from pathlib import Path

import pytest

from ish.adapters.file_source._requests import TooLarge
from ish.adapters.file_source.git import _limits as limits
from ish.adapters.file_source.git._pack import (
    BLOB,
    COMMIT,
    TREE,
    GitObject,
    Room,
    apply_delta,
    object_id,
    read_pack,
)
from ish.application.ports.file_source import FileSourceError
from tests.unit.adapters.file_source.git.local_server import Repository
from tests.unit.adapters.file_source.mutations import mutations

OFS_DELTA, REF_DELTA = 6, 7


def header(kind: int, size: int) -> bytes:
    """Return the header of one pack entry: its kind and its size."""
    out = bytearray([(kind << 4) | (size & 0x0F)])
    size >>= 4
    while size:
        out[-1] |= 0x80
        out.append(size & 0x7F)
        size >>= 7
    return bytes(out)


def size_field(size: int) -> bytes:
    """Return a size of a delta header, seven bits a byte."""
    out = bytearray()
    while True:
        byte, size = size & 0x7F, size >> 7
        out.append(byte | (0x80 if size else 0))
        if not size:
            return bytes(out)


def distance_field(distance: int) -> bytes:
    """Return how far back an offset delta finds its base, as git writes it."""
    out = bytearray([distance & 0x7F])
    distance >>= 7
    while distance:
        distance -= 1
        out.insert(0, 0x80 | (distance & 0x7F))
        distance >>= 7
    return bytes(out)


def entry(kind: int, data: bytes, prefix: bytes = b"") -> bytes:
    """Return one pack entry of *kind*: header, base field, and compressed data."""
    return header(kind, len(data)) + prefix + zlib.compress(data)


def pack_of_entries(entries: list[bytes], version: int = 2) -> bytes:
    """Return a pack of the entries, with its header and its checksum."""
    head = b"PACK" + version.to_bytes(4, "big") + len(entries).to_bytes(4, "big")
    body = head + b"".join(entries)
    return body + hashlib.sha1(body, usedforsecurity=False).digest()


def pack_of_objects(objects: list[tuple[int, bytes]]) -> bytes:
    """Return a pack that holds each object whole."""
    return pack_of_entries([entry(kind, data) for kind, data in objects])


def raw_entry(raw: bytes) -> bytes:
    """Return a pack of one entry of *raw* bytes, with no checksum."""
    return b"PACK" + (2).to_bytes(4, "big") + (1).to_bytes(4, "big") + raw


def delta(base: bytes, result_size: int, ops: bytes) -> bytes:
    """Return a delta from *base* to an object of *result_size* by *ops*."""
    return size_field(len(base)) + size_field(result_size) + ops


def applied(base: bytes, change: bytes) -> bytes:
    """Return what *change* makes of *base*, as the only delta of a pack."""
    return apply_delta(base, change, Room())


def blob_id(data: bytes) -> str:
    return object_id(GitObject(BLOB, data))


def noise(size: int) -> bytes:
    """Return *size* bytes that do not compress, the same on every run."""
    out = bytearray()
    seed = b"ish"
    while len(out) < size:
        seed = hashlib.sha256(seed).digest()
        out += seed
    return bytes(out[:size])


class TestPacksOfGit:
    """Verify every object of a pack that git writes reads back as git stores it."""

    @pytest.fixture()
    def repository(self, tmp_path: Path) -> Repository:
        made = Repository(tmp_path / "repo")
        text = "".join(f"line {n} of a file long enough to delta\n" for n in range(400))
        made.write("big.txt", text)
        made.write("docs/small.md", "# Small\n")
        made.commit("one")
        made.write("big.txt", text.replace("line 200 ", "line two hundred "))
        made.commit("two")
        return made

    def pack(self, repository: Repository, *options: str) -> bytes:
        return subprocess.run(
            ["git", "pack-objects", "--stdout", "--revs", *options],
            cwd=repository.path,
            input=b"HEAD\n",
            capture_output=True,
            check=True,
        ).stdout

    @pytest.mark.parametrize("options", [(), ("--delta-base-offset",)])
    def test_each_object_reads_as_git_stores_it(self, repository, options) -> None:
        pack = self.pack(repository, *options)
        objects = read_pack(pack)
        listed = repository.git("rev-list", "--objects", "HEAD").splitlines()
        ids = {line.split()[0] for line in listed}
        assert set(objects) == ids
        for oid, made in objects.items():
            kind = repository.git("cat-file", "-t", oid)
            assert {"commit": COMMIT, "tree": TREE, "blob": BLOB}[kind] == made.kind
            stored = subprocess.run(
                ["git", "cat-file", kind, oid],
                cwd=repository.path,
                capture_output=True,
                check=True,
            ).stdout
            assert made.data == stored

    def test_the_pack_holds_a_delta(self, repository) -> None:
        pack = self.pack(repository, "--delta-base-offset")
        path = repository.path / "probe.pack"
        path.write_bytes(pack)
        repository.git("index-pack", str(path))
        shown = repository.git("verify-pack", "-v", str(path.with_suffix(".idx")))
        assert "chain length = 1" in shown


class TestDeltas:
    """Verify a delta entry resolves from its base, by offset or by id."""

    def test_an_offset_delta_far_from_its_base(self) -> None:
        base = noise(300)
        ops = bytes([0x91, 0x00, 0x10]) + bytes([3]) + b"end"
        first = entry(BLOB, base)
        change = delta(base, 19, ops)
        second = entry(OFS_DELTA, change, distance_field(len(first)))
        assert len(first) > 0x80
        objects = read_pack(pack_of_entries([first, second]))
        assert objects[blob_id(base[:16] + b"end")].data == base[:16] + b"end"

    def test_a_ref_delta_before_its_base(self) -> None:
        base = b"0123456789"
        change = delta(base, 7, bytes([0x90, 4]) + bytes([3]) + b"abc")
        first = entry(REF_DELTA, change, bytes.fromhex(blob_id(base)))
        objects = read_pack(pack_of_entries([first, entry(BLOB, base)]))
        assert objects[blob_id(b"0123abc")].kind == BLOB

    def test_a_delta_whose_base_is_absent_fails(self) -> None:
        change = delta(b"x", 1, bytes([1]) + b"y")
        lost = entry(REF_DELTA, change, bytes(20))
        with pytest.raises(FileSourceError, match="whose base it lacks"):
            read_pack(pack_of_entries([lost]))

    def test_a_copy_with_no_length_copies_65536_bytes(self) -> None:
        base = bytes(range(256)) * 256
        assert applied(base, delta(base, 0x10000, bytes([0x80]))) == base


class TestBrokenPacks:
    """Verify a pack that does not read fails with a source error."""

    @pytest.mark.parametrize(
        ("pack", "words"),
        [
            (b"NOPE" + bytes(8), "sent no git pack"),
            (b"PACK", "sent no git pack"),
            (pack_of_entries([], version=4), "of version 4"),
            (pack_of_entries([entry(5, b"x")]), "of kind 5"),
            (raw_entry(bytes([0x9F])), "inside a header"),
            (pack_of_entries([header(BLOB, 3) + b"not zlib"]), "is damaged"),
            (
                raw_entry(header(BLOB, 300) + zlib.compress(noise(300))[:40]),
                "ends inside an object",
            ),
        ],
    )
    def test_the_pack_fails(self, pack, words) -> None:
        with pytest.raises(FileSourceError, match=words):
            read_pack(pack)

    @pytest.mark.parametrize(
        ("base", "change", "words"),
        [
            (b"ab", size_field(3) + size_field(1) + bytes([1]) + b"x", "another size"),
            (b"ab", size_field(2) + size_field(1) + bytes([0x91, 0]), "inside a copy"),
            (b"ab", size_field(2) + size_field(4) + bytes([0x90, 4]), "past the end"),
            (b"ab", size_field(2) + size_field(1) + bytes([0]), "instruction of 0"),
            (b"ab", size_field(2) + size_field(5) + bytes([1]) + b"x", "another size"),
            (b"ab", bytes([0x82]), "inside its header"),
        ],
    )
    def test_the_delta_fails(self, base, change, words) -> None:
        with pytest.raises(FileSourceError, match=words):
            applied(base, change)


class TestMutatedPacks:
    """Verify a damaged pack or delta raises no error of another kind."""

    BASE = bytes(range(256)) * 4

    def test_a_mutated_pack(self) -> None:
        change = delta(self.BASE, 12, b"\x90\x08" + b"\x04new\n")
        first = entry(BLOB, self.BASE)
        whole = pack_of_entries(
            [
                first,
                entry(OFS_DELTA, change, distance_field(len(first))),
                entry(REF_DELTA, change, bytes.fromhex(blob_id(self.BASE))),
            ]
        )
        assert blob_id(self.BASE[:8] + b"new\n") in read_pack(whole)
        for pack in mutations(whole, 3000):
            with contextlib.suppress(FileSourceError):
                read_pack(pack)

    def test_a_mutated_delta(self) -> None:
        whole = delta(self.BASE, 312, b"\xb3\x10\x01\x2c\x01" + b"\x0c" + b"x" * 12)
        assert len(applied(self.BASE, whole)) == 312
        for change in mutations(whole, 3000):
            with contextlib.suppress(FileSourceError):
                applied(self.BASE, change)


def peak_of(run) -> int:
    """Return the most memory that *run* holds, which must fail as the source."""
    tracemalloc.start()
    try:
        with pytest.raises(FileSourceError):
            run()
        return tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()


class TestAPackThatExpands:
    """A small pack could expand to gigabytes, and a chain of deltas to more.

    The header of each object declares its size, so the reader checks the
    size against the limits before it makes a byte, and stops at the
    first byte past the size.
    """

    def test_an_object_larger_than_it_declares_stops_early(self) -> None:
        raw = zlib.compress(bytes(64 * 2**20))
        pack = pack_of_entries([header(BLOB, 10) + raw])
        with pytest.raises(FileSourceError, match="larger than the 10 bytes"):
            read_pack(pack)
        assert peak_of(lambda: read_pack(pack)) < 2**20

    def test_an_object_smaller_than_it_declares_fails(self) -> None:
        pack = pack_of_entries([header(BLOB, 10) + zlib.compress(b"short")])
        with pytest.raises(FileSourceError, match="smaller than the 10 bytes"):
            read_pack(pack)

    def test_an_object_past_the_limit_fails_before_it_is_made(self) -> None:
        size = limits.OBJECT_BYTES + 1
        pack = pack_of_entries([header(BLOB, size) + zlib.compress(b"x")])
        with pytest.raises(TooLarge) as caught:
            read_pack(pack)
        assert str(caught.value) == (
            f"The git pack holds an object of {size} bytes, more than the 512 MB "
            f"that ish reads of one object"
        )

    def test_the_objects_of_one_pack_share_a_limit(self, monkeypatch) -> None:
        monkeypatch.setattr(limits, "PACK_BYTES", 2**20)
        half = bytes(2**19)
        assert len(read_pack(pack_of_objects([(BLOB, half), (BLOB, half)]))) == 1
        with pytest.raises(TooLarge, match="hold more than 1 MB, the most"):
            read_pack(pack_of_objects([(BLOB, half), (BLOB, half), (BLOB, b"x")]))

    def test_a_chain_of_deltas_shares_the_limit(self, monkeypatch) -> None:
        """Each delta of this chain makes an object twice as large as its base."""
        monkeypatch.setattr(limits, "PACK_BYTES", 2**20)
        size, entries = 1000, [entry(BLOB, bytes(1000))]
        for _ in range(12):
            whole = bytes([0xB0, size & 0xFF, size >> 8])
            change = size_field(size) + size_field(2 * size) + 2 * whole
            distance = len(entries[-1])
            entries.append(entry(OFS_DELTA, change, distance_field(distance)))
            size *= 2
            if size >= 2**16:
                break
        assert len(read_pack(pack_of_entries(entries))) == len(entries)
        monkeypatch.setattr(limits, "PACK_BYTES", 2**16)
        with pytest.raises(TooLarge, match="the most that ish reads in one"):
            read_pack(pack_of_entries(entries))

    def test_a_delta_that_makes_more_than_it_declares_stops_early(self) -> None:
        base = bytes(0x10000)
        change = delta(base, 10, bytes([0x80]) * 1000)
        with pytest.raises(FileSourceError, match="another size"):
            applied(base, change)
        assert peak_of(lambda: applied(base, change)) < 2**20

    @pytest.mark.parametrize("op", [b"\x90\x01", b"\x01a"], ids=["copy", "insert"])
    def test_the_deltas_of_one_pack_share_a_limit(self, monkeypatch, op) -> None:
        """A pack of 63 KB took 11.6 s, one byte for each instruction."""
        monkeypatch.setattr(limits, "DELTA_INSTRUCTIONS", 100)
        base = bytes(16)
        first = entry(BLOB, base)

        def deltas(*counts: int) -> bytes:
            made = [entry(REF_DELTA, delta(base, n, op * n), oid) for n in counts]
            return pack_of_entries([first, *made])

        oid = bytes.fromhex(blob_id(base))
        assert len(read_pack(deltas(60, 40))) == 3
        with pytest.raises(TooLarge) as caught:
            read_pack(deltas(60, 41))
        assert str(caught.value) == (
            "The deltas of the git pack hold more than 100 instructions, the most "
            "that ish reads in one fetch"
        )

    def test_a_pack_of_too_many_objects_fails_before_it_is_read(self) -> None:
        count = limits.PACK_OBJECTS + 1
        pack = b"PACK" + (2).to_bytes(4, "big") + count.to_bytes(4, "big")
        with pytest.raises(TooLarge, match=f"holds {count} objects, more than"):
            read_pack(pack)

    def test_a_size_that_never_ends_fails(self) -> None:
        with pytest.raises(FileSourceError, match="a size of more than 63 bits"):
            read_pack(raw_entry(bytes([0xB0]) + bytes([0xFF]) * 100))
        with pytest.raises(FileSourceError, match="a size of more than 63 bits"):
            applied(b"", bytes([0xFF]) * 100)

    def test_a_base_before_the_pack_fails(self) -> None:
        far = bytes([(OFS_DELTA << 4) | 1]) + bytes([0xFF]) * 100
        with pytest.raises(FileSourceError, match="names a base before the pack"):
            read_pack(raw_entry(far))
        near = entry(OFS_DELTA, delta(b"", 0, b""), distance_field(100))
        with pytest.raises(FileSourceError, match="whose base it lacks"):
            read_pack(pack_of_entries([near]))
