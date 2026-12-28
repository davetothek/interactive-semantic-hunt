"""Test loading parsers the user wrote."""

import json
import os
import sys
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest

from ish.adapters.parser import _plugins
from ish.adapters.parser._plugins import load_parsers, parsers_digest
from ish.application.ports.parser import Parser

GOOD = """
from pathlib import Path
from ish.domain.chunk import Chunk


class Toy:
    language = "toy"
    suffixes = frozenset({".toy"})

    def parse(self, path, source):
        return [Chunk(path=path, text=source, kind="document",
                      language="toy", symbol=path.stem,
                      start_line=1, end_line=len(source.splitlines()) or 1)]


def parser():
    return Toy()
"""


def write(directory: Path, name: str, body: str) -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / name
    path.write_text(body)
    return path


class TestDiscovery:
    """Verify a parser is found and usable."""

    def test_a_parser_is_loaded(self, tmp_path: Path) -> None:
        write(tmp_path, "toy.py", GOOD)
        found = load_parsers(tmp_path)
        assert set(found) == {"toy"}

    def test_the_loaded_parser_satisfies_the_port(self, tmp_path: Path) -> None:
        write(tmp_path, "toy.py", GOOD)
        assert isinstance(load_parsers(tmp_path)["toy"].build(), Parser)

    def test_it_parses(self, tmp_path: Path) -> None:
        write(tmp_path, "toy.py", GOOD)
        parser = load_parsers(tmp_path)["toy"].build()
        chunks = parser.parse(Path("a.toy"), "one\ntwo\n")
        assert chunks[0].language == "toy"
        assert chunks[0].end_line == 2

    def test_no_directory(self, tmp_path: Path) -> None:
        assert load_parsers(tmp_path / "absent") == {}

    def test_a_directory_that_does_not_open(self, tmp_path: Path) -> None:
        (tmp_path / "closed" / "parsers").mkdir(parents=True)
        (tmp_path / "closed").chmod(0o000)
        try:
            assert load_parsers(tmp_path / "closed" / "parsers") == {}
        finally:
            (tmp_path / "closed").chmod(0o700)

    def test_an_empty_directory(self, tmp_path: Path) -> None:
        tmp_path.mkdir(exist_ok=True)
        assert load_parsers(tmp_path) == {}

    def test_a_private_module_is_skipped(self, tmp_path: Path) -> None:
        write(tmp_path, "_helper.py", GOOD)
        assert load_parsers(tmp_path) == {}

    def test_only_python_files_are_read(self, tmp_path: Path) -> None:
        write(tmp_path, "notes.txt", "not code")
        assert load_parsers(tmp_path) == {}


class TestBadPlugins:
    """Verify one broken parser cannot stop the tool."""

    def _only_broken(self, tmp_path: Path, body: str, caplog) -> dict:
        write(tmp_path, "broken.py", body)
        write(tmp_path, "toy.py", GOOD)
        with caplog.at_level("WARNING"):
            found = load_parsers(tmp_path)
        return found

    def test_a_module_that_raises_on_import(self, tmp_path, caplog) -> None:
        found = self._only_broken(tmp_path, "raise RuntimeError('boom')\n", caplog)
        assert set(found) == {"toy"}
        assert "failed to load" in caplog.text

    def test_a_module_with_no_factory(self, tmp_path, caplog) -> None:
        found = self._only_broken(tmp_path, "x = 1\n", caplog)
        assert set(found) == {"toy"}
        assert "no parser()" in caplog.text

    def test_a_factory_that_raises(self, tmp_path, caplog) -> None:
        body = "def parser():\n    raise ValueError('nope')\n"
        found = self._only_broken(tmp_path, body, caplog)
        assert set(found) == {"toy"}
        assert "could not be built" in caplog.text

    def test_something_that_is_not_a_parser(self, tmp_path, caplog) -> None:
        body = "def parser():\n    return 42\n"
        found = self._only_broken(tmp_path, body, caplog)
        assert set(found) == {"toy"}
        assert "not a parser" in caplog.text

    def test_a_parser_with_no_language(self, tmp_path, caplog) -> None:
        body = (
            "class P:\n"
            "    language = ''\n"
            "    suffixes = frozenset({'.x'})\n"
            "    def parse(self, path, source): return []\n"
            "def parser(): return P()\n"
        )
        found = self._only_broken(tmp_path, body, caplog)
        assert set(found) == {"toy"}
        assert "no language" in caplog.text

    def test_a_parser_claiming_no_suffix(self, tmp_path, caplog) -> None:
        body = (
            "class P:\n"
            "    language = 'p'\n"
            "    suffixes = frozenset()\n"
            "    def parse(self, path, source): return []\n"
            "def parser(): return P()\n"
        )
        found = self._only_broken(tmp_path, body, caplog)
        assert set(found) == {"toy"}
        assert "no suffix" in caplog.text

    def test_a_suffix_without_a_dot(self, tmp_path, caplog) -> None:
        """Discovery matches on Path.suffix, which always has a dot."""
        body = (
            "class P:\n"
            "    language = 'p'\n"
            "    suffixes = frozenset({'toy'})\n"
            "    def parse(self, path, source): return []\n"
            "def parser(): return P()\n"
        )
        found = self._only_broken(tmp_path, body, caplog)
        assert set(found) == {"toy"}
        assert "leading dot" in caplog.text

    def test_two_parsers_claiming_one_language(self, tmp_path, caplog) -> None:
        write(tmp_path, "a_toy.py", GOOD)
        write(tmp_path, "b_toy.py", GOOD)
        with caplog.at_level("WARNING"):
            found = load_parsers(tmp_path)
        assert set(found) == {"toy"}
        assert "claim the language" in caplog.text


