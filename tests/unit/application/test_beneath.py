"""Test the open of a file of the disk."""

import os
from pathlib import Path

import pytest

from ish.application.beneath import NOT_REGULAR, open_regular
from tests.unit.limited import limited


class TestOnlyARegularFileOpens:
    """A pipe has no end to read to, and a directory has no text."""

    def test_a_file_opens_through_a_link(self, tmp_path: Path) -> None:
        (tmp_path / "a.md").write_bytes(b"one\r\ntwo\n")
        (tmp_path / "link.md").symlink_to(tmp_path / "a.md")
        with open_regular(tmp_path / "link.md") as handle:
            assert handle.read() == b"one\r\ntwo\n"

    def test_a_directory_does_not_open(self, tmp_path: Path) -> None:
        with pytest.raises(PermissionError, match=NOT_REGULAR):
            open_regular(tmp_path)

    def test_a_pipe_does_not_hold_the_reader(self, tmp_path: Path) -> None:
        pipe = tmp_path / "pipe.md"
        os.mkfifo(pipe)
        with pytest.raises(PermissionError, match=NOT_REGULAR):
            limited(pipe, lambda: open_regular(pipe))

    def test_a_refusal_leaves_nothing_open(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        opened: list[int] = []
        real = os.open

        def recorded(*args, **given) -> int:
            opened.append(real(*args, **given))
            return opened[-1]

        monkeypatch.setattr(os, "open", recorded)
        with pytest.raises(PermissionError):
            open_regular(tmp_path)
        (descriptor,) = opened
        with pytest.raises(OSError):
            os.fstat(descriptor)
