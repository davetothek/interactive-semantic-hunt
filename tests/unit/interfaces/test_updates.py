"""Test the notice of a newer ish, and the update for the tool that installed it."""

import http.client
import io
import json
import subprocess
import urllib.error
from pathlib import Path

import pytest

from ish import bootstrap
from ish.application.ports.service_manager import ServiceState
from ish.interfaces import updates
from ish.interfaces.installed import Installed
from ish.interfaces.updates import Update

# The conftest keeps every test off PyPI. Take the real question before
# it does, and give it a fake network.
REAL_PYPI = updates.pypi_version


class TestCommand:
    @pytest.mark.parametrize(
        ("found", "expected"),
        [
            (
                Installed("uv", from_pypi=True),
                ("uv", "tool", "upgrade", updates.PACKAGE),
            ),
            (Installed("pipx", from_pypi=True), ("pipx", "upgrade", updates.PACKAGE)),
            (
                Installed("mise", from_pypi=True, tool="pipx:ish"),
                ("mise", "upgrade", "pipx:ish"),
            ),
            (Installed("uv", from_pypi=False), ()),
            (Installed("mise", from_pypi=False), ()),
            (Installed("other"), ()),
            (Installed("asdf", from_pypi=True), ()),
        ],
    )
    def test_a_tool_that_fetches_from_pypi_gets_its_own_command(
        self, found: Installed, expected: tuple[str, ...]
    ) -> None:
        assert updates.command(found) == expected

    def test_the_advice_names_ish_update_only_with_a_command(self) -> None:
        assert Update("1.0.0", "1.1.0", ("pipx", "upgrade", "x")).advice() == (
            "Run: ish update"
        )
        assert "the way you installed it" in Update("1.0.0", "1.1.0").advice()
        assert Update("1.0.0", "1.1.0", ("pipx", "upgrade", "x")).line() == (
            "pipx upgrade x"
        )


class TestLatest:
    def test_pypi_is_asked_once_a_day(self, tmp_path: Path) -> None:
        path = tmp_path / "update.json"
        asked: list[bool] = []

        def ask() -> str:
            asked.append(True)
            return "0.18.0"

        assert updates.latest(path=path, ask=ask, now=1000.0) == "0.18.0"
        assert updates.latest(path=path, ask=ask, now=1000.0 + updates.DAY - 1) == (
            "0.18.0"
        )
        assert asked == [True]
        updates.latest(path=path, ask=ask, now=1000.0 + updates.DAY)
        assert asked == [True, True]

    def test_no_answer_keeps_the_last_one_and_waits_a_day(self, tmp_path) -> None:
        """A machine with no network must not wait on PyPI on every run."""
        path = tmp_path / "update.json"
        updates.latest(path=path, ask=lambda: "0.18.0", now=1.0)
        later = 1.0 + updates.DAY
        assert updates.latest(path=path, ask=lambda: None, now=later) == "0.18.0"
        assert updates.kept(path) == (later, "0.18.0")

    def test_a_first_run_asks_whatever_the_clock_says(self, tmp_path) -> None:
        """Nothing kept means never asked, not asked at time zero."""
        path = tmp_path / "update.json"
        assert updates.latest(path=path, ask=lambda: "0.18.0", now=60.0) == "0.18.0"

    def test_every_zero_always_asks(self, tmp_path: Path) -> None:
        path = tmp_path / "update.json"
        updates.latest(path=path, ask=lambda: "0.18.0", now=5.0)
        assert updates.latest(path=path, ask=lambda: "0.19.0", now=5.0, every=0) == (
            "0.19.0"
        )

    def test_a_clock_that_went_back_asks_again(self, tmp_path: Path) -> None:
        path = tmp_path / "update.json"
        updates.latest(path=path, ask=lambda: "0.18.0", now=500.0)
        assert updates.latest(path=path, ask=lambda: "0.19.0", now=10.0) == "0.19.0"

    @pytest.mark.parametrize("text", ["", "not json", "{}", '{"checked": "x"}'])
    def test_a_file_that_cannot_be_read_is_nothing_kept(
        self, tmp_path: Path, text: str
    ) -> None:
        path = tmp_path / "update.json"
        path.write_text(text)
        assert updates.kept(path) == (0.0, "")

    def test_a_state_that_cannot_be_written_still_answers(self, tmp_path) -> None:
        blocked = tmp_path / "file"
        blocked.write_text("")
        path = blocked / "update.json"
        assert updates.latest(path=path, ask=lambda: "0.18.0", now=1.0) == "0.18.0"

    def test_the_state_lives_in_the_state_directory(self) -> None:
        from ish import paths

        assert updates.state_path() == paths.state_dir() / "update.json"
        # The default reads that file, and the conftest leaves PyPI silent.
        assert updates.latest() == ""