class TestRegistryIntegration:
    """Verify how a user parser meets the built-in ones."""

    def test_it_joins_the_registry(self, tmp_path, monkeypatch) -> None:
        from ish import bootstrap
        from ish.settings import Settings

        write(tmp_path, "toy.py", GOOD)
        monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path.parent))
        (tmp_path.parent / "ish").mkdir(exist_ok=True)
        target = tmp_path.parent / "ish" / "parsers"
        target.mkdir(parents=True, exist_ok=True)
        (target / "toy.py").write_text(GOOD)

        available = bootstrap.all_parsers(Settings())
        assert "toy" in available
        assert "python" in available

    def test_a_user_parser_replaces_a_built_in(self, tmp_path, monkeypatch) -> None:
        """This is how a project teaches ish its own dialect."""
        from ish import bootstrap
        from ish.settings import Settings

        body = GOOD.replace('language = "toy"', 'language = "python"').replace(
            'language="toy"', 'language="python"'
        )
        target = tmp_path / "ish" / "parsers"
        target.mkdir(parents=True, exist_ok=True)
        (target / "mine.py").write_text(body)
        monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))

        built = bootstrap.all_parsers(Settings())["python"].build()
        assert built.suffixes == frozenset({".toy"})

    def test_plugins_can_be_turned_off(self, tmp_path, monkeypatch) -> None:
        from dataclasses import replace

        from ish import bootstrap
        from ish.settings import Settings

        target = tmp_path / "ish" / "parsers"
        target.mkdir(parents=True, exist_ok=True)
        (target / "toy.py").write_text(GOOD)
        monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))

        assert "toy" not in bootstrap.all_parsers(replace(Settings(), plugins=False))


class TestOwnVocabulary:
    """Verify a user parser may name itself the way a registered one does."""

    SPEAKS = GOOD.replace(
        '    suffixes = frozenset({".toy"})',
        '    suffixes = frozenset({".toy"})\n'
        '    aliases = frozenset({"ty", "plaything"})\n'
        '    category = "doc"',
    )

    def test_declared_aliases_and_category_are_kept(self, tmp_path: Path) -> None:
        write(tmp_path, "toy.py", self.SPEAKS)
        found = load_parsers(tmp_path)["toy"]
        assert found.aliases == frozenset({"ty", "plaything"})
        assert found.category == "doc"

    def test_a_parser_that_says_nothing_holds_code_and_has_no_alias(
        self, tmp_path: Path
    ) -> None:
        write(tmp_path, "toy.py", GOOD)
        found = load_parsers(tmp_path)["toy"]
        assert found.aliases == frozenset()
        assert found.category == "code"

    def test_the_alias_reaches_a_search(self, tmp_path, monkeypatch) -> None:
        """A plugin's own spelling narrows a search, like a built-in one."""
        from ish import bootstrap
        from ish.settings import Settings

        target = tmp_path / "ish" / "parsers"
        target.mkdir(parents=True, exist_ok=True)
        (target / "toy.py").write_text(self.SPEAKS)
        monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))

        words = bootstrap.build_vocabulary(Settings())
        assert words.resolve("ty") == "toy"
        assert "plaything" in words.spellings


class TestLateFailures:
    """Verify the guards around building a parser after discovery."""

    def test_a_parser_removed_after_discovery(self, tmp_path: Path) -> None:
        """Discovery and use are separate moments."""
        path = write(tmp_path, "toy.py", GOOD)
        factory = load_parsers(tmp_path)["toy"].build
        path.unlink()

        with pytest.raises(ValueError, match="no longer be loaded"):
            factory()

    def test_a_file_importlib_cannot_describe(
        self, tmp_path: Path, monkeypatch, caplog
    ) -> None:
        import importlib.util

        write(tmp_path, "toy.py", GOOD)
        monkeypatch.setattr(
            importlib.util, "spec_from_file_location", lambda *a, **k: None
        )
        with caplog.at_level("WARNING"):
            assert load_parsers(tmp_path) == {}
        assert "Cannot load a parser" in caplog.text


