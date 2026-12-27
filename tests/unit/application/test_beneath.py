"""Test the open of a file of the disk, while links come and go."""

import os
from collections.abc import Callable
from pathlib import Path
from typing import BinaryIO

import pytest

from ish.application import beneath
from ish.application.beneath import (
    NOT_REGULAR,
    REPLACED,
    directories_beneath,
    open_beneath,
    open_found,
    open_regular,
)
from tests.unit.limited import limited

INSIDE = b"the file of the tree\n"
OUTSIDE = b"the file outside\n"


class Disk:
    """A tree with one file two directories down, and a copy of it outside.

    ``swap()`` puts a link out of the tree where a part of the path was,
    and ``restore()`` puts the part back.
    """

    PARTS = ("sub", "sub/deep", "sub/deep/a.md")

    def __init__(self, home: Path) -> None:
        self.tree = home / "tree"
        self.outside = home / "outside"
        for top, text in ((self.tree, INSIDE), (self.outside, OUTSIDE)):
            (top / "sub" / "deep").mkdir(parents=True)
            (top / "sub" / "deep" / "a.md").write_bytes(text)
        self.file = self.tree / "sub" / "deep" / "a.md"
        self._kept = home / "kept"

    def swap(self, part: str) -> None:
        (self.tree / part).rename(self._kept)
        target = self.outside / part
        (self.tree / part).symlink_to(target, target_is_directory=target.is_dir())

    def restore(self, part: str) -> None:
        (self.tree / part).unlink()
        self._kept.rename(self.tree / part)


@pytest.fixture()
def disk(tmp_path: Path) -> Disk:
    return Disk(tmp_path.resolve())


@pytest.fixture()
def as_windows(monkeypatch: pytest.MonkeyPatch) -> None:
    """Open as on Windows, which opens no name in an open directory."""
    monkeypatch.setattr(beneath, "_STEPS", False)


@pytest.fixture()
def opened(monkeypatch: pytest.MonkeyPatch) -> list[int]:
    """Return a list that gets each descriptor that ``os.open()`` gives."""
    found: list[int] = []
    real = os.open

    def recorded(*args, **given) -> int:
        found.append(real(*args, **given))
        return found[-1]

    monkeypatch.setattr(os, "open", recorded)
    return found


def content(top: Path, real: Path) -> bytes:
    with open_beneath(top, real) as handle:
        return handle.read()


