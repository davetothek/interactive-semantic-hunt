"""Verify the record that tells a program where the daemon is."""

import errno
import json
import os
import stat
from dataclasses import replace
from pathlib import Path

import pytest

from ish.adapters.channel import _daemon_file
from ish.adapters.channel._daemon_file import read_record, write_record
from ish.application.ports.channel import DaemonRecord, Unreachable

# The most that a process ID of POSIX can be.
MAX_PID = 2**31 - 1

RECORD = DaemonRecord(
    address="/run/user/1000/ish/daemon-0123456789ab.sock",
    pid=4711,
    version="0.30.0",
    prefix="/home/user/.local/share/uv/tools/ish",
    index=Path("/home/user/.local/share/ish"),
    started=1000.5,
    started_by="host",
)


@pytest.fixture()
def path(tmp_path) -> Path:
    return tmp_path / "daemon.json"


def test_a_program_reads_what_the_daemon_wrote(path) -> None:
    assert read_record(path) is None
    write_record(path, RECORD)
    assert read_record(path) == RECORD
    again = replace(RECORD, pid=4712, started_by="service")
    write_record(path, again)
    assert read_record(path) == again
    assert list(path.parent.iterdir()) == [path]


def test_the_key_of_the_doorway_comes_back(path) -> None:
    held = replace(RECORD, key="0123abcd")
    write_record(path, held)
    assert read_record(path) == held
    assert "0123abcd" not in repr(read_record(path))
    # A record of a socket names no key.
    raw = json.loads(path.read_text())
    del raw["key"]
    path.write_text(json.dumps(raw))
    assert read_record(path) == RECORD


@pytest.fixture()
def pauses(monkeypatch) -> list[float]:
    """Each pause of a call that Windows refuses. No test waits for one."""
    made: list[float] = []
    monkeypatch.setattr(_daemon_file.time, "sleep", made.append)
    return made


@pytest.mark.parametrize("refusals", [1, _daemon_file.TRIES - 1])
def test_a_file_that_another_program_has_open_gets_more_tries(
    path, monkeypatch, pauses, refusals: int
) -> None:
    """Windows renames no file over one that a program reads, and reads none then."""

    def refused_first(real):
        def call(*given):
            if len(pauses) < limit:
                raise PermissionError(errno.EACCES, "in use")
            return real(*given)

        return call

    limit = refusals
    monkeypatch.setattr(os, "replace", refused_first(os.replace))
    write_record(path, RECORD)
    limit += refusals
    monkeypatch.setattr(Path, "read_bytes", refused_first(Path.read_bytes))
    assert read_record(path) == RECORD
    assert pauses == [_daemon_file.PAUSE_SECONDS] * 2 * refusals


def test_a_file_that_stays_closed_is_an_error(path, monkeypatch, pauses) -> None:
    write_record(path, RECORD)

    def refused(*_given: object) -> None:
        raise PermissionError(errno.EACCES, "in use")

    monkeypatch.setattr(Path, "read_bytes", refused)
    with pytest.raises(Unreachable) as said:
        read_record(path)
    assert said.value.kind == "denied"
    assert len(pauses) == _daemon_file.TRIES - 1


@pytest.mark.skipif(os.name != "posix", reason="Windows has no mode bits")
def test_the_user_alone_reads_the_file(path) -> None:
    path.write_text("{}")
    path.chmod(0o644)
    write_record(path, RECORD)
    assert stat.S_IMODE(path.stat().st_mode) == 0o600


def test_the_next_write_deletes_each_part_that_a_dead_daemon_left(path) -> None:
    """A kill before the rename leaves one, and the next daemon has another ID."""
    for number in (os.getpid(), 1, 4194304):
        path.with_name(f".{path.name}.{number}.part").write_text("half")
    write_record(path, RECORD)
    assert read_record(path) == RECORD
    assert list(path.parent.iterdir()) == [path]


def test_a_write_deletes_no_file_with_another_name(path) -> None:
    names = {
        ".daemon.json.part",
        ".daemon.json.0.part",
        ".daemon.json.12a.part",
        ".daemon.json.12.part.old",
        ".daemon-json.12.part",
        ".other.json.12.part",
        "daemon.json.12.part",
    }
    for name in names:
        path.with_name(name).write_text("keep")
    # Nobody but a person makes a directory with the name of a part.
    path.with_name(".daemon.json.12.part").mkdir()
    write_record(path, RECORD)
    assert read_record(path) == RECORD
    left = {each.name for each in path.parent.iterdir()}
    assert left == names | {path.name, ".daemon.json.12.part"}


