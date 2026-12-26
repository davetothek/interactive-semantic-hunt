"""Verify the lock that lets one writer into an index at a time."""

import errno
import logging
import stat
import subprocess
import sys
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest

from ish.adapters.vector_store.sqlite import _lock
from ish.adapters.vector_store.sqlite._lock import lock_file, sweeping, writing
from ish.application.ports.vector_store import LockFailed, StoreBusy

TREE = Path("/tmp/tree/proj")
BUSY = f"Another ish program refreshes the index of {TREE} now."

# Take the lock, say so, and hold it until the parent writes a line.
HOLDER = """
import sys
from pathlib import Path
from ish.adapters.vector_store.sqlite._lock import writing
with writing(Path(sys.argv[1]), None):
    print("held", flush=True)
    sys.stdin.readline()
"""


class Holder:
    """Another process that holds the lock of an index."""

    def __init__(self, index: Path) -> None:
        self.process = subprocess.Popen(
            [sys.executable, "-c", HOLDER, str(index)],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            text=True,
        )
        assert self.process.stdout is not None
        assert self.process.stdout.readline() == "held\n"

    def let_go(self) -> None:
        """Let the process free the lock and end."""
        self.process.communicate("\n")
        assert self.process.returncode == 0

    def kill(self) -> None:
        """End the process while it holds the lock."""
        self.process.kill()
        self.process.communicate()


@pytest.fixture()
def index(tmp_path) -> Path:
    return tmp_path / "proj-1234.db"


@pytest.fixture()
def holder(index):
    held = Holder(index)
    yield held
    held.kill()


class TestOneWriterOnWindowsAndPosix:
    """The lock as each platform gives it. CI runs this class on Windows too."""

    def test_another_process_is_kept_out_until_the_holder_ends(
        self, index, holder
    ) -> None:
        with pytest.raises(StoreBusy) as said, writing(index, TREE):
            raise AssertionError("two writers")
        assert str(said.value) == BUSY
        holder.let_go()
        with writing(index, TREE):
            pass

    def test_another_thread_of_the_process_is_kept_out(self, index) -> None:
        said: list[str] = []

        def second() -> None:
            try:
                with writing(index, TREE):
                    said.append("two writers")
            except StoreBusy as exc:
                said.append(str(exc))

        with writing(index, TREE):
            thread = threading.Thread(target=second)
            thread.start()
            thread.join()
        assert said == [BUSY]
        second()
        assert said == [BUSY, "two writers"]

    def test_a_killed_process_leaves_an_index_that_locks(self, index, holder) -> None:
        holder.kill()
        with writing(index, TREE, wait=True):
            assert lock_file(index).exists()

    def test_a_writer_that_waits_says_so_once_and_gets_the_lock(
        self, index, holder, caplog
    ) -> None:
        looks: list[str] = []

        def pause(seconds: float) -> None:
            assert seconds == _lock.LOOK_SECONDS
            if len(looks) == 2:
                holder.let_go()

        with writing(
            index, TREE, wait=True, on_wait=lambda: looks.append("look"), pause=pause
        ):
            assert holder.process.returncode == 0
        assert looks == ["look", "look"]
        assert [(r.levelno, r.getMessage()) for r in caplog.records] == [
            (logging.WARNING, f"{BUSY} Waiting until it ends.")
        ]

    @pytest.mark.parametrize("error", [KeyboardInterrupt, OSError])
    def test_an_error_ends_the_wait(self, index, holder, error) -> None:
        """Ctrl+c arrives in the pause, and a window stops a run in the callback."""

        def stop(*_seconds: float) -> None:
            raise error

        with pytest.raises(error), writing(index, TREE, wait=True, pause=stop):
            raise AssertionError("two writers")
        with pytest.raises(error), writing(index, TREE, wait=True, on_wait=stop):
            raise AssertionError("two writers")

    def test_an_error_of_the_writer_frees_the_lock(self, index) -> None:
        with pytest.raises(ValueError, match="broken"), writing(index, TREE):
            raise ValueError("broken")
        with writing(index, TREE):
            pass

    def test_the_lock_file_stays(self, index) -> None:
        """A second file under the name lets a second writer in."""
        with writing(index, TREE):
            made = lock_file(index).stat().st_ino
        assert lock_file(index).stat().st_ino == made
        with writing(index, TREE):
            assert lock_file(index).stat().st_ino == made

    @pytest.mark.parametrize("wait", [False, True])
    def test_a_lock_file_that_does_not_open_stops_the_writer(self, index, wait) -> None:
        """Another writer can hold the lock, and a second one takes its vectors."""
        lock_file(index).mkdir()
        with pytest.raises(LockFailed) as said, writing(index, TREE, wait=wait):
            raise AssertionError("two writers")
        assert str(lock_file(index)) in str(said.value)
        assert str(TREE) in str(said.value)

    def test_a_sweep_keeps_another_one_out(self, index) -> None:
        with sweeping(index, TREE), pytest.raises(StoreBusy) as said:
            with sweeping(index, TREE):
                raise AssertionError("two sweeps")
        assert (
            str(said.value) == f"Another ish program sweeps the vectors of {TREE} now."
        )

    def test_an_index_of_no_tree_is_named_by_its_file(self, index) -> None:
        with writing(index, None), pytest.raises(StoreBusy) as said:
            with writing(index, None):
                raise AssertionError("two writers")
        assert str(index) in str(said.value)


