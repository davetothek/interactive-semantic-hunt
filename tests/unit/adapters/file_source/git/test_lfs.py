"""Test the pointers of Git LFS and the download of their objects."""

import hashlib
import json

import pytest

from ish.adapters.file_source._requests import TooLarge, megabytes
from ish.adapters.file_source.git import _limits as limits
from ish.adapters.file_source.git._lfs import Pointer, download, pointer_of
from ish.application.ports.file_source import FileSourceError

URL = "https://git.example.com/hw/specs.git"
CONTENT = b"PK\x03\x04 slides"
OID = hashlib.sha256(CONTENT).hexdigest()
POINTER = Pointer(OID, len(CONTENT))
SPEC = "version https://git-lfs.github.com/spec/v1\n"


class TestPointerOf:
    """Verify only a well-formed pointer of Git LFS reads as one."""

    def test_a_pointer_gives_its_oid_and_size(self) -> None:
        text = f"{SPEC}oid sha256:{OID}\nsize {len(CONTENT)}\n"
        assert pointer_of(text.encode()) == POINTER

    def test_a_pointer_with_another_key_still_reads(self) -> None:
        text = f"{SPEC}ext-0-foo sha256:{'0' * 64}\noid sha256:{OID}\nsize 15\n"
        assert pointer_of(text.encode()) == Pointer(OID, 15)

    def test_a_pointer_with_crlf_endings_reads(self) -> None:
        text = f"{SPEC}oid sha256:{OID}\nsize 15\n".replace("\n", "\r\n")
        assert pointer_of(text.encode()) == Pointer(OID, 15)

    def test_a_pointer_with_the_legacy_spec_line_reads(self) -> None:
        text = f"version https://hawser.github.com/spec/v1\noid sha256:{OID}\nsize 15\n"
        assert pointer_of(text.encode()) == Pointer(OID, 15)

    @pytest.mark.parametrize(
        "blob",
        [
            f"{SPEC}oid sha256:{OID}\nsize 15\n{'x' * 1024}".encode(),
            f"version https://example.com/v1\noid sha256:{OID}\nsize 15\n".encode(),
            f"{SPEC}oid sha256:{OID[:-1]}\nsize 15\n".encode(),
            f"{SPEC}oid md5:{OID}\nsize 15\n".encode(),
            f"{SPEC}oid sha256:{OID}\nsize -15\n".encode(),
            f"{SPEC}oid sha256:{OID}\n".encode(),
            f"{SPEC}size 15\n".encode(),
            b"# A file\n",
        ],
    )
    def test_another_blob_is_no_pointer(self, blob: bytes) -> None:
        assert pointer_of(blob) is None


class Answers:
    """Give each of *answers* in turn, and record each request."""

    def __init__(self, *answers: bytes | Exception) -> None:
        self.pending = list(answers)
        self.sent: list[tuple[str, bytes | None, dict[str, str]]] = []
        self.limits: list[int] = []

    def __call__(self, url: str, body: bytes | None, headers, limit: int) -> bytes:
        self.sent.append((url, body, dict(headers)))
        self.limits.append(limit)
        answer = self.pending.pop(0)
        if isinstance(answer, Exception):
            raise answer
        if len(answer) > limit:
            raise TooLarge(f"{url} sent more than {megabytes(limit)}")
        return answer


def batch(*entries: object) -> bytes:
    return json.dumps({"objects": list(entries)}).encode()


def entry(**download: object) -> dict:
    return {"oid": OID, "size": len(CONTENT), "actions": {"download": download}}