def test_a_field_of_a_newer_daemon_is_passed_over(path) -> None:
    write_record(path, RECORD)
    raw = json.loads(path.read_text())
    path.write_text(json.dumps(raw | {"more": 1}))
    assert read_record(path) == RECORD


def test_the_reason_of_a_closed_doorway_comes_back(path) -> None:
    closed = replace(RECORD, obstacle="shared", obstacle_path="/run/ish")
    write_record(path, closed)
    assert read_record(path) == closed
    # A newer daemon can give a kind that this ish does not know.
    raw = json.loads(path.read_text())
    path.write_text(json.dumps(raw | {"obstacle": "full moon"}))
    assert read_record(path) == replace(closed, obstacle="failed")


def test_a_record_with_no_word_of_the_doorway_is_whole(path) -> None:
    write_record(path, RECORD)
    raw = json.loads(path.read_text())
    del raw["obstacle"], raw["obstacle_path"]
    path.write_text(json.dumps(raw))
    assert read_record(path) == RECORD


@pytest.mark.parametrize(
    "text",
    [
        "",
        "[]",
        "{}",
        '{"pid": ',
        json.dumps({"started_by": ["host"]}),
        json.dumps({"started_by": "nobody"}),
        json.dumps({"started_by": "host", "address": "a", "pid": "many"}),
        pytest.param("[" * 200_000, id="deep"),
    ],
)
def test_a_file_of_another_shape_is_no_record(path, caplog, text) -> None:
    path.write_text(text)
    assert read_record(path) is None
    assert _warnings(caplog) == [_warning(path)]


def test_many_looks_at_a_damaged_record_give_one_warning(path, caplog) -> None:
    path.write_text("{}")
    for _look in range(3):
        assert read_record(path) is None
    assert _warnings(caplog) == [_warning(path)]


@pytest.mark.parametrize(
    ("field", "value"),
    [
        *((name, None) for name in ("address", "pid", "version", "prefix", "index")),
        ("started", None),
        ("address", 7),
        ("pid", "4711"),
        ("pid", True),
        ("pid", 1.5),
        # A signal to one of these goes to a group, or raises an OverflowError.
        ("pid", 0),
        ("pid", -1),
        ("pid", MAX_PID + 1),
        ("started", "1000.5"),
        ("started", float("nan")),
        ("started", float("inf")),
        ("started", float("-inf")),
        ("started", 10**400),
        # No file has such a name, so each call with it raises a ValueError.
        ("address", "/tmp/a\0b/x.sock"),
        pytest.param(
            "address",
            "/tmp/\ud800/x.sock",
            marks=pytest.mark.skipif(os.name == "nt", reason="Windows has such names"),
        ),
        ("index", "/tmp/a\0b"),
        ("obstacle", ["shared"]),
        ("obstacle_path", None),
    ],
)
def test_a_field_of_another_shape_is_no_record(path, caplog, field, value) -> None:
    """The text of a null is no address, and a program would connect to it."""
    write_record(path, RECORD)
    raw = json.loads(path.read_text())
    path.write_text(json.dumps(raw | {field: value}))
    assert read_record(path) is None
    assert _warnings(caplog) == [_warning(path)]


def _warnings(caplog: pytest.LogCaptureFixture) -> list[str]:
    return [record.getMessage() for record in caplog.records]


def _warning(path: Path) -> str:
    return f"Cannot read the record of the ish daemon in {path}."


@pytest.mark.parametrize("pid", [1, MAX_PID])
def test_each_process_id_of_the_system_is_one(path, pid) -> None:
    write_record(path, replace(RECORD, pid=pid))
    assert read_record(path) == replace(RECORD, pid=pid)


def test_a_whole_number_is_a_time(path) -> None:
    write_record(path, replace(RECORD, started=1000))
    assert read_record(path) == replace(RECORD, started=1000.0)


def test_a_write_that_fails_leaves_the_old_record_and_no_part(
    path, monkeypatch
) -> None:
    write_record(path, RECORD)

    def full(*_args: object) -> None:
        raise OSError(errno.ENOSPC, "No space left on device")

    monkeypatch.setattr(os, "replace", full)
    with pytest.raises(Unreachable) as said:
        write_record(path, replace(RECORD, pid=4712))
    assert (said.value.kind, said.value.path) == ("failed", path)
    assert read_record(path) == RECORD
    assert list(path.parent.iterdir()) == [path]


def test_a_file_that_does_not_open_is_an_error(path) -> None:
    path.mkdir()
    with pytest.raises(Unreachable) as said:
        read_record(path)
    assert said.value.path == path
    with pytest.raises(Unreachable):
        write_record(path, RECORD)
