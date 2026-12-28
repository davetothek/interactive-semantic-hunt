"""Verify the lock that lets one daemon run for each data directory."""

import errno
import os
import shutil
import subprocess
import sys
import threading
from pathlib import Path

import pytest

from ish.adapters import _file_lock
from ish.adapters._file_lock import LOOK_SECONDS, NO_LOCKS
from ish.adapters.channel import _daemon_lock
from ish.adapters.channel._daemon_lock import DaemonLock
from ish.application.ports.channel import Unreachable

# Take the lock, say so, and hold it until the parent writes a line.
HOLDER = """
import sys
from pathlib import Path
from ish.adapters.channel._daemon_lock import DaemonLock
assert DaemonLock(Path(sys.argv[1])).take()
print("held", flush=True)
sys.stdin.readline()
"""


SOON = 60
"""How long a test waits for a lock that must come free."""


@pytest.fixture()
def path(tmp_path) -> Path:
    return tmp_path / "data" / "daemon.lock"


@pytest.fixture()
def holder(path):
    """Another process that holds the lock."""
    with subprocess.Popen(
        [sys.executable, "-c", HOLDER, str(path)],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        text=True,
    ) as process:
        assert process.stdout is not None
        assert process.stdout.readline() == "held\n"
        yield process
        process.kill()


@pytest.fixture()
def descriptors(monkeypatch) -> tuple[list[int], list[int]]:
    """Each descriptor that a lock file opened, and each that closed."""
    opened: list[int] = []
    closed: list[int] = []
    real_open, real_close = _daemon_lock.open_lock, os.close

    def open_lock(at: Path) -> int:
        opened.append(real_open(at))
        return opened[-1]

    def close(descriptor: int) -> None:
        closed.append(descriptor)
        real_close(descriptor)

    monkeypatch.setattr(_daemon_lock, "open_lock", open_lock)
    monkeypatch.setattr(os, "close", close)
    return opened, closed


def test_a_second_daemon_gets_no_lock(path, holder) -> None:
    lock = DaemonLock(path)
    assert not lock.take()
    assert lock.taken()
    holder.kill()
    holder.wait()
    # The Python of a virtual environment on Windows is a launcher. The process below
    # it holds the lock, and ends a moment after the launcher.
    assert lock.take(SOON)
    lock.free()
    assert not lock.taken()


def test_the_holder_keeps_the_lock_until_it_frees_it(path) -> None:
    lock, other = DaemonLock(path), DaemonLock(path)
    assert lock.take()
    # A daemon that opens its doorway again takes the lock that it holds.
    assert lock.take()
    assert other.taken()
    assert not other.take()
    lock.free()
    lock.free()
    assert other.take()
    other.free()


@pytest.mark.skipif(
    sys.platform == "win32", reason="Windows deletes no file that is open"
)
class TestADeletedLockFile:
    """A person can delete the data directory while a daemon runs."""

    def test_the_holder_gives_way_to_the_daemon_that_locked_the_next_one(
        self, path
    ) -> None:
        """Two holders would take the doorway from each other without end."""
        lock, other = DaemonLock(path), DaemonLock(path)
        assert lock.take()
        shutil.rmtree(path.parent)
        assert not lock.taken()
        assert other.take()
        assert not lock.take()
        assert other.take()
        other.free()
        assert lock.take()
        lock.free()

    def test_the_holder_takes_the_next_one_when_no_other_daemon_did(
        self, path, descriptors
    ) -> None:
        lock, other = DaemonLock(path), DaemonLock(path)
        assert lock.take()
        path.unlink()
        assert lock.take()
        opened, closed = descriptors
        assert closed == opened[:1]
        assert not other.take()
        lock.free()

    def test_a_file_that_goes_before_its_lock_is_no_lock(
        self, path, monkeypatch
    ) -> None:
        real = _daemon_lock.open_lock
        opened: list[int] = []

        def open_and_lose(at: Path, **options: bool) -> int:
            opened.append(real(at, **options))
            if len(opened) == 1:
                at.unlink()
            return opened[-1]

        monkeypatch.setattr(_daemon_lock, "open_lock", open_and_lose)
        lock = DaemonLock(path, clock=lambda: 0.0, pause=lambda _seconds: None)
        assert lock.take(1.0)
        assert len(opened) == 2
        assert DaemonLock(path).taken()
        lock.free()

    def test_a_look_at_the_lock_that_is_held_takes_nothing(self, path) -> None:
        """A doorway asks this, and must never get the lock of the next file."""
        lock, other = DaemonLock(path), DaemonLock(path)
        assert not lock.held()
        assert lock.take()
        assert lock.held()
        path.unlink()
        assert not lock.held()
        assert not path.exists()
        assert other.take()
        assert not lock.held()
        assert other.held()
        other.free()
        assert not other.held()
        lock.free()


