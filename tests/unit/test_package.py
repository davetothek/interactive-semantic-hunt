"""Test the package root and the layer boundary it must respect."""

import re
import subprocess
import sys
import tomllib
from pathlib import Path

from ish.interfaces.python.api import Ish


def test_ish_instantiates() -> None:
    """Confirm the skeleton API class can be constructed."""
    instance = Ish()
    assert isinstance(instance, Ish)


def test_package_root_imports_no_layers() -> None:
    """Confirm ``import ish`` pulls in no layer modules.

    Run in a fresh interpreter so modules imported by other tests
    cannot mask a violation.
    """
    code = (
        "import ish, sys; "
        "layers = ('ish.interfaces', 'ish.application', "
        "'ish.adapters', 'ish.bootstrap'); "
        "bad = [m for m in sys.modules if m.startswith(layers)]; "
        "assert not bad, bad"
    )
    result = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True
    )
    assert result.returncode == 0, result.stderr


def test_the_st_extra_takes_no_release_that_trusts_a_local_folder() -> None:
    """A tree can name a folder of its own as the model.

    Before 6.0, sentence-transformers runs the Python code of such a
    folder with no ``trust_remote_code``.
    """
    project = Path(__file__).resolve().parents[2] / "pyproject.toml"
    extras = tomllib.loads(project.read_text())["project"]["optional-dependencies"]
    (requirement,) = extras["st"]
    lowest = re.fullmatch(r"sentence-transformers>=(\d+)\.(\d+)", requirement)
    assert lowest is not None
    assert tuple(map(int, lowest.groups())) >= (6, 0)
