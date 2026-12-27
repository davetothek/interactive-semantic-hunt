"""Test the log of a program that nobody watches: its file, and what it hides."""

import gc
import logging
import os
import sys
import threading
import warnings
from collections.abc import Iterator
from pathlib import Path

import pytest

from ish.application.ports.file_source import FileSourceError
from ish.interfaces import log_file
from ish.interfaces.log_file import LogFile, all_to, without_text

SECRET = "hunter2"
log = logging.getLogger("ish.test")
posix = pytest.mark.skipif(os.name != "posix", reason="Windows has no such mode")


@pytest.fixture()
def path(tmp_path: Path) -> Path:
    return tmp_path / "daemon.log"


@pytest.fixture()
def logged(path: Path) -> Iterator[Path]:
    """Send all that the process logs to the file."""
    with all_to(LogFile(path)):
        yield path


def fail(text: str = SECRET) -> None:
    raise ValueError(text)


class TestTheFile:
    @posix
    def test_only_the_user_can_read_it_from_its_first_byte(self, path: Path) -> None:
        before = os.umask(0)
        try:
            handler = LogFile(path)
        finally:
            os.umask(before)
        assert path.stat().st_mode & 0o777 == 0o600
        handler.close()
        # A file from before gets the mode too.
        path.chmod(0o644)
        LogFile(path).close()
        assert path.stat().st_mode & 0o777 == 0o600

    def test_it_keeps_one_old_file(self, path: Path, monkeypatch) -> None:
        monkeypatch.setattr(log_file, "MAX_BYTES", 200)
        with all_to(LogFile(path)):
            for number in range(20):
                log.warning("line %d %s", number, "x" * 40)
        old = path.with_name("daemon.log.1")
        assert sorted(path.parent.iterdir()) == [path, old]
        assert "line 19 " in path.read_text() and "line 17 " in old.read_text()
        for file in (path, old):
            assert file.stat().st_size <= 200
            if os.name == "posix":
                assert file.stat().st_mode & 0o777 == 0o600

    def test_it_goes_on_with_the_file_of_the_last_program(self, path: Path) -> None:
        for number in range(2):
            with all_to(LogFile(path)):
                log.warning("program %d", number)
        assert [line[-9:] for line in path.read_text().splitlines()] == [
            "program 0",
            "program 1",
        ]

    def test_a_long_line_is_cut(self, path: Path, monkeypatch) -> None:
        monkeypatch.setattr(log_file, "MAX_BYTES", 100)
        with all_to(LogFile(path)):
            log.warning("%s", "x" * 500)
        assert path.stat().st_size == 100

    def test_a_name_that_is_not_utf_8_is_written(self, logged: Path) -> None:
        log.warning("Cannot read %s", Path("/p/\udcff"))
        assert "\\udcff" in logged.read_text()

    @posix
    def test_it_follows_no_link(self, path: Path, tmp_path: Path) -> None:
        other = tmp_path / "other"
        other.write_text("")
        path.symlink_to(other)
        with pytest.raises(OSError):
            LogFile(path)
        assert other.read_text() == ""

    @posix
    def test_a_pipe_is_refused_and_holds_nobody(self, path: Path) -> None:
        os.mkfifo(path)
        with pytest.raises(OSError):
            LogFile(path)
        # A pipe with a reader opens.
        reader = os.open(path, os.O_RDONLY | os.O_NONBLOCK)
        with pytest.raises(OSError, match="is no file"):
            LogFile(path)
        os.close(reader)

    def test_a_turn_that_fails_is_tried_again(self, path: Path, monkeypatch) -> None:
        def cannot(*_given) -> None:
            raise PermissionError

        monkeypatch.setattr(log_file, "MAX_BYTES", 100)
        with all_to(LogFile(path)):
            log.warning("%s", "x" * 60)
            with monkeypatch.context() as patch:
                patch.setattr(os, "replace", cannot)
                log.warning("lost %s", "x" * 60)
            log.warning("kept")
        assert "kept" in path.read_text()

    def test_a_record_after_the_close_changes_no_file(
        self, path: Path, monkeypatch
    ) -> None:
        """The next daemon can have the file then."""
        handler = LogFile(path)
        handler.close()
        handler.emit(logging.makeLogRecord({"name": "ish", "msg": "late"}))
        assert path.read_text() == ""


