"""Test that a server stopped with SIGTERM stops the model it runs.

The Stop of the Chat view of VS Code ends an answer with SIGTERM to its
server. Python ends a process at once on SIGTERM, so no ``finally`` ran,
and ``claude -p`` ran on, and spent the quota of the person, for each
Stop.
"""

import json
import os
import select
import shutil
import signal
import subprocess
import sys
from pathlib import Path

import pytest

# A server whose one tool runs a child the way the claude-cli backend
# runs claude, and says the pid of the child on the file descriptor of
# its first argument.
SERVER = """
import os, subprocess, sys
from pathlib import Path

import ish.interfaces.mcp.server as server
from ish.adapters.language_model.claude_cli import run_whole
from ish.interfaces.mcp.protocol import Tool

told, closed = int(sys.argv[1]), Path(sys.argv[2])
started = subprocess.Popen


def recorded(*args, **kwargs):
    process = started(*args, **kwargs)
    os.write(told, f"{process.pid}\\n".encode())
    return process


subprocess.Popen = recorded


def answer(_arguments):
    child = [sys.executable, "-c", "import time; time.sleep(120)"]
    run_whole(child, "", cwd=".", env=os.environ, timeout=120)
    return "done"


class Tools:
    def __init__(self, settings, root, over_http=False):
        pass

    def tools(self):
        return [Tool("answer", "Run a model.", {}, answer)]

    def warm_reader(self):
        pass

    def close(self):
        closed.write_text("closed")
        os.write(told, b"closed\\n")


server.IshTools = Tools
sys.exit(server.main([]))
"""

# The editor of a server: it starts the server, asks it a question, and
# waits. The test kills it as a crash of VS Code kills it.
EDITOR = """
import json, subprocess, sys

told = int(sys.argv[1])
server = subprocess.Popen(
    [sys.executable, sys.argv[2], sys.argv[1], sys.argv[3]],
    stdin=subprocess.PIPE,
    stdout=subprocess.DEVNULL,
    stderr=subprocess.DEVNULL,
    text=True,
    pass_fds=(told,),
    start_new_session=True,
)
call = {"jsonrpc": "2.0", "id": 1, "method": "tools/call",
        "params": {"name": "answer", "arguments": {}}}
server.stdin.write(json.dumps(call) + "\\n")
server.stdin.flush()
server.wait()
"""


def _said(read: int) -> str:
    """Return the next line a server wrote on the pipe *read*, within a minute."""
    line = b""
    while not line.endswith(b"\n"):
        ready, _, _ = select.select([read], [], [], 60)
        assert ready, "the server said nothing for a minute"
        piece = os.read(read, 1)
        assert piece, "the server closed the pipe"
        line += piece
    return line.decode().strip()


def _gone(pid: int) -> bool:
    """Return True when the process *pid* runs no more.

    A process that ended stays a zombie until its parent, or init after
    its parent ends, reaps it. It runs no more, so it counts as gone.
    """
    state = subprocess.run(
        ["ps", "-o", "stat=", "-p", str(pid)], capture_output=True, text=True
    ).stdout.strip()
    return state == "" or state.startswith("Z")


@pytest.mark.skipif(sys.platform == "win32", reason="SIGTERM ends a process at once")
@pytest.mark.skipif(shutil.which("ps") is None, reason="ps is not installed")
class TestAStoppedServerStopsItsModel:
    def test_sigterm_leaves_no_model_child(self, tmp_path: Path) -> None:
        script = tmp_path / "server.py"
        script.write_text(SERVER)
        closed = tmp_path / "closed"
        read, write = os.pipe()
        process = subprocess.Popen(
            [sys.executable, str(script), str(write), str(closed)],
            stdin=subprocess.PIPE,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            text=True,
            cwd=tmp_path,
            pass_fds=(write,),
        )
        os.close(write)
        try:
            call = {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "tools/call",
                "params": {"name": "answer", "arguments": {}},
            }
            assert process.stdin is not None
            process.stdin.write(json.dumps(call) + "\n")
            process.stdin.flush()
            child = int(_said(read))
            assert not _gone(child)

            process.send_signal(signal.SIGTERM)
            assert process.wait(timeout=60) == 0
        finally:
            os.close(read)
            if process.poll() is None:
                process.kill()
                process.wait()
        assert _gone(child)
        assert closed.read_text() == "closed"

    def test_a_server_whose_editor_died_stops_its_model(self, tmp_path: Path) -> None:
        """A busy server outlived a killed VS Code until its answer ended.

        The server leads a process group of its own, as the extension
        starts it, so no signal to the group of the editor reaches it.
        """
        server = tmp_path / "server.py"
        server.write_text(SERVER)
        editor = tmp_path / "editor.py"
        editor.write_text(EDITOR)
        closed = tmp_path / "closed"
        read, write = os.pipe()
        process = subprocess.Popen(
            [sys.executable, str(editor), str(write), str(server), str(closed)],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            cwd=tmp_path,
            pass_fds=(write,),
        )
        os.close(write)
        child = 0
        try:
            child = int(_said(read))
            assert not _gone(child)
            process.kill()
            process.wait(timeout=60)
            # The server finds its new parent, stops the model, and closes.
            assert _said(read) == "closed"
        finally:
            os.close(read)
            if process.poll() is None:
                process.kill()
                process.wait()
            if child and not _gone(child):
                os.kill(child, signal.SIGKILL)
        assert _gone(child)