class TestALinkThatReplacesAPartOfTheJudgedPath:
    """A read by path followed a link that came after the gate judged it."""

    def test_the_file_opens_while_each_part_stays(self, disk: Disk) -> None:
        assert content(disk.tree, disk.file) == INSIDE

    @pytest.mark.parametrize("part", Disk.PARTS)
    def test_no_part_leads_out(self, disk: Disk, part: str) -> None:
        disk.swap(part)
        assert disk.file.read_bytes() == OUTSIDE
        with pytest.raises(OSError):
            open_beneath(disk.tree, disk.file)

    def test_the_tree_itself_leads_out(self, disk: Disk) -> None:
        disk.tree.rename(disk.tree.with_name("moved"))
        disk.tree.symlink_to(disk.outside)
        with pytest.raises(OSError):
            open_beneath(disk.tree, disk.file)

    @pytest.mark.parametrize("part", Disk.PARTS[:2])
    def test_a_directory_replaced_during_the_open_gives_the_judged_file(
        self, disk: Disk, part: str, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """The directory is open, so a new link at its name changes nothing."""
        opened = os.open

        def then_swap(name, flags, **given) -> int:
            descriptor = opened(name, flags, **given)
            if name == "deep":
                disk.swap(part)
            return descriptor

        monkeypatch.setattr(os, "open", then_swap)
        assert content(disk.tree, disk.file) == INSIDE
        assert disk.file.read_bytes() == OUTSIDE

    def test_a_tree_of_one_file(self, disk: Disk) -> None:
        assert content(disk.file, disk.file) == INSIDE
        disk.swap("sub/deep/a.md")
        with pytest.raises(OSError):
            open_beneath(disk.file, disk.file)


class TestAFileThatAWalkFound:
    """An index run read by path, so a link that came after the walk led it out.

    A link to a file that stays joins the index, as the walk takes it.
    """

    def test_a_plain_file_is_its_own_real_path(self, disk: Disk) -> None:
        handle, real = open_found(disk.tree, disk.file)
        with handle:
            assert handle.read() == INSIDE
        assert real == disk.file

    @pytest.mark.parametrize("outside", [False, True])
    def test_a_link_to_a_file_gives_the_file_that_it_leads_to(
        self, disk: Disk, outside: bool
    ) -> None:
        target = (disk.outside if outside else disk.tree) / "sub" / "deep" / "a.md"
        link = disk.tree / "link.md"
        link.symlink_to(target)
        handle, real = open_found(disk.tree, link)
        with handle:
            assert handle.read() == (OUTSIDE if outside else INSIDE)
        assert real == target

    @pytest.mark.parametrize("part", Disk.PARTS[:2])
    def test_a_directory_that_became_a_link_leads_nowhere(
        self, disk: Disk, part: str
    ) -> None:
        disk.swap(part)
        with pytest.raises(OSError):
            open_found(disk.tree, disk.file)

    def test_a_link_below_a_directory_that_became_one_leads_nowhere(
        self, disk: Disk
    ) -> None:
        """The copy outside can hold a link at the name of the file."""
        link = disk.outside / "sub" / "deep" / "b.md"
        link.symlink_to(disk.outside / "sub" / "deep" / "a.md")
        disk.swap("sub")
        with pytest.raises(OSError):
            open_found(disk.tree, disk.tree / "sub" / "deep" / "b.md")

    def test_with_no_flag_to_pass_a_directory_the_walk_starts_at_the_tree(
        self, disk: Disk, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """macOS must list each directory it opens, and one above can refuse."""
        opened: list[object] = []
        real = os.open

        def recorded(name, flags, **given) -> int:
            opened.append(name)
            return real(name, flags, **given)

        monkeypatch.setattr(beneath, "_PASS", 0)
        monkeypatch.setattr(os, "open", recorded)
        open_found(disk.tree, disk.file)[0].close()
        assert opened == [disk.tree, "sub", "deep", "a.md"]


class TestTheDirectoriesOfAJudgedDirectory:
    """A listing by path gave the names of a directory that a link led to."""

    def test_only_a_directory_is_named_and_a_link_to_one_too(self, disk: Disk) -> None:
        (disk.tree / "link").symlink_to(disk.outside)
        (disk.tree / "a.md").write_bytes(INSIDE)
        assert directories_beneath(disk.tree, disk.tree) == ["link", "sub"]
        assert directories_beneath(disk.tree, disk.tree / "sub") == ["deep"]

    def test_a_link_that_leads_to_itself_is_left_out(self, disk: Disk) -> None:
        (disk.tree / "loop").symlink_to(disk.tree / "loop")
        assert directories_beneath(disk.tree, disk.tree) == ["sub"]

    @pytest.mark.parametrize("part", Disk.PARTS[:2])
    def test_no_part_leads_out(self, disk: Disk, part: str) -> None:
        disk.swap(part)
        with pytest.raises(OSError):
            directories_beneath(disk.tree, disk.tree / part)


class TestARefusalLeavesNothingOpen:
    """A server runs for weeks, so a refused read must keep no descriptor."""

    def test_each_directory_is_closed(self, disk: Disk, opened: list[int]) -> None:
        with pytest.raises(PermissionError, match=NOT_REGULAR):
            open_regular(disk.tree)
        directories_beneath(disk.tree, disk.tree / "sub")
        assert len(opened) == 3
        for descriptor in opened:
            with pytest.raises(OSError):
                os.fstat(descriptor)

    @pytest.mark.parametrize("part", [*Disk.PARTS, ""])
    def test_each_descriptor_is_closed(
        self, disk: Disk, opened: list[int], part: str
    ) -> None:
        if part:
            disk.swap(part)
            with pytest.raises(OSError):
                open_beneath(disk.tree, disk.file)
        else:
            with pytest.raises(PermissionError, match=NOT_REGULAR):
                open_beneath(disk.tree, disk.file.parent)
        assert opened
        for descriptor in opened:
            with pytest.raises(OSError):
                os.fstat(descriptor)

    def test_an_interrupt_after_a_close_ends_the_open(
        self, disk: Disk, opened: list[int], monkeypatch
    ) -> None:
        """The error of a second close hid the interrupt, and the work went on."""
        close = os.close

        def interrupted(descriptor: int) -> None:
            close(descriptor)
            monkeypatch.setattr(os, "close", close)
            raise KeyboardInterrupt

        monkeypatch.setattr(os, "close", interrupted)
        with pytest.raises(KeyboardInterrupt):
            open_beneath(disk.tree, disk.file)
        for descriptor in opened:
            with pytest.raises(OSError):
                os.fstat(descriptor)


OPENS = [open_beneath, lambda top, path: open_regular(path)]


class TestOnlyARegularFileOpens:
    """A pipe has no end to read to, and a directory has no text."""

    def test_a_file_opens_through_a_link(self, tmp_path: Path) -> None:
        (tmp_path / "a.md").write_bytes(b"one\r\ntwo\n")
        (tmp_path / "link.md").symlink_to(tmp_path / "a.md")
        with open_regular(tmp_path / "link.md") as handle:
            assert handle.read() == b"one\r\ntwo\n"

    @pytest.mark.parametrize("open_file", OPENS)
    def test_a_directory_does_not_open(
        self, disk: Disk, open_file: Callable[[Path, Path], BinaryIO]
    ) -> None:
        with pytest.raises(PermissionError, match=NOT_REGULAR):
            open_file(disk.tree, disk.file.parent)

    @pytest.mark.parametrize("open_file", OPENS)
    def test_a_pipe_does_not_hold_the_reader(
        self, disk: Disk, open_file: Callable[[Path, Path], BinaryIO]
    ) -> None:
        pipe = disk.tree / "pipe.md"
        os.mkfifo(pipe)
        with pytest.raises(PermissionError, match=NOT_REGULAR):
            limited(pipe, lambda: open_file(disk.tree, pipe))


@pytest.mark.usefixtures("as_windows")
class TestTheOpenOnWindows:
    """Windows opens a whole path alone, so the open checks what it opened.

    The checks job of CI runs these tests on Windows, by their names.
    """

    def test_windows_opens_the_file_while_each_part_stays(self, disk: Disk) -> None:
        assert content(disk.tree, disk.file) == INSIDE
        assert content(disk.file, disk.file) == INSIDE

    @pytest.mark.parametrize("part", Disk.PARTS)
    def test_windows_refuses_a_link_that_stays(self, disk: Disk, part: str) -> None:
        disk.swap(part)
        with pytest.raises(PermissionError, match=REPLACED):
            open_beneath(disk.tree, disk.file)

    @pytest.mark.parametrize("part", Disk.PARTS)
    def test_windows_refuses_a_link_that_goes_before_the_check(
        self, disk: Disk, part: str, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """The path is right again, and the open file is not the file of it."""
        monkeypatch.setattr(
            os.path,
            "realpath",
            after(lambda: disk.restore(part), os.path.realpath),
        )
        disk.swap(part)
        with pytest.raises(PermissionError, match=REPLACED):
            open_beneath(disk.tree, disk.file)
        assert disk.file.read_bytes() == INSIDE

    def test_windows_closes_the_file_it_refuses(
        self, disk: Disk, opened: list[int]
    ) -> None:
        disk.swap("sub")
        with pytest.raises(PermissionError):
            open_beneath(disk.tree, disk.file)
        (descriptor,) = opened
        with pytest.raises(OSError):
            os.fstat(descriptor)

    def test_windows_names_no_directory_of_a_link(self, disk: Disk) -> None:
        assert directories_beneath(disk.tree, disk.tree / "sub") == ["deep"]
        disk.swap("sub")
        with pytest.raises(PermissionError, match=REPLACED):
            directories_beneath(disk.tree, disk.tree / "sub")

    def test_windows_opens_the_file_that_a_walk_found(self, disk: Disk) -> None:
        link = disk.tree / "link.md"
        link.symlink_to(disk.outside / "sub" / "deep" / "a.md")
        handle, real = open_found(disk.tree, link)
        with handle:
            assert handle.read() == OUTSIDE
        assert real == disk.outside / "sub" / "deep" / "a.md"
        disk.swap("sub")
        with pytest.raises(PermissionError, match=REPLACED):
            open_found(disk.tree, disk.file)

    def test_windows_gives_the_error_of_a_file_that_is_gone(self, disk: Disk) -> None:
        with pytest.raises(FileNotFoundError):
            open_beneath(disk.tree, disk.tree / "gone.md")


def after(first: Callable[[], None], then: Callable) -> Callable:
    """Return *then*, which runs *first* before its first call."""
    waiting = [first]

    def called(*args, **given):
        while waiting:
            waiting.pop()()
        return then(*args, **given)

    return called
