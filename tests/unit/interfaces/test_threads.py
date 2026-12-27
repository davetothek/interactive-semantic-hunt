"""Test the count of math threads that a program of ish starts with."""

import os
import subprocess
import sys
from pathlib import Path

import pytest

from ish.interfaces.threads import USER_THREAD_VARIABLES, cap_blas_threads


class TestCapBlasThreads:
    """Verify the cap on the threads of OpenBLAS, and that no child gets it.

    24 threads cost 0.86 s of CPU for one search of 70,000 chunks, and 4
    cost 0.06 s, in less time. A count in the environment of the program
    reached the reader of a PDF and torch, which run on their own terms.
    """

    def test_numpy_loads_with_the_cap(self) -> None:
        env: dict[str, str] = {}
        seen: list[dict[str, str]] = []
        assert cap_blas_threads(env, lambda: seen.append(dict(env)))
        assert seen == [{"OPENBLAS_NUM_THREADS": "4"}]

    def test_no_child_gets_the_cap(self) -> None:
        env = {"PATH": "/bin"}
        cap_blas_threads(env, lambda: None)
        assert env == {"PATH": "/bin"}

    @pytest.mark.parametrize(
        "name",
        [
            "OPENBLAS_NUM_THREADS",
            "OMP_NUM_THREADS",
            "MKL_NUM_THREADS",
            "GOTO_NUM_THREADS",
        ],
    )
    def test_any_count_of_the_user_stays(self, name: str) -> None:
        """A count in any of these variables is a choice of the user."""
        env = {name: "12"}
        loaded: list[int] = []
        assert not cap_blas_threads(env, lambda: loaded.append(1))
        assert env == {name: "12"}
        assert loaded == []

    def test_the_cap_goes_when_numpy_fails_to_load(self) -> None:
        env: dict[str, str] = {}

        def broken() -> None:
            raise ImportError("no numpy")

        with pytest.raises(ImportError):
            cap_blas_threads(env, broken)
        assert env == {}


class TestEachProgramCapsTheThreads:
    """Verify each program that multiplies matrices calls the cap once."""

    @pytest.fixture()
    def capped(self, monkeypatch) -> list[int]:
        from ish.interfaces import indexer
        from ish.interfaces.cli import gui, main

        calls: list[int] = []
        for module in (indexer, gui, main):
            monkeypatch.setattr(
                module, "cap_blas_threads", lambda: calls.append(1) or True
            )
        return calls

    def test_the_process_that_refreshes_for_the_server(
        self, capped: list[int], tmp_path: Path, monkeypatch
    ) -> None:
        """A refresh with no change loads no numpy, so it calls no cap."""
        from ish import bootstrap
        from tests.unit.interfaces.test_daemon import StubEmbedder

        monkeypatch.setitem(bootstrap.EMBEDDERS, "ollama", StubEmbedder)
        from ish.application.ports.indexer import Job, Owner
        from ish.interfaces.indexer import InProcess

        (tmp_path / "a.py").write_text("def a():\n    pass\n")
        job = Job(Owner(tmp_path), create=True)
        InProcess().refresh(job, lambda _step: None)
        assert capped
        capped.clear()
        InProcess().refresh(job, lambda _step: None)
        assert capped == []

    def test_the_window(self, capped: list[int], tmp_path: Path, monkeypatch) -> None:
        from ish.interfaces.cli import gui
        from ish.interfaces.gui import app

        monkeypatch.setattr(gui, "toolkit", lambda: "")
        monkeypatch.setattr(app, "run", lambda *a, **k: None)
        assert gui.main([str(tmp_path), "--browser"]) == 0
        assert capped == [1]

    @pytest.mark.parametrize(
        "words",
        [
            ["query"],
            ["ask", "query"],
            ["chat"],
            ["index"],
            ["list", "sources"],
            ["--sweep"],
        ],
    )
    def test_a_search_an_answer_a_chat_an_index_a_listing_and_a_sweep(
        self, capped: list[int], tmp_path: Path, words: list[str]
    ) -> None:
        from ish.interfaces.cli import main

        main.main([*words, str(tmp_path), "--no-cache"])
        assert capped

    def test_a_refresh_caps_before_it_refreshes(
        self, capped: list[int], tmp_path: Path, monkeypatch
    ) -> None:
        from ish.interfaces.cli import main
        from ish.interfaces.python.api import Ish

        events: list[str] = []
        monkeypatch.setattr(main, "cap_blas_threads", lambda: events.append("cap"))
        monkeypatch.setattr(
            Ish, "refresh_all", lambda self, *a, **k: events.append("refresh")
        )
        main.main(["--refresh", "query", str(tmp_path), "--no-cache"])
        assert events[:2] == ["cap", "refresh"]

    def test_the_picker_caps_on_the_threads_that_search_and_index(
        self, monkeypatch
    ) -> None:
        """The first frame never waits for numpy, so no thread of the loop caps."""
        import asyncio
        import threading

        from ish.interfaces import refresher
        from ish.interfaces.tui import app as tui_app
        from tests.unit.interfaces.tui.fakes import FakeSession, _ready

        names: list[str] = []
        # The search thread caps in the picker, and the index thread in
        # the refresh that the picker and the chats share.
        for module in (tui_app, refresher):
            monkeypatch.setattr(
                module,
                "cap_blas_threads",
                lambda: names.append(threading.current_thread().name),
            )
        app = tui_app.IshApp(FakeSession(), Path("."))

        async def body() -> None:
            async with app.run_test() as pilot:
                await _ready(app, pilot)
                await asyncio.sleep(0.1)

        asyncio.run(body())
        assert sorted(names) == ["ish-index", "ish-search"]


