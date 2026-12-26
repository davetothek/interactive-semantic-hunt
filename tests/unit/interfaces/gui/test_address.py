"""Test the address of the window: its port, and the line that names it."""

import asyncio
import socket
import sys
from types import SimpleNamespace

import pytest

from ish.interfaces.gui import address


class TestRefusal:
    def test_a_free_port_is_not_refused(self) -> None:
        with socket.create_server((address.HOST, 0)) as held:
            port = held.getsockname()[1]
        assert address.refusal(port) == ""

    def test_a_port_that_another_program_holds_is_refused(self) -> None:
        with socket.create_server((address.HOST, 0)) as held:
            assert address.refusal(held.getsockname()[1]) != ""

    def test_the_port_of_a_window_that_ended_is_free(self) -> None:
        """The kernel keeps a connection that the server closed for a minute."""
        with socket.create_server((address.HOST, 0)) as held:
            port = held.getsockname()[1]
            with socket.create_connection((address.HOST, port)) as client:
                served, _ = held.accept()
                served.close()
                assert client.recv(1) == b""
        assert address.refusal(port) == ""

    @pytest.mark.parametrize(("system", "shares"), [("posix", True), ("nt", False)])
    def test_only_posix_reuses_the_port_of_a_window_that_ended(
        self, monkeypatch, system: str, shares: bool
    ) -> None:
        """On Windows, SO_REUSEADDR takes a port that another program holds."""
        options: list[tuple] = []

        def record(self, *option) -> None:
            options.append(option)

        monkeypatch.setattr(address, "os", SimpleNamespace(name=system))
        monkeypatch.setattr(address.socket.socket, "setsockopt", record)
        monkeypatch.setattr(address.socket.socket, "bind", lambda self, where: None)
        assert address.refusal(8123) == ""
        assert options == [(socket.SOL_SOCKET, socket.SO_REUSEADDR, shares)]

    def test_an_error_with_no_text_of_the_system_names_itself(
        self, monkeypatch
    ) -> None:
        def refuse(self, where) -> None:
            raise OSError("no such port")

        monkeypatch.setattr(address.socket.socket, "bind", refuse)
        assert address.refusal(8123) == "no such port"


class TestAnnounce:
    def test_the_line_waits_until_the_server_listens(self, capsys) -> None:
        answers = [False, False, True]
        written: list[str] = []

        async def pause(seconds: float) -> None:
            written.append(capsys.readouterr().err)

        asyncio.run(address.announce(8123, lambda: answers.pop(0), pause))
        assert written == ["", ""]
        said = capsys.readouterr()
        assert said.out == ""
        assert (
            said.err
            == "The window is at http://127.0.0.1:8123. Press ctrl+c to stop it.\n"
        )

    def test_a_program_with_no_console_writes_nothing(self, monkeypatch) -> None:
        monkeypatch.setattr(sys, "stdout", None)
        monkeypatch.setattr(sys, "stderr", None)
        asyncio.run(address.announce(8123, lambda: True))