class TestDownload:
    """Verify each answer of the batch API gives the object or a reason."""

    def test_the_object_comes_with_the_header_map(self) -> None:
        href = "https://media.example.com/o"
        send = Answers(
            batch(entry(href=href, header={"X-Ticket": "t", "Bad": 3})), CONTENT
        )
        assert download(URL, [POINTER], send) == ({OID: CONTENT}, {})
        assert send.sent[1] == (href, None, {"X-Ticket": "t"})
        assert send.limits == [limits.BATCH_BYTES, len(CONTENT)]

    def test_a_batch_answer_past_its_limit_fails(self, monkeypatch) -> None:
        """The answer had no limit, so a server filled the memory with it."""
        monkeypatch.setattr(limits, "BATCH_BYTES", 2**20)
        send = Answers(b" " * (2**20 + 1))
        assert download(URL, [POINTER], send) == (
            {},
            {OID: f"{URL}/info/lfs/objects/batch sent more than 1 MB"},
        )

    def test_the_batch_api_sits_under_the_dot_git_address(self) -> None:
        send = Answers(batch(entry(href="https://media.example.com/o")), CONTENT)
        download("https://git.example.com/hw/specs", [POINTER], send)
        assert send.sent[0][0] == (
            "https://git.example.com/hw/specs.git/info/lfs/objects/batch"
        )

    def test_a_body_longer_than_the_pointer_fails(self) -> None:
        send = Answers(batch(entry(href="https://media.example.com/o")), CONTENT + b"x")
        assert download(URL, [POINTER], send) == (
            {},
            {OID: f"{URL} sent an object longer than its pointer"},
        )

    def test_an_action_with_no_header_sends_none(self) -> None:
        send = Answers(batch(entry(href="https://media.example.com/o")), CONTENT)
        assert download(URL, [POINTER], send)[0] == {OID: CONTENT}
        assert send.sent[1][2] == {}

    def test_a_failed_download_gives_its_reason(self) -> None:
        send = Answers(
            batch(entry(href="https://media.example.com/o")),
            FileSourceError("https://media.example.com/o answered 403 Forbidden"),
        )
        assert download(URL, [POINTER], send) == (
            {},
            {OID: "https://media.example.com/o answered 403 Forbidden"},
        )

    @pytest.mark.parametrize(
        ("error", "said"),
        [
            (
                {"code": 403, "message": "no \x1b[2J at https://u:pw@a.invalid/o"},
                "403 no \N{REPLACEMENT CHARACTER}[2J at https://a.invalid/o",
            ),
            ({"code": "\x1b", "message": ["x"]}, "no reason given"),
            ({"message": "Gone"}, "Gone"),
            ({}, "no reason given"),
        ],
        ids=["control-character", "other-types", "no-code", "empty"],
    )
    def test_the_words_of_the_server_are_safe_to_show(self, error, said) -> None:
        """A reason quoted each value of the answer as it came."""
        answer = batch({"oid": OID, "error": error})
        signed = URL.replace("https://", "https://user:secret@")
        assert download(signed, [POINTER], Answers(answer)) == (
            {},
            {OID: f"{URL} cannot send the object: {said}"},
        )

    @pytest.mark.parametrize(
        ("answer", "reason"),
        [
            (b"<html>", f"{URL} sent a batch answer that is not JSON"),
            (b"\xff", f"{URL} sent a batch answer that is not JSON"),
            (b"[" * 100_000, f"{URL} sent a batch answer that is not JSON"),
            (batch({"oid": ["a"]}), f"{URL} sent no batch answer for the object"),
            (b"[]", f"{URL} sent no batch answer for the object"),
            (json.dumps({"objects": "none"}).encode(), "no batch answer"),
            (batch("text", {"oid": "other"}), "no batch answer for the object"),
            (batch({"oid": OID}), f"{URL} sent no address for the object"),
            (batch({"oid": OID, "actions": []}), "no address for the object"),
            (batch(entry(href=7)), "no address for the object"),
            (batch(entry()), "no address for the object"),
            (
                batch({"oid": OID, "error": {"code": 410, "message": "Gone"}}),
                f"{URL} cannot send the object: 410 Gone",
            ),
        ],
    )
    def test_a_bad_batch_answer_gives_a_reason(self, answer, reason) -> None:
        found, failed = download(URL, [POINTER], Answers(answer))
        assert found == {}
        assert reason in failed[OID]