def test_an_error_that_does_not_say_gone_keeps_the_lock(
    path, descriptors, monkeypatch
) -> None:
    """Another daemon would take the lock that this one gives up."""
    lock, other = DaemonLock(path), DaemonLock(path)
    assert lock.take()

    def denied(*_args: object, **_options: object) -> os.stat_result:
        raise PermissionError(errno.EACCES, "Permission denied")

    with monkeypatch.context() as patch:
        patch.setattr(Path, "stat", denied)
        with pytest.raises(Unreachable) as said:
            lock.take()
        assert (said.value.kind, said.value.path) == ("denied", path)
        assert not lock.held()
    opened, closed = descriptors
    assert closed == []
    assert lock.held()
    assert not other.take()
    assert lock.take()
    assert len(opened) == 2
    lock.free()


@pytest.mark.parametrize("error", [FileNotFoundError, FileExistsError])
class TestADirectoryThatGoesDuringATake:
    """``open`` gives the first error then, and ``mkdir`` the second."""

    def test_the_daemon_looks_again(self, path, monkeypatch, error) -> None:
        real = _daemon_lock.open_lock
        errors = iter([error(), error()])

        def open_lock(at: Path) -> int:
            for each in errors:
                raise each
            return real(at)

        monkeypatch.setattr(_daemon_lock, "open_lock", open_lock)
        rests: list[float] = []
        lock = DaemonLock(path, clock=lambda: 0.0, pause=rests.append)
        assert lock.take(1.0)
        assert rests == [LOOK_SECONDS] * 2
        lock.free()

    def test_the_error_comes_when_the_time_is_over(
        self, path, monkeypatch, error
    ) -> None:
        now = [0.0]

        def open_lock(_at: Path) -> int:
            raise error

        def pause(_seconds: float) -> None:
            now[0] += 0.5

        monkeypatch.setattr(_daemon_lock, "open_lock", open_lock)
        with pytest.raises(Unreachable) as said:
            DaemonLock(path, clock=lambda: now[0], pause=pause).take(1.0)
        assert said.value.path == path
        assert isinstance(said.value.__cause__, error)
        assert now[0] == 1.0


def test_two_threads_that_take_one_lock_leave_one_file_open(
    path, descriptors, monkeypatch
) -> None:
    counted = _daemon_lock.open_lock
    lock = DaemonLock(path)
    answers: list[bool] = []

    def open_lock(at: Path) -> int:
        monkeypatch.setattr(_daemon_lock, "open_lock", counted)
        descriptor = counted(at)
        # The other thread takes the lock between the open and the look.
        thread = threading.Thread(target=lambda: answers.append(lock.take()))
        thread.start()
        thread.join()
        return descriptor

    monkeypatch.setattr(_daemon_lock, "open_lock", open_lock)
    assert not lock.take()
    assert answers == [True]
    opened, closed = descriptors
    assert closed == opened[:1]
    assert lock.held()
    lock.free()
    assert sorted(closed) == sorted(opened)


def test_a_lock_that_is_not_taken_leaves_no_file_open(path, descriptors) -> None:
    """A daemon that starts looks many times."""
    client, lock = DaemonLock(path), DaemonLock(path)
    assert client.take()
    assert not lock.take()
    opened, closed = descriptors
    assert len(opened) == 2
    assert closed == opened[1:]
    client.free()


def test_a_look_at_the_lock_makes_no_file(path) -> None:
    assert not DaemonLock(path).taken()
    assert not path.parent.exists()


def test_a_daemon_that_starts_looks_again_until_its_time_is_over(path) -> None:
    """A client that tests the lock holds it for an instant."""
    now = [0.0]
    client = DaemonLock(path)
    client.take()
    rests: list[float] = []

    def pause(seconds: float) -> None:
        rests.append(seconds)
        now[0] += 0.5
        if len(rests) == 4:
            client.free()

    lock = DaemonLock(path, clock=lambda: now[0], pause=pause)
    assert not lock.take(1.0)
    assert rests == [LOOK_SECONDS] * 2
    assert lock.take(5.0)
    assert len(rests) == 4
    lock.free()


@pytest.mark.parametrize(
    ("number", "kind"),
    [*((n, "locks") for n in sorted(NO_LOCKS)), (errno.EIO, "failed")],
)
def test_a_daemon_does_not_go_on_without_a_lock(
    path, monkeypatch, number, kind
) -> None:
    """Two daemons would take the doorway from each other."""

    def broken(*_args: object, **_options: object) -> None:
        raise OSError(number, "No locks available")

    monkeypatch.setattr(_file_lock, "_call", broken)
    lock = DaemonLock(path)
    with pytest.raises(Unreachable) as said:
        lock.take()
    assert (said.value.kind, said.value.path) == (kind, path)
    with pytest.raises(Unreachable) as said:
        lock.taken()
    assert said.value.kind == kind


def test_a_lock_file_that_does_not_open_is_an_error(path) -> None:
    path.mkdir(parents=True)
    lock = DaemonLock(path)
    with pytest.raises(Unreachable) as said:
        lock.take()
    assert said.value.path == path
    with pytest.raises(Unreachable):
        lock.taken()
