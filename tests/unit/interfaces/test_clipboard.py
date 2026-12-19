"""Tests of the clipboard of the desktop, with a fake command for each platform."""

import os
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

import pytest

from ish.interfaces import clipboard
from ish.interfaces.clipboard import ClipboardError, NoCommand

# A clipboard command as xclip and wl-copy are: it reads the text, starts
# a child that keeps the text and every stream it was given, and exits.
FORKING = """#!/bin/sh
cat > "$FAKE_CLIPBOARD"
sleep 30 &
echo $! > "$FAKE_CLIPBOARD.pid"
"""


class Ran:
    """Record each command, and finish it with *status* or raise *error*."""

    def __init__(self, status: int = 0, error: BaseException | None = None) -> None:
        self.status = status
        self.error = error
        self.calls: list[tuple[list[str], dict[str, Any]]] = []

    def __call__(self, words: list[str], **options: Any) -> subprocess.CompletedProcess:
        self.calls.append((words, options))
        if self.error is not None:
            raise self.error
        return subprocess.CompletedProcess(words, self.status)


def found(*names: str):
    """Return a ``which`` that finds *names* alone."""
    return lambda name: f"/usr/bin/{name}" if name in names else None


WAYLAND = {"WAYLAND_DISPLAY": "wayland-1", "DISPLAY": ":0"}
X11 = {"DISPLAY": ":0"}


class TestCommand:
    def test_wayland_copies_with_wl_copy(self) -> None:
        which = found("wl-copy", "xclip")
        assert clipboard.command("linux", WAYLAND, which) == ["wl-copy"]

    def test_wayland_with_no_wl_copy_copies_through_x11(self) -> None:
        which = found("xclip")
        assert clipboard.command("linux", WAYLAND, which) == [
            "xclip",
            "-selection",
            "clipboard",
        ]

    def test_x11_copies_with_xclip(self) -> None:
        which = found("wl-copy", "xclip", "xsel")
        assert clipboard.command("linux", X11, which)[0] == "xclip"

    def test_x11_with_no_xclip_copies_with_xsel(self) -> None:
        assert clipboard.command("linux", X11, found("xsel")) == [
            "xsel",
            "--clipboard",
            "--input",
        ]

    def test_no_display_has_no_command(self) -> None:
        assert clipboard.command("linux", {}, found("wl-copy", "xclip")) is None

    def test_a_display_with_no_command_has_none(self) -> None:
        assert clipboard.command("linux", WAYLAND, found()) is None

    def test_macos_copies_with_pbcopy(self) -> None:
        assert clipboard.command("darwin", {}, found()) == ["pbcopy"]

    def test_windows_copies_with_clip(self) -> None:
        assert clipboard.command("win32", {}, found()) == ["clip"]


class TestCopy:
    def test_linux_sends_utf8_on_standard_input(self) -> None:
        ran = Ran()
        clipboard.copy(
            "Grüße [1]", platform="linux", environ=X11, which=found("xclip"), run=ran
        )
        [(words, options)] = ran.calls
        assert words == ["xclip", "-selection", "clipboard"]
        assert options["input"] == "Grüße [1]".encode()
        assert "env" not in options
        assert "creationflags" not in options

    def test_macos_reads_the_text_as_utf8(self) -> None:
        ran = Ran()
        clipboard.copy(
            "Grüße", platform="darwin", environ={"HOME": "/h"}, which=found(), run=ran
        )
        [(words, options)] = ran.calls
        assert words == ["pbcopy"]
        assert options["input"] == "Grüße".encode()
        assert options["env"] == {"HOME": "/h", "LC_CTYPE": "UTF-8"}

    def test_windows_sends_utf16_with_a_byte_order_mark(self) -> None:
        ran = Ran()
        clipboard.copy("Grüße", platform="win32", environ={}, which=found(), run=ran)
        [(words, options)] = ran.calls
        assert words == ["clip"]
        assert options["input"] == "Grüße".encode("utf-16")
        assert options["input"][:2] in (b"\xff\xfe", b"\xfe\xff")
        assert "creationflags" in options

    @pytest.mark.parametrize(
        ("environ", "named"),
        [
            (WAYLAND, r"Install wl-copy \(wl-clipboard\)\.$"),
            (X11, "Install xclip or xsel."),
            ({}, "wl-copy .* on Wayland, or xclip or xsel on X11"),
        ],
    )
    def test_no_command_says_what_to_install(
        self, environ: dict[str, str], named: str
    ) -> None:
        ran = Ran()
        with pytest.raises(NoCommand, match=named):
            clipboard.copy(
                "x", platform="linux", environ=environ, which=found(), run=ran
            )
        assert ran.calls == []

    def test_a_command_that_fails_raises(self) -> None:
        ran = Ran(status=1)
        with pytest.raises(ClipboardError, match="xclip exited with status 1"):
            clipboard.copy(
                "x", platform="linux", environ=X11, which=found("xclip"), run=ran
            )

    @pytest.mark.parametrize(
        "error",
        [
            FileNotFoundError("no such file"),
            subprocess.TimeoutExpired(["wl-copy"], clipboard.TIMEOUT_SECONDS),
        ],
    )
    def test_a_command_that_cannot_run_raises(self, error: BaseException) -> None:
        ran = Ran(error=error)
        with pytest.raises(ClipboardError, match="wl-copy failed"):
            clipboard.copy(
                "x", platform="linux", environ=WAYLAND, which=found("wl-copy"), run=ran
            )


@pytest.mark.skipif(sys.platform == "win32", reason="the fake command is a sh script")
class TestACommandThatForks:
    """xclip and wl-copy leave a child that keeps the text, and exit.

    A pipe of their output stays open in that child, and a wait for the
    end of the pipe would last as long as the child.
    """

    def test_copy_returns_at_once_with_the_text_delivered(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        folder = tmp_path / "bin"
        folder.mkdir()
        fake = folder / "xclip"
        fake.write_text(FORKING)
        fake.chmod(0o755)
        held = tmp_path / "held"
        monkeypatch.setenv("FAKE_CLIPBOARD", str(held))
        monkeypatch.setenv("PATH", f"{folder}{os.pathsep}{os.environ['PATH']}")
        started = time.monotonic()
        try:
            clipboard.copy(
                "Grüße [1]",
                platform="linux",
                environ=X11,
                which=lambda name: shutil.which(name, path=str(folder)),
            )
            took = time.monotonic() - started
        finally:
            pid = Path(f"{held}.pid")
            if pid.exists():
                os.kill(int(pid.read_text()), signal.SIGTERM)
        assert held.read_text(encoding="utf-8") == "Grüße [1]"
        assert took < clipboard.TIMEOUT_SECONDS