class TestNoTextOfAnError:
    def test_a_traceback_gives_files_lines_and_types(self, logged: Path) -> None:
        try:
            try:
                fail()
            except ValueError as exc:
                raise OSError(SECRET) from exc
        except OSError:
            log.exception("It failed")
        said = logged.read_text()
        assert SECRET not in said
        assert f"{__file__}:" in said
        assert "\n  OSError\n" in said and "\n  ValueError\n" in said

    def test_the_error_before_shows_unless_the_code_hides_it(
        self, logged: Path
    ) -> None:
        for hides in (False, True):
            try:
                try:
                    fail()
                except ValueError:
                    if hides:
                        raise OSError(SECRET) from None
                    raise OSError(SECRET)  # noqa: B904
            except OSError:
                log.exception("It failed")
        said = logged.read_text()
        assert said.count("  ValueError") == 1 and SECRET not in said

    def test_a_long_traceback_and_a_circle_end(self, logged: Path) -> None:
        def deep(left: int) -> None:
            if left:
                deep(left - 1)
            fail()

        try:
            deep(200)
        except ValueError as exc:
            exc.__cause__ = OSError()
            exc.__cause__.__cause__ = exc
            log.exception("It failed")
        assert len(logged.read_text().splitlines()) == log_file.MAX_FRAMES + 3

    def test_an_argument_gives_the_type_alone(self, logged: Path) -> None:
        log.warning("Cannot do it: %s", ValueError(SECRET))
        log.warning("Cannot do %(it)s", {"it": ValueError(SECRET)})
        log.warning("Cannot do it: %s", [ValueError(SECRET)])
        log.warning("%s has %d of %s", Path("/p/a\nb"), 3, None)
        said = logged.read_text()
        assert SECRET not in said
        assert said.count("ValueError at an unknown place.") == 2
        assert "Cannot do it: list" in said
        assert "/p/a b has 3 of None" in said

    def test_an_error_that_ish_wrote_for_a_person_keeps_its_text(self) -> None:
        said = without_text(FileSourceError("https://u:hunter2@host/x does not answer"))
        assert said == "https://host/x does not answer"

    def test_a_url_in_a_text_shows_no_user_and_no_query(self, logged: Path) -> None:
        """A person can write a URL with a password into any option."""
        log.warning("%s", "'extensions' names 'git+https://u:hunter2@host/p?t=hunter2'")
        said = logged.read_text()
        assert "'extensions' names " in said and "host/p" in said
        assert SECRET not in said

    def test_a_library_gives_its_place_alone(self, logged: Path) -> None:
        other = logging.getLogger("urllib3.pool")
        try:
            fail()
        except ValueError as exc:
            other.exception(f"failed: {exc}")  # noqa: G004
        said = logged.read_text()
        assert "urllib3.pool logs at" in said and "  ValueError" in said
        assert SECRET not in said

    def test_a_thread_that_fails(self, logged: Path, capfd) -> None:
        for target in (fail, sys.exit):
            thread = threading.Thread(target=target, name="ish-test")
            thread.start()
            thread.join()
        said = logged.read_text()
        assert said.count("An error ends the thread ish-test") == 1
        assert "  ValueError" in said
        assert SECRET not in said + capfd.readouterr().err

    def test_a_thread_with_no_object_is_named_unknown(self, logged: Path) -> None:
        given = threading.ExceptHookArgs((ValueError, None, None, None))
        threading.excepthook(given)
        assert "the thread unknown" in logged.read_text()

    def test_an_error_that_python_cannot_raise(self, logged: Path, capfd) -> None:
        class Bad:
            def __del__(self) -> None:
                fail()

        Bad()
        gc.collect()
        said = logged.read_text()
        assert "Python cannot raise an error" in said and "  ValueError" in said
        assert SECRET not in said + capfd.readouterr().err

    def test_a_warning_gives_its_kind_and_its_place(self, logged: Path, capfd) -> None:
        with warnings.catch_warnings():
            warnings.simplefilter("always")
            # ``catch_warnings`` puts the function of Python back.
            warnings.showwarning = log_file._warned
            warnings.warn(SECRET, ResourceWarning, stacklevel=1)
        said = logged.read_text()
        assert f"Python gives a ResourceWarning at {__file__}:" in said
        assert SECRET not in said + capfd.readouterr().err

    def test_each_hook_and_each_handler_comes_back(self, path: Path) -> None:
        def now() -> list[object]:
            handlers = [logging.getLogger(name).handlers[:] for name in ("", "ish")]
            hooks = sys.unraisablehook, threading.excepthook
            return [*handlers, *hooks, warnings.showwarning]

        before = now()
        with all_to(LogFile(path)):
            assert now() != before
        assert now() == before