class TestDigest:
    """Verify the digest changes with each file that a parser can come from."""

    def test_no_module_gives_no_digest(self, tmp_path: Path) -> None:
        assert parsers_digest(tmp_path / "absent") == ""
        assert parsers_digest(tmp_path) == ""
        write(tmp_path, "notes.txt", "not code")
        assert parsers_digest(tmp_path) == ""

    def test_each_change_of_a_module_gives_another_digest(self, tmp_path: Path) -> None:
        seen = []
        toy = write(tmp_path, "toy.py", GOOD)
        seen.append(parsers_digest(tmp_path))
        toy.write_text(GOOD + "\n")
        seen.append(parsers_digest(tmp_path))
        helper = write(tmp_path, "_helper.py", "x = 1\n")
        seen.append(parsers_digest(tmp_path))
        helper.rename(tmp_path / "_other.py")
        seen.append(parsers_digest(tmp_path))
        assert len(set(seen)) == 4
        assert {len(digest) for digest in seen} == {12}
        (tmp_path / "_other.py").unlink()
        toy.write_text(GOOD)
        assert parsers_digest(tmp_path) == seen[0]

    def test_a_module_that_nobody_can_read_counts_by_its_name(
        self, tmp_path: Path
    ) -> None:
        """Its bytes change the digest once somebody can read it."""
        (tmp_path / "toy.py").mkdir()
        unread = parsers_digest(tmp_path)
        assert unread
        (tmp_path / "toy.py").rmdir()
        write(tmp_path, "toy.py", "")
        assert parsers_digest(tmp_path) != unread

    def test_the_lock_file_of_an_editor_does_not_count(
        self, tmp_path: Path, caplog
    ) -> None:
        """Emacs makes a dangling link for each file with an unsaved edit."""
        write(tmp_path, "toy.py", GOOD)
        before = parsers_digest(tmp_path)
        (tmp_path / ".#toy.py").symlink_to("nobody@nowhere.1")
        assert parsers_digest(tmp_path) == before
        assert set(load_parsers(tmp_path)) == {"toy"}
        assert not caplog.records

    def test_a_parser_that_works_with_no_edit_gives_another_digest(
        self, tmp_path: Path, monkeypatch
    ) -> None:
        """The files were read with the built-in parser until then."""
        plugins, library = tmp_path / "plugins", tmp_path / "library"
        plugins.mkdir()
        library.mkdir()
        monkeypatch.syspath_prepend(str(library))
        monkeypatch.setitem(sys.modules, "_ish_test_library", None)
        write(plugins, "toy.py", f"import _ish_test_library\n{GOOD}")
        failed = parsers_digest(plugins)
        assert parsers_digest(plugins) == failed
        del sys.modules["_ish_test_library"]
        write(library, "_ish_test_library.py", "")
        assert parsers_digest(plugins) != failed


