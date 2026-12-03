"""Test the pack reader against packs git writes and packs a test writes."""

import hashlib
import subprocess
import zlib
from pathlib import Path

import pytest

from ish.adapters.file_source.git._pack import (
    BLOB,
    COMMIT,
    TREE,
    GitObject,
    apply_delta,
    object_id,
    read_pack,
)
from ish.application.ports.file_source import FileSourceError
from tests.unit.adapters.file_source.git.local_server import Repository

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
        assert apply_delta(base, delta(base, 0x10000, bytes([0x80]))) == base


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
            apply_delta(base, change)