class TestPypi:
    @staticmethod
    def real(monkeypatch, reply):
        calls: list = []

        def answer(request, timeout):
            calls.append((request.full_url, timeout))
            if isinstance(reply, Exception):
                raise reply
            return io.BytesIO(reply)

        monkeypatch.setattr("ish.adapters._http.open_request", answer)
        return REAL_PYPI, calls

    def test_the_version_comes_from_the_json_of_pypi(self, monkeypatch) -> None:
        body = json.dumps({"info": {"version": "0.18.0"}}).encode()
        ask, calls = self.real(monkeypatch, body)
        assert ask(timeout=1.5) == "0.18.0"
        assert calls == [(updates.PYPI_URL, 1.5)]

    @pytest.mark.parametrize(
        "reply",
        [
            urllib.error.URLError("no network"),
            TimeoutError(),
            b"not json",
            b"{}",
            json.dumps({"info": {"version": 18}}).encode(),
            pytest.param(b"[" * 200_000, id="deep"),
            http.client.HTTPException("got more than 100 headers"),
        ],
    )
    def test_no_usable_answer_is_none(self, monkeypatch, reply) -> None:
        ask, _calls = self.real(monkeypatch, reply)
        assert ask() is None

    @pytest.mark.parametrize(("spare", "found"), [(0, "0.18.0"), (-1, None)])
    def test_an_answer_has_a_most_in_bytes(self, spare, found, monkeypatch) -> None:
        body = json.dumps({"info": {"version": "0.18.0"}}).encode()
        monkeypatch.setattr(updates, "MAX_REPLY_BYTES", len(body) + spare)
        ask, _calls = self.real(monkeypatch, body)
        assert ask() == found


class TestAvailable:
    def test_off_asks_nothing(self) -> None:
        def never() -> str:
            raise AssertionError("asked PyPI")

        assert updates.available(False, ask=never) is None

    def test_a_newer_release_names_the_command_of_its_tool(self, tmp_path) -> None:
        (tmp_path / "pipx_metadata.json").write_text("{}")
        found = updates.available(
            True,
            current="0.17.0",
            prefix=tmp_path,
            environ={},
            path=tmp_path / "update.json",
            ask=lambda: "0.18.0",
            now=1.0,
        )
        assert found == Update("0.17.0", "0.18.0", ("pipx", "upgrade", updates.PACKAGE))
        assert updates.notice(found) == (
            "ish 0.18.0 is out, and this is 0.17.0. Run: ish update"
        )

    def test_not_fresh_reads_only_what_is_kept(self, tmp_path: Path) -> None:
        path = tmp_path / "update.json"
        path.write_text(json.dumps({"checked": 5, "latest": "0.18.0"}))

        def never() -> str:
            raise AssertionError("asked PyPI")

        found = updates.available(
            True, fresh=False, current="0.17.0", prefix=tmp_path, path=path, ask=never
        )
        assert found is not None and found.command == ()

    def test_the_same_version_is_no_update(self, tmp_path: Path) -> None:
        found = updates.available(
            True,
            current="0.18.0",
            path=tmp_path / "update.json",
            ask=lambda: "0.18.0",
        )
        assert found is None

    def test_the_version_that_runs_is_the_default(self, monkeypatch, tmp_path) -> None:
        monkeypatch.setattr(updates, "version", lambda: "0.1.0")
        found = updates.available(
            True, path=tmp_path / "update.json", ask=lambda: "0.2.0"
        )
        assert found is not None and found.current == "0.1.0"