class TestLoadAfterAnEdit:
    """Verify a load gives the code that the directory holds now.

    Old code under the digest of the new code leaves the old chunks for ever.
    """

    def test_an_edit_that_keeps_the_size_and_the_time_is_loaded(
        self, tmp_path: Path
    ) -> None:
        """Python would take the bytecode of the first load as current."""
        path = write(tmp_path, "toy.py", GOOD)
        os.utime(path, (1_000_000_000, 1_000_000_000))
        assert set(load_parsers(tmp_path)) == {"toy"}
        path.write_text(GOOD.replace('"toy"', '"yot"'))
        os.utime(path, (1_000_000_000, 1_000_000_000))
        assert set(load_parsers(tmp_path)) == {"yot"}

    @pytest.fixture()
    def helped(self, tmp_path: Path, monkeypatch) -> Path:
        """Return a directory whose parser takes its language from a helper.

        The helper takes it from another helper of the directory.
        """
        monkeypatch.syspath_prepend(str(tmp_path))
        for name in ("_ish_test_helper", "_ish_test_names"):
            # Record the absence of the module, so the end of the test drops it.
            monkeypatch.setitem(sys.modules, name, None)
            del sys.modules[name]
        body = GOOD.replace('language = "toy"', "language = NAME")
        write(tmp_path, "toy.py", f"from _ish_test_helper import NAME\n{body}")
        write(tmp_path, "_ish_test_helper.py", "from _ish_test_names import NAME\n")
        write(tmp_path, "_ish_test_names.py", 'NAME = "one"\n')
        return tmp_path

    def test_a_helper_that_a_parser_imports_is_read_again(self, helped: Path) -> None:
        """A resident program kept the first import of each helper."""
        assert set(load_parsers(helped)) == {"one"}
        write(helped, "_ish_test_names.py", 'NAME = "second"\n')
        assert set(load_parsers(helped)) == {"second"}

    def test_a_helper_that_goes_is_not_kept(self, helped: Path, caplog) -> None:
        """A new process cannot load the parser, so this one must not either."""
        assert set(load_parsers(helped)) == {"one"}
        (helped / "_ish_test_names.py").unlink()
        assert load_parsers(helped) == {}
        assert "_ish_test_names" in caplog.text

    @pytest.mark.parametrize("new_process", [False, True])
    def test_an_edit_of_a_helper_that_keeps_its_size_and_time_is_loaded(
        self, helped: Path, monkeypatch, new_process: bool
    ) -> None:
        """Python would take the bytecode file of the helper as current."""
        monkeypatch.setattr(sys, "dont_write_bytecode", False)
        names = helped / "_ish_test_names.py"
        os.utime(names, (1_000_000_000, 1_000_000_000))
        assert set(load_parsers(helped)) == {"one"}
        names.write_text('NAME = "two"\n')
        os.utime(names, (1_000_000_000, 1_000_000_000))
        if new_process:
            monkeypatch.setattr(_plugins, "_seen", {})
            del sys.modules["_ish_test_helper"], sys.modules["_ish_test_names"]
        assert set(load_parsers(helped)) == {"two"}

    def test_a_helper_that_stays_is_imported_once(self, helped: Path) -> None:
        load_parsers(helped)
        first = sys.modules["_ish_test_helper"]
        load_parsers(helped)
        assert sys.modules["_ish_test_helper"] is first

    @pytest.mark.parametrize("step", ["load", "build"])
    def test_a_load_waits_for_the_import_of_another_thread(
        self, helped: Path, monkeypatch, caplog, step: str
    ) -> None:
        """ish-mcp refreshes each tree on a thread, and one lost its parser.

        Edit the directory and load it while another thread imports a helper,
        for a load of its own or for the build of a parser. The helper goes
        on when the load of this thread waits, or when it forgot the helper.
        """
        importing, reached = threading.Event(), threading.Event()
        names = helped / "_ish_test_names.py"
        build = load_parsers(helped)["one"].build
        for name in ("_ish_test_helper", "_ish_test_names"):
            del sys.modules[name]
        write(
            helped,
            names.name,
            "import _ish_test_events as events\nevents.importing.set()\n"
            'assert events.reached.wait(10)\nNAME = "one"\n',
        )
        events = SimpleNamespace(importing=importing, reached=reached)
        monkeypatch.setitem(sys.modules, "_ish_test_events", events)
        forget = _plugins._forget

        class Lock:
            """The lock of the module, which tells when a thread waits for it."""

            held = _plugins._LOADING

            def __enter__(self) -> None:
                if not self.held.acquire(blocking=False):
                    reached.set()
                    self.held.acquire()

            def __exit__(self, *_exc) -> None:
                self.held.release()

        def forgotten(path: Path) -> None:
            forget(path)
            if path == names and importing.is_set():
                reached.set()

        monkeypatch.setattr(_plugins, "_LOADING", Lock())
        monkeypatch.setattr(_plugins, "_forget", forgotten)
        found: list[set[str]] = []

        def other() -> None:
            if step == "load":
                found.append(set(load_parsers(helped)))
            else:
                found.append({build().language})

        thread = threading.Thread(target=other)
        thread.start()
        assert importing.wait(10)
        write(helped, "_ish_test_other.py", "")
        found.append(set(load_parsers(helped)))
        thread.join()
        assert found == [{"one"}, {"one"}]
        assert not caplog.records

    def test_a_parser_is_compiled_once_for_each_version(
        self, tmp_path: Path, monkeypatch
    ) -> None:
        """One search loads the directory several times."""
        path = write(tmp_path, "toy.py", GOOD)
        _plugins._compiled.cache_clear()
        for _ in range(3):
            load_parsers(tmp_path)["toy"].build()
        assert _plugins._compiled.cache_info().misses == 1
        path.write_text(GOOD + "\n")
        load_parsers(tmp_path)
        assert _plugins._compiled.cache_info().misses == 2

    def test_a_module_of_another_place_with_the_same_name_stays(
        self, tmp_path: Path
    ) -> None:
        write(tmp_path, "json.py", GOOD)
        assert set(load_parsers(tmp_path)) == {"toy"}
        assert sys.modules["json"] is json
