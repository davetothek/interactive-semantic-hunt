"""Test the lines, commands, and answers of version 2 of the git protocol."""

import tracemalloc

import pytest

from ish.adapters.file_source.git._protocol import (
    DELIM,
    FLUSH,
    capabilities,
    command,
    lines,
    pack_of,
    pkt,
    refs,
)
from ish.application.ports.file_source import FileSourceError


def band(number: int, data: bytes) -> bytes:
    """Return one line of the pack section in *number* band."""
    return f"{len(data) + 5:04x}".encode() + bytes([number]) + data


class TestLines:
    """Verify a message splits into its lines, with a flush or a delimiter as None."""

    def test_a_line_holds_its_length(self) -> None:
        assert pkt("version 2") == b"000eversion 2\n"

    def test_a_message_yields_lines_and_markers(self) -> None:
        message = pkt("a") + DELIM + pkt("b") + FLUSH
        assert list(lines(message)) == [b"a\n", None, b"b\n", None]

    def test_a_length_that_is_not_hex_fails(self) -> None:
        with pytest.raises(FileSourceError, match="not a pkt-line"):
            list(lines(b"zzzzdata"))

    @pytest.mark.parametrize(
        "message", [b"+00ab", b" 10 " + b"x" * 12, b"1_0_" + b"x" * 300, b"00", b"0"]
    )
    def test_a_length_that_only_python_reads_as_hex_fails(self, message) -> None:
        with pytest.raises(FileSourceError, match="not a pkt-line"):
            list(lines(message))

    def test_a_message_that_ends_inside_a_line_fails(self) -> None:
        with pytest.raises(FileSourceError, match="ends inside a line"):
            list(lines(b"0010short"))


class TestCapabilities:
    """Verify the advertisement of a server names what it can do."""

    def test_an_http_advertisement_names_the_service_first(self) -> None:
        advertised = (
            pkt("# service=git-upload-pack")
            + FLUSH
            + pkt("version 2")
            + pkt("ls-refs=unborn")
            + pkt("fetch=shallow filter")
            + pkt("server-option")
            + FLUSH
        )
        assert capabilities(advertised) == {
            "ls-refs": "unborn",
            "fetch": "shallow filter",
            "server-option": "",
        }

    def test_an_advertisement_without_the_service(self) -> None:
        assert capabilities(pkt("version 2") + pkt("fetch") + FLUSH) == {"fetch": ""}

    @pytest.mark.parametrize("advertised", [b"", FLUSH, pkt("version 1") + FLUSH])
    def test_a_server_without_version_2_fails(self, advertised) -> None:
        with pytest.raises(FileSourceError, match="version 2"):
            capabilities(advertised)


class TestCommand:
    """Verify a request names its command, its object format, and its arguments."""

    def test_the_body_of_a_command(self) -> None:
        body = command("ls-refs", ["peel"])
        assert body == (
            pkt("command=ls-refs")
            + pkt("object-format=sha1")
            + DELIM
            + pkt("peel")
            + FLUSH
        )


class TestRefs:
    """Verify an ls-refs answer gives each ref with its id and the id it peels to."""

    def test_refs_and_peeled_tags(self) -> None:
        answer = (
            pkt("a" * 40 + " HEAD symref-target:refs/heads/main")
            + pkt("a" * 40 + " refs/heads/main")
            + pkt("b" * 40 + " refs/tags/v1 peeled:" + "a" * 40)
            + FLUSH
        )
        assert refs(answer) == {
            "HEAD": ("a" * 40, None),
            "refs/heads/main": ("a" * 40, None),
            "refs/tags/v1": ("b" * 40, "a" * 40),
        }


class TestPackOf:
    """Verify a fetch answer gives the data band of its pack section."""

    def test_the_pack_joins_the_data_band(self) -> None:
        answer = (
            pkt("acknowledgments")
            + pkt("ready")
            + DELIM
            + pkt("shallow-info")
            + pkt("shallow " + "a" * 40)
            + DELIM
            + pkt("packfile")
            + band(2, b"Counting objects\n")
            + band(1, b"PACK")
            + band(1, b"rest")
            + FLUSH
        )
        assert pack_of(answer) == b"PACKrest"

    def test_a_pack_is_joined_with_no_second_copy(self) -> None:
        """A pack of 1 GB took 3 GB: the answer, the joined pack, and a copy of it."""
        answer = pkt("packfile") + band(1, b"x" * 65000) * 128 + FLUSH
        tracemalloc.start()
        try:
            pack = pack_of(answer)
            _now, peak = tracemalloc.get_traced_memory()
        finally:
            tracemalloc.stop()
        assert len(pack) == 128 * 65000
        assert peak < 1.5 * len(pack)

    def test_an_error_line_names_what_the_server_said(self) -> None:
        with pytest.raises(FileSourceError, match="refused the fetch: no such"):
            pack_of(pkt("ERR no such object") + FLUSH)

    def test_an_error_band_names_what_the_server_said(self) -> None:
        answer = pkt("packfile") + band(3, b"out of memory\n") + FLUSH
        with pytest.raises(FileSourceError, match="stopped the fetch: out of memory"):
            pack_of(answer)

    def test_a_line_with_no_band_fails(self) -> None:
        """A line of a pack that holds nothing stopped the refresh, an IndexError."""
        with pytest.raises(FileSourceError, match="a line of a pack with no band"):
            pack_of(pkt("packfile") + b"0004" + FLUSH)

    @pytest.mark.parametrize(
        "answer",
        [
            pkt("ERR no \x1b[2Jaccess to https://u:pw@a.invalid/x"),
            pkt("packfile") + band(3, b"no \x1b[2Jaccess to https://u:pw@a.invalid/x"),
        ],
        ids=["line", "band"],
    )
    def test_the_words_of_the_server_are_safe_to_show(self, answer) -> None:
        with pytest.raises(FileSourceError) as caught:
            pack_of(answer + FLUSH)
        assert str(caught.value).endswith(
            "the fetch: no \N{REPLACEMENT CHARACTER}[2Jaccess to https://a.invalid/x"
        )

    def test_an_answer_with_no_pack_fails(self) -> None:
        with pytest.raises(FileSourceError, match="sent no pack"):
            pack_of(pkt("acknowledgments") + pkt("NAK") + FLUSH)