class _FakeOllama:
    """A server on this machine that embeds each text as 8 numbers."""

    def __enter__(self) -> "_FakeOllama":
        import hashlib
        import json
        import threading
        from http.server import BaseHTTPRequestHandler, HTTPServer

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def _reply(self, body: dict) -> None:
                data = json.dumps(body).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def do_GET(self) -> None:
                self._reply({"models": []})

            def do_POST(self) -> None:
                size = int(self.headers["Content-Length"])
                texts = json.loads(self.rfile.read(size)).get("input", [])
                if isinstance(texts, str):
                    texts = [texts]
                vectors = [
                    [b / 255 + 0.1 for b in hashlib.sha256(t.encode()).digest()[:8]]
                    for t in texts
                ]
                self._reply({"embeddings": vectors})

            def log_message(self, *args) -> None:
                pass

        self.http = HTTPServer(("127.0.0.1", 0), Handler)
        self.address = f"127.0.0.1:{self.http.server_address[1]}"
        threading.Thread(target=self.http.serve_forever, daemon=True).start()
        return self

    def __exit__(self, *_exc) -> None:
        self.http.shutdown()
        self.http.server_close()


def _first_numpy_import(
    words: list[str],
    cwd: Path,
    *,
    home: Path | None = None,
    extra: dict[str, str] | None = None,
) -> str:
    """Return what OPENBLAS_NUM_THREADS held at the first import of numpy.

    Run the command in a fresh interpreter and a clean home. Return
    ``"never"`` when it loads no numpy.
    """
    code = (
        "import os, sys\n"
        "seen = []\n"
        "class Watch:\n"
        "    def find_spec(self, name, path=None, target=None):\n"
        "        if name == 'numpy' and not seen:\n"
        "            seen.append(os.environ.get('OPENBLAS_NUM_THREADS', 'unset'))\n"
        "sys.meta_path.insert(0, Watch())\n"
        "from ish.interfaces.cli import run\n"
        "try:\n"
        f"    run({words!r})\n"
        "except SystemExit:\n"
        "    pass\n"
        "print()\n"
        "print(seen[0] if seen else 'never')"
    )
    home = home or cwd / "home"
    env = {
        name: value
        for name, value in os.environ.items()
        if name not in USER_THREAD_VARIABLES
    }
    env.update(
        HOME=str(home),
        XDG_CONFIG_HOME=str(home / "config"),
        XDG_DATA_HOME=str(home / "data"),
        XDG_STATE_HOME=str(home / "state"),
        XDG_CACHE_HOME=str(home / "cache"),
        XDG_RUNTIME_DIR=str(home / "run"),
        ISH_CONFIG=str(home / "ish.toml"),
        **(extra or {}),
    )
    (home / "run").mkdir(parents=True, mode=0o700, exist_ok=True)
    (home / "ish.toml").write_text("")
    done = subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True,
        text=True,
        cwd=cwd,
        env=env,
        timeout=120,
    )
    return done.stdout.splitlines()[-1]


class TestTheCapComesFirst:
    """Verify numpy loads with the cap, on each path that multiplies matrices."""

    @pytest.mark.parametrize(
        "words",
        [
            ["query", "."],
            ["--refresh", "query", "."],
            ["index", "."],
            ["list", "sources", "."],
            ["--sweep", "."],
        ],
    )
    def test_numpy_first_loads_with_the_cap(
        self, tmp_path: Path, words: list[str]
    ) -> None:
        assert _first_numpy_import(words, tmp_path) == "4"

    @pytest.mark.parametrize(
        "words",
        [
            ["--version"],
            ["doctor"],
            ["service", "status"],
            ["complete", "ty"],
            ["list", "."],
        ],
    )
    def test_a_command_that_needs_no_matrix_loads_no_numpy(
        self, tmp_path: Path, words: list[str]
    ) -> None:
        """The cap loads numpy, so only a program that multiplies calls it."""
        assert _first_numpy_import(words, tmp_path) == "never"

    def test_a_refresh_of_a_changed_file_caps_before_it_embeds(
        self, tmp_path: Path
    ) -> None:
        """Index a tree, change a file, and refresh it with a query.

        The refresh writes new vectors, so it loads numpy before the
        search does. A tree with no index would load it at the cap alone.
        """
        tree = tmp_path / "tree"
        tree.mkdir()
        source = tree / "mod.py"
        source.write_text("def first():\n    return 1\n")
        home = tmp_path / "home"
        with _FakeOllama() as ollama:
            env = {"OLLAMA_HOST": ollama.address}
            _first_numpy_import(["index", "."], tree, home=home, extra=env)
            source.write_text("def first():\n    return 2\n\ndef second():\n    pass\n")
            seen = _first_numpy_import(
                ["--refresh", "query", "."], tree, home=home, extra=env
            )
        assert seen == "4"

    def test_numpy_loads_through_the_cap_function(self) -> None:
        from ish.interfaces.threads import _load_numpy

        assert _load_numpy().__name__ == "numpy"

    def test_numpy_that_is_loaded_keeps_its_count(self) -> None:
        import numpy  # noqa: F401

        assert cap_blas_threads({}) is False