class FakeMsvcrt(SimpleNamespace):
    """Lock as ``msvcrt.locking`` does, for one file."""

    LK_NBLCK = 2
    LK_UNLCK = 0

    def __init__(self) -> None:
        super().__init__(calls=[], held=False)

    def locking(self, descriptor: int, mode: int, count: int) -> None:
        self.calls.append((mode, count))
        if mode == self.LK_NBLCK and self.held:
            raise PermissionError(errno.EACCES, "Permission denied")
        self.held = mode == self.LK_NBLCK


def test_windows_locks_the_first_byte(index, monkeypatch) -> None:
    fake = FakeMsvcrt()
    monkeypatch.setitem(sys.modules, "msvcrt", fake)
    with writing(index, TREE, platform="win32"):
        with pytest.raises(StoreBusy), writing(index, TREE, platform="win32"):
            raise AssertionError("two writers")
    assert not fake.held
    assert fake.calls == [(2, 1), (2, 1), (0, 1)]


def test_the_user_alone_reads_the_lock_file(index) -> None:
    with writing(index, TREE):
        assert stat.S_IMODE(lock_file(index).stat().st_mode) == 0o600


class TestAFileSystemWithNoLocks:
    """A refresh there has no lock, so it goes on, and says so."""

    @pytest.fixture(autouse=True)
    def nothing_reported(self, monkeypatch) -> None:
        monkeypatch.setattr(_lock, "_REPORTED", set())

    @pytest.mark.parametrize("number", sorted(_lock.NO_LOCKS))
    def test_a_writer_goes_on_and_warns_once(
        self, index, monkeypatch, caplog, number
    ) -> None:
        def no_locks(*_args: object, **_options: object) -> None:
            raise OSError(number, "No locks available")

        monkeypatch.setattr(_lock, "_lock", no_locks)
        done = []
        for _ in range(2):
            with writing(index, TREE):
                done.append("wrote")
        assert done == ["wrote", "wrote"]
        assert len(caplog.records) == 1
        assert "No locks available" in caplog.text
        assert str(lock_file(index)) in caplog.text

    def test_another_error_of_the_lock_stops_the_writer(
        self, index, monkeypatch, caplog
    ) -> None:
        def broken(*_args: object, **_options: object) -> None:
            raise OSError(errno.EIO, "Input/output error")

        monkeypatch.setattr(_lock, "_lock", broken)
        with pytest.raises(LockFailed, match="Input/output error"):
            with writing(index, TREE):
                raise AssertionError("two writers")
        assert not caplog.records
