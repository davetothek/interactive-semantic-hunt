"""Test what the modules that no interface owns import."""

import subprocess
import sys

import pytest


class TestWhatTheSharedModulesImport:
    """A module that no interface owns loads no screen library and no adapter."""

    @pytest.mark.parametrize(
        "module", ["ish.interfaces.vocabulary", "ish.interfaces.results"]
    )
    def test_a_fresh_interpreter_loads_no_screen_and_no_adapter(
        self, module: str
    ) -> None:
        code = (
            f"import sys, {module}\n"
            "banned = ('textual', 'nicegui', 'rich', 'numpy', 'ish.adapters',"
            " 'ish.bootstrap', 'ish.interfaces.tui', 'ish.interfaces.gui')\n"
            "print(*sorted(m for m in sys.modules"
            " if any(m == b or m.startswith(b + '.') for b in banned)))"
        )
        done = subprocess.run(
            [sys.executable, "-c", code], capture_output=True, text=True, check=True
        )
        assert done.stdout.split() == []