class TestApply:
    @pytest.fixture(autouse=True)
    def service(self, monkeypatch) -> None:
        """Keep each test off the service manager of the system."""

        class Service:
            def state(self) -> ServiceState:
                return ServiceState(False, False, False)

        monkeypatch.setattr(bootstrap, "build_service_manager", Service)

    @pytest.mark.parametrize("taken", [False, True])
    def test_no_daemon_runs_meanwhile(self, taken: bool, caplog) -> None:
        """A window and ``ish update`` both call it, so both hold the lock."""
        lock = bootstrap.build_daemon_lock()
        assert not taken or lock.take()
        held: list[bool] = []

        def run(words, check, cwd):
            held.append(bootstrap.build_daemon_lock().taken())
            return subprocess.CompletedProcess(words, 0)

        said: list[str] = []
        found = Update("1", "2", ("pipx",))
        assert updates.apply(found, run, say=said.append, warn=said.append)
        lock.free()
        assert held == [True]
        assert bool(said) is taken

    def test_it_runs_the_command_and_says_whether_it_worked(self) -> None:
        ran: list = []

        def run(words, check, cwd):
            ran.append(words)
            return subprocess.CompletedProcess(words, 0 if len(ran) == 1 else 1)

        found = Update("1", "2", ("pipx", "upgrade", "x"))
        assert updates.apply(found, run) is True
        assert updates.apply(found, run) is False
        assert ran == [["pipx", "upgrade", "x"]] * 2

    def test_no_command_runs_nothing(self) -> None:
        def run(*_a, **_k):
            raise AssertionError("ran a command")

        assert updates.apply(Update("1", "2"), run) is False

    def test_a_tool_that_is_not_there_fails(self) -> None:
        def run(*_a, **_k):
            raise FileNotFoundError("pipx")

        assert updates.apply(Update("1", "2", ("pipx",)), run) is False

    def test_subprocess_runs_it_by_default(self, monkeypatch) -> None:
        monkeypatch.setattr(
            subprocess,
            "run",
            lambda words, check, cwd: subprocess.CompletedProcess(words, 0),
        )
        assert updates.apply(Update("1", "2", ("true",))) is True


class TestAPinnedUvTool:
    """A tool installed with one version was chosen so, and ish keeps it."""

    @staticmethod
    def tool(specifier: str) -> Installed:
        return Installed(
            "uv",
            from_pypi=True,
            requirement={"name": updates.PACKAGE, "specifier": specifier},
        )

    def test_a_pinned_tool_gets_no_command_and_says_why(self) -> None:
        found = self.tool("==0.18.0")
        assert updates.pinned(found) == "==0.18.0"
        assert updates.command(found) == ()
        update = Update("0.18.0", "0.18.1", (), "==0.18.0")
        assert update.advice() == "ish is pinned to ==0.18.0, so ish update leaves it."

    def test_a_range_upgrades_within_it(self) -> None:
        found = self.tool(">=0.17")
        assert updates.pinned(found) == ""
        assert updates.command(found)[:3] == ("uv", "tool", "upgrade")

    def test_only_a_uv_tool_is_read_for_a_pin(self) -> None:
        assert updates.pinned(Installed("pipx", from_pypi=True)) == ""

    def test_the_notice_of_a_pinned_tool_names_the_pin(self, tmp_path) -> None:
        (tmp_path / "uv-receipt.toml").write_text(
            "[tool]\nrequirements = [{ name = "
            f'"{updates.PACKAGE}", specifier = "==0.17.0" }}]\n'
        )
        found = updates.available(
            True,
            current="0.17.0",
            prefix=tmp_path,
            environ={},
            path=tmp_path / "update.json",
            ask=lambda: "0.18.0",
        )
        assert found is not None
        assert (found.command, found.pinned) == ((), "==0.17.0")
        assert "pinned to ==0.17.0" in updates.notice(found)
